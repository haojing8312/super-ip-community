"""Owned cloud speech preparation with explicit consent and durable reuse.

Only Admin is contacted. A quote needs explicit confirmation or the current
owned automatic workflow's authorization; status reads and cached timing never submit.
"""
from __future__ import annotations
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import threading
import time
import uuid
import weakref

from .media_runner import MediaFailure, probe_media, run_command
from .prepared_speech import digest_file, manifest, validate_rows

_contexts = weakref.WeakValueDictionary()


def binding(config):
    config = config or {}
    context = config.get("_speech_context")
    service = _contexts.get(context) if isinstance(context, str) else None
    if context and service is None:
        raise MediaFailure("speech_session_unavailable", "请重新打开原账号的语音任务，原记录已保留")
    return (service, str(config.get("_speech_owner", ""))) if service else (None, "")


class CloudSpeechService:
    def __init__(self, store, cloud, root):
        self.store, self.cloud, self.root = store, cloud, Path(root)
        self.context = hashlib.sha256(str(self.root.resolve()).encode()).hexdigest()
        self.locks, self.guard, self.decisions = {}, threading.RLock(), {}
        self.closing = threading.Event()
        _contexts[self.context] = self
        with store.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS cloud_speech_analysis(owner TEXT,key TEXT,value TEXT NOT NULL,PRIMARY KEY(owner,key))")
        from .speech_source_consent import initialize
        initialize(store)
        from .workflow_speech import initialize as initialize_workflow
        initialize_workflow(store)

    def config(self, user):
        return {"_speech_context": self.context, "_speech_owner": str(user)}

    def close(self):
        self.closing.set()
        if _contexts.get(self.context) is self:
            _contexts.pop(self.context, None)

    def _read(self, user, key):
        row = self.store.one("SELECT value FROM cloud_speech_analysis WHERE owner=? AND key=?", (str(user), key))
        if not row:
            raise MediaFailure("speech_not_found", "语音任务不存在或不属于当前账号")
        return json.loads(row["value"])

    def _save(self, user, key, value):
        with self.store.transaction() as db:
            old = db.execute("SELECT value FROM cloud_speech_analysis WHERE owner=? AND key=?", (str(user), key)).fetchone()
            if old and json.loads(old["value"])["status"] == "completed" and value["status"] != "completed":
                return  # A late status read cannot rewind a completed analysis.
            db.execute("INSERT INTO cloud_speech_analysis VALUES(?,?,?) ON CONFLICT(owner,key) DO UPDATE SET value=excluded.value",
                       (str(user), key, json.dumps(value, ensure_ascii=False, allow_nan=False)))

    def _decision(self, user, key):
        with self.guard:
            return self.decisions.setdefault((str(user), key), threading.RLock())

    @staticmethod
    def public(value):
        return {k: value[k] for k in ("id", "operation", "name", "status", "quote", "duration_seconds", "error", "remote_id", "confirmation_mode") if k in value}

    def requests(self, user):
        rows = self.store.all("SELECT value FROM cloud_speech_analysis WHERE owner=?", (str(user),))
        with self.guard:
            waiting = {key for (owner, key), lock in self.locks.items() if owner == str(user) and lock.locked()}
        return [{**self.public(v), **({"awaiting_user": True} if v["status"] == "quoted" and v["id"] in waiting else {})}
                for row in rows if (v := json.loads(row["value"]))["status"] in
                {"quoted", "confirming", "running", "unknown", "failed"}][-20:]

    def confirm(self, user, key, quote_id, points):
        # A poll must not restore its pre-confirmation snapshot after rejection.
        with self._decision(user, key):
            return self._confirm(user, key, quote_id, points)

    def _confirm(self, user, key, quote_id, points):
        from .cloud_media import _points
        with self._decision(user, key):
            value = self._read(user, key)
            if quote_id != value["quote"]["id"] or _points(points) != _points(value["quote"]["points"]):
                raise MediaFailure("speech_quote_changed", "语音报价已变化，请重新核对后确认")
            if value["status"] == "cancelled":
                raise MediaFailure("cancelled", "这次语音处理已取消")
            accepted = value.get("confirmed")
            if not accepted:
                value.update(status="confirming", confirmed=True, error=None)
                self._save(user, key, value)  # Consent is durable before submission.
        if accepted:
            return self.poll(user, key)
        try:
            remote = self.cloud.submit_job(str(user), quote_id, points, value["request_id"])
            value.update(remote_id=remote["id"], status="running")
            self._save(user, key, value)
            return self.poll(user, key)
        except Exception as exc:
            # A failed status read cannot erase a durable accepted receipt.
            definite = not value.get("remote_id") and getattr(exc, "status", 500) in {400, 401, 402, 403, 409, 422} and not getattr(exc, "uncertain", False)
            value.update(status="quoted" if definite else "unknown", confirmed=not definite,
                error={"code": getattr(exc, "code", "speech_submission_unknown"),
                       "message": getattr(exc, "message", "正在核对原语音请求，请勿重复提交")})
            self._save(user, key, value)
            raise

    def refresh_quote(self, user, key):
        with self._decision(user, key):
            return self._refresh_quote(user, key)

    def _refresh_quote(self, user, key):
        value = self._read(user, key)
        if value.get("confirmed"):
            remote = self.cloud.get_job(str(user), value["remote_id"]) if value.get("remote_id") else None
            if not remote or remote["status"] != "failed":
                raise MediaFailure("speech_submission_unknown", "原任务尚未明确失败，只能继续核对，不能重新提交")
        revision = uuid.uuid4().hex
        speech_actual = (value["quote"].get("billing") or {}).get("mode") == "speech_actual_v1"
        quote = self.cloud.quote(str(user), value["operation"], audioAssetId=value["asset_id"],
            text=value.get("supplied_text"), requestId="speech-q-" + revision, speech_actual=speech_actual)
        value.setdefault("previous_attempts", []).append({k: value[k] for k in ("quote", "request_id", "remote_id", "status", "error") if k in value})
        value.update(quote=quote, status="quoted", confirmed=False, request_id="speech-j-" + revision, error=None)
        value.pop("remote_id", None)
        self._save(user, key, value)
        return self.public(value)

    def cancel(self, user, key):
        with self._decision(user, key):
            value = self._read(user, key)
            if value.get("confirmed"):
                raise MediaFailure("speech_already_submitted", "语音已提交，继续查询原任务可避免重复付费")
            value.update(status="cancelled")
            self._save(user, key, value)
            return self.public(value)

    def poll(self, user, key):
        with self._decision(user, key):
            return self._poll(user, key)

    def _poll(self, user, key):
        value = self._read(user, key)
        if not value.get("confirmed") or value["status"] in {"completed", "failed", "cancelled"}:
            return self.public(value)
        if value.get("remote_id"):
            remote = self.cloud.get_job(str(user), value["remote_id"])
        else:
            # Reconnection is read-only. Only an explicit recover operation may
            # enter the shared client's idempotent POST replay branch.
            journal = getattr(self.cloud, "request_state", None)
            state = journal(str(user), value["request_id"]) if journal else None
            if state is None and not (journal and value["status"] == "confirming"):
                return self.public(value)
            if state and state.get("status") == "rejected" and not state.get("remote_job_id"):
                from .cloud_media import _remote_error
                rejection = state.get("error") or {}
                failure = _remote_error(rejection.get("code"), rejection.get("status", 409), value["operation"])
                value.update(status="quoted", confirmed=False, error={"code": failure.code, "message": failure.message})
                self._save(user, key, value)
                return self.public(value)
            remote = next((job for job in self.cloud.list_jobs(str(user)) if job["requestId"] == value["request_id"]), None)
            if remote is None:
                value["status"] = "unknown"
                self._save(user, key, value)
                return self.public(value)
            remote = self.cloud.get_job(str(user), remote["id"])
        value["remote_id"] = remote["id"]
        if remote["status"] == "succeeded":
            result = remote.get("result", {}).get("speech")
            if not isinstance(result, dict) or result.get("source_sha256") != value["audio_sha256"]:
                raise MediaFailure("speech_result_invalid", "语音结果与原音轨不一致，原任务已保留")
            rows = validate_rows(result.get("segments"), value["duration_seconds"] + .1)
            value.update(status="completed", result={**result, "segments": rows})
        elif remote["status"] == "failed":
            value.update(status="failed", error=remote.get("error") or {"code": "speech_failed", "message": "语音处理失败"})
        else:
            value.update(status="unknown" if remote["status"] == "reconciliation_required" else "running")
        self._save(user, key, value)
        return self.public(value)

    def recover(self, user, key, quote_id, points):
        from .cloud_media import _points
        with self._decision(user, key):
            value = self._read(user, key)
            if quote_id != value["quote"]["id"] or _points(points) != _points(value["quote"]["points"]):
                raise MediaFailure("speech_quote_changed", "原报价与恢复确认不一致")
            if not value.get("confirmed") or value["status"] in {"failed", "cancelled"}:
                raise MediaFailure("speech_recovery_unavailable", "请先读取原任务，明确失败后重新确认报价")
            if value.get("remote_id") or value["status"] == "completed":
                return self.poll(user, key)
            try:
                journal = getattr(self.cloud, "request_state", None)
                if journal and journal(str(user), value["request_id"]) is None:
                    # The process may have stopped after persisting consent
                    # but before the transport wrote its submission intent.
                    remote = self.cloud.submit_job(str(user), quote_id, _points(points), value["request_id"])
                else:
                    remote = self.cloud.recover_submission(str(user), value["request_id"])
            except Exception as exc:
                if getattr(exc, "code", None) == "quote_expired" and not getattr(exc, "uncertain", False):
                    value.update(status="quoted", confirmed=False,
                        error={"code": "quote_expired", "message": "原报价已过期，尚未创建任务，请更新报价后重新确认"})
                    self._save(user, key, value)
                raise
            value.update(remote_id=remote["id"], status="running")
            self._save(user, key, value)
        return self.poll(user, key)

    def obtain(self, user, source, directory, stop, config, *, text=None, progress=None):
        if stop.is_set() or self.closing.is_set():
            raise MediaFailure('cancelled','语音处理已停止')
        # Resume any existing single request before choosing a new extraction
        # strategy. An upgrade must not create children for an already paid job.
        if text is None:
            from .speech_segments import analysis_key,SEGMENT_SECONDS,has_batch
            sha=digest_file(Path(source))
            existing=self.store.one('SELECT 1 FROM cloud_speech_analysis WHERE owner=? AND key=?',(str(user),analysis_key(sha)))
            if not existing and (has_batch(self,user,sha) or
                    probe_media(Path(source),config.get('ffprobe') or 'ffprobe').get('duration',0)>SEGMENT_SECONDS):
                from .speech_batch import obtain
                return obtain(self,user,source,directory,stop,config,progress=progress)
        return self._obtain_single(user,source,directory,stop,config,text=text,progress=progress)

    def _obtain_single(self, user, source, directory, stop, config, *, text=None, progress=None, prepared_audio=False):
        from .cloud_media import CloudMediaError
        if stop.is_set() or self.closing.is_set():
            raise MediaFailure("cancelled", "语音处理已停止")
        source, directory = Path(source), Path(directory)
        source_sha = digest_file(source)
        spoken_text = None if text is None else "".join(c for c in text if c.isalnum()).casefold()
        if text is not None and not spoken_text:
            raise MediaFailure("transcript_required", "请先提供与原声对应的口播文字")
        key = hashlib.sha256(json.dumps([source_sha, spoken_text, "speech-audio-v1"], ensure_ascii=False).encode()).hexdigest()
        with self.guard:
            lock = self.locks.setdefault((str(user), key), threading.Lock())
        while not lock.acquire(timeout=.25):
            if stop.is_set() or self.closing.is_set():
                raise MediaFailure("cancelled", "语音处理已停止")
        try:
            try:
                value = self._read(user, key)
            except MediaFailure as exc:
                if exc.code != "speech_not_found": raise
                value = None
            if not prepared_audio and (not value or value['status'] not in {'completed', 'running'}):
                from .task_speech_fees import authorize_mcp_start
                authorize_mcp_start(self, user, config)
            if value:
                if value["status"] in {"failed", "cancelled"} or (config.get('_speech_task_key') and value['status'] == 'quoted' and value.get('error') and not value.get('confirmed')):
                    self.refresh_quote(user, key)
                    value = self._read(user, key)
            else:
                automatic_billing = False
                if config.get('_speech_production_job'):
                    from .workflow_speech import check_single_source
                    binding = config.get('_speech_segment_binding') or {}
                    automatic_billing = check_single_source(
                        self, user, binding.get('parent_sha256', source_sha), config['_speech_production_job'])
                directory.mkdir(parents=True, exist_ok=True)
                info = probe_media(source, config.get("ffprobe") or "ffprobe")
                if not info.get("has_audio") or not 0 < info.get("duration", 0) <= 7200:
                    raise MediaFailure("invalid_audio", "语音处理支持两小时以内且含音轨的素材")
                long = info["duration"] > 3000
                audio = source if prepared_audio else directory / ("speech-source.ogg" if long else "speech-source.wav")
                codec = ["-c:a", "libopus", "-b:a", "32k"] if long else ["-c:a", "pcm_s16le"]
                if not prepared_audio:
                    run_command([config.get("ffmpeg") or "ffmpeg", "-y", "-v", "error", "-nostdin", "-i", source,
                        "-vn", "-af", "aresample=async=1:first_pts=0", "-ac", "1", "-ar", "16000", *codec, audio],
                        cwd=directory, env=None, log=directory / "speech-audio.log", stop=stop, timeout=7200)
                asset = self.cloud.register_asset(str(user), "speech-audio-" + source_sha, audio, "audio", source.name[:100])
                if digest_file(source) != source_sha:
                    raise MediaFailure("speech_source_changed", "原素材在准备过程中发生变化，请重新读取")
                operation = "speech_align" if text is not None else "speech_transcribe"
                from .task_speech_fees import uses_actual_billing
                quote = self.cloud.quote(str(user), operation, audioAssetId=asset["id"], text=text,
                                         requestId="speech-quote-" + key,
                                         speech_actual=automatic_billing or uses_actual_billing(self, user, config))
                value = {"id": key, "status": "quoted", "operation": operation, "name": source.name[:100],
                    "source_sha256": source_sha, "audio_sha256": asset["sha256"],
                    "duration_seconds": float(asset["durationSeconds"]), "source_duration": info["duration"],
                    "asset_id": asset["id"], "supplied_text": text, "quote": quote,
                    "request_id": "speech-job-" + key, "confirmed": False, "error": None,
                    "production_job_ids": [config["_speech_production_job"]] if config.get("_speech_production_job") else []}
                if stop.is_set() or self.closing.is_set():
                    raise MediaFailure("cancelled", "语音处理已停止")
                self._save(user, key, value)
            if config.get("_speech_production_job"):
                with self._decision(user, key):
                    value = self._read(user, key)
                    jobs = value.setdefault("production_job_ids", [])
                    if config["_speech_production_job"] not in jobs:
                        jobs.append(config["_speech_production_job"])
                        self._save(user, key, value)
            from .speech_source_consent import claim
            from .workflow_speech import claim as workflow_claim
            from .task_speech_fees import claim as task_claim
            owned = config.get('_speech_task_key') or config.get('_speech_production_job')
            if owned and value['status'] in {'unknown', 'confirming'} and value.get('confirmed'):
                self.poll(user, key)
                value = self._read(user, key)
                if value['status'] == 'unknown' and not value.get('remote_id'):
                    # Only a newly accepted owning action may recover the SAME
                    # request. Read-only polling never enters this branch.
                    decision = {**value, 'status': 'quoted', 'confirmed': False, 'error': None}
                    if task_claim(self, user, decision, config) or workflow_claim(self, user, decision, config):
                        self.recover(user, key, value['quote']['id'], value['quote']['points'])
                        value = self._read(user, key)
            if not stop.is_set() and not self.closing.is_set() and (
                    task_claim(self, user, value, config) or workflow_claim(self, user, value, config)):
                self._save(user, key, value)
                self.confirm(user, key, value["quote"]["id"], value["quote"]["points"])
                value = self._read(user, key)
            if not stop.is_set() and not self.closing.is_set() and claim(self, user, value):
                try:
                    self.confirm(user, key, value["quote"]["id"], value["quote"]["points"])
                except CloudMediaError:
                    pass  # Keep the existing receipt/error; never replay paid submission.
                value = self._read(user, key)
            if value["status"] == "quoted" and progress:
                progress({"stage": "awaiting_speech_confirmation", "message": "请确认语音处理积分后继续"})
            next_poll = 0.0
            next_auth = 0.0
            while value["status"] != "completed":
                if stop.is_set() or self.closing.is_set():
                    if not value.get("confirmed"):
                        self.cancel(user, key)
                    raise MediaFailure("cancelled", "语音处理已停止，原素材与已提交任务保留")
                if value["status"] in {"failed", "cancelled"}:
                    error = value.get("error") or {"code": "cancelled", "message": "语音处理已取消"}
                    raise MediaFailure(error["code"], error["message"])
                if config.get('_speech_task_key') and value['status'] == 'quoted':
                    if task_claim(self, user, value, config):
                        self._save(user, key, value)
                        self.confirm(user, key, value['quote']['id'], value['quote']['points'])
                        value = self._read(user, key)
                        continue
                    from .connector_speech import waiting
                    if not value.get('error') and waiting(self, user, config):
                        if progress:
                            progress({'stage':'paused','message':'原制作已暂停，继续后处理剩余语音。'})
                        stop.wait(.5)
                        value = self._read(user, key)
                        continue
                    error = value.get('error') or {'code': 'task_fee_required', 'message': '本次任务尚未确认积分，请返回原功能重新开始'}
                    raise MediaFailure(error['code'], error['message'])
                if owned and value['status'] == 'unknown':
                    raise MediaFailure('speech_submission_unknown', '本次任务的处理结果暂未确认，原请求已保留；请在本任务重试，将先核对原请求，避免重复扣费')
                if claim(self, user, value):
                    try:
                        self.confirm(user, key, value["quote"]["id"], value["quote"]["points"])
                    except CloudMediaError:
                        pass
                    value = self._read(user, key)
                if time.monotonic() >= next_auth:
                    check = getattr(self.cloud, "_headers", None)
                    if check is not None:
                        try:
                            check(str(user))
                        except CloudMediaError as exc:
                            if exc.status >= 500:
                                pass  # Temporary refresh failures are not proof of logout.
                            elif exc.status in {401, 403} and not value.get("confirmed"):
                                try: self.cancel(user, key)
                                except MediaFailure: pass  # A simultaneous confirmation keeps its receipt.
                                raise
                            else:
                                raise
                    next_auth = time.monotonic() + 5
                if value.get("confirmed") and time.monotonic() >= next_poll:
                    try:
                        self.poll(user, key)
                    except CloudMediaError as exc:
                        if exc.status < 500:
                            raise
                    next_poll = time.monotonic() + 2
                if stop.wait(.5): continue
                value = self._read(user, key)
            result = value["result"]
            result = {**result, "backend": "volcengine_cloud", "analysis_id": value["remote_id"],
                "prepared_speech": manifest(result["segments"], source_sha, value["source_duration"], analysis_id=value["remote_id"])}
            return result
        finally:
            lock.release()

    def align(self, user, source, segments, directory, stop, config):
        from .ai_edit_alignment import _units, _locked_tokens
        text = "".join(row["text"] for row in segments)
        spoken = lambda value: "".join(c for c in value if c.isalnum()).casefold()
        if not spoken(text):
            raise MediaFailure("transcript_required", "请先提供与原声对应的口播文字")
        source_sha = digest_file(source)
        original_key = hashlib.sha256(json.dumps([source_sha, None, "speech-audio-v1"], ensure_ascii=False).encode()).hexdigest()
        result = None
        original = None
        try:
            prior = self._read(user, original_key)
            if prior["status"] == "completed":
                original = prior["result"]
        except MediaFailure:
            pass
        if original is None:
            # Preserve the user's given text. Source ASR is separate evidence
            # and requires its own explicit quote if no analysis exists yet.
            original = self.obtain(user, source, Path(directory) / "source-analysis", stop, config)
        weak_native = any(not row.get("words") or any(w["end"] - w["start"] < .055 for w in row["words"])
                          for row in original["segments"])
        if spoken(original["text"]) == spoken(text) and not weak_native:
            result = original
        if result is None:
            result = self.obtain(user, source, directory, stop, config, text=text)
        from difflib import SequenceMatcher
        baseline_units = [u["text"].casefold() for u in _units(original["text"]) if u["kind"] == "speech"]
        given_units = [u["text"].casefold() for row in segments for u in _units(row["text"]) if u["kind"] == "speech"]
        added = set()
        for tag, a, b, c, d in SequenceMatcher(None, baseline_units, given_units, autojunk=False).get_opcodes():
            if tag == "insert" or tag == "replace" and d-c > b-a:
                added.update(range(c, d))
        measured = [word for sentence in result["segments"] for word in sentence.get("words", [])]
        cursor, spoken_index, tokens = 0, 0, []
        for row_index, row in enumerate(segments):
            units = _units(row["text"])
            speech = [u for u in units if u["kind"] == "speech"]
            words = measured[cursor:cursor + len(speech)]
            cursor += len(speech)
            if len(words) != len(speech) or any(spoken(w["text"]) != spoken(u["text"]) for w, u in zip(words, speech)):
                tokens.extend(_locked_tokens(row, units, "云端发声单元与这段文字不一致，请核对"))
                spoken_index += len(speech)
                continue
            old = original["segments"][row_index] if len(original["segments"]) == len(segments) else None
            untouched_bounds = old is not None and abs(old["start"]-row["start"]) < .001 and abs(old["end"]-row["end"]) < .001
            tolerance = .25 if untouched_bounds else .03
            iterator = iter(words)
            for index, unit in enumerate(units):
                word = next(iterator) if unit["kind"] == "speech" else None
                short = word is not None and word["end"] - word["start"] < .055
                outside = word is not None and (word["start"] < row["start"] - tolerance or word["end"] > row["end"] + tolerance)
                stretched = word is not None and word["end"] - word["start"] > (3. if len(unit["text"]) > 1 else 1.2)
                inserted = word is not None and spoken_index in added
                if word is not None:
                    spoken_index += 1
                tokens.append({"segment_id": row["id"], "index": index, "text": unit["text"], "kind": unit["kind"],
                    "start": word["start"] if word else None, "end": word["end"] if word else None,
                    "status": "unaligned" if short or inserted or outside or stretched else "aligned", "confidence": None,
                    "timing_source": "volcengine_measured",
                    "reason": "新增文字没有原声识别依据，请复核" if inserted else "发声位置需要复核" if outside or stretched else "短词切口需要复核" if short else None})
        if cursor != len(measured):
            return [t for row in segments for t in _locked_tokens(row, _units(row["text"]), "对齐没有覆盖完整文稿")]
        return tokens

    def acoustics(self, user, source, directory, stop, config):
        sha = digest_file(source)
        rows = self.store.all("SELECT value FROM cloud_speech_analysis WHERE owner=?", (str(user),))
        for row in rows:
            value = json.loads(row["value"])
            if value.get("source_sha256") == sha and value["status"] == "completed":
                evidence = value["result"].get("acoustics")
                if isinstance(evidence, dict):
                    return evidence
        result = self.obtain(user, source, directory, stop, config)
        evidence = result.get("acoustics")
        if not isinstance(evidence, dict):
            raise MediaFailure("cloud_pause_unavailable", "云端停顿分析尚未就绪，原片和语音结果保留")
        return evidence
