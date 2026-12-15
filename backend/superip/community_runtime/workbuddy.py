"""Only the optional WorkBuddy media API, never a browser/account login."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from pathlib import Path


from .storage import Notice
from ..cloud_media import _points

BASE = "https://workbuddy.taoofagi.com/api/superip/v1/"
SERVICE = "workbuddy"
ASSETS = {
    "voice_clone": {"sampleAssetId": "voice_sample"},
    "tts": {},
    "lip_sync": {"videoAssetId": "avatar_video", "audioAssetId": "audio"},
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
                if len(buf) > 2 * 1024 * 1024:
                    raise Notice("服务响应异常。")
        obj = json.loads(buf)
        if not isinstance(obj, dict):
            raise Notice("服务响应无效。")
        return obj

    def verify(self):
        result = self.call("verify")
        if not re.fullmatch("[0-9a-f]{64}", result.get("subject", "")) or not isinstance(
            result.get("operations"), list
        ):
            raise Notice("服务验证信息不完整。")
        return result["subject"], [k for k in ASSETS if k in result["operations"]]

    def quote(self, operation, inputs, assets, request):
        subject, enabled = self.verify()
        if operation not in enabled:
            raise Notice("当前密钥未开通所选能力。请在资源站核对。")
        payload = dict(operation=operation, requestId=code("quote." + request))
        for field, kind in ASSETS[operation].items():
            item = assets[field]
            if kind == "voice_sample" and item["size"] >= 10 * 1024 * 1024:
                raise Notice("克隆声音的样本必须小于 10 MB。")
            with Path(item["path"]).open("rb") as stream:
                uploaded = self.call(
                    "assets",
                    "POST",
                    headers={
                        "Content-Type": "application/octet-stream",
                        "Content-Length": str(item["size"]),
                        "X-Asset-Kind": kind,
                        "X-Request-Id": code(kind + "." + item["sha256"]),
                    },
                    content=stream,
                )
            if (
                uploaded.get("kind") != kind
                or uploaded.get("size") != item["size"]
                or uploaded.get("sha256") != item["sha256"]
            ):
                raise Notice("资源站素材校验失败，未请求生成。")
            payload[field] = identifier(uploaded["id"])
        if operation == "tts":
            payload.update(voiceId=identifier(inputs["voiceId"]), text=inputs["text"])
        if operation == "voice_clone":
            payload.update(name=inputs["name"])
        remote = self.call("quotes", "POST", json=payload)
        if remote.get("operation") != operation or datetime.fromisoformat(
            remote["expiresAt"].replace("Z", "+00:00")
        ) <= datetime.now(timezone.utc):
            raise Notice("当前报价无效，请刷新后重新确认。")
        return dict(
            id=identifier(remote["id"]),
            points=_points(remote["points"]),
            expiresAt=remote["expiresAt"],
            subject=subject,
        )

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
        if status in ("accepted", "submitting", "queued", "running", "processing"):
            return {"handle": job}
        if status in ("failed", "cancelled"):
            return {"failed": True}
        if status != "succeeded":
            raise Notice("结果待核对，请先在资源站核对原任务。")
        result = obj["result"]
        if spec["operation"] == "voice_clone":
            return dict(voiceId=identifier(result["voiceId"]))
        return dict(siteAsset=identifier(result["assetId"]), sha256=result.get("sha256"))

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
            if not 0 < length <= limit:
                raise Notice("结果大小无法核对。")
            for block in res.iter_bytes(65536):
                if f.tell() + len(block) > length:
                    raise Notice("结果超过预期大小。")
                sha.update(block)
                f.write(block)
            if length != f.tell() or (receipt.get("sha256") and receipt["sha256"] != sha.hexdigest()):
                raise Notice("结果不完整，请从原任务重试。")
