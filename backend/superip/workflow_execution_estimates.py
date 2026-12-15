"""Non-generating preparation and server-bound first-submission estimates.

These are not provider quotes. No fake audio, provider job or quote is created.
The original production services still quote and submit each paid operation.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import hashlib
import json
from pathlib import Path
import threading
from uuid import uuid4

from .ip_profile import encoded
from .text_length import count_text, custom_target_words, length_policy
from .workflow_execution_config import WorkflowAutomationCreate


class EstimateUnavailable(ValueError):
    """Pricing is unavailable; source preparation and production may continue."""


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def amount(value):
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise EstimateUnavailable("暂时无法读取积分预估规则") from None
    if not result.is_finite() or result < 0:
        raise EstimateUnavailable("暂时无法读取积分预估规则")
    return result


def money(value):
    return str(value.quantize(Decimal("0.01"), rounding=ROUND_CEILING))


def pricing_scope(capabilities):
    # Include configuration changes in the digest, but never expose raw rules,
    # internal multipliers or vendor details in an estimate response.
    return digest(capabilities)


def estimate_capabilities(media, user, execution):
    if execution != "cloud":
        return {}
    return getattr(media, "estimate_capabilities", media.capabilities)(user)


def estimate_points(capabilities, preset, text, source_seconds, direction, execution, versions, *, speech_quote=None):
    """Apply actual public rates to explicitly estimated future input ranges."""
    options = preset["options"]
    target = count_text(text)
    rewritten = direction.get("_rewrite", False)
    if rewritten and direction.get("length_mode") == "custom":
        target = custom_target_words(direction.get("target_words"), direction.get("target_seconds"))
    words = length_policy(target) if rewritten and direction.get("length_mode") == "custom" else {"min": len(text), "max": len(text), "target": len(text)}
    speed = amount(options["narration"].get("speed", 1))
    if not speed:
        raise ValueError("invalid speech speed")
    base_seconds = amount(source_seconds) if source_seconds else Decimal(max(1, count_text(text))) / 4
    ratio = Decimal(target) / max(1, count_text(text))
    seconds = (max(Decimal("0.25"), base_seconds * ratio * Decimal("0.75") / speed),
               max(Decimal("0.25"), base_seconds * ratio * Decimal("1.25") / speed))
    stages = []
    limits = {}
    if execution == "local":
        stages.extend([{"kind": "narration", "label": "声音生成", "min": "0.00", "max": "0.00", "points": "0", "basis": "本机制作，不提交平台付费生成"},
                       {"kind": "avatar", "label": "数字人视频", "min": "0.00", "max": "0.00", "points": "0", "basis": "本机制作，不提交平台付费生成"}])
    else:
        operations = capabilities.get("operations", {})
        speech = operations.get("tts", {})
        model = options["narration"].get("model_code")
        if (model not in {None, "provider-default"} or speech.get("quoteDefault")) and speech_quote is None:
            raise EstimateUnavailable("暂时无法预估声音积分")
        if speech_quote is None and (not capabilities.get("enabled") or not speech.get("enabled") or "pointsPerCharacter" not in speech):
            raise EstimateUnavailable("暂时无法预估声音积分")
        if speech_quote is not None:
            low = high = amount(speech_quote["points"])
            basis = "按原文字数获取所选模型报价，改写后按实际稿件核算" if rewritten else "所选模型对当前完整稿件的真实配音报价，尚未提交生成"
        else:
            rate, minimum = amount(speech["pointsPerCharacter"]), amount(speech.get("minPoints", 0))
            low, high = max(minimum, words["min"] * rate), max(minimum, words["max"] * rate)
            basis = "按原文字数与公开单价预估，改写后按实际稿件核算" if rewritten else "公开字数单价与当前完整稿件"
        stages.append({"kind": "narration", "label": "声音生成", "min": money(low), "max": money(high), "points": f"{money(low)}–{money(high)}", "basis": basis})
        if options["avatar"].get("mode") != "narration":
            avatar = preset["asset_refs"]["avatar"]
            photo = avatar["kind"] == "avatar_image"
            economy = operations.get("economy_avatar", {}).get("enabled")
            quality = options["avatar"].get("quality")
            advanced = photo and (quality == "advanced" or (not quality and not economy))
            if photo and not advanced and not economy:
                raise ValueError("图片普通模式暂未开放，请选择高级模式或逐步制作")
            photo_rule, video_rule = operations.get("photo_avatar", {}), operations.get("lip_sync", {})
            def photo_range(start, end):
                if "quoteBySecond" not in photo_rule:
                    return photo_price(start), photo_price(end)
                values = photo_rule["quoteBySecond"]
                if not photo_rule.get("enabled") or not values or len(values) != 100:
                    raise EstimateUnavailable("未取得完整的照片数字人报价")
                first, last = (int(d.to_integral_value(rounding=ROUND_CEILING)) for d in (start, end))
                if not 1 <= first <= last <= len(values):
                    raise EstimateUnavailable("照片数字人时长超出报价范围")
                # Prices may jump in either direction across the 60-second tier.
                prices = [amount(x) for x in values[first - 1:last]]
                return min(prices), max(prices)

            def photo_price(duration):
                if not photo_rule.get("enabled") or "pointsPerSecond" not in photo_rule:
                    raise EstimateUnavailable("暂时无法预估图片数字人积分")
                rates = [amount(photo_rule["pointsPerSecond"]), amount(photo_rule.get("ultraPointsPerSecond", photo_rule["pointsPerSecond"]))]
                return max(amount(photo_rule.get("minPoints", 0)), duration.to_integral_value(rounding=ROUND_CEILING) * max(rates))
            if advanced:
                photo_limit = amount(photo_rule.get("maxDurationSeconds", 100)) if photo_rule.get("segmentedGeneration") is True else Decimal("100")
                if photo_limit > Decimal("3600") or seconds[1] > photo_limit:
                    raise ValueError("预计配音长度可能超过图片高级模式限制，请调整字数或选择普通模式")
                low, high = photo_range(*seconds)
            else:
                if not video_rule.get("enabled") or "pointsPerSecond" not in video_rule:
                    raise EstimateUnavailable("暂时无法预估视频积分")
                rate = amount(video_rule["pointsPerSecond"])
                low, high = (amount(money(x.to_integral_value(rounding=ROUND_CEILING) * rate)) for x in seconds)
                if photo:
                    # Public economy contract creates at most an eight-second image
                    # template. Cache status is unknown: conservatively include it.
                    template = photo_range(Decimal("8"), Decimal("8"))[1]
                    low += template
                    high += template
            basis = ("按预计配音时长匹配资源站整秒报价，含最低收费，最终按实际成本结算"
                     if advanced and "quoteBySecond" in photo_rule else "按预计配音时长和当前单价估算")
            stages.append({"kind": "avatar", "label": "数字人视频", "min": money(low), "max": money(high), "points": f"{money(low)}–{money(high)}", "basis": basis})
            captions = operations.get("speech_transcribe", {})
            if options.get("subtitles", {}).get("enabled") and captions.get("workbuddy"):
                if not captions.get("enabled"):
                    raise EstimateUnavailable("未取得字幕转写报价")
                rate = amount(captions.get("pointsPerMinute"))
                low, high = (money(t * rate / 60) for t in seconds)
                stages.append({"kind": "captions", "label": "字幕转写", "min": low, "max": high,
                               "points": f"{low}–{high}", "basis": "按预计时长和分钟单价估算，预留金额可能更高"})
    stages.extend([{"kind": "edit", "label": f"剪辑 · {versions}个版本", "min": "0.00", "max": "0.00", "points": "0", "basis": "共用本机剪辑；已登录工具账号额度另计"},
                   {"kind": "cover", "label": "标题封面", "min": "0.00", "max": "0.00", "points": "0", "basis": "本机制作；AI工具账号额度另计"}])
    if options["avatar"].get("mode") == "narration":
        stages = [stage for stage in stages if stage["kind"] != "avatar"]
    for stage in stages:
        limits[stage["kind"]] = stage["max"]
    low = sum(amount(row["min"]) for row in stages)
    high = sum(amount(row["max"]) for row in stages)
    return {"min": money(low), "max": money(high)}, stages, limits


class WorkflowEstimates:
    MAX_PREPARATION_FAILURES = 3

    def __init__(self, service):
        self.service, self.lock = service, threading.RLock()
        with self.store.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS workflow_estimates(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_id TEXT NOT NULL,scope TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id))")
            db.execute("CREATE TABLE IF NOT EXISTS workflow_estimate_sources(user_id TEXT NOT NULL,url TEXT NOT NULL,value TEXT NOT NULL,PRIMARY KEY(user_id,url))")
            db.execute("CREATE TABLE IF NOT EXISTS workflow_source_requests(user_id TEXT NOT NULL,request_id TEXT NOT NULL,payload TEXT NOT NULL,download_id TEXT NOT NULL,PRIMARY KEY(user_id,request_id))")

    @property
    def store(self):
        return self.service.store

    def normalize(self, body):
        raw = body.model_dump() if hasattr(body, "model_dump") else deepcopy(body)
        raw.pop("authorization", None)
        raw.pop("estimate_id", None)
        raw.pop("request_id", None)
        if raw.get("task_title") is None:
            raw.pop("task_title", None)
        if raw.get("schedule") is None:
            raw.pop("schedule", None)
        if raw.get("submission_limit_points") is None:
            raw.pop("submission_limit_points", None)
        if raw.get("draft_id") is None:
            raw.pop("draft_id", None)
        if raw["source"].get("manuscript") is None:
            raw["source"].pop("manuscript", None)
        if raw["source"].get("article") is None:
            raw["source"].pop("article", None)
        raw.setdefault("fee_policy", "confirm_each")
        direction = raw.setdefault("direction", {})
        if direction.get("length_mode") in {None, "legacy"}:
            direction["length_mode"] = "source"
        if not direction.get("rewrite_mode"):
            direction.update(ip_profile_id=None, instructions="")
        for key in ("rewrite_mode", "expected_profile_version", "product", "selling_points", "audience"):
            if direction.get(key) in (None, ""):
                direction.pop(key, None)
        if direction["length_mode"] == "source":
            direction.update(target_seconds=None, target_words=None)
        if raw["source"]["kind"] == "url":
            from .video_providers.douyin import ProviderFailure, extract_share_url
            try:
                raw["source"]["url"] = extract_share_url(raw["source"]["url"])
            except ProviderFailure as exc:
                raise self.service.error(400, exc.code, exc.message) from None
        return raw

    def _read(self, user, identifier, db=None):
        row = ((db.execute("SELECT value FROM workflow_estimates WHERE user_id=? AND id=?", (user, identifier)).fetchone())
               if db is not None else self.store.one("SELECT value FROM workflow_estimates WHERE user_id=? AND id=?", (user, identifier)))
        if not row:
            raise self.service.error(404, "estimate_not_found", "本次预估不存在，请重新查看制作设置")
        return json.loads(row["value"])

    def _save(self, user, value):
        with self.store.transaction() as db:
            db.execute("UPDATE workflow_estimates SET value=? WHERE user_id=? AND id=?", (encoded(value), user, value["id"]))

    def _failure(self, user, value, exc, stage, *, warning=False):
        """Correlate caught exceptions without saving messages, locals or content."""
        from .diagnostics.context import owner_key, request_id
        identifier = uuid4().hex
        value["diagnostic_id"] = identifier
        try:
            log = self.service.app.state.support_diagnostics
            preparation = value.get("preparation") or {}
            fields = {"request_id": identifier, "parent_request_id": request_id.get(),
                      "task_id": value["id"], "owner_key": owner_key(user), "visibility": "member",
                      "execution_id": preparation.get("transcription_id") or preparation.get("download_id") or value["id"],
                      "parent_task_id": preparation.get("download_id"),
                      "operation": "workflow_estimate", "stage": stage,
                      "attempt": value.get("preparation_failures", 0),
                      "severity": "warning" if warning else "error"}
            error, seen = exc, set()
            for _ in range(5):
                if error is None or id(error) in seen:
                    break
                seen.add(id(error))
                errno = getattr(error, "errno", None)
                failure_code = getattr(error, "code", None) if type(error).__module__.startswith("superip.") else None
                log.record("workflow_estimate_failure", **fields, error_type=type(error).__name__,
                           code=failure_code,
                           category=f"errno_{errno}" if type(errno) is int else "caught_exception")
                frames, tb = [], error.__traceback__
                while tb is not None:
                    code = tb.tb_frame.f_code
                    filename = "/" + code.co_filename.replace("\\", "/").lstrip("/")
                    # Source and frozen code keep the superip package segment.
                    # External/user modules never contribute filenames or functions.
                    package = filename.rsplit("/superip/", 1)[-1] if "/superip/" in filename else None
                    if package and all(part.isidentifier() for part in package.removesuffix(".py").split("/")):
                        frames.append(("superip." + package.removesuffix(".py").replace("/", "."), code.co_name, tb.tb_lineno))
                    tb = tb.tb_next
                for component, function, line in frames[-20:]:
                    log.record("exception_frame", **fields, component=component, function=function, line=line,
                               error_type=type(error).__name__)
                error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
        except Exception:
            # Logging failure cannot replace the business error or lose saved work.
            pass
        return identifier

    def _download_source(self, user, url, *, retry_failed, request_id=None, source_input=None):
        """Shared metadata-only cache boundary; never transcribe or price here."""
        downloads = self.service.app.state.video_downloads
        with self.lock:
            row = self.store.one("SELECT value FROM workflow_estimate_sources WHERE user_id=? AND url=?", (user, url))
            prepared = json.loads(row["value"]) if row else {}
            job = downloads.get_download(user, prepared["download_id"]) if prepared.get("download_id") else None
            original = self.store.one("SELECT payload FROM video_download_jobs WHERE id=? AND user_id=?", (job["id"], user)) if job else None
            source_exists = bool(job and job.get("video_source_id") and self.store.one(
                "SELECT id FROM video_sources WHERE id=? AND user_id=?", (job["video_source_id"], user)))
            unavailable = (not job or job["status"] in {"failed", "cancelled", "interrupted"}
                           or not original or json.loads(original["payload"]).get("source_url") != url
                           or job["status"] == "succeeded" and (not source_exists or not job.get("asset_id") or not job.get("managed_file_path")))
            if unavailable and retry_failed:
                prepared, job = {}, None
            if not prepared.get("download_id"):
                job = downloads.create_download(user, request_id or "estimate-source:" + str(uuid4()), source_input or url)
                prepared = {"download_id": job["id"]}
                with self.store.transaction() as db:
                    db.execute("INSERT INTO workflow_estimate_sources VALUES(?,?,?) ON CONFLICT(user_id,url) DO UPDATE SET value=excluded.value", (user, url, encoded(prepared)))
            if job is None:
                raise self.service.error(409, "source_preparation_failed", "原视频下载记录暂不可用，请重新解析内容")
            return prepared, job

    def prepare_source(self, user, request_id, source_input):
        """Explicit source-only user action; independent of preset and estimate."""
        from .video_providers.douyin import ProviderFailure, extract_share_url
        self.service.app.state.production_actions.authorize(user)
        raw = source_input.strip()
        try:
            url = extract_share_url(raw)
        except ProviderFailure as exc:
            raise self.service.error(400, exc.code, exc.message) from None
        payload = encoded({"source_input": raw, "source_url": url})
        with self.lock:
            old = self.store.one("SELECT payload,download_id FROM workflow_source_requests WHERE user_id=? AND request_id=?", (user, request_id))
            if old:
                if old["payload"] != payload:
                    raise self.service.error(409, "idempotency_conflict", "此解析请求已用于其他来源，请重新解析")
                job = self.service.app.state.video_downloads.get_download(user, old["download_id"])
                if job is None:
                    raise self.service.error(404, "source_preparation_failed", "原下载记录已不可用，请重新解析内容")
                return job
            from .video_download import DownloadFailure
            try:
                _, job = self._download_source(user, url, retry_failed=True, request_id=request_id, source_input=raw)
            except DownloadFailure as exc:
                raise self.service.error(exc.status, exc.code, exc.message) from None
            with self.store.transaction() as db:
                db.execute("INSERT INTO workflow_source_requests VALUES(?,?,?,?)", (user, request_id, payload, job["id"]))
            return job

    def _public(self, value):
        result = {key: deepcopy(value[key]) for key in ("status", "ready", "issues", "expected_points", "points_range", "balance_points", "stages", "notices", "authorization", "source", "preparation_stage", "preparation_message", "confirm_paid_stages", "diagnostic_id") if key in value}
        result["estimate_id"] = value["id"]
        result.setdefault("stages", [])
        result.setdefault("notices", [])
        if result["status"] == "cancelled":
            result["status"] = "blocked"
        return result

    def estimate(self, user, body):
        self.service.app.state.production_actions.authorize(user)
        request = body.request_id if hasattr(body, "request_id") else body["request_id"]
        plan = self.normalize(body)
        scope = digest(plan)
        with self.lock, self.store.transaction() as db:
            row = db.execute("SELECT id,scope FROM workflow_estimates WHERE user_id=? AND request_id=?", (user, request)).fetchone()
            if row:
                if row["scope"] != scope:
                    raise self.service.error(409, "idempotency_conflict", "预估请求已用于其他制作设置")
                identifier = row["id"]
                value = self._read(user, identifier, db)
                if value["status"] == "blocked" and not value.get("claimed_request"):
                    # A POST explicitly retries free preparation, using the same
                    # estimate/request identity. GETs never revive failed work;
                    # cancelled or already-submitted work is never reopened.
                    value.update(status="preparing", ready=False, issues=[], authorization=None,
                                 expected_points=None, stages=[], preparation_failures=0, retry_source=True,
                                 expires_at=(datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat())
                    value.pop("points_range", None)
                    db.execute("UPDATE workflow_estimates SET value=? WHERE user_id=? AND id=?", (encoded(value), user, identifier))
            else:
                identifier = str(uuid4())
                value = {"id": identifier, "plan": plan, "status": "preparing", "ready": False, "issues": [], "expected_points": None,
                         "created_at": datetime.now(timezone.utc).isoformat(), "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()}
                db.execute("INSERT INTO workflow_estimates VALUES(?,?,?,?,?)", (identifier, user, request, scope, encoded(value)))
        return self.get(user, identifier)

    def _source(self, user, value):
        plan, app = value["plan"], self.service.app
        source = plan["source"]
        if source["kind"] == "text":
            if source.get("manuscript"):
                from .workflow_manuscript import resolve_manuscript
                value["prepared_manuscript"] = resolve_manuscript(app, user, source, self.service.error)
            return source["body"], None, {"title": source["title"], "word_count": count_text(source["body"])}
        if source["kind"] == "creation":
            row = self.store.one("SELECT value FROM creations WHERE user_id=? AND id=?", (user, source["creation_id"]))
            creation = json.loads(row["value"]) if row else {}
            if creation.get("version") != source["expected_version"] or creation.get("status") != "approved":
                raise self.service.error(409, "source_not_current", "所选稿件已变化，请重新选择")
            revision = self.store.one("SELECT value FROM creation_revisions WHERE creation_id=? ORDER BY number DESC LIMIT 1", (creation["id"],))
            draft = json.loads(revision["value"]) if revision else {}
            text = draft.get("body") or ""
            if not text:
                raise self.service.error(409, "source_not_current", "所选稿件还没有完整正文")
            return text, None, {"title": draft.get("title", ""), "word_count": count_text(text)}
        downloads = app.state.video_downloads
        previous = deepcopy(value.get("preparation") or {})
        retry = value.pop("retry_source", False)
        prepared, job = self._download_source(user, source["url"], retry_failed=retry or not previous)
        value["preparation"] = prepared
        value.update(preparation_stage="download", preparation_message=job["stage"])
        if job["status"] in {"failed", "cancelled", "interrupted"}:
            raise self.service.error(409, "source_preparation_failed", "参考视频未能读取，请更换链接或上传完整稿件")
        if job["status"] != "succeeded":
            return None
        reference = downloads.get_source(user, job["video_source_id"])
        if not reference:
            raise self.service.error(409, "source_preparation_failed", "参考视频记录已不可用，请重新解析内容")
        texts = [t for t in reference.get("texts", []) if t["kind"] in {"transcript", "user_correction"}]
        if not texts:
            if prepared.get("transcription_id") and (retry or previous.get("transcription_id") != prepared["transcription_id"]):
                cached = downloads.get_transcription(user, reference["id"], prepared["transcription_id"])
                if not cached or cached["status"] in {"failed", "cancelled", "interrupted"}:
                    prepared.pop("transcription_id", None)
                    prepared.pop('transcription_request_id', None)
            if not prepared.get("transcription_id"):
                request_id = prepared.setdefault('transcription_request_id', 'estimate-asr:' + str(uuid4()))
                self._save(user, value)
                connector = getattr(app.state, 'connector_workflow', None)
                if connector is not None:
                    from .connector_speech import prepare
                    prepare(connector, user, value, reference, request_id)
                prepared["transcription_id"] = downloads.create_transcription(user, reference["id"], request_id, prepare_only=True)["id"]
                with self.store.transaction() as db:
                    db.execute("UPDATE workflow_estimate_sources SET value=? WHERE user_id=? AND url=?", (encoded(prepared), user, source["url"]))
            transcription = downloads.get_transcription(user, reference["id"], prepared["transcription_id"])
            if not transcription:
                raise self.service.error(409, "source_preparation_failed", "原文提取记录已不可用，请点击开始制作重试")
            value.update(preparation_stage="transcription", preparation_message=transcription["stage"])
            if transcription["status"] in {"failed", "cancelled", "interrupted"}:
                raise self.service.error(409, "source_preparation_failed", "本机原文提取未完成，请检查组件或粘贴完整稿件")
            if transcription["status"] != "succeeded":
                return None
            reference = downloads.get_source(user, reference["id"])
            texts = [t for t in reference.get("texts", []) if t["kind"] in {"transcript", "user_correction"}]
        chosen = next((t for t in texts if t["id"] == reference.get("selected_text_id")), texts[-1] if texts else {})
        if not chosen.get("text"):
            raise self.service.error(409, "source_preparation_failed", "尚无完整口播原文，请粘贴完整稿件")
        path = Path(reference["managed_file_path"])
        with path.open("rb") as stream:
            file_sha = hashlib.file_digest(stream, "sha256").hexdigest()
        value["prepared_source"] = {"source_id": reference["id"], "text_id": chosen["id"], "text_version": chosen["version"], "text_sha256": digest(chosen["text"]), "download_id": prepared["download_id"], "file_sha256": file_sha}
        return chosen["text"], reference.get("media_info", {}).get("duration"), {"title": reference.get("title") or reference.get("post_caption") or "参考视频", "duration_seconds": reference.get("media_info", {}).get("duration"), "word_count": count_text(chosen["text"]), "canonical_url": source["url"], "source_id": reference["id"], "preview_url": f"/api/media/assets/{reference['asset_id']}/file"}

    def get(self, user, identifier):
        with self.lock:
            value = self._read(user, identifier)
            if (not value.get("claimed_request") and value["status"] == "ready"
                    and datetime.fromisoformat(value["expires_at"]) <= datetime.now(timezone.utc)):
                value.pop("points_range", None)
                value.update(status="blocked", ready=False, authorization=None, expected_points=None, stages=[],
                             issues=[{"field": "estimate", "code": "estimate_expired", "message": "本次预估已过期，请重新预估后确认"}])
                self._save(user, value)
            if value["status"] != "preparing":
                return self._public(value)
            field = "source"
            stage = "source"
            try:
                prepared = self._source(user, value)
                if prepared is None:
                    self._save(user, value)
                    return self._public(value)
                text, seconds, summary = prepared
                value["source"] = summary
                plan = value["plan"]
                field = "preset"
                stage = "preset"
                preset = self.service.manager.presets.snapshot(user, plan["preset"]["id"], plan["preset"]["version"])
                field = "estimate"
                stage = "capabilities"
                caps = estimate_capabilities(self.service.app.state.cloud_media, user, plan["execution"])
                specific_quote = None
                speech_options = preset["options"]["narration"]
                speech_profile = None
                if plan["execution"] == "cloud":
                    stage = "speech_model"
                    speech_profile = self.service.app.state.cloud_workbench.resolve_speech_model(user, speech_options.get("model_code"))
                    target_words = custom_target_words(plan["direction"].get("target_words"), plan["direction"].get("target_seconds")) if plan["direction"].get("length_mode") == "custom" else count_text(text)
                    upper = target_words if plan["source"]["kind"] == "url" else len(text)
                    limit = speech_profile.get("max_text_length")
                    if limit is not None and upper > limit:
                        raise ValueError(f"预计正文最多{upper}字，本次配音最多可提交{limit}字，请调整字数后再制作")
                quote_unavailable = False
                if plan["execution"] == "cloud" and (speech_options.get("model_code") not in {None, "provider-default"}
                                                     or caps["operations"]["tts"].get("quoteDefault")):
                    quote_values = {key: item for key, item in speech_options.items() if key != "voice_id"}
                    try:
                        specific_quote = self.service.app.state.cloud_workbench.prepare_quote(user,
                            {"request_id": "estimate-speech:" + identifier, "operation": "tts", "voice_asset_id": speech_options["voice_id"], "text": text, **quote_values})
                    except Exception as exc:
                        self._failure(user, value, exc, "speech_quote", warning=True)
                        # An estimate cannot authorize spending. Actual generation
                        # will obtain a fresh quote and require explicit approval.
                        quote_unavailable = True
                try:
                    stage = "points"
                    if quote_unavailable:
                        raise EstimateUnavailable("暂时无法预估声音积分")
                    points, stages, limits = estimate_points(caps, preset, text, seconds, {**plan["direction"], "_rewrite": plan["source"]["kind"] == "url"}, plan["execution"], len(plan["editing"]["effect_ids"]), speech_quote=specific_quote)
                except EstimateUnavailable as exc:
                    self._failure(user, value, exc, "points", warning=True)
                    points, stages, limits = None, [], {}
                expiry = datetime.now(timezone.utc) + timedelta(hours=24)
                if plan["publishing"]["mode"] == "scheduled":
                    scheduled = datetime.fromisoformat(plan["publishing"]["scheduled_at"].replace("Z", "+00:00"))
                    expiry = max(expiry, scheduled + timedelta(hours=24))
                model = preset["options"]["narration"].get("model_code")
                stage = "avatar_model"
                operation = self.service._avatar_operation(user, preset) if plan["execution"] == "cloud" else "lip_sync"
                authorization = {"adopt_generated": True, "submission_budget_points": points["max"] if points else "0", "expires_at": expiry.isoformat(),
                                 "allowed_model_codes": [model] if model and model != "provider-default" else [],
                                 "allowed_operations": (["tts", *([operation] if operation else [])] if plan["execution"] == "cloud" else []),
                                 "default_model_policy": "service_default_explicit", "first_attempts": 1, "publish_scope": plan["publishing"]["mode"] != "generate_only"}
                trial = WorkflowAutomationCreate(request_id="estimate-check:" + identifier, **plan, authorization=authorization)
                stage = "preflight"
                checked = self.service.preflight(user, trial)
                if not checked["ready"]:
                    value.update(status="blocked", issues=checked["issues"])
                else:
                    try:
                        balance = self.service.app.state.cloud_media.balance(user)["available"] if plan["execution"] == "cloud" and not caps.get("community") else None
                    except Exception as exc:
                        self._failure(user, value, exc, "balance", warning=True)
                        balance = None
                    automatic = plan.get("fee_policy") == "automatic"
                    notices = [("预计积分仅供参考，开始后按本次所选配置自动生成，按实际用量结算。" if points else "暂时无法预估总积分，开始后会按本次所选配置自动生成，按实际用量结算。") if automatic else ("改写按原文字数预估积分，实际生成按最终稿件与配音时长核算。报价超过预计范围时确认后继续；最终费用按实际用量结算。" if points else "暂时无法预估总积分，可以开始制作。到付费步骤会展示真实报价，确认后才生成并冻结积分。"), "本机改写、剪辑或AI封面可能使用已登录工具账号的额度，不计入平台积分。"]
                    if points and preset["asset_refs"].get("avatar", {}).get("kind") == "avatar_image" and preset["options"]["avatar"].get("quality") != "advanced":
                        notices.append("图片普通模式已计入创建形象模板的预计积分；模板已可复用时，实际所需积分可能更少。")
                    if plan["source"]["kind"] == "url" and plan["direction"].get("length_mode") == "custom":
                        notices.append(f"本次参考约{plan['direction']['target_words']}字改写；自定义时长按每秒约4字估算，完整表达优先。")
                    value.update(status="ready", ready=True, expected_points=f"{points['min']}–{points['max']}" if points else None, points_range=points, stages=stages, stage_limits=limits,
                                 confirm_paid_stages=points is None and not automatic,
                                 balance_points=balance, authorization=authorization, preset_fingerprint=digest(preset), pricing_fingerprint=pricing_scope(caps), model_fingerprint=digest(speech_profile), source=summary,
                                 notices=notices)
            except Exception as exc:
                code = getattr(exc, "code", "estimate_unavailable")
                failures = value.get("preparation_failures", 0) + 1
                value["preparation_failures"] = failures
                retry = field == "source" and code == "estimate_unavailable" and failures < self.MAX_PREPARATION_FAILURES
                diagnostic = self._failure(user, value, exc, stage, warning=retry)
                detail = str(exc)
                message = (detail if isinstance(exc, ValueError) and detail.startswith(("当前", "所选", "图片", "预计")) else
                           getattr(exc, "message", "读取制作信息时遇到问题，请点击开始制作重试。"))
                value.update(status="preparing" if retry else "blocked", ready=False, authorization=None,
                             issues=[] if retry else [{"field": field, "code": code, "message": f"{message} 问题编号：{diagnostic}"}])
                if retry:
                    value.update(preparation_message="读取内容暂时中断，正在重新检查…")
            self._save(user, value)
            return self._public(value)

    def resolve(self, user, body):
        with self.lock:
            value = self._read(user, body.estimate_id)
            now = datetime.now(timezone.utc)
            if value["status"] != "ready" or datetime.fromisoformat(value["expires_at"]) <= now:
                raise self.service.error(409, "estimate_expired", "本次制作条件已变化，请重新预估后确认")
            if self.normalize(body) != self.normalize(value["plan"]):
                raise self.service.error(409, "estimate_scope_changed", "本次输入或制作设置已变化，请重新确认")
            self.validate_binding(user, value)
            return WorkflowAutomationCreate(request_id=body.request_id, **value["plan"], authorization=value["authorization"], estimate_id=body.estimate_id), value

    def resolve_planned(self, user, body):
        """Revalidate the original immutable preparation for an automatic start plan.

        This does not retry preparation or submit a supplier request. Ordinary
        single-run estimates keep their existing expiration boundary.
        """
        with self.lock:
            value = self._read(user, body.estimate_id)
            if value['status'] != 'ready' or not value.get('authorization') or value.get('claimed_request') not in {None, body.request_id}:
                raise self.service.error(409, 'estimate_used', '本条内容需要重新检查，请核对原任务后继续')
            if self.normalize(body) != self.normalize(value['plan']):
                raise self.service.error(409, 'estimate_scope_changed', '本次内容或制作设置已变化，请重新确认')
            self.validate_binding(user, value, allow_price_change=True)
            expiry = datetime.fromisoformat(value['authorization']['expires_at'].replace('Z', '+00:00'))
            if body.schedule.mode == 'scheduled':
                from .workflow_schedule import utc
                expiry = max(expiry, utc(body.schedule.scheduled_at) + timedelta(hours=48))
            if expiry <= datetime.now(timezone.utc):
                raise self.service.error(409, 'authorization_expired', '本次制作确认已到期，请重新核对后继续')
            value['authorization']['expires_at'] = expiry.isoformat()
            value['expires_at'] = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
            self._save(user, value)
            return WorkflowAutomationCreate(request_id=body.request_id, **value['plan'], authorization=value['authorization'], estimate_id=body.estimate_id), value

    def validate_binding(self, user, value, *, allow_price_change=False):
        plan = value["plan"]
        preset = self.service.manager.presets.snapshot(user, plan["preset"]["id"], plan["preset"]["version"])
        caps = estimate_capabilities(self.service.app.state.cloud_media, user, plan["execution"])
        if digest(preset) != value["preset_fingerprint"] or (not allow_price_change and pricing_scope(caps) != value["pricing_fingerprint"]):
            raise self.service.error(409, "estimate_scope_changed", "素材版本或积分规则已变化，请重新确认")
        model = (self.service.app.state.cloud_workbench.resolve_speech_model(user, preset["options"]["narration"].get("model_code"))
                 if plan["execution"] == "cloud" else None)
        if digest(model) != value.get("model_fingerprint", digest(None)):
            raise self.service.error(409, "estimate_scope_changed", "声音模型参数已变化，请重新确认")
        original = value.get("prepared_source")
        if original:
            downloads = self.service.app.state.video_downloads
            source = downloads.get_source(user, original["source_id"])
            path = Path(source["managed_file_path"])
            try:
                with path.open("rb") as stream:
                    unchanged = hashlib.file_digest(stream, "sha256").hexdigest() == original["file_sha256"]
            except OSError:
                unchanged = False
            text = downloads.get_text(user, original["source_id"], original["text_id"])
            if not text or text["version"] != original["text_version"] or digest(text["text"]) != original["text_sha256"]:
                raise self.service.error(409, "estimate_scope_changed", "参考原文已变化，请重新确认")
            if not unchanged or source.get("selected_text_id") != original["text_id"]:
                raise self.service.error(409, "estimate_scope_changed", "参考视频或选定原文已变化，请重新确认")
        elif plan["source"]["kind"] == "creation":
            self._source(user, value)
        if plan["source"].get("manuscript"):
            from .workflow_manuscript import resolve_manuscript
            current = resolve_manuscript(self.service.app, user, plan["source"], self.service.error)
            if digest(current) != digest(value.get("prepared_manuscript")):
                raise self.service.error(409, "manuscript_changed", "改写稿或来源已有变化，请重新读取后继续。")

    def claim(self, db, user, identifier, request):
        value = self._read(user, identifier, db)
        if (value["status"] != "ready" or datetime.fromisoformat(value["expires_at"]) <= datetime.now(timezone.utc)
                or value.get("claimed_request") not in {None, request}):
            raise self.service.error(409, "estimate_used", "本次预估已用于其他任务，请重新确认")
        value["claimed_request"] = request
        db.execute("UPDATE workflow_estimates SET value=? WHERE user_id=? AND id=?", (encoded(value), user, identifier))

    def cancel(self, user, identifier):
        with self.lock:
            value = self._read(user, identifier)
            if value.get("claimed_request"):
                raise self.service.error(409, "estimate_used", "本次制作已提交，请在原任务中暂停")
            value.pop("points_range", None)
            value.update(status="cancelled", ready=False, authorization=None, expected_points=None, stages=[])
            value["issues"] = [{"field": "estimate", "code": "estimate_cancelled", "message": "本次预估准备已取消"}]
            self._save(user, value)
            source = value["plan"]["source"]
            preparation = value.get("preparation") or {}
            if source["kind"] == "url" and preparation:
                other = self.store.one("SELECT 1 FROM workflow_estimates WHERE user_id=? AND id<>? AND json_extract(value,'$.status') IN ('preparing','ready') AND json_extract(value,'$.plan.source.url')=? LIMIT 1", (user, identifier, source["url"]))
                if not other:
                    downloads = self.service.app.state.video_downloads
                    job = downloads.get_download(user, preparation["download_id"])
                    if job["status"] in {"queued", "running"}:
                        downloads.cancel_download(user, job["id"])
                        with self.store.transaction() as db:
                            db.execute("DELETE FROM workflow_estimate_sources WHERE user_id=? AND url=?", (user, source["url"]))
                    elif preparation.get("transcription_id") and job.get("video_source_id"):
                        transcription = downloads.get_transcription(user, job["video_source_id"], preparation["transcription_id"])
                        if transcription and transcription["status"] in {"queued", "running"}:
                            downloads.cancel_transcription(user, job["video_source_id"], preparation["transcription_id"])
                            preparation.pop("transcription_id", None)
                            with self.store.transaction() as db:
                                db.execute("UPDATE workflow_estimate_sources SET value=? WHERE user_id=? AND url=?", (encoded(preparation), user, source["url"]))
            return self._public(value)
