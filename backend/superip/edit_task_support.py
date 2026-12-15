"""Owned task lookup and bounded, technical-only editing diagnostics."""
import io
import json
import os
from pathlib import Path
import re
import traceback
import uuid
import zipfile
from itertools import islice

from fastapi import APIRouter, Depends
from fastapi.responses import Response

from . import __version__
from .business_number_store import resolve_number


ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
LOG_NAMES = re.compile(r"(?:studio-(?:render|agent-error(?:-\d+)?|waveform|source-frame|mix)|adu-[a-z-]+|planner-\d+\.stderr|runtime|render|asr|timed-asr|alignment|audio|verify)\.log\Z")
SIGNATURES = {
    "directory_create_failed": r"(?:mkdir|makedirs).*(?:error|failed)|(?:error|failed).*mkdir",
    "filesystem_unknown": r"UNKNOWN: unknown error",
    "disk_full": r"ENOSPC|\[Errno 28\]",
    "access_denied": r"EACCES|EPERM|\[WinError 5\]|\[Errno 13\]",
    "missing_file": r"ENOENT|FileNotFoundError|\[WinError 2\]",
    "browser_closed": r"Target closed",
    "local_media_http_500": r"localhost.*500|500.*localhost",
    "image_decode_failed": r"EncodingError|image cannot be decoded",
    "media_frame_failed": r"Could not extract frame",
    "scene_compile_failed": r"SyntaxError:|Module build failed|Cannot find module|Can't resolve",
    "render_budget_exhausted": r"渲染预算已用完",
    "os_error": r"OSError|\[WinError \d+\]|\[Errno \d+\]",
}
MAX_FILE = 512 * 1024
MAX_FILES = 40
FAILURE_CODES = {"runtime_failed", "runtime_unavailable", "runtime_timeout", "runtime_startup_timeout", "interrupted",
                 "studio_incomplete", "studio_render_failed", "model_timeout", "agent_connection_lost",
                 "cancelled", "edit_directory_untrusted", "edit_assets_unavailable", "long_edit_context_invalid",
                 "asr_unavailable", "asr_failed", "asr_process_crashed", "asr_timeout", "asr_output_exists",
                 "asr_memory_exhausted", "asr_dependency_missing", "asr_result_invalid", "asr_timestamps_invalid",
                 "empty_transcript", "transcript_required", "transcript_too_large", "edit_cache_changed"}


def failure_code(value):
    # New typed product error codes must not disappear merely because support
    # has not previously encountered that feature's failure.
    return value if isinstance(value, str) and re.fullmatch(r'[a-z][a-z0-9_]{1,95}', value) else None


def failure_evidence(value):
    """Fixed technical facts; reject arbitrary paths, error text and input data."""
    if not isinstance(value, dict):
        return {}
    from .diagnostics.projection import exit_details, STAGES
    result = exit_details(value.get("exit_code"))
    from .diagnostics.error_details import process_failure_details
    result.update(process_failure_details(value))
    if isinstance(value.get("diagnostic_stage"), str) and value["diagnostic_stage"] in STAGES | {"preflight", "transcription"}:
        result["diagnostic_stage"] = value["diagnostic_stage"]
    checks = value.get("runtime_check")
    if isinstance(checks, dict):
        result["runtime_check"] = {k: checks[k] for k in ("python_configured", "python_exists", "model_configured",
            "model_directory_exists", "model_weights_exists", "model_config_exists") if type(checks.get(k)) is bool}
    return result


def safe_path(root, path):
    """Reject links at every level, including links pointing back inside root."""
    root, path = Path(root).absolute(), Path(path).absolute()
    if not path.is_relative_to(root):
        return False
    for item in (path, *path.parents):
        if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
            return False
    return path.resolve().is_relative_to(root.resolve())


