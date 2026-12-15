"""Personal provider backend for the native workbench media, generation and speech contracts.

All file handles, requests and results are scoped to the local workbench identity.
No provider credentials or temporary URLs are returned to the React client.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import shutil
import threading
import uuid

import httpx

from ..cloud_media import CloudMediaService, CloudMediaError, _now, _encoded, _points
from .storage import seal, unseal, SERVICES, Notice
from .providers import Provider, probe, digest, download
from .workbuddy import WorkBuddy, Rejected, SERVICE
from .generation_catalog import MODELS
from .rh_contract import validate_input


def failure(message):
    return CloudMediaError("community_unavailable", message, 409)


class PersonalMedia(CloudMediaService):
    def __init__(self, *args, connections, network=None, **kwargs):
        super().__init__(*args, **kwargs)
        from .gallery import Gallery

        self.gallery = Gallery(self)
        self.connections = connections
        self.network = network
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="personal-media")
        self.stopping = threading.Event()
        self.running = set()
        self._catalog = None
        self._catalog_lock = threading.Lock()
        self._settlement_lock = threading.RLock()
        self._billing_refresh = {}
        self.guard = threading.Lock()
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS personal_files(owner TEXT,id TEXT,asset TEXT,path TEXT,PRIMARY KEY(owner,id));
                CREATE TABLE IF NOT EXISTS personal_calls(owner TEXT,id TEXT,phase TEXT,spec BLOB,receipt BLOB,
                    PRIMARY KEY(owner,id));
                CREATE TABLE IF NOT EXISTS personal_voices(owner TEXT,id TEXT,revision TEXT,name TEXT,
                    PRIMARY KEY(owner,id,revision));
                CREATE TABLE IF NOT EXISTS personal_preflight(owner TEXT,request TEXT,id TEXT,spec BLOB,
                    PRIMARY KEY(owner,request), UNIQUE(owner,id));
            """)

    def close(self):
        self.stopping.set()
        self.pool.shutdown(wait=True, cancel_futures=True)
        super().close()

    def balance(self, user_key):
        self._headers(user_key)
        # Numeric placeholders satisfy the legacy job contract only. There is no wallet.
        return dict(balance="0", frozen="0", available="0")

    def _remember(self, revision, remote):
        import time

        self._catalog = (revision, time.monotonic(), remote.catalog)

    def catalog(self, fetch=False):
        import time

        revision = self.connections.revision(SERVICE)
        if not revision:
            return None
        with self._catalog_lock:
            old = self._catalog
            if old and old[0] == revision and (not fetch or time.monotonic() - old[1] < 180):
                return old[2]
            if not fetch:
                return None
            try:
                with httpx.Client(transport=self.network, trust_env=False, follow_redirects=False) as net:
                    remote = WorkBuddy(net, lambda: self.connections.secret(SERVICE, revision))
                    remote.verify()
                    if revision != self.connections.revision(SERVICE):
                        raise Notice("密钥已更换，请刷新。")
                    self._remember(revision, remote)
                    return remote.catalog
            except Exception:
                raise failure("暂时无法刷新资源站能力，请在设置中心测试连接。") from None

    def estimate_capabilities(self, user_key):
        # Rehydrate the verified catalog after a restart before freezing a price scope.
        self.catalog(fetch=True)
        return self.capabilities(user_key)

    def speech_capabilities(self, user_key):
        if self.connections.route("volcengine")[0] == SERVICE:
            self.catalog(fetch=True)
        return self.capabilities(user_key)

    def capabilities(self, user_key):
        self._headers(user_key)
        result = {
            "provider": "tenant-configured",
            "enabled": True,
            "community": True,
            "operations": {
                "voice_clone": {"enabled": True, "points": "0"},
                "tts": {
                    "enabled": True,
                    "defaultModel": "rh-indextts2",
                    "ordinaryEnabled": True,
                    "pointsPerCharacter": "0",
                    "minPoints": "0",
                },
                "photo_avatar": {
                    "enabled": True,
                    "maxDurationSeconds": 100,
                    "pointsPerSecond": "0",
                    "ultraPointsPerSecond": "0",
                },
                "lip_sync": {"enabled": True, "pointsPerSecond": "0"},
                "economy_avatar": {"enabled": False},
                "speech_transcribe": {
                    "enabled": True,
                    "pointsPerMinute": "0",
                    "requiresConfirmation": True,
                },
                "speech_align": {
                    "enabled": True,
                    "pointsPerMinute": "0",
                    "requiresConfirmation": True,
                },
            },
        }

        catalog = self.catalog()
        ops = result["operations"]
        if self.connections.route("runninghub")[0] == SERVICE:
            ops["tts"]["quoteDefault"] = True
            ops["photo_avatar"]["quoteBySecond"] = (catalog or {}).get("photoAvatarEstimates")
        if self.connections.route("volcengine")[0] == SERVICE:
            ops["speech_transcribe"]["workbuddy"] = True
        if self.connections.route("aihotbear")[0] == SERVICE:
            ops["lip_sync"]["workbuddy"] = True
        if catalog is not None:
            for k, provider in (
                ("voice_clone", "aihotbear"),
                ("lip_sync", "aihotbear"),
                ("photo_avatar", "runninghub"),
                ("speech_align", "volcengine"),
                ("speech_transcribe", "volcengine"),
            ):
                if self.connections.route(provider)[0] != SERVICE:
                    continue
                ops[k]["enabled"] = k in catalog["operations"]
                if k.startswith("speech_"):
                    ops[k]["pointsPerMinute"] = catalog["rates"].get(k)
                    if k not in catalog["rates"]:
                        ops[k]["enabled"] = False
                else:
                    ops[k]["pointsPerSecond"] = catalog["rates"].get(k)
            if self.connections.route("aihotbear")[0] == SERVICE:
                ops["tts"]["ordinaryEnabled"] = "tts" in catalog["operations"]
            if self.connections.route("runninghub")[0] == SERVICE:
                ops["tts"]["indexAvailable"] = "rh-indextts2" in catalog["models"]
                ops["tts"]["enabled"] = (
                    ops["tts"]["ordinaryEnabled"]
                    or ops["tts"]["indexAvailable"]
                    or any(MODELS[x]["operation"] == "audio_generate" for x in catalog["models"])
                )
        return result

    def portrait_model(self):
        mt = "mt-sunburst-2k-edit"
        rh = "rh-gpt-image-2-edit"
        if self.connections.route("mixtoken")[0] == "mixtoken" and self.connections.revision("mixtoken"):
            return mt
        if self.connections.route("runninghub")[0] == "runninghub":
            return rh
        catalog = self.catalog()
        if catalog and mt in catalog["models"]:
            return mt
        return rh

    def avatar_scene_capabilities(self, user_key):
        self._headers(user_key)
        model = self.portrait_model()
        mt = model.startswith("mt-")
        catalog = self.catalog()
        available = (
            not catalog
            or self.connections.route(MODELS[model]["provider_code"])[0] != SERVICE
            or model in catalog["models"]
        )
        return {
            "enabled": available,
            "model_name": "MixToken" if mt else "RunningHub",
            "aspect_ratios": ["9:16", "16:9"] if mt else ["9:16", "16:9", "4:3", "3:4", "1:1", "3:2", "2:3"],
            "max_reference_bytes": 10 * 1024 * 1024 if mt else 20 * 1024 * 1024,
            "photo_studio_version": 1,
        }

    def avatar_scene_quote(
        self, user_key, reference_asset_id, prompt, aspect_ratio, request_id, *, style=None
    ):
        self._headers(user_key)
        if (
            self.connections.route("mixtoken")[0] == SERVICE
            and self.connections.route("runninghub")[0] == SERVICE
        ):
            self.catalog(fetch=True)
        return self.gallery.scene(user_key, reference_asset_id, prompt, aspect_ratio, request_id, style)

    def generation_models(self, user_key):
        self._headers(user_key)
        direct = self.connections.overrides()
        try:
            catalog = self.catalog(fetch=not {"runninghub", "mixtoken"}.issubset(direct))
        except CloudMediaError:
            # An offline optional site may not disable explicitly selected direct connections.
            catalog = {"models": []}
        return {
            "models": [
                dict(
                    modelCode=k,
                    operation=v["operation"],
                    name=v.get("display_name", k),
                    enabled=(not catalog or v["provider_code"] in direct or k in catalog["models"]),
                    parameterSchema=v["parameter_schema"],
                    assetSlots=v["asset_slots"],
                    outputKinds=v["output_kinds"],
                    speechControls=v.get("speech_controls", {}),
                )
                for k, v in MODELS.items()
            ]
        }

    def _file(self, owner, uid):
        with self._db() as db:
            row = db.execute("SELECT * FROM personal_files WHERE owner=? AND id=?", (owner, uid)).fetchone()
        if not row:
            raise failure("找不到当前工作区的素材。")
        asset = json.loads(row["asset"])
        path = Path(row["path"])
        if not path.is_file() or path.is_symlink() or digest(path) != asset["sha256"]:
            raise failure("素材已移动或变更，请重新选择。")
        return dict(asset, path=str(path))

    def register_asset(self, user_key, local_asset_id, path, kind, name, request_id=None):
        self._headers(user_key)
        path = Path(path).resolve(strict=True)
        if not 0 < path.stat().st_size <= self.upload_limit_bytes:
            raise failure("素材大小超出范围。")
        sha = digest(path)
        uid = hashlib.sha256(_encoded([user_key, local_asset_id, kind, sha]).encode()).hexdigest()
        try:
            if kind == "text":
                if path.stat().st_size > 8 * 1024 * 1024:
                    raise Notice("文本结果过大。")
                path.read_bytes().decode("utf-8-sig")
                family, mime, length = "text", "text/plain", 0
            else:
                family, mime, length = probe(path)
        except Notice as exc:
            raise failure(str(exc)) from None
        asset = dict(
            id=uid,
            name=name,
            kind=kind,
            mime=mime,
            size=path.stat().st_size,
            sha256=sha,
            status="ready",
            durationSeconds=length,
        )
        with self._db(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO personal_files VALUES(?,?,?,?)",
                (user_key, uid, _encoded(asset), str(path)),
            )
        return asset

    def list_assets(self, user_key, kind=None):
        self._headers(user_key)
        with self._db() as db:
            assets = [
                json.loads(r[0])
                for r in db.execute("SELECT asset FROM personal_files WHERE owner=?", (user_key,))
            ]
        return [a for a in assets if not kind or a["kind"] == kind]

    def verify_workbuddy(self, user_key, revision):
        self._headers(user_key)
        with httpx.Client(transport=self.network, trust_env=False, follow_redirects=False) as net:
            remote = WorkBuddy(net, lambda: self.connections.secret(SERVICE, revision))
            _, ops = remote.verify()
            voices = remote.call("voices")["voices"] if "tts" in ops else []
        if self.connections.revision(SERVICE) != revision:
            raise Notice("密钥已更换，请重新检测。")
        with self._db(write=True) as db:
            db.execute("DELETE FROM personal_voices WHERE owner=? AND revision=?", (user_key, revision))
            for voice in voices:
                db.execute(
                    "INSERT OR REPLACE INTO personal_voices VALUES(?,?,?,?)",
                    (user_key, voice["id"], revision, voice["name"]),
                )
        self._remember(revision, remote)
        return ops

    def list_voices(self, user_key):
        self._headers(user_key)
        with self._db() as db:
            return [
                dict(id=r["id"], name=r["name"], status="ready")
                for r in db.execute(
                    "SELECT * FROM personal_voices WHERE owner=? AND revision=?",
                    (user_key, self.connections.route("aihotbear")[1]),
                )
            ]

    def generation_quote(self, user_key, model_code, parameters, assets, request_id):
        if model_code not in MODELS:
            raise failure("此模型不在本地目录中。")
        return self.quote(
            user_key,
            MODELS[model_code]["operation"],
            modelCode=model_code,
            parameters=parameters,
            assets=assets,
            requestId=request_id,
        )

    def quote(self, user_key, operation, *, speech_actual=False, **inputs):
        self._headers(user_key)
        model = MODELS.get(inputs.get("modelCode"))
        if model:
            service = model["provider_code"]
        elif operation in ("voice_clone", "lip_sync", "tts"):
            service = "aihotbear"
        elif operation in ("speech_transcribe", "speech_align"):
            service = "volcengine"
        elif operation == "photo_avatar":
            service = "runninghub"
        else:
            raise failure("当前流程尚未提供个人服务连接，请选择已支持的制作方式。")
        service, revision = self.connections.route(service)
        if not revision:
            raise failure("请在设置中心填写超级 IP API Key，或在高级设置填写对应的直连密钥。")
        relay = service != SERVICE and (
            operation == "lip_sync" or (operation == "speech_align" and len(inputs["text"].encode()) > 1200)
        )
        dependencies = [service] + (["runninghub"] if relay else [])
        versions = {
            key: revision if key == service else self.connections.revision(key) for key in dependencies
        }
        for key, revision in versions.items():
            if not revision:
                raise failure("请在设置中心的 API Key 管理中配置 " + SERVICES[key][0] + "。")
        spec = {
            "operation": operation,
            "service": service,
            "versions": versions,
            "inputs": inputs,
            "relay": relay,
        }
        if model:
            assets = []
            by_id = {}
            for ref in inputs["assets"]:
                file = self._file(user_key, ref["assetId"])
                by_id[ref["assetId"]] = file
                assets.append(
                    dict(
                        slot=ref["slot"],
                        kind=file["mime"].split("/")[0],
                        size=file["size"],
                        sha256=file["sha256"],
                        url=file["id"],
                    )
                )
            try:
                spec["validated"] = validate_input(
                    operation, inputs["modelCode"], dict(parameters=inputs["parameters"], assets=assets)
                )
            except ValueError:
                raise failure("素材或参数不符合所选模型要求。") from None
        if operation == "tts" and not any(v["id"] == inputs["voiceId"] for v in self.list_voices(user_key)):
            raise failure("请先检测当前密钥并同步声音，或使用当前服务重新克隆。")
        files = {
            key: self._file(user_key, inputs[key])
            for key in ("videoAssetId", "audioAssetId", "sampleAssetId", "imageAssetId")
            if key in inputs
        }
        if operation in ("speech_transcribe", "speech_align") and "audioAssetId" not in files:
            raise failure("请选择要处理的录音。")
        fingerprint = hashlib.sha256(_encoded(spec).encode()).hexdigest()
        request = inputs["requestId"]
        if service == SERVICE:
            with self._db() as db:
                cached = db.execute(
                    "SELECT q.value FROM personal_preflight p JOIN cloud_media_quotes q ON q.user_key=p.owner AND q.quote_id=p.id WHERE p.owner=? AND p.request=?",
                    (user_key, request),
                ).fetchone()
            if not cached:
                try:
                    with httpx.Client(transport=self.network, trust_env=False, follow_redirects=False) as net:
                        provider = WorkBuddy(net, lambda: self.connections.secret(SERVICE, versions[SERVICE]))
                        if model:
                            files["by_id"] = by_id
                        spec["site_quote"] = provider.quote(operation, inputs, files, request)
                        self._remember(versions[SERVICE], provider)
                except Notice as exc:
                    raise failure(str(exc)) from None
                except Exception:
                    raise failure("未能获取资源站报价，请检查密钥和网络。尚未提交生成。") from None
        with self._db(write=True) as db:
            row = db.execute(
                "SELECT q.value FROM personal_preflight p JOIN cloud_media_quotes q ON q.user_key=p.owner AND q.quote_id=p.id WHERE p.owner=? AND p.request=?",
                (user_key, request),
            ).fetchone()
            if row:
                previous = json.loads(row[0])
                if previous["inputDigest"] != fingerprint:
                    raise failure("原任务的输入或服务连接已变化，请重新准备。")
                return previous
            uid = uuid.uuid4().hex
            result = dict(
                id=uid,
                operation=operation,
                points="0",
                inputDigest=fingerprint,
                community=True,
                service=SERVICES[service][0],
                usesTemporaryUpload=relay,
                expiresAt=(datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
            )
            if service == SERVICE:
                result.update(
                    workbuddy=True,
                    points=spec["site_quote"]["points"],
                    expiresAt=spec["site_quote"]["expiresAt"],
                )
                if "billing" in spec["site_quote"]:
                    result["billing"] = spec["site_quote"]["billing"]
            elif operation in ("speech_transcribe", "speech_align"):
                # The shared consent checks compare the exact decoded media clock.
                # No platform wallet is involved. Never waive explicit authorization.
                result["billing"] = {
                    "mode": "duration_v1",
                    "rounding": "ceil_0.01_points",
                    "pointsPerMinute": "0",
                    "durationSeconds": files["audioAssetId"]["durationSeconds"],
                }
            db.execute(
                "INSERT INTO personal_preflight VALUES(?,?,?,?)",
                (user_key, request, uid, seal(_encoded(spec))),
            )
            db.execute(
                "INSERT INTO cloud_media_quotes VALUES(?,?,?,?)",
                (user_key, uid, fingerprint, _encoded(result)),
            )
        return result

    def _perform_submission(self, user_key, quote_id, points, request_id):
        # The native submission journal owns request_id. A quote can create only one local call.
        self._headers(user_key)
        with self._db(write=True) as db:
            row = db.execute(
                "SELECT p.spec,q.value FROM personal_preflight p JOIN cloud_media_quotes q ON q.user_key=p.owner AND q.quote_id=p.id WHERE p.owner=? AND p.id=?",
                (user_key, quote_id),
            ).fetchone()
            previous = db.execute(
                "SELECT id FROM personal_calls WHERE owner=? AND id=?", (user_key, quote_id)
            ).fetchone()
            valid = row and _points(points) == _points(json.loads(row[1])["points"]) and not previous
            if valid:
                spec = json.loads(unseal(row[0]))
                valid = all(
                    self.connections.revision(k) == v for k, v in spec["versions"].items()
                ) and datetime.fromisoformat(json.loads(row[1])["expiresAt"]) > datetime.now(timezone.utc)
            if valid:
                db.execute(
                    "INSERT INTO personal_calls VALUES(?,?,?,?,NULL)", (user_key, quote_id, "new", row[0])
                )
            else:
                db.execute(
                    "UPDATE cloud_media_job_requests SET status='rejected',error=? WHERE user_key=? AND request_id=?",
                    (_encoded({"code": "quote_expired", "status": 409}), user_key, request_id),
                )
        if not valid:
            raise failure("确认已失效或已使用，请先查看作品记录。")
        job = dict(
            id=quote_id,
            requestId=request_id,
            operation=spec["operation"],
            points=_points(points),
            workbuddy=spec["service"] == SERVICE,
            status="running",
            createdAt=_now(),
            modelCode=spec["inputs"].get("modelCode"),
            result=None,
            error=None,
        )
        self._cache_job(user_key, job)
        self._schedule(user_key, job)
        return job

    def _schedule(self, user, job):
        tag = user, job["id"]
        with self.guard:
            if tag in self.running or self.stopping.is_set():
                return
            self.running.add(tag)
        self.pool.submit(self._worker, user, dict(job))

    def list_jobs(self, user_key):
        self._headers(user_key)
        with self._db() as db:
            jobs = [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT value FROM cloud_media_remote_jobs WHERE user_key=? ORDER BY rowid DESC",
                    (user_key,),
                )
            ]
        for job in jobs:
            job.pop("_history_observed", None)
            if job["status"] == "running" and job.get("workbuddy"):
                self._resume(user_key, job)
        return jobs

    def get_job(self, user_key, job_id):
        self._headers(user_key)
        with self._db() as db:
            row = db.execute(
                "SELECT value FROM cloud_media_remote_jobs WHERE user_key=? AND remote_job_id=?",
                (user_key, job_id),
            ).fetchone()
        if not row:
            raise failure("没有找到原任务。")
        job = json.loads(row[0])
        job.pop("_history_observed", None)
        if job["status"] == "running":
            self._resume(user_key, job)
        return job

    def _resume(self, user, job):
        import time

        status = ((job.get("result") or {}).get("billing") or {}).get("status")
        if status == "awaiting_confirmation":
            return
        if status in ("awaiting_funds", "awaiting_cost", "reserved"):
            key = (user, job["id"])
            with self.guard:
                if self._billing_refresh.get(key, 0) > time.monotonic():
                    return
                self._billing_refresh[key] = time.monotonic() + 15
        self._schedule(user, job)

    def confirm_billing(self, user_key, job_id, accepted_points):
        self._headers(user_key)
        with self._settlement_lock:
            with self._db() as db:
                row = db.execute(
                    "SELECT spec,receipt,phase FROM personal_calls WHERE owner=? AND id=?", (user_key, job_id)
                ).fetchone()
            if not row or row["phase"] != "settle" or not row["receipt"]:
                raise failure("任务没有待确认的结算。")
            spec = json.loads(unseal(row["spec"]))
            receipt = json.loads(unseal(row["receipt"]))
            bill = receipt.get("billing") or {}
            if (
                spec["service"] != SERVICE
                or bill.get("status") != "awaiting_confirmation"
                or _points(bill.get("finalPoints")) != _points(accepted_points)
            ):
                raise failure("确认金额与原任务不一致，请刷新后核对。")
            try:
                with httpx.Client(transport=self.network, trust_env=False, follow_redirects=False) as net:
                    site = WorkBuddy(net, lambda: self.connections.secret(SERVICE, spec["versions"][SERVICE]))
                    handle = receipt["siteJob"]
                    # Recheck before any write, including after a lost confirmation response.
                    next_receipt = site.poll(spec, handle)
                    if (
                        next_receipt
                        and (next_receipt.get("billing") or {}).get("status") == "awaiting_confirmation"
                    ):
                        if _points(next_receipt["billing"]["finalPoints"]) != _points(accepted_points):
                            raise Notice("账单已变化，请重新核对。")
                        next_receipt = site.confirm(spec, handle, accepted_points)
            except Notice as exc:
                raise failure(str(exc)) from None
            except Exception:
                raise failure("暂未确认结算状态，请重新核对原任务。") from None
            if not next_receipt or next_receipt.get("settling") or next_receipt.get("unknown"):
                raise failure("尚未完成结算，请先核对资源站账户。")
            with self._db(write=True) as db:
                db.execute(
                    "UPDATE personal_calls SET phase='save',receipt=? WHERE owner=? AND id=? AND phase='settle'",
                    (seal(_encoded(next_receipt)), user_key, job_id),
                )
            job = self.get_job(user_key, job_id)
            self._schedule(user_key, job)
            return job

    def _worker(self, user, job):
        uid = job["id"]

        def persist(state, receipt):
            with self._db(write=True) as db:
                db.execute(
                    "UPDATE personal_calls SET phase=?,receipt=? WHERE owner=? AND id=?",
                    (state, seal(_encoded(receipt)), user, uid),
                )

        phase = "new"
        try:
            with self._db() as db:
                row = db.execute(
                    "SELECT * FROM personal_calls WHERE owner=? AND id=?", (user, uid)
                ).fetchone()
            phase = row["phase"]
            spec = json.loads(unseal(row["spec"]))
            receipt = json.loads(unseal(row["receipt"])) if row["receipt"] else {}

            def begin():
                nonlocal phase
                with self._db(write=True) as db:
                    if (
                        db.execute(
                            "UPDATE personal_calls SET phase='sent' WHERE owner=? AND id=? AND phase='new'",
                            (user, uid),
                        ).rowcount
                        != 1
                    ):
                        raise Notice("请核对原服务。")
                phase = "sent"

            site = spec["service"] == SERVICE
            if phase == "sent" and not site:
                raise Notice("上次提交结果不明，请先核对原服务，不会重新提交。")
            with httpx.Client(
                transport=self.network, trust_env=False, timeout=120, follow_redirects=False
            ) as net:
                provider = Provider(
                    net,
                    lambda key: self._file(user, key),
                    lambda k: self.connections.secret(k, spec["versions"][k]),
                )
                if site:
                    provider = WorkBuddy(
                        net, lambda: self.connections.secret(SERVICE, spec["versions"][SERVICE])
                    )
                if phase in ("new", "sent"):
                    if phase == "sent":
                        receipt = provider.recover(spec, uid)
                    else:
                        try:
                            receipt = provider.submit(spec, uid, begin)
                        except Rejected:
                            phase = "rejected"
                            raise
                        except Exception:
                            if not site or phase != "sent":
                                raise
                            receipt = provider.recover(spec, uid)
                    phase = "poll" if "handle" in receipt else "save"
                    persist(phase, receipt)
                if phase == "poll":
                    while not self.stopping.is_set():
                        result = provider.poll(spec, str(receipt["handle"]))
                        if result:
                            receipt = result
                            persist("save", receipt)
                            phase = "save"
                            break
                        self.stopping.wait(5)
                    else:
                        return
                if phase == "settle":
                    receipt = provider.poll(spec, receipt["siteJob"])
                    if not receipt:
                        return
                if receipt.get("settling"):
                    with self._settlement_lock:
                        persist("settle", receipt)
                        job.update(status="running", result={"billing": receipt["billing"]})
                        self._cache_job(user, job)
                    return
                if receipt.get("unknown"):
                    job.update(
                        status="reconciliation_required",
                        error={"code": "provider_pending", "message": "结果待核对，请查看原任务。"},
                    )
                    return
                if phase == "settle":
                    persist("save", receipt)
                    phase = "save"
                billing = receipt.get("billing")
                if receipt.get("failed"):
                    raise Notice("服务未完成生成，请在原服务中核对。")
                if "voiceId" in receipt:
                    with self._db(write=True) as db:
                        db.execute(
                            "INSERT OR REPLACE INTO personal_voices VALUES(?,?,?,?)",
                            (
                                user,
                                receipt["voiceId"],
                                spec["versions"][spec["service"]],
                                spec["inputs"]["name"],
                            ),
                        )
                elif "speech" not in receipt:
                    receipt = self._save_media(net, user, uid, spec, receipt, provider)
            receipt.pop("siteJob", None)
            if billing:
                receipt["billing"] = billing
            job.update(status="succeeded", result=receipt, finishedAt=_now())
        except Exception as exc:
            if phase in ("poll", "save", "settle") and isinstance(exc, httpx.TransportError):
                return  # Only polling/download may be resumed by the next read.
            message = str(exc) if isinstance(exc, Notice) else "生成或保存未完成，请检查服务权限和原任务。"
            if phase == "sent":
                message = "提交结果不明，请先核对服务商记录，不会自动重发。"
            job.update(
                status="reconciliation_required" if phase == "sent" else "failed",
                error={"code": "provider_failed", "message": message},
            )
        finally:
            try:
                if job["status"] != "running":
                    self._cache_job(user, job)
            finally:
                with self.guard:
                    self.running.discard((user, uid))

    def _save_media(self, net, user, uid, spec, receipt, provider=None):
        folder = self.output_dir / "personal" / uid
        folder.mkdir(parents=True, exist_ok=True)
        items = []
        site_items = receipt.get("siteItems") or [receipt]
        links = [None] * len(site_items) if spec["service"] == SERVICE else receipt.get("links", [None])
        for index, url in enumerate(links):
            if index >= (64 if spec["service"] == SERVICE else 20):
                raise Notice("返回文件数量过多。")
            target = folder / str(index)
            tmp = folder / uuid.uuid4().hex
            try:
                if spec["service"] == SERVICE:
                    provider.download(site_items[index], tmp, self.download_limit_bytes)
                elif url:
                    download(net, spec["service"], url, tmp, self.download_limit_bytes)
                else:
                    tmp.write_bytes(base64.b64decode(receipt["bytes"], validate=True))
                declared = site_items[index].get("kind") if spec["service"] == SERVICE else None
                if declared == "text":
                    if tmp.stat().st_size > 8 * 1024 * 1024:
                        raise Notice("文本内容过长。")
                    tmp.read_bytes().decode("utf-8-sig")
                    family, mime, duration = "text", "text/plain", 0
                else:
                    family, mime, duration = probe(tmp)
                if declared and declared != family:
                    raise Notice("文件与结果清单不符。")
                model = MODELS.get(spec["inputs"].get("modelCode"))
                valid = (
                    model["output_kinds"] if model else ["audio" if spec["operation"] == "tts" else "video"]
                )
                if family not in valid:
                    raise Notice("结果与请求的媒体类型不符。")
                tmp.replace(target)
            finally:
                tmp.unlink(missing_ok=True)
            asset = self.register_asset(user, uid + str(index), target, family, "作品")
            items.append(
                dict(
                    kind=family,
                    index=site_items[index].get("index", index) if spec["service"] == SERVICE else index,
                    assetId=asset["id"],
                    mime=mime,
                    sha256=asset["sha256"],
                    size=asset["size"],
                    durationSeconds=duration,
                )
            )
        if not items:
            raise Notice("没有可保存的结果。")
        return {"items": items} if "modelCode" in spec["inputs"] else items[0]

    def download_result(
        self,
        user_key,
        asset_id,
        destination=None,
        expected_sha256=None,
        *,
        expected_size=None,
        expected_mime=None,
        validate_media=None,
        cancel_event=None,
        on_progress=None,
    ):
        self._headers(user_key)
        asset = self._file(user_key, asset_id)
        if (
            (expected_sha256 and asset["sha256"] != expected_sha256)
            or (expected_size and expected_size != asset["size"])
            or (expected_mime and expected_mime != asset["mime"])
        ):
            raise failure("结果文件校验失败。")
        if cancel_event and cancel_event.is_set():
            raise failure("已停止本地保存。")
        if destination is None:
            return Path(asset["path"])
        dest = Path(destination)
        dest.parent.mkdir(parents=True, exist_ok=True)
        temp = dest.with_name(uuid.uuid4().hex + dest.suffix)
        try:
            shutil.copyfile(asset["path"], temp)
            if digest(temp) != asset["sha256"]:
                raise failure("文件校验失败。")
            if validate_media:
                validate_media(temp)
            temp.replace(dest)
        finally:
            temp.unlink(missing_ok=True)
        return dest
