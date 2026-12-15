"""Only the optional WorkBuddy media API, never a browser/account login."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from pathlib import Path


from .storage import Notice
from ..cloud_media import _points, _billing
from ..cloud_speech_result import public_result as speech_result
from ..cloud_generation import public_billing
from .generation_catalog import MODELS

BASE = "https://workbuddy.taoofagi.com/api/superip/v1/"
SERVICE = "workbuddy"
ASSETS = {
    "voice_clone": {"sampleAssetId": "voice_sample"},
    "tts": {},
    "lip_sync": {"videoAssetId": "avatar_video", "audioAssetId": "audio"},
    "photo_avatar": {"imageAssetId": "avatar_image", "audioAssetId": "audio"},
    "speech_transcribe": {"audioAssetId": "audio"},
    "speech_align": {"audioAssetId": "audio"},
}


class Rejected(Notice):
    """Request rejected before acceptance."""


def validate_key(key):
    if not re.fullmatch(r"wb_[a-zA-Z0-9_-]{43}", key):
        raise Notice("请粘贴在 WorkBuddy 资源站申请的完整 API Key。")


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_:-]{0,127}", value):
        raise Notice("资源站返回的记录编号无效。")
    return value


def code(value):
    return hashlib.sha256(value.encode()).hexdigest()


def check_status(r):
    if r.status_code == 200:
        return
    if r.status_code in (401, 403):
        raise Rejected("资源站密钥已失效或服务未授权，请到申请页核对。")
    if r.status_code == 402:
        raise Rejected("本次生成积分不足，请在 WorkBuddy 资源站核对。")
    if r.status_code in (400, 404, 413, 422):
        raise Rejected("资源站未接受该请求，请检查素材格式、大小与归属。")
    if r.status_code == 429:
        raise Notice("资源站繁忙，请稍后核对原任务。")
    if r.status_code == 409:
        raise Notice("报价已过期或原请求尚待核对，请查看原任务。")
    raise Notice("暂时无法连接资源站，请检查网络，勿重复提交。")


class WorkBuddy:
    def __init__(self, net, secret):
        self.net = net
        self.secret = secret

    def headers(self):
        key = self.secret()
        validate_key(key)
        return {"Authorization": "Bearer " + key}

    def call(self, path, method="GET", headers=None, **kw):
        with self.net.stream(
            method,
            BASE + path,
            headers={**self.headers(), **(headers or {})},
            follow_redirects=False,
            timeout=250 if path == "assets" else 35,
            **kw,
        ) as response:
            check_status(response)
            buf = bytearray()
            for chunk in response.iter_bytes():
                buf.extend(chunk)
                if len(buf) > (32 if path.startswith(("jobs", "requests/")) else 2) * 1024 * 1024:
                    raise Notice("服务响应异常。")
        obj = json.loads(buf)
        if not isinstance(obj, dict):
            raise Notice("服务响应无效。")
        return obj

    def verify(self):
        result = self.call("verify")
        names = result.get("operations")
        models = result.get("models", [])
        rates = result.get("rates", {})
        if (
            not re.fullmatch("[a-f0-9]{64}", result.get("subject", ""))
            or not isinstance(names, list)
            or not all(isinstance(k, str) for k in names)
            or not isinstance(models, list)
            or not all(isinstance(k, str) for k in models)
            or not isinstance(rates, dict)
        ):
            raise Notice("资源站返回的能力目录不完整。")
        supported = set(ASSETS) | {v["operation"] for v in MODELS.values()}
        ops = list(dict.fromkeys(k for k in names if k in supported))
        allowed = [k for k in MODELS if k in models and MODELS[k]["operation"] in ops]
        self.catalog = {
            "models": allowed,
            "operations": ops,
            "rates": {k: _points(rates[k]) for k in ASSETS if k in rates and k in ops},
        }
        # Seconds 1..100. A partial table must never fall back to a per-second rate.
        table = result.get("photoAvatarEstimates")
        if (
            "photo_avatar" in ops
            and isinstance(table, list)
            and len(table) == 100
            and all(isinstance(x, str) and re.fullmatch(r"\d{1,12}(?:\.\d{1,2})?", x) for x in table)
        ):
            self.catalog["photoAvatarEstimates"] = [_points(x) for x in table]
        return result["subject"], ops

    def upload(self, kind, item):
        size = item["size"]
        family = item["mime"].split("/")[0]
        expected = {"avatar_video": "video", "avatar_image": "image", "voice_sample": "audio"}.get(kind, kind)
        if family != expected or expected not in ("audio", "image", "video"):
            raise Notice("素材格式与所选用途不符。")
        if kind == "voice_sample" and size >= 10 * 1024 * 1024:
            raise Notice("克隆声音的样本必须小于 10 MB。")
        if family == "image" and size > 20 * 1024 * 1024:
            raise Notice("图片不能超过 20 MB。")
        with Path(item["path"]).open("rb") as stream:
            uploaded = self.call(
                "assets",
                "POST",
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(size),
                    "X-Asset-Kind": kind,
                    "X-Request-Id": code(kind + "." + item["sha256"]),
                },
                content=stream,
            )
        if (
            uploaded.get("kind") != kind
            or uploaded.get("size") != size
            or uploaded.get("sha256") != item["sha256"]
        ):
            raise Notice("资源站素材校验失败，未请求生成。")
        return identifier(uploaded["id"])

    def quote(self, operation, inputs, assets, request):
        subject, enabled = self.verify()
        if operation not in enabled:
            raise Notice("当前密钥未开通所选能力，请在资源站核对。")
        payload = dict(operation=operation, requestId=code("quote." + request))
        if operation in ASSETS:
            for field, kind in ASSETS[operation].items():
                payload[field] = self.upload(kind, assets[field])
            if operation == "tts":
                payload.update(voiceId=identifier(inputs["voiceId"]), text=inputs["text"])
            if operation == "voice_clone":
                payload.update(name=inputs["name"])
            if operation == "speech_align":
                payload.update(text=inputs["text"])
            if operation == "photo_avatar":
                payload.update(mode=inputs.get("mode") or "plus")
        else:
            model = inputs.get("modelCode")
            if model not in self.catalog["models"] or MODELS[model]["operation"] != operation:
                raise Notice("该模型暂未在资源站开通，请测试连接刷新模型列表，或在高级设置选择直连。")
            refs = []
            uploaded = {}
            for ref in inputs["assets"]:
                item = assets["by_id"][ref["assetId"]]
                kind = item["mime"].split("/")[0]
                key = (item["sha256"], kind)
                if key not in uploaded:
                    uploaded[key] = self.upload(kind, item)
                refs.append({"slot": ref["slot"], "assetId": uploaded[key]})
            payload.update(modelCode=model, parameters=inputs["parameters"], assets=refs)
        remote = self.call("quotes", "POST", json=payload)
        if remote.get("operation") != operation or datetime.fromisoformat(
            remote["expiresAt"].replace("Z", "+00:00")
        ) <= datetime.now(timezone.utc):
            raise Notice("当前报价无效，请刷新后重新确认。")
        result = dict(
            id=identifier(remote["id"]),
            points=_points(remote["points"]),
            expiresAt=remote["expiresAt"],
            subject=subject,
        )
        raw = remote.get("billing")
        if raw:
            bill = public_billing(raw) if operation not in ASSETS else _billing(raw)
            if bill:
                result["billing"] = bill
        if operation.startswith("speech_"):
            bill = result.get("billing", {})
            audio = assets["audioAssetId"]
            if (
                bill.get("mode") not in {"duration_v1", "speech_actual_v1"}
                or "pointsPerMinute" not in bill
                or abs(bill["durationSeconds"] - audio["durationSeconds"]) > 0.11
            ):
                raise Notice("语音报价中的素材时长或计费信息不符。")
            result["source_sha256"] = audio["sha256"]
        return result

    def submit(self, spec, uid, begin):
        quote = spec["site_quote"]
        if self.verify()[0] != quote["subject"]:
            raise Notice("服务账号已变化。请重新获取报价。")
        begin()
        obj = self.call(
            "jobs", "POST", json={"requestId": uid, "quoteId": quote["id"], "acceptedPoints": quote["points"]}
        )
        return self.receipt(spec, obj)

    def receipt(self, spec, obj, expected=None):
        job = identifier(obj["id"])
        if expected and expected != job or obj.get("operation") != spec["operation"]:
            raise Notice("任务或服务不一致。")
        status = obj["status"]
        raw = obj.get("result") or {}
        billing = raw.get("billing") or obj.get("billing")
        bill = _billing(billing) if billing else None
        extra = {"siteJob": job}
        if bill:
            extra["billing"] = bill
        if status in ("failed", "cancelled"):
            return {"failed": True}
        if bill and (
            bill.get("status") in ("awaiting_confirmation", "awaiting_funds", "awaiting_cost")
            or (bill.get("status") == "reserved" and status == "succeeded")
        ):
            return dict(extra, settling=True)
        if status in ("accepted", "submitting", "queued", "running", "processing"):
            return {"handle": job}
        if status != "succeeded":
            return dict(extra, unknown=True)
        op = spec["operation"]
        if op == "voice_clone":
            return dict(extra, voiceId=identifier(raw["voiceId"]))
        if op in ("speech_transcribe", "speech_align"):
            speech = speech_result(raw["speech"])
            if speech["source_sha256"] != spec["site_quote"]["source_sha256"] or not speech.get("segments"):
                raise Notice("返回的语音分析与本次原始音频不符。")
            return dict(extra, speech=speech)
        if op not in ASSETS:
            model = spec["inputs"]["modelCode"]
            if raw.get("modelCode", model) != model:
                raise Notice("模型与原任务不符。")
            items = raw.get("items")
            if not isinstance(items, list) or not 1 <= len(items) <= 64:
                raise Notice("结果文件列表无效。")
            results = []
            seen = set()
            for index, value in enumerate(items):
                i = value.get("index", index)
                if (
                    type(i) is not int
                    or not 0 <= i < 64
                    or i in seen
                    or value.get("kind") not in MODELS[model]["output_kinds"]
                ):
                    raise Notice("返回的结果类型或顺序不符。")
                seen.add(i)
                results.append(
                    dict(
                        siteAsset=identifier(value["assetId"]),
                        kind=value["kind"],
                        index=i,
                        sha256=value.get("sha256"),
                        size=value.get("size"),
                    )
                )
            return dict(extra, siteItems=sorted(results, key=lambda x: x["index"]))
        return dict(extra, siteAsset=identifier(raw["assetId"]), sha256=raw.get("sha256"))

    def confirm(self, spec, job, amount):
        result = self.call(
            "jobs/" + identifier(job) + "/confirm-billing", "POST", json={"acceptedPoints": _points(amount)}
        )
        return self.receipt(spec, result, job)

    def recover(self, spec, uid):
        return self.receipt(spec, self.call("requests/" + identifier(uid)))

    def poll(self, spec, handle):
        info = self.receipt(spec, self.call("jobs/" + identifier(handle)), handle)
        return None if "handle" in info else info

    def download(self, receipt, path, limit):
        sha = hashlib.sha256()
        with (
            self.net.stream(
                "GET",
                BASE + "assets/" + identifier(receipt["siteAsset"]) + "/content",
                headers=self.headers(),
                timeout=250,
                follow_redirects=False,
            ) as res,
            path.open("xb") as f,
        ):
            check_status(res)
            length = int(res.headers.get("content-length", "0"))
            if not 0 < length <= limit or (receipt.get("size") is not None and receipt["size"] != length):
                raise Notice("结果大小无法核对。")
            for block in res.iter_bytes(65536):
                if f.tell() + len(block) > length:
                    raise Notice("结果超过预期大小。")
                sha.update(block)
                f.write(block)
            if length != f.tell() or (receipt.get("sha256") and receipt["sha256"] != sha.hexdigest()):
                raise Notice("结果不完整，请从原任务重试。")