def record_task_failure(directory, exc):
    """Persist navigation metadata plus a separate, original failure record."""
    try:
        directory = Path(directory)
        if not safe_path(directory.parent, directory):
            return
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / "task-failure.json"
        if not safe_path(directory, target):
            return
        original=exc
        chain, seen = [], set()
        while exc is not None and id(exc) not in seen and len(chain) < 5:
            seen.add(id(exc))
            chain.append({"type": type(exc).__name__,
                          "code": failure_code(getattr(exc, "code", None)),
                          **failure_evidence(getattr(exc, "details", {})),
                          "errno": getattr(exc, "errno", None), "winerror": getattr(exc, "winerror", None),
                          "sqlite_errorcode": getattr(exc, "sqlite_errorcode", None)
                              if type(getattr(exc, "sqlite_errorcode", None)) is int else None,
                          "frames": [{"module": Path(f.filename).name, "function": f.name, "line": f.lineno}
                                     for f in traceback.extract_tb(exc.__traceback__)[-20:]]})
            exc = exc.__cause__ or exc.__context__
        target.write_text(json.dumps({"client_version": __version__, "exceptions": chain}, ensure_ascii=False), encoding="utf-8")
        # Keep each attempt separately. A later retry must not overwrite the
        # native planner's original reasons or the earlier error stack.
        raw=[]
        seen.clear()
        while original is not None and id(original) not in seen:
            seen.add(id(original))
            raw.append({'type':type(original).__name__,'code':getattr(original,'code',None),'message':str(original),
                        'details':getattr(original,'details',{}),
                        'frames':traceback.format_list(traceback.extract_tb(original.__traceback__))})
            original=original.__cause__ or original.__context__
        with (directory/('failure-original-'+uuid.uuid4().hex+'.json')).open('x',encoding='utf8') as stream:
            json.dump({'client_version':__version__,'exceptions':raw},stream,ensure_ascii=False,default=str)
    except Exception:
        pass  # Reporting must never replace the original task failure.


def technical_log(text):
    """Extract fixed signatures; never copy arbitrary model/process output."""
    matches = []
    for line_no, line in enumerate(text.splitlines(), 1):
        codes = [code for code, pattern in SIGNATURES.items() if re.search(pattern, line, re.I)]
        if codes:
            matches.append({"line_in_excerpt": line_no, "codes": codes,
                            "os_codes": re.findall(r"\[(?:WinError|Errno) (\d+)\]", line)[:4]})
        if len(matches) >= 500:
            break
    return matches


def failure_details(value):
    result = []
    for entry in value.get("exceptions", [])[:5]:
        item = {k: v for k, v in entry.items() if k in {"errno", "winerror", "sqlite_errorcode"} and type(v) is int}
        item.update(failure_evidence(entry))
        item["type"] = entry.get("type") if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", str(entry.get("type", ""))) else "Exception"
        if failure_code(entry.get('code')):
            item['code'] = entry['code']
        item["frames"] = [{"module": f["module"], "function": f["function"], "line": f["line"]}
                          for f in entry.get("frames", [])[-20:]
                          if re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", str(f.get("module", "")))
                          and re.fullmatch(r"[A-Za-z0-9_<>]{1,100}", str(f.get("function", "")))
                          and type(f.get("line")) is int]
        result.append(item)
    report = {"exceptions": result}
    if isinstance(value.get("client_version"), str) and re.fullmatch(r"[0-9][A-Za-z0-9.+_-]{0,63}", value["client_version"]):
        report["client_version"] = value["client_version"]
    return report


def recovery_details(value):
    """Project only fixed recovery states, never execution text/model messages."""
    result = {"attempts": [], "saved_render": []}
    from .editing_agent_protocol import FAILURE_MESSAGES
    for row in value.get("attempts", [])[:2]:
        if not isinstance(row, dict) or row.get("attempt") not in (1, 2):
            continue
        result["attempts"].append({"attempt": row["attempt"], "model_finished": row.get("model_finished") is True,
            "finish_reason": row.get("finish_reason") if row.get("finish_reason") in ("success", "error_max_turns", "no_result") else "other",
            "interruption": row.get("interruption") if row.get("interruption") in {"model_timeout", "agent_connection_lost", *FAILURE_MESSAGES} else None,
            "exit_code": row.get("exit_code") if type(row.get("exit_code")) is int else None})
    for row in value.get("saved_render", [])[:2]:
        if isinstance(row, dict) and row.get("status") in ("succeeded", "failed"):
            result["saved_render"].append({"status": row["status"]})
    return result


