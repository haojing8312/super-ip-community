"""One bounded technical bundle for native, HTTP and offline consumers.

Only fixed machine sources are available without authentication. Owned task and
setup projections must be supplied by their authenticated service adapters.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
import uuid
import zipfile

from .. import __version__
from ..support_diagnostics import SupportDiagnostics, utc_now
from .projection import (SPEECH_PROCESS_STAGES, identifier, native_runtime_identifier, process_log, process_record, speech_job, timestamp, version)
from .safe_io import read_json, read_tail, safe_path
from .system_info import environment, speech_versions, windows_crash


MAX_CONTENT = 32 * 1024 * 1024
MAX_ITEM = 1024 * 1024
MAX_ENTRIES = 512
_EXPORT_LOCK = threading.RLock()
FILE_RETRY_SECONDS = 1.0


def _retry_shared_file(operation, timeout):
    deadline = time.monotonic() + timeout
    while True:
        try:
            return operation()
        except OSError as exc:
            if getattr(exc, 'winerror', None) not in (32, 33) or time.monotonic() >= deadline:
                raise
            time.sleep(min(.05, max(0, deadline - time.monotonic())))


class BundleError(RuntimeError):
    def __init__(self, message, *, code='unavailable'):
        super().__init__(message)
        self.code = code


class DiagnosticBundle:
    def __init__(self, root: Path, *, browser_events=None, task_report=None, setup_report=None, execution_id=None, owner=None,
                 task_reports=None, scope_note=None):
        self.root = Path(root).absolute()
        self.report_id = uuid.uuid4().hex
        self.created_at = utc_now()
        self.files = {}
        self.sources = []
        self.total = 0
        self.browser_events = browser_events
        self.task_report = task_report
        self.task_reports = list(task_reports or [])
        self.scope_note = scope_note
        self.coverage = {}
        self.collected = False
        self.setup_report = setup_report
        self.owner = owner
        if execution_id is not None and not re.fullmatch(r"[a-f0-9]{32}", str(execution_id)):
            raise BundleError("请选择有效的问题记录。")
        self.execution_id = execution_id

    @property
    def partial(self):
        return self.coverage.get('status') == 'incomplete' or any(item.get('required') and item['status'] != 'collected' for item in self.sources)

    @staticmethod
    def filename():
        return "工作台-故障资料-" + uuid.uuid4().hex[:12] + ".zip"

    def add(self, name, value, *, essential=False):
        raw = (json.dumps(value, ensure_ascii=False, separators=(',', ':')) + "\n").encode("utf-8")
        reserve = min(262144, MAX_CONTENT // 16)
        limit = MAX_CONTENT if essential or name in {'environment.json', 'summary.json'} else MAX_CONTENT - reserve
        old_size = len(self.files.get(name, b''))
        if len(raw) > MAX_ITEM or self.total - old_size + len(raw) > limit or (name not in self.files and len(self.files) >= (MAX_ENTRIES-2 if essential else MAX_ENTRIES-12)):
            self.sources.append({"source": name, "status": "truncated", "reason": "bundle_budget", "required": True})
            return False
        self.files[name] = raw
        self.total += len(raw) - old_size
        return True

    def add_timeline(self, events, browser):
        from .timeline import priority
        ranked = sorted(enumerate(events), key=lambda pair: (priority(pair[1]), pair[0]))
        selected = ranked[-2000:]
        retained = [row for _, row in sorted(selected)]
        payload = {'events': retained, 'browser_events': browser}
        while len((json.dumps(payload, ensure_ascii=False, indent=2) + '\n').encode()) > MAX_ITEM and len(retained) > 1:
            size = len((json.dumps(payload, ensure_ascii=False, indent=2) + '\n').encode())
            keep = max(1, min(len(retained)-1, int(len(retained)*MAX_ITEM/size*.95)))
            selected = selected[-keep:]
            retained = [row for _, row in sorted(selected)]
            payload['events'] = retained
        self.add('timeline.json', payload)
        kept = {index for index, _ in selected}
        critical = [row for i, row in enumerate(events) if i not in kept and priority(row) >= 3]
        paths, chunk, size, omitted = [], [], 0, 0
        def save_chunk():
            nonlocal chunk, size, omitted
            name = f'timeline-critical/{len(paths)+1}.json'
            if len(self.files) < 120 and self.add(name, {'events': chunk}, essential=True):
                paths.append({'archive_path': name, 'events': len(chunk)})
            else:
                omitted += len(chunk)
            chunk, size = [], 0
        for row in critical:
            row_size = len(json.dumps(row, ensure_ascii=False, indent=2).encode('utf-8')) + 64
            if chunk and size + row_size > MAX_ITEM * .85:
                save_chunk()
            chunk.append(row); size += row_size
        if chunk:
            save_chunk()
        if paths or omitted:
            self.add('timeline-index.json', {'schema': 1, 'parts': paths,
                     'evidence_status': 'incomplete' if omitted else 'complete', 'critical_omitted': omitted, 'ordinary_history_omitted': len(events)-len(retained)-len(critical)}, essential=True)
        if omitted or any(row.get('event') in {'diagnostic_history_gap', 'diagnostic_source_gap'} for row in events):
            self.sources.append({'source': 'timeline_critical', 'status': 'truncated', 'required': True,
                                 'omitted_events': omitted, 'reason': 'critical_history_incomplete'})
        if len(retained) < len(events):
            self.sources.append({'source': 'timeline_projection', 'status': 'truncated', 'required': True,
                                 'original_events': len(events), 'retained_events': len(retained)})

    def add_task(self, report):
        return self.add_task_at(report, 'tasks')

    def add_task_at(self, report, prefix):
        from .submission import collection_sources
        self.sources.extend(collection_sources(report))
        size = len((json.dumps(report, ensure_ascii=False, indent=2) + '\n').encode())
        if size <= MAX_ITEM and self.total + size <= MAX_CONTENT - min(65536, MAX_CONTENT // 16):
            self.add(prefix + '/task-diagnostics.json', report)
            return
        fields = ('files', 'agent_executions', 'tool_executions', 'artifacts', 'stage_events')
        metadata = {k: v for k, v in report.items() if k not in fields}
        for field in fields:
            references = []
            for index, entry in enumerate(report.get(field, [])):
                path = f'{prefix}/{field}/{index+1}.json'
                included = self.add(path, entry)
                references.append({'name': entry.get('name', entry.get('source', entry.get('directory'))), 'status': entry.get('status'),
                                   'archive_path': path if included else None,
                                   'archive_status': 'included' if included else 'truncated'})
            metadata[field] = references
        metadata['files_split'] = True
        self.add(prefix + '/task-diagnostics.json', metadata, essential=True)

    def source_json(self, relative):
        from .quota import QuotaStore
        if QuotaStore(self.root).speech_expired(self.root / relative):
            self.sources.append({'source': relative, 'status': 'expired'})
            return None
        value, info = read_json(self.root, self.root / relative)
        self.sources.append({"source": relative, **info})
        return value

    def attempt(self, name, collect, fallback, *, required=True):
        """A broken collector must not destroy evidence from the other sources."""
        try:
            return collect()
        except Exception as exc:
            from .error_details import error_excerpt
            self.sources.append({'source': name, 'status': 'collector_failed', 'required': required})
            self.add('collection-errors/' + name + '.json',
                     {'error': error_excerpt(type(exc).__name__ + ': ' + str(exc))}, essential=True)
            return fallback

    def log(self, relative, *, required=False):
        from .quota import QuotaStore
        if QuotaStore(self.root).speech_expired(self.root / relative):
            self.sources.append({'source': relative, 'status': 'expired', 'required': required})
            return None
        raw, info = read_tail(self.root, self.root / relative)
        self.sources.append({"source": relative, "required": required, **info})
        return process_log(raw) if raw is not None else None

    def collect(self):
        self.add("environment.json", self.attempt('environment', environment, {'status': 'unavailable'}))
        from .components import collect_components
        components, component_sources = self.attempt('component_history', lambda: collect_components(self.root), ({}, []))
        self.sources.extend(component_sources)
        self.add('components/lifecycle.json', components, essential=True)
        # Selected task errors must win the budget before generic polling history.
        if self.task_report is not None:
            self.add_task(self.task_report)
            self.sources.append({"source": "owned_task_directory", "required": True,
                                 "status": "collected" if self.task_report.get('directory_available') else "missing"})
            omitted = self.task_report.get('collection', {}).get('files_omitted', 0)
            if omitted:
                self.sources.append({'source': 'owned_task_files', 'status': 'truncated', 'required': True, 'omitted_files': omitted})
        for index, report in enumerate(self.task_reports):
            self.add_task_at(report, f'tasks/recent/{index+1}')
        if hasattr(self, 'selection'):
            self.add('tasks/selection.json', self.selection, essential=True)
        if hasattr(self, 'task_catalog'):
            catalog = self.task_catalog
            self.sources.extend({'source':'catalog:'+s['source'],'status':s['status'],'required':True}
                                for s in catalog.get('sources',[]) if s.get('status')!='collected')
            records = catalog.get('records', [])
            parts = []
            for offset in range(0, len(records), 500):
                name = f'tasks/catalog/{len(parts)+1}.json'
                if self.add(name, {'records': records[offset:offset+500]}):
                    parts.append(name)
            self.add('tasks/catalog.json', {**{k:v for k,v in catalog.items() if k!='records'},
                                           'record_count':len(records),'parts':parts}, essential=True)
        if getattr(self, 'export_notes', None):
            self.add('collection-errors/export-request.json', {'attempts': self.export_notes}, essential=True)
        if self.scope_note:
            self.sources.append({'source': 'account_context', 'status': self.scope_note, 'required': True})
        from ..workdir_migration import diagnostic_report
        migration = self.attempt('work_directory', lambda: diagnostic_report(self.root), None, required=False)
        if migration:
            self.add("work-directory-migration.json", migration, essential=True)
        # The legacy report remains compatible; fixed-root reads must also reject links.
        logger = SupportDiagnostics(self.root)
        logger.root = self.root / "diagnostics"
        task_ids = {self.task_report.get('task', {}).get('id')} if self.task_report else None
        if task_ids is not None:
            # The authenticated projection contains only same-source owned rows.
            # Include parents so batch creation/rejection survives child exports.
            lineage = self.task_report.get('submission', {})
            related = [self.task_report.get('task', {}), *lineage.get('related_jobs', [])[:20], *lineage.get('batches', [])[:21]]
            for item in related:
                task_ids.update(value for value in (item.get('id'), item.get('parent_task_id')) if isinstance(value, str))
        from .execution_store import read_execution_evidence
        invocations, info = self.attempt('execution_evidence', lambda: read_execution_evidence(self.root, owner=self.owner, task_ids=task_ids),
                                         ([], {'status': 'collector_failed'}))
        if info['status'] != 'not_applicable':
            self.sources.append({'source': 'execution_evidence', 'required': info['status'] != 'truncated' or bool(info.get('critical_omitted')), **info})
        for index, invocation in enumerate(invocations):
            self.add(f'executions/{index+1}.json', invocation)
        report = self.attempt('technical_events', lambda: logger.report(owner=self.owner, task_ids=task_ids),
                              {'events': [], 'read_failed': True, 'write_health': {}})
        events = report["events"]
        from .event_schema import browser_event
        browser = [browser_event(row) for row in self.browser_events[-100:] if isinstance(row, dict)] if isinstance(self.browser_events, list) else []
        seen = {row.get('id') for row in events if row.get('id')}
        browser = [row for row in browser if row and (not row.get('id') or row['id'] not in seen)]
        self.add_timeline(events, browser)
        from .events import read_events
        detailed, failed, clipped = self.attempt('detailed_events', lambda: read_events(self.root, category='debug', max_bytes=1024**2,
                                               owner=self.owner, task_ids=task_ids), ([], True, False), required=False)
        if detailed:
            # Keep complete newest records within the per-item JSON budget.
            while len(json.dumps(detailed, ensure_ascii=False, indent=2).encode()) > MAX_ITEM - 128:
                detailed = detailed[len(detailed)//4 + 1:]
                clipped = True
            self.add('detailed-events.json', {'events': detailed})
        self.sources.append({'source': 'detailed_events', 'status': 'unreadable' if failed else 'truncated' if clipped else 'collected'})
        try:
            from .quota import QuotaStore
            self.add('diagnostic-storage.json', {'managed': QuotaStore(self.root).usage(read_only=True),
                'excludes': ['business_data', 'legacy_raw_logs', 'user_saved_exports'], 'observed_now': True})
        except Exception:
            self.sources.append({'source': 'diagnostic_storage', 'status': 'unreadable'})
        limited = report.get('read_limited') or len(events) > 2000
        self.sources.append({"source": "technical_events", "status": "unreadable" if report["read_failed"] else 'truncated' if limited else "collected", 'required': True})
        write_health = report.get('write_health', {})
        self.add('diagnostic-write-health.json', write_health)
        from .incidents import read_incidents
        incidents, incident_limited = self.attempt('incident_history', lambda: read_incidents(self.root, owner=self.owner, task_ids=task_ids), ([], True))
        for index, value in enumerate(incidents):
            self.add(f'incidents/{index+1}.json', value)
        self.sources.append({'source': 'incident_history', 'status': 'truncated' if incident_limited else 'collected', 'required': True})

        folder = "runtimes/ai-edit-alignment/"
        selected = self.source_json(folder + f"diagnostic-runs/{self.execution_id}.json") if self.execution_id else None
        if self.execution_id and not selected:
            raise BundleError("这次问题的记录已不可用，请选择其他问题。", code='missing_record')
        if selected and (selected.get('execution_id') != self.execution_id or
                         selected.get('stage') not in SPEECH_PROCESS_STAGES):
            raise BundleError("这次问题的记录已不可用，请选择其他问题。", code='missing_record')
        job = self.source_json(folder + "setup-job.json")
        if selected and job and job.get("id") != selected.get("run_id"):
            job = None
        if job:
            self.add("components/speech.json", speech_job(job))
        failed_stage = speech_job(job).get('stage') if job else None
        recovered = None
        if not selected and job:
            # 0.23 wrote per-execution logs, but its quota allowlist rejected
            # dependencies/venv pointers. Recover that existing failure by its
            # exact generated filename; never scan or rerun the installer.
            error = job.get('error') if isinstance(job.get('error'), dict) else {}
            details = error.get('details') if isinstance(error.get('details'), dict) else {}
            log_name = details.get('log_file')
            if isinstance(log_name, str) and re.fullmatch(r'[a-f0-9]{32}\.log', log_name):
                candidate = self.source_json(folder + f'diagnostic-runs/{log_name[:-4]}.json')
                if (candidate and candidate.get('run_id') == job.get('id') and
                        candidate.get('stage') == failed_stage and
                        candidate.get('execution_id') == log_name[:-4]):
                    recovered = candidate
        processes = []
        # Preserve each actual subprocess stage plus legacy install records.
        for stage in SPEECH_PROCESS_STAGES:
            if selected and selected.get("stage") != stage:
                continue
            if selected:
                record = selected
            elif recovered and recovered.get('stage') == stage:
                record = recovered
            else:
                record = self.source_json(folder + f"diagnostic-{stage}.json")
            required = bool(selected or (job and failed_stage == stage))
            if record and (record.get('stage') != stage or
                           (required and job and record.get('run_id') != job.get('id'))):
                record = None
            if required and not record:
                self.sources.append({'source': f'speech_{stage}_record', 'status': 'missing', 'required': True})
            projected = process_record(record) if record else None
            if projected:
                processes.append((stage, projected))
                self.add(f"processes/speech-{stage}.json", projected)
                if projected.get('output_truncated'):
                    self.sources.append({'source': f'speech_{stage}_capture', 'status': 'truncated', 'required': True})
            # New executions have independent logs; legacy files are compatibility-only.
            execution = projected.get("execution_id") if projected else None
            path = folder + (f"diagnostic-runs/{execution}.log" if execution else f"{stage}.log")
            log = self.log(path, required=required)
            if log is not None:
                self.add(f"processes/speech-{stage}-output.json", log)
        marker = self.source_json(folder + "ready.json")
        if marker:
            self.add("components/speech-ready.json", {"component_id": identifier(marker.get("component_id")),
                "native_runtime_id": native_runtime_identifier(marker.get('native_runtime_id')),
                "native_runtime_version": version(marker.get('native_runtime_version')),
                "verified_at": timestamp(marker.get("verified_at")),
                "schema": marker.get("schema") if type(marker.get("schema")) is int else None})
        # Installed package version metadata, without importing any native libraries.
        self.add("components/package-versions.json", {"packages": self.attempt('package_versions', lambda: speech_versions(self.root / folder), []), "imports_executed": False,
                                                     "observed_now": True})
        for relative in ("service.log", "updates/install.log"):
            value = self.log(relative)
            if value is not None:
                self.add("processes/" + relative.replace("/", "-") + ".json", value)
        crash_process = next((value for stage, value in reversed(processes) if value.get("status") == "failed"), None)
        info, crashes = self.attempt('windows_crash', lambda: windows_crash(crash_process, self.root / folder / "venv/Scripts/python.exe"),
                                    ({'status': 'collector_failed'}, None), required=False)
        self.sources.append({"source": "windows_application_error", **info})
        if crashes:
            self.add("crashes/windows.json", crashes)
        platform_startup = self.source_json('browser-host-failure.json')
        if platform_startup:
            from .error_details import redact_error
            self.add('components/platform-browser-startup.json', {
                key:redact_error(platform_startup.get(key,'')) for key in ('stage','code','message','at')})
        if self.setup_report is not None:
            self.add("components/preparation.json", self.setup_report)
        else:
            self.sources.append({"source": "member_tasks_and_preparation", "status": "ownership_unverified"})
        scope = 'owned_task' if self.task_report is not None else 'account' if self.owner is not None else 'machine'
        from .coverage import coverage_report
        self.coverage = coverage_report(task_reports=([self.task_report] if self.task_report is not None else self.task_reports),
                                        sources=self.sources, write_health=write_health, scope=scope)
        self.add('evidence-coverage.json', self.coverage, essential=True)
        self.add("summary.json", {"report_id": self.report_id, "created_at": self.created_at,
            "version": __version__, "scope": scope, 'evidence_status': self.coverage['status'],
            "speech_failure": speech_job(job) if job else None,
            "selected_execution": self.execution_id,
            "root_cause": "unknown", "raw_logs_included": False, "uploads_performed": False})
        self.collected = True
        return self

    def archive(self):
        if not _EXPORT_LOCK.acquire(blocking=False):
            raise BundleError("正在导出故障资料，请等待完成。")
        try:
            from .export_lock import collection_lock
            from .quota import QuotaUnavailable
            try:
                with collection_lock(self.root):
                    return self._archive()
            except QuotaUnavailable:
                raise BundleError('正在导出故障资料，请等待完成。') from None
        finally:
            _EXPORT_LOCK.release()

    def _archive(self):
        if not self.collected:
            self.collect()
        manifest = {"schema": 1, "report_id": self.report_id, "created_at": self.created_at, "version": __version__,
                    "collector_version": 5, "partial": self.partial, "sources": self.sources,
                    'evidence_status': self.coverage.get('status', 'unknown'),
                    "limits": {"max_content_bytes": MAX_CONTENT, "max_item_bytes": MAX_ITEM, "source_tail_bytes": 512 * 1024},
                    "files": [{"name": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                              for name, raw in self.files.items()]}
        explanation = ("超级 IP 工作台故障资料\n报告编号：" + self.report_id + "\n版本：" + __version__ +
            "\n包含技术事件、运行步骤与可取得的故障信息，不包含原始日志全文、账号密码、稿件或音视频。\n"
            "未自动上传。缺少记录不代表没有问题，未识别错误不代表运行正常。\n"
            "manifest.json 记录缺失、读取失败、截断、权限限制和采集范围。\n"
            "当前退出原因与最终根因分开记录；root_cause=unknown 表示仍需核查。\n").encode("utf-8")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as output:
            output.writestr("说明.txt", explanation)
            output.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            for name, raw in self.files.items():
                output.writestr(name, raw)
        raw = buffer.getvalue()
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if archive.testzip() is not None:
                raise BundleError("故障资料校验未通过，请重新导出。")
        from .inspect_bundle import inspect_bundle, InspectionError
        try:
            inspect_bundle(raw)
        except InspectionError:
            raise BundleError('故障资料内容校验未通过，请保留现有资料后重新导出。') from None
        return raw

    def save(self, destination: Path, *, archive=None):
        destination = Path(destination).absolute()
        if not destination.parent.is_dir() or not safe_path(destination.parent, destination):
            raise BundleError("保存位置不可用，请选择其他文件夹。")
        if destination.exists():
            raise BundleError("同名文件已存在，请选择其他文件名。")
        if not _EXPORT_LOCK.acquire(blocking=False):
            raise BundleError("正在导出故障资料，请等待完成。")
        temporary = None
        try:
            raw = self.archive() if archive is None else archive
            from .inspect_bundle import inspect_bundle, InspectionError
            try:
                inspect_bundle(raw)
            except InspectionError:
                raise BundleError('故障资料内容校验未通过，请重新导出。') from None
            if len(raw) > MAX_CONTENT + 128 * 1024:
                raise BundleError("故障资料超出大小限制，请联系支持人员。")
            with zipfile.ZipFile(io.BytesIO(raw)) as check:
                members = check.infolist()
                if (len(members) > MAX_ENTRIES or sum(item.file_size for item in members) > MAX_CONTENT + 128 * 1024 or
                        any(item.filename.startswith(('/', '\\')) or '..' in item.filename.replace('\\', '/').split('/') for item in members)):
                    raise BundleError("故障资料校验未通过，请重新导出。")
                if check.testzip() is not None:
                    raise BundleError("故障资料校验未通过，请重新导出。")
                manifest = json.loads(check.read('manifest.json'))
                if not isinstance(manifest, dict) or not re.fullmatch(r'[a-f0-9]{32}', str(manifest.get('report_id', ''))):
                    raise BundleError("故障资料校验未通过，请重新导出。")
                self.report_id = manifest['report_id']
            with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".superip-diagnostics-", suffix=".zip", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            # Link creates the final name atomically and refuses to replace an existing file.
            if os.name == 'nt':
                _retry_shared_file(lambda: os.rename(temporary, destination), FILE_RETRY_SECONDS)
            else:
                os.link(temporary, destination)
            return {"status": "saved", "report_id": self.report_id, "partial": manifest.get('partial') is True,
                    'size_bytes': len(raw),
                    'evidence_status': manifest.get('evidence_status', 'unknown')}
        except OSError as exc:
            if getattr(exc, 'winerror', None) in (32, 33):
                raise BundleError('故障资料文件暂时被其他程序占用，请更换保存位置后重试。', code='file_busy') from None
            raise BundleError("故障资料未能保存，请检查保存位置和磁盘空间后重试。") from None
        except (ValueError, KeyError, zipfile.BadZipFile):
            raise BundleError("故障资料校验未通过，请重新导出。") from None
        finally:
            try:
                if temporary is not None:
                    _retry_shared_file(lambda: temporary.unlink(missing_ok=True), .25)
            except OSError:
                # A scanner or sync client may still hold the temporary file.
                # Cleanup must not mask the save error or block future exports.
                pass
            finally:
                _EXPORT_LOCK.release()
