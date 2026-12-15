"""Shared protocol preparation and the single durable submission boundary."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import time

from PIL import Image

from ..browser_publish_platforms import (BrowserPublishError, PLATFORMS, observe_identity,
                                        open_creator, wait_identity)
from ..media_runner import child_options
from .bridge import CreatorBridge
from .cos import CosUpload
from .douyin import DouyinUpload, DouyinImageUpload
from .wechat import WechatUpload
from .journal import UploadJournal
from .payloads import validate_text, xhs_payload, douyin_payload, wechat_payload
from .defaults import BUILTIN
from .response import receipt_from_response


def inspect_media(path, ffprobe="ffprobe"):
    try:
        result = subprocess.run([ffprobe or "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            capture_output=True, encoding="utf-8", timeout=30, check=True, **child_options())
        value = json.loads(result.stdout)
        video = next(s for s in value["streams"] if s["codec_type"] == "video")
        audio = next(s for s in value["streams"] if s["codec_type"] == "audio")
        def duration(stream):
            return round(float(stream.get("duration") or value["format"]["duration"]) * 1000)
        num, den = map(int, video["avg_frame_rate"].split("/"))
        return {"video": {"bitrate": int(video.get("bit_rate") or 0), "duration": duration(video),
                "format": {"h264": "AVC", "hevc": "HEVC"}.get(video["codec_name"], video["codec_name"]),
                "frame_rate": num / den, "width": int(video["width"]), "height": int(video["height"]),
                "rotation": int(next((s.get("rotation", 0) for s in video.get("side_data_list", []) if "rotation" in s), 0))},
            "audio": {"bitrate": int(audio.get("bit_rate") or 0), "duration": duration(audio), "format": audio["codec_name"].upper(),
                "channels": int(audio["channels"]), "sampling_rate": int(audio["sample_rate"])}}
    except (OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError, ZeroDivisionError):
        raise BrowserPublishError("invalid_media", "无法核对视频信息，请检查视频文件与媒体工具设置") from None


class NativePublisher:
    def __init__(self, page, platform, account, user_id, store, guard, *, rules=None, ffprobe="ffprobe"):
        self.page, self.platform, self.account, self.user_id, self.guard = page, platform, account, user_id, guard
        self.rules = rules or BUILTIN
        if platform not in {"douyin", "xhs", "wxSph", "bilibili", "kuaishou"}:
            raise BrowserPublishError("platform_unsupported", "此平台暂未开放自动视频发布")
        self.bridge = CreatorBridge(page, platform, guard, rules=self.rules) if platform in {"douyin", "xhs", "wxSph"} else None
        self.journal = UploadJournal(store)
        self.ffprobe = ffprobe
        self.connector_key = "builtin"

    def _upload(self, path, progress, *, image=False):
        with Path(path).open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        key = self.journal.key(self.user_id, self.platform, self.account["uid"], digest, "cover" if image else "video", [self.rules["revision"], self.connector_key])
        record = self.journal.load(self.user_id, key)
        # A bounded reuse window avoids treating old CDN uploads as permanent.
        if not record or time.time() - record.get("created_at", 0) > 1800:
            record = {"permit": self.bridge.upload_permit(image=image), "checkpoint": {}, "created_at": time.time()}
            self.journal.save(self.user_id, key, record)
        def save(value):
            record["checkpoint"] = value
            self.journal.save(self.user_id, key, record)
        for generation in range(2):
            checkpoint, upload = record["checkpoint"], None
            try:
                if self.platform == "xhs":
                    upload = CosUpload(record["permit"], guard=self.guard)
                elif self.platform == "wxSph":
                    upload = WechatUpload(record["permit"], guard=self.guard, path=path, checkpoint=checkpoint, image=image)
                else:
                    upload = (DouyinImageUpload if image else DouyinUpload)(record["permit"], guard=self.guard, path=path,
                                                                          checkpoint=checkpoint, uid=self.account["uid"])
                def update(done, total):
                    progress("uploading", f"正在上传{'封面' if image else '视频'}（{done * 100 / total:.1f}%）")
                return upload.upload(path, checkpoint, save, update, chunk_size=self.rules["platforms"][self.platform]["chunk_bytes"])
            except BrowserPublishError as exc:
                if exc.code != "upload_permit_expired" or generation or checkpoint.get("completing") or checkpoint.get("committing"):
                    raise
            finally:
                if upload is not None:
                    upload.close()
            # A new grant has its own object key; never mix old parts into it.
            # Refresh is bounded and occurs only before any public submission.
            record = {"permit": self.bridge.upload_permit(image=image), "checkpoint": {}, "created_at": time.time()}
            self.journal.save(self.user_id, key, record)

    def prepare(self, target, video_path, cover_path, progress):
        if self.platform in {"bilibili", "kuaishou"}:
            from .creator_api import CreatorPublisher
            self.creator = CreatorPublisher(self.page, self.platform, self.account, self.user_id,
                self.journal, self.guard, connector_key=self.connector_key)
            return self.creator.prepare(target, video_path, cover_path, progress)
        validate_text(self.platform, target)
        metadata = inspect_media(video_path, self.ffprobe)
        with Image.open(cover_path) as cover_image:
            cover_size = cover_image.size
        self.guard()
        observed = observe_identity(self.page, self.platform)
        open_creator(self.page, PLATFORMS[self.platform]["url"])
        actual = wait_identity(self.page, self.platform, observed, self.guard)
        if not actual or actual["uid"] != self.account["uid"]:
            raise BrowserPublishError("platform_login_required", "无法核验当前平台账号，请刷新或在工作台重新授权")
        if self.platform == "wxSph":
            _, check = self.bridge.request("identity_check", {})
            data = check.get("data") or {}
            base = data.get("baseResp") or {}
            codes = [check.get("errCode"), base.get("errcode"), data.get("blockLevel"), data.get("status")]
            if any(type(code) is not int or code != 0 for code in codes):
                raise BrowserPublishError("platform_verification_required", "请在视频号官方后台完成身份验证后重试，作品尚未提交")
        video = self._upload(video_path, progress)
        cover = self._upload(cover_path, progress, image=True)
        self.guard()
        if self.platform in {"douyin", "xhs"}:
            self._check_video(video, metadata, progress)
        if self.platform == "xhs":
            payload = xhs_payload(target, video, cover, metadata, cover_size)
        elif self.platform == "douyin":
            payload = douyin_payload(target, video, cover, cover_size)
        else:
            meta = metadata["video"]
            _, response = self.bridge.request("clip", {"url": video["download_url"], "timeStart": 0, "cropDuration": 0,
                "height": meta["height"], "width": meta["width"], "x": 0, "y": 0,
                "clipOriginVideoInfo": {"height": meta["height"], "width": meta["width"], "duration": meta["duration"] / 1000,
                                        "fileSize": Path(video_path).stat().st_size},
                "traceInfo": {}, "targetWidth": meta["width"], "targetHeight": meta["height"], "type": 0, "useAstraThumbCover": 0})
            clip = response.get("data")
            if type(response.get("errCode")) is not int or response["errCode"] != 0 or not isinstance(clip, dict) or not all(clip.get(k) for k in ("clipKey", "draftId")):
                raise BrowserPublishError("video_processing_failed", "平台未完成视频准备，作品尚未提交，请稍后重试")
            with Path(video_path).open("rb") as stream:
                md5 = hashlib.file_digest(stream, "md5").hexdigest()
            payload = wechat_payload(target, video, cover, metadata, size=Path(video_path).stat().st_size, md5=md5, clip=clip)
        return {"platform": self.platform, "payload": payload, "rules_revision": self.rules["revision"],
                "video": video, "cover": cover, "metadata": metadata}

    def _check_video(self, video, metadata, progress):
        progress("uploading", "正在核对平台视频处理状态")
        if self.platform == "xhs" and not video.get("video_id"):
            _, value = self.bridge.request("video_id", {"file_key": video["file_id"], "biz_name": "217"})
            video_id = (value.get("data") or {}).get("video_id")
            if value.get("success") is not True or not isinstance(video_id, str) or not video_id:
                raise BrowserPublishError("video_processing_failed", "平台未返回有效的视频信息，作品尚未提交")
            video["video_id"] = video_id
        needs_transcode = self.platform == "xhs" and metadata["video"]["format"] != "AVC"
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            self.guard()
            query = {"video_id": video.get("video_id") if self.platform == "xhs" else video["file_id"]}
            if self.platform == "xhs":
                query.update(need_transcode=needs_transcode, resource_type=0)
                if needs_transcode:
                    query["level"] = "14"
            _, value = self.bridge.request("transcode", query)
            if self.platform == "douyin":
                if type(value.get("status_code")) is not int or value["status_code"] != 0 or type(value.get("encode")) is not int:
                    raise BrowserPublishError("video_processing_failed", "暂时无法核对平台视频状态，作品尚未提交")
                if value["encode"] == 0:
                    return
            else:
                if value.get("success") is not True or not isinstance(value.get("data"), dict):
                    raise BrowserPublishError("video_processing_failed", "暂时无法核对平台视频状态，作品尚未提交")
                # AVC + a separately uploaded cover needs no preview transcode.
                # Other codecs wait for the platform's actual transcode signal.
                if not needs_transcode or (value["data"].get("trans_progress_info") or {}).get("progress") == "100%":
                    return
            self.page.wait_for_timeout(3000)
        raise BrowserPublishError("video_processing_pending", "平台仍在处理视频，作品尚未提交，请稍后重试")

    def submit(self, prepared, before_submit):
        if self.platform in {"bilibili", "kuaishou"}:
            return self.creator.submit(prepared, before_submit)
        if prepared["platform"] != self.platform or prepared["rules_revision"] != self.rules["revision"]:
            raise BrowserPublishError("publish_preparation_changed", "发布内容已变化，请重新准备")
        result = None
        def once():
            nonlocal result
            url, response = self.bridge.request("submit", prepared["payload"])
            result = receipt_from_response(self.platform, url, "POST", response)
        self.guard()
        before_submit(once)
        if result is None:
            raise BrowserPublishError("result_unknown", "暂时无法确认是否发布成功，请先在平台检查作品状态，避免重复发布", uncertain=True)
        return result