def attempt_directories(root, directory):
    """Read only bounded manifest references, never walk media/project trees."""
    manifest = directory / "long-edit.json"
    if not safe_path(root, manifest) or not manifest.is_file():
        return []
    try:
        with manifest.open("rb") as stream:
            raw = stream.read(MAX_FILE + 1)
        if len(raw) > MAX_FILE:
            return []
        value = json.loads(raw)
        parts = value.get("segments", []) if isinstance(value, dict) else []
        if not isinstance(parts, list):
            return []
        # Failed/running segments and their latest attempts take precedence when
        # the overall file budget is exhausted. No arbitrary manifest paths.
        parts = sorted((p for p in parts[:200] if isinstance(p, dict)),
                       key=lambda p: p.get("status") not in ("failed", "interrupted", "running"))
        result = []
        for part in parts:
            attempts = part.get("attempts", [])
            if not isinstance(attempts, list):
                continue
            for attempt in reversed(attempts[-MAX_FILES:]):
                relative = attempt.get("directory") if isinstance(attempt, dict) else None
                if not isinstance(relative, str) or not re.fullmatch(
                    r"segments/seg-[0-9a-f]{16}/attempt-[0-9a-f]{32}", relative
                ):
                    continue
                path = directory / relative
                if safe_path(root, path) and path.is_dir() and path not in result:
                    result.append(path)
                    if len(result) == MAX_FILES:
                        return result
        return result
    except (OSError, ValueError, TypeError):
        return []


def task_report(job, root, directory, scope):
    from .diagnostics.submission import snapshot
    report = {"schema": 1, "client_version": __version__, "scope": scope,
              "task": {key: job.get(key) for key in ("id", "business_number", "parent_task_id", "parent_business_number",
                         "project_id", "source_job_id", "effect_id", "effect_version", "status", "created_at", "updated_at")},
              "submission": job.get('_diagnostic_submission', {'schema': 1, 'selected': snapshot(job), 'status': 'not_collected'}),
              "directory_id": job["id"], "directory_available": directory.is_dir(),
              "files": [], "limits": {"max_files": MAX_FILES, "max_bytes_per_file": MAX_FILE},
              "format": "Technical errors and redacted exception excerpts. No raw logs, prompts, credentials or media."}
    # Fixed depth/allowlist for the task and manifest-owned native attempts.
    candidates = []
    bases = [directory, *attempt_directories(root, directory)]
    for base in bases:
        candidates.extend([base / "task-failure.json", base / "studio-last-error.json", base / "studio-recovery.json"])
        if (base / 'motion-runtime-diagnostics.json').is_file():
            candidates.insert(len(candidates) - 2, base / 'motion-runtime-diagnostics.json')
        if (base / 'dependency-downloads.json').is_file():
            candidates.insert(len(candidates) - 2, base / 'dependency-downloads.json')
        if (base / "studio-process-failure.json").is_file():
            candidates.insert(len(candidates) - 2, base / "studio-process-failure.json")
        for folder in (base, base / "asr", base / "alignment", base / "speech-timing"):
            try:
                if safe_path(root, folder) and folder.is_dir():
                    candidates.extend(sorted(islice((p for p in folder.iterdir() if LOG_NAMES.fullmatch(p.name)), MAX_FILES)))
            except OSError:
                if len(report["files"]) < MAX_FILES:
                    report["files"].append({"name": folder.relative_to(directory).as_posix(), "status": "unreadable"})
    for path in dict.fromkeys(candidates):
        if len(report["files"]) >= MAX_FILES:
            break
        item = {"name": path.relative_to(directory).as_posix()}
        if not safe_path(root, path):
            item["status"] = "unsafe_path"
        elif not path.is_file():
            item["status"] = "missing"
        else:
            try:
                with path.open("rb") as stream:
                    size = os.fstat(stream.fileno()).st_size
                    stream.seek(max(0, size - MAX_FILE))
                    raw = stream.read(MAX_FILE)
                item.update(status="read", bytes=size, truncated=size > MAX_FILE)
                text = raw.decode("utf-8", errors="replace")
                if path.name == "task-failure.json" and size <= MAX_FILE:
                    item["details"] = failure_details(json.loads(text))
                elif path.name == 'motion-runtime-diagnostics.json' and size <= MAX_FILE:
                    from .diagnostics.error_details import motion_diagnostics
                    item['details'] = motion_diagnostics(json.loads(text))
                elif path.name == 'dependency-downloads.json' and size <= MAX_FILE:
                    from .dependency_cache import diagnostic_projection
                    item['details'] = diagnostic_projection(json.loads(text))
                elif path.name == "studio-process-failure.json" and size <= MAX_FILE:
                    from .diagnostics.error_details import process_failure_details
                    item["details"] = process_failure_details(json.loads(text))
                elif path.name == "studio-recovery.json" and size <= MAX_FILE:
                    item["details"] = recovery_details(json.loads(text))
                elif path.name in {"asr.log", "timed-asr.log"}:
                    from .diagnostics.projection import process_log
                    item["details"] = process_log(raw)
                    from .diagnostics.error_details import error_excerpt
                    item["error_excerpt"] = error_excerpt(text)
                else:
                    if path.name == "studio-last-error.json" and size <= MAX_FILE:
                        value = json.loads(text)
                        text = str(value.get("detail", ""))
                        from .diagnostics.error_details import process_failure_details
                        item["details"] = process_failure_details(value)
                    item["events"] = technical_log(text)
                    # Renderers emit exceptions from generated code as well as
                    # dependencies; unknown exception classes must remain useful.
                    if path.name == "studio-last-error.json" or path.suffix == '.log':
                        from .diagnostics.error_details import error_excerpt
                        item["error_excerpt"] = error_excerpt(text)
            except (OSError, ValueError, TypeError, AttributeError):
                item["status"] = "unreadable"
        report["files"].append(item)
    segment_report = segment_details(root, directory)
    report["segments"] = segment_report.pop('segments')
    report["segment_collection"] = segment_report
    report["collection"] = {"candidate_files": len(dict.fromkeys(candidates)), "included_files": len(report["files"]),
                            "files_omitted": max(0, len(dict.fromkeys(candidates)) - len(report["files"]))}
    from .diagnostics.task_evidence import collect_task_evidence, assess_task
    report.update(collect_task_evidence(root, directory, bases, failed=job.get('status') == 'failed'))
    report['coverage'] = assess_task(report)
    return report


def segment_details(root, directory):
    """Keep segment/attempt identity and states, never media, script or plan text."""
    from .diagnostics.safe_io import read_json
    from .diagnostics.projection import choice, timestamp
    value, info = read_json(root, directory / "long-edit.json", MAX_FILE)
    if not isinstance(value, dict) or not isinstance(value.get('segments'), list):
        return {'segments': [], 'status': info['status'] if value is None else 'invalid_format'}
    states = {'queued', 'running', 'failed', 'succeeded', 'cancelled', 'interrupted'}
    rows = []
    for part in value['segments'][:200]:
        if not isinstance(part, dict):
            continue
        row = {'status': choice(part.get('status'), states), 'attempts': []}
        if re.fullmatch(r'seg-[0-9a-f]{16}', str(part.get('id', ''))):
            row['id'] = part['id']
        for key in ('index', 'start', 'end', 'progress'):
            if type(part.get(key)) in (int, float) and 0 <= part[key] <= 10**7:
                row[key] = part[key]
        attempts = part.get('attempts') if isinstance(part.get('attempts'), list) else []
        for attempt in attempts[-40:]:
            if not isinstance(attempt, dict):
                continue
            record = {'status': choice(attempt.get('status'), states)}
            relative = attempt.get('directory')
            if isinstance(relative, str) and re.fullmatch(r'segments/seg-[0-9a-f]{16}/attempt-[0-9a-f]{32}', relative):
                record['directory'] = relative
            for key in ('started_at', 'finished_at'):
                if timestamp(attempt.get(key)):
                    record[key] = attempt[key]
            row['attempts'].append(record)
        rows.append(row)
    return {'segments': rows, 'status': 'truncated' if len(value['segments']) > 200 else 'collected',
            'total_segments': len(value['segments'])}


def archive(job, root, directory, scope):
    report = task_report(job, root, directory, scope)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as output:
        output.writestr("task-diagnostics.json", json.dumps(report, ensure_ascii=False, indent=2))
        output.writestr("说明.txt", "本包对应 task.business_number（旧任务使用 task.id）。\n"
                        "directory_id 是该次执行的文件夹名；parent_business_number 是主任务编号。\n"
                        "仅包含已识别的技术错误、调用位置和读取状态，不包含原始日志全文、视频、稿件或凭据。\n"
                        "missing 表示未生成文件，unreadable 表示无法读取，truncated 表示仅检查末尾部分。\n"
                        "没有错误记录不代表任务成功；旧任务未记录的异常无法补回。\n")
    return buffer.getvalue()


def owned_task(app, error, scope, identifier, auth):
    mapping = {"production": ("production_jobs", "production"), "ai-edit": ("ai_edit_effect_jobs", "ai_edit_effects")}
    if scope not in mapping:
        raise error(404, "not_found", "剪辑任务不存在")
    table, manager = mapping[scope]
    uid = str(auth["user"]["id"])
    store = app.state.store
    with store.transaction() as db:
        resolved = resolve_number(db, uid, identifier)
        if resolved and resolved["table"] == table:
            identifier = resolved["id"]
        if not ID.fullmatch(identifier) or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            raise error(404, "not_found", "剪辑任务不存在或不属于当前账号")
        row = db.execute(f"SELECT value FROM {table} WHERE id=? AND user_id=?", (identifier, uid)).fetchone()
        if row:
            from .diagnostics.submission import lineage
            raw_job = json.loads(row['value'])
            try:
                submission = lineage(db, table, uid, raw_job)
            except Exception:
                submission = {'schema': 1, 'status': 'unreadable'}
    job = json.loads(row["value"]) if row else None
    if job:
        job['_diagnostic_submission'] = submission
    if not job or (scope == "production" and job.get("kind") != "edit"):
        raise error(404, "not_found", "剪辑任务不存在或不属于当前账号")
    root = Path(getattr(app.state, manager).root).absolute()
    directory = root / identifier
    if not safe_path(root, directory):
        raise error(409, "task_directory_changed", "任务文件夹位置已变化，请保留现有资料并联系客服")
    return job, root, directory


def create_edit_task_support_router(app, authenticated, error):
    router = APIRouter(prefix="/api/edit-task-support")

    def owned(scope, identifier, auth):
        return owned_task(app, error, scope, identifier, auth)

    @router.post("/{scope}/{identifier}/open-folder")
    def open_folder(scope: str, identifier: str, auth=Depends(authenticated)):
        _, _, directory = owned(scope, identifier, auth)
        if not directory.is_dir():
            raise error(404, "task_directory_missing", "这次任务尚未创建文件夹，或文件夹已被移动；仍可导出任务日志")
        try:
            if not hasattr(os, "startfile"):
                raise OSError()
            os.startfile(str(directory))
        except OSError:
            raise error(409, "folder_open_failed", "无法打开任务文件夹，请先导出任务日志") from None
        return {"opened": True}

    @router.get("/{scope}/{identifier}/diagnostics")
    def diagnostics(scope: str, identifier: str, auth=Depends(authenticated)):
        job, root, directory = owned(scope, identifier, auth)
        number = job.get("business_number") or job["id"]
        filename = number if ID.fullmatch(number) else job["id"]
        return Response(archive(job, root, directory, scope), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{filename}-diagnostics.zip"', "Cache-Control": "no-store"})

    @router.get("/{scope}/{identifier}/session")
    def session(scope: str, identifier: str, detail: bool = False, auth=Depends(authenticated)):
        """Plain-language progress, and the complete AI editing conversation on request."""
        _, _, directory = owned(scope, identifier, auth)
        from .edit_harness_view import view
        return view(directory, detail=detail) if directory.is_dir() else {"available": False}

    return router
