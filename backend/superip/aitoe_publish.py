"""Small, strict AiToEarn Open Platform adapter for desktop publishing.

The official Open Platform demo documents the signed upload method and the
immediate-release ``publishAt`` convention. This module has no workbench state
and never treats a created Flow as proof of publication.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
import re
import time
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from .http_retry import TRANSIENT_HTTP, read_retry_delay


BASE_URLS = frozenset({"https://aitoearn.cn/api", "https://aitoearn.ai/api"})
STORAGE_SUFFIXES = (".aliyuncs.com", ".amazonaws.com", ".cloudflarestorage.com")
PLUGIN_ONLY = frozenset({"xhs", "wxSph"})  # Official minimum publishing demo.
REQUIRED_DYNAMIC_OPTIONS = {"bilibili": {"tid"}, "youtube": {"categoryId"}, "pinterest": {"boardId"}}
RESERVED_OPTION_KEYS = frozenset({"workLink"})  # Not a publishing option: identifies an already-posted work.
SEGMENT = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")


class AiToEarnPublishError(Exception):
    def __init__(self, code: str, message: str, status: int = 502):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)


def _bad_response(message: str = "AiToEarn 返回的数据格式无效") -> AiToEarnPublishError:
    return AiToEarnPublishError("publisher_bad_response", message)


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _segment(value: str) -> str:
    if not isinstance(value, str) or not SEGMENT.fullmatch(value):
        raise AiToEarnPublishError("publisher_invalid_id", "发布账号或任务标识无效", 400)
    return quote(value, safe="")


def _safe_url(value: Any, *, hosts: set[str] | None = None, storage: bool = False) -> str:
    if not _nonempty(value) or value != value.strip():
        raise _bad_response("AiToEarn 返回了无效的资源地址")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise _bad_response("AiToEarn 返回了无效的资源地址") from None
    if parsed.scheme != "https" or not host or parsed.username or parsed.password or port or parsed.fragment:
        raise _bad_response("AiToEarn 返回了不安全的资源地址")
    allowed = host in (hosts or set())
    if storage:
        allowed = allowed or any(host.endswith(suffix) for suffix in STORAGE_SUFFIXES)
    if not allowed:
        raise _bad_response("AiToEarn 返回了不支持的资源域名")
    return value


def _clean_error(value: Any, api_key: str) -> str | None:
    if not _nonempty(value):
        return None
    clean = value.replace(api_key, "[已隐藏]")
    clean = re.sub(r"https?://\S+", "[链接已隐藏]", clean)
    clean = re.sub(r"(?:[A-Za-z]:\\|/)[^\s]+", "[路径已隐藏]", clean)
    return clean[:240]


def _public_link(value: Any) -> str | None:
    if not _nonempty(value):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
            return value
    except ValueError:
        pass
    return None


def _positive_number(value: Any) -> int | float | None:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        return None
    return value


def _tasks(value: Any, api_key: str) -> list[dict]:
    if not isinstance(value, list):
        raise _bad_response()
    tasks = []
    seen = set()
    for source in value:
        if not isinstance(source, dict) or not all(_nonempty(source.get(key)) for key in ("id", "accountId", "platform")):
            raise _bad_response()
        if source["id"] in seen:
            raise _bad_response()
        seen.add(source["id"])
        task = {key: source[key] for key in ("id", "accountId", "platform")}
        if type(source.get("status")) is not int:
            raise _bad_response()
        task["status"] = source["status"]
        for key in ("publishTime", "platformWorkId"):
            if _nonempty(source.get(key)):
                task[key] = source[key]
        if _public_link(source.get("workLink")):
            task["workLink"] = source["workLink"]
        message = _clean_error(source.get("errorMsg"), api_key)
        if message:
            task["errorMsg"] = message
        tasks.append(task)
    return tasks


class AiToEarnPublishClient:
    def __init__(self, base_url: str, api_key: str, transport=None, timeout: float = 30):
        normalized = base_url.rstrip("/") if isinstance(base_url, str) else ""
        if normalized not in BASE_URLS:
            raise AiToEarnPublishError("publisher_invalid_region", "请选择受支持的 AiToEarn 服务区域", 400)
        if not _nonempty(api_key) or len(api_key) > 2048 or any(c in api_key for c in "\r\n\0"):
            raise AiToEarnPublishError("publisher_key_required", "请配置有效的 AiToEarn API Key", 409)
        self.base_url = normalized
        self.api_key = api_key
        self.asset_host = "assets.aitoearn.cn" if normalized == "https://aitoearn.cn/api" else "assets.aitoearn.ai"
        self.client = httpx.Client(timeout=timeout, transport=transport, follow_redirects=False, trust_env=False)
        self._platform_cache: list[dict] | None = None

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> "AiToEarnPublishClient":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _request(self, method: str, path: str, *, json: dict | None = None, params: dict | None = None) -> Any:
        read_options = ({"timeout": httpx.Timeout(min(10, self.client.timeout.read or 10),
                                                   connect=min(5, self.client.timeout.connect or 5))}
                        if method == "GET" else {})
        for attempt in range(3 if method == "GET" else 1):
            try:
                response = self.client.request(
                    method, f"{self.base_url}{path}", json=json, params=params,
                    headers={"Accept": "application/json", "X-Api-Key": self.api_key},
                    **read_options,
                )
            except httpx.HTTPError as exc:
                if method == "GET" and attempt < 2:
                    time.sleep(read_retry_delay(attempt))
                    continue
                if isinstance(exc, httpx.TimeoutException):
                    raise AiToEarnPublishError("publisher_timeout", "AiToEarn 请求超时，请查询发布记录后再操作") from None
                raise AiToEarnPublishError("publisher_unavailable", "AiToEarn 暂时无法连接") from None
            delay = read_retry_delay(attempt, response.headers.get("Retry-After"))
            if method == "GET" and response.status_code in TRANSIENT_HTTP and attempt < 2 and delay is not None:
                response.close()
                time.sleep(delay)
                continue
            break
        if response.status_code in (401, 403):
            raise AiToEarnPublishError("publisher_auth_failed", "AiToEarn 授权失败，请检查 API Key 和服务区域")
        if response.status_code == 404:
            raise AiToEarnPublishError("publisher_not_found", "AiToEarn 尚未找到对应的发布记录", 404)
        if response.status_code == 429:
            raise AiToEarnPublishError("publisher_rate_limited", "AiToEarn 请求过于频繁，请稍后重试")
        if not response.is_success:
            raise AiToEarnPublishError("publisher_http_error", f"AiToEarn 请求失败（HTTP {response.status_code}）")
        try:
            payload = response.json()
        except ValueError:
            raise _bad_response() from None
        if not isinstance(payload, dict) or type(payload.get("code")) is not int:
            raise _bad_response()
        if payload["code"] != 0:
            raise AiToEarnPublishError("publisher_rejected", "AiToEarn 拒绝请求，请检查账号授权或发布参数")
        if "data" not in payload:
            raise _bad_response()
        return payload["data"]

    def platforms(self) -> list[dict]:
        """Return only provider-advertised capabilities, never a fallback platform list."""
        if self._platform_cache is not None:
            return deepcopy(self._platform_cache)
        data = self._request("GET", "/v2/channels/platforms")
        if not isinstance(data, list):
            raise _bad_response()
        output = []
        seen = set()
        for source in data:
            if not isinstance(source, dict) or not _nonempty(source.get("platform")):
                raise _bad_response()
            platform = source["platform"]
            if platform in seen:
                raise _bad_response()
            seen.add(platform)
            title = source.get("displayName")
            name = (title.get("zh-CN") or title.get("en-US")) if isinstance(title, dict) else None
            limits = source.get("contentLimits") or {}
            rules = source.get("mediaRules") or {}
            capabilities = source.get("capabilities") or {}
            publish = capabilities.get("publish") or {} if isinstance(capabilities, dict) else {}
            if not all(isinstance(value, dict) for value in (limits, rules, capabilities, publish)):
                raise _bad_response()
            modes = limits.get("modes") or []
            formats = rules.get("videoFormats") or []
            if not isinstance(modes, list) or not isinstance(formats, list):
                raise _bad_response()
            status = source.get("status")
            auth_type = source.get("authType")
            video_advertised = (
                any(isinstance(mode, str) and mode.lower().startswith("video") for mode in modes)
                or _positive_number(limits.get("maxVideos")) is not None
                or bool(formats)
            )
            video_supported = (
                status == "available" and publish.get("supported") is True
                and auth_type != "plugin" and platform not in PLUGIN_ONLY and video_advertised
            )
            content_limits: dict[str, Any] = {}
            for original, key in (("maxTitleLength", "title_max"), ("maxBodyLength", "body_max"),
                                  ("maxTotalTextLength", "total_text_max"), ("maxVideos", "max_videos")):
                number = _positive_number(limits.get(original))
                if number is not None:
                    content_limits[key] = number
            # A zero title limit is an explicit no-title declaration in the
            # official demo; other zero limits may mean unspecified.
            if limits.get("maxTitleLength") == 0 and type(limits.get("maxTitleLength")) is int:
                content_limits["title_max"] = 0
            media_rules: dict[str, Any] = {}
            if formats and all(isinstance(item, str) for item in formats):
                media_rules["video_formats"] = formats
            image_formats = rules.get("imageFormats") or []
            if image_formats and isinstance(image_formats, list) and all(isinstance(item, str) for item in image_formats):
                media_rules["image_formats"] = image_formats
            for original, key in (("maxVideoSize", "max_bytes"), ("minVideoDuration", "min_duration"),
                                  ("maxVideoDuration", "max_duration"), ("maxImageSize", "max_image_bytes"),
                                  ("minImageWidth", "min_image_width"), ("minImageHeight", "min_image_height"),
                                  ("maxImageWidth", "max_image_width"), ("maxImageHeight", "max_image_height")):
                number = _positive_number(rules.get(original))
                if number is not None:
                    media_rules[key] = number
            if isinstance(rules.get("aspectRatio"), dict):
                media_rules["aspect_ratio"] = rules["aspectRatio"]
            item = {
                "id": platform, "name": name if _nonempty(name) else platform,
                "video_supported": video_supported,
                "content_limits": content_limits, "media_rules": media_rules,
                "status": status if isinstance(status, str) else "unknown",
                "auth_type": auth_type if isinstance(auth_type, str) else "unknown",
            }
            if not video_supported:
                if status != "available":
                    item["reason"] = "该平台在当前服务区域暂不可用"
                elif auth_type == "plugin" or platform in PLUGIN_ONLY:
                    item["reason"] = "该平台当前需插件发布"
                elif publish.get("supported") is not True:
                    item["reason"] = "AiToEarn 开放接口尚未开放该平台发布"
                else:
                    item["reason"] = "AiToEarn 未声明可发布视频"
            if isinstance(source.get("optionSchema"), dict):
                item["option_schema"] = source["optionSchema"]
            output.append(item)
        self._platform_cache = output
        return deepcopy(output)

    def accounts(self) -> list[dict]:
        data = self._request("GET", "/v2/channels/accounts")
        if not isinstance(data, dict) or type(data.get("total")) is not int or not isinstance(data.get("list"), list):
            raise _bad_response("AiToEarn 账号列表格式无效")
        rows = data["list"]
        if data["total"] < 0 or data["total"] != len(rows):
            raise AiToEarnPublishError("publisher_accounts_incomplete", "AiToEarn 未返回全部已授权账号，请在服务端确认账号分页后重试")
        output = []
        seen = set()
        for source in rows:
            if not isinstance(source, dict) or not all(_nonempty(source.get(key)) for key in ("id", "type")):
                raise _bad_response("AiToEarn 账号数据格式无效")
            if type(source.get("status")) is not int or source["id"] in seen:
                raise _bad_response("AiToEarn 账号数据格式无效")
            seen.add(source["id"])
            platform = source["type"]
            selectable = source["status"] == 1 and platform not in PLUGIN_ONLY
            nickname = source.get("nickname") or source.get("account") or source["id"]
            item = {
                "id": source["id"], "platform": platform, "nickname": nickname,
                "status": source["status"], "selectable": selectable,
            }
            if _nonempty(source.get("avatar")) and source["avatar"].startswith("https://"):
                item["avatar"] = source["avatar"]
            if not selectable:
                item["reason"] = "该平台当前需插件发布" if platform in PLUGIN_ONLY else "账号当前不可发布，请检查授权状态"
            output.append(item)
        return output

    def options(self, platform: str, account_id: str) -> dict:
        _segment(platform)
        _segment(account_id)
        metadata = next((item for item in self.platforms() if item["id"] == platform), None)
        if metadata is None:
            raise AiToEarnPublishError("publisher_platform_unknown", "AiToEarn 未提供该平台的发布能力", 400)
        if not metadata["video_supported"]:
            raise AiToEarnPublishError("publisher_platform_unavailable", "该平台暂不支持通过开放接口发布视频", 409)
        sources = self._request("GET", f"/v2/channels/platforms/{_segment(platform)}/publish-options")
        if not isinstance(sources, list):
            raise _bad_response("AiToEarn 发布选项格式无效")
        schema = metadata.get("option_schema") or {}
        properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
        required_list = schema.get("required", []) if isinstance(schema, dict) else []
        if not isinstance(properties, dict) or not isinstance(required_list, list):
            raise _bad_response("AiToEarn 发布选项规则无效")
        required = {item for item in required_list if isinstance(item, str)} | REQUIRED_DYNAMIC_OPTIONS.get(platform, set())
        fields: dict[str, dict] = {}
        for name, definition in properties.items():
            if not isinstance(name, str) or not isinstance(definition, dict):
                raise _bad_response("AiToEarn 发布选项规则无效")
            if name in RESERVED_OPTION_KEYS:
                continue
            if not SEGMENT.fullmatch(name):
                if name in required:
                    raise AiToEarnPublishError("publisher_option_unsupported", "平台有暂无法填写的必填发布选项", 409)
                continue
            value_type = {"string": "text", "integer": "number", "number": "number", "boolean": "boolean"}.get(definition.get("type"))
            values = definition.get("enum")
            if isinstance(values, list):
                value_type = "list"
            if value_type is None:
                if name in required:
                    raise AiToEarnPublishError("publisher_option_unsupported", "平台有暂无法填写的必填发布选项", 409)
                continue
            field = {"name": name, "label": definition.get("title") or definition.get("description") or name,
                     "required": name in required, "value_type": value_type}
            if isinstance(values, list):
                field["choices"] = [{"value": item, "label": str(item)} for item in values if type(item) in (str, int, float)]
            fields[name] = field
        if platform == "bilibili":
            # Its live JSON schema is anyOf(original, reprint); the static
            # fields below are shared in the official minimum publishing demo.
            fields["copyright"] = {"name": "copyright", "label": "版权类型", "required": False,
                                   "value_type": "list", "choices": [
                                       {"value": 1, "label": "原创"}, {"value": 2, "label": "转载"}]}
            fields.setdefault("source", {"name": "source", "label": "转载来源", "required": False,
                                        "value_type": "text"})
        for source in sources:
            if not isinstance(source, dict) or not _nonempty(source.get("field")) or source.get("valueType") not in ("list", "tree"):
                raise _bad_response("AiToEarn 发布选项格式无效")
            name = source["field"]
            if not SEGMENT.fullmatch(name):
                raise _bad_response("AiToEarn 发布选项字段无效")
            field = fields.get(name, {"name": name, "label": source.get("label") or name, "required": name in required})
            field["value_type"] = source["valueType"]
            if source.get("requiresAccount") is True:
                data = self._request("GET", f"/v2/channels/accounts/{_segment(account_id)}/publish-options/{_segment(name)}/values")
                if not isinstance(data, dict) or data.get("field") != name or data.get("valueType") != source["valueType"] or not isinstance(data.get("items"), list):
                    raise _bad_response("AiToEarn 账号发布选项取值无效")
                field["choices"] = self._choices(data["items"])
            if field.get("required") and not field.get("choices"):
                raise AiToEarnPublishError("publisher_option_unsupported", "平台必填选项未返回可选值，暂不能提交", 409)
            fields[name] = field
        if required - fields.keys():
            raise AiToEarnPublishError("publisher_option_unsupported", "平台有暂无法填写的必填发布选项", 409)
        return {"fields": list(fields.values())}

    @staticmethod
    def _choices(rows: list) -> list[dict]:
        output = []
        for row in rows:
            if not isinstance(row, dict) or type(row.get("value")) not in (str, int, float) or not _nonempty(row.get("label")):
                raise _bad_response("AiToEarn 发布选项取值无效")
            item = {"value": row["value"], "label": row["label"]}
            if row.get("disabled") is True:
                item["disabled"] = True
            if isinstance(row.get("children"), list):
                item["children"] = AiToEarnPublishClient._choices(row["children"])
            output.append(item)
        return output

    def upload(self, path: str | Path, mime: str) -> str:
        file_path = Path(path)
        if not file_path.is_file() or file_path.stat().st_size <= 0 or mime not in ("video/mp4", "image/jpeg", "image/png"):
            raise AiToEarnPublishError("publisher_invalid_media", "发布素材不存在或格式不受支持", 400)
        sign = self._request("POST", "/assets/uploadSign", json={
            "filename": file_path.name, "size": file_path.stat().st_size, "type": "publishMedia",
        })
        if not isinstance(sign, dict) or not _nonempty(sign.get("id")):
            raise _bad_response("AiToEarn 上传签名无效")
        sign_url = _safe_url(sign.get("url"), hosts={self.asset_host})
        upload_url = _safe_url(sign.get("uploadUrl") or sign.get("url"), hosts={self.asset_host}, storage=True)
        fields = sign.get("uploadFields") or {}
        if not isinstance(fields, dict) or any(not isinstance(key, str) or not isinstance(value, str) or key == "file" for key, value in fields.items()):
            raise _bad_response("AiToEarn 上传签名字段无效")
        try:
            with file_path.open("rb") as stream:
                if fields:
                    response = self.client.post(upload_url, data=fields, files={"file": (file_path.name, stream, mime)})
                else:
                    response = self.client.put(upload_url, content=stream, headers={"Content-Type": mime})
        except httpx.TimeoutException:
            raise AiToEarnPublishError("publisher_upload_timeout", "素材上传超时，请检查发布任务状态") from None
        except (httpx.HTTPError, OSError):
            raise AiToEarnPublishError("publisher_upload_failed", "素材上传失败，请稍后重试") from None
        if not response.is_success:
            raise AiToEarnPublishError("publisher_upload_failed", "素材上传失败，请检查网络和文件格式")
        asset_id = _segment(sign["id"])
        confirmed = self._request("POST", f"/assets/{asset_id}/confirm", json={"id": sign["id"]})
        if not isinstance(confirmed, dict) or confirmed.get("id") != sign["id"]:
            raise _bad_response("AiToEarn 未确认素材上传")
        return _safe_url(confirmed.get("url") or sign_url, hosts={self.asset_host})

    def prepare_flow(self, content: dict, items: list[dict]) -> dict:
        """Validate and freeze the complete request before any external Flow attempt."""
        if not isinstance(content, dict) or not isinstance(items, list) or not items:
            raise AiToEarnPublishError("publisher_invalid_flow", "发布内容或目标账号无效", 400)
        video_url = _safe_url(content.get("video_url"), hosts={self.asset_host})
        cover_url = _safe_url(content.get("cover_url"), hosts={self.asset_host}) if content.get("cover_url") else None
        if not _nonempty(content.get("body")):
            raise AiToEarnPublishError("publisher_invalid_flow", "发布正文不能为空", 400)
        include_base_title = all(_nonempty(item.get("title", content.get("title"))) for item in items if isinstance(item, dict))
        base = self._content(content.get("title") if include_base_title else None, content["body"], video_url, cover_url)
        targets = []
        seen = set()
        for item in items:
            if not isinstance(item, dict) or not all(_nonempty(item.get(key)) for key in ("platform", "account_id")):
                raise AiToEarnPublishError("publisher_invalid_flow", "发布账号无效", 400)
            if item["account_id"] in seen:
                raise AiToEarnPublishError("publisher_invalid_flow", "发布账号重复", 400)
            seen.add(item["account_id"])
            target = {"accountId": item["account_id"], "platform": item["platform"]}
            title = item.get("title", content.get("title"))
            body = item.get("body", content["body"])
            target_cover = item.get("cover_url", cover_url)
            if target_cover:
                target_cover = _safe_url(target_cover, hosts={self.asset_host})
            target["overrides"] = self._content(title, body, video_url, target_cover)
            option = item.get("option") or {}
            if not isinstance(option, dict):
                raise AiToEarnPublishError("publisher_invalid_flow", "平台发布选项无效", 400)
            if any(key in RESERVED_OPTION_KEYS for key in option):
                raise AiToEarnPublishError("publisher_invalid_flow", "发布选项包含已发布作品字段", 400)
            if item["platform"] == "bilibili":
                option = {"copyright": 1, **option}
                if option["copyright"] == 2 and not _nonempty(option.get("source")):
                    raise AiToEarnPublishError("publisher_invalid_flow", "B 站转载视频需要填写来源", 400)
            if option:
                target["option"] = option
            targets.append(target)
        # Official minimum demo includes publishAt, defaulting to now + 5 seconds.
        publish_at = (datetime.now(timezone.utc) + timedelta(seconds=5)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        payload = {
            "content": base, "publishAt": publish_at,
            "context": {"type": "video", "videoUrl": video_url, "source": "web"},
            "items": targets,
        }
        return payload

    def submit_flow(self, payload: dict) -> dict:
        """Send a previously validated request. A failure here may be ambiguous."""
        data = self._request("POST", "/v2/channels/publish/flows", json=payload)
        return self._flow_data(data, expected=payload["items"])

    def create_flow(self, content: dict, items: list[dict]) -> dict:
        return self.submit_flow(self.prepare_flow(content, items))

    @staticmethod
    def _content(title: Any, body: Any, video_url: str, cover_url: str | None) -> dict:
        if not _nonempty(body):
            raise AiToEarnPublishError("publisher_invalid_flow", "发布正文不能为空", 400)
        value = {"body": body, "media": [{"url": video_url, "metadata": {"type": "video"}}]}
        if _nonempty(title):
            value["title"] = title
        if cover_url:
            value["cover"] = {"url": cover_url, "metadata": {"type": "image"}}
        return value

    def _flow_data(self, data: Any, expected: list[dict] | None = None) -> dict:
        if not isinstance(data, dict) or not _nonempty(data.get("flowId")):
            raise _bad_response("AiToEarn Flow 响应无效，请查询发布历史确认")
        tasks = _tasks(data.get("tasks"), self.api_key)
        if expected is not None:
            requested = {(item["accountId"], item["platform"]) for item in expected}
            returned = {(item["accountId"], item["platform"]) for item in tasks}
            if requested != returned or len(tasks) != len(expected):
                raise _bad_response("AiToEarn Flow 任务不完整，请查询发布历史确认")
        return {"flowId": data["flowId"], "tasks": tasks}

    def flow(self, flow_id: str) -> dict:
        data = self._request("GET", f"/v2/channels/publish/flows/{_segment(flow_id)}")
        result = self._flow_data(data)
        if result["flowId"] != flow_id:
            raise _bad_response("AiToEarn Flow 标识不匹配")
        return result

    def records(self, flow_id: str, tasks: list[dict] | None = None) -> list[dict]:
        """Read records with bounded concurrency; reuse a verified Flow snapshot."""
        current = self.flow(flow_id) if tasks is None else {"tasks": _tasks(tasks, self.api_key)}

        def read_one(task: dict) -> dict | None:
            try:
                data = self._request("GET", f"/v2/channels/publish/records/{_segment(task['id'])}")
            except AiToEarnPublishError as error:
                if error.code == "publisher_not_found":
                    return None  # The record may appear shortly after Flow creation.
                raise
            if not isinstance(data, dict):
                raise _bad_response("AiToEarn 发布记录格式无效")
            if data.get("flowId") not in (None, flow_id) or data.get("taskId") not in (None, task["id"]):
                raise _bad_response("AiToEarn 发布记录与 Flow 不匹配")
            if data.get("accountId") not in (None, task["accountId"]):
                raise _bad_response("AiToEarn 发布记录账号不匹配")
            if type(data.get("status")) is not int:
                raise _bad_response("AiToEarn 发布记录状态无效")
            record = {
                "id": data.get("id") or task["id"], "recordId": data.get("id") or task["id"],
                "taskId": task["id"], "flowId": flow_id,
                "accountId": task["accountId"], "platform": task["platform"],
                "status": data["status"],
            }
            for key in ("platformWorkId", "publishTime"):
                if _nonempty(data.get(key)):
                    record[key] = data[key]
            if _public_link(data.get("workLink")):
                record["workLink"] = data["workLink"]
            message = _clean_error(data.get("errorMsg"), self.api_key)
            if message:
                record["errorMsg"] = message
            return record

        tasks_to_read = current["tasks"]
        if len(tasks_to_read) < 2:
            return [record for task in tasks_to_read if (record := read_one(task)) is not None]
        with ThreadPoolExecutor(max_workers=min(4, len(tasks_to_read)), thread_name_prefix="aitoearn-record") as pool:
            return [record for record in pool.map(read_one, tasks_to_read) if record is not None]

    def user_action(self, record_id: str) -> dict:
        data = self._request("GET", f"/v2/channels/publish/records/{_segment(record_id)}/user-action")
        if not isinstance(data, dict) or data.get("recordId") != record_id:
            raise _bad_response("AiToEarn 用户操作信息无效")
        result = {"recordId": record_id}
        if _nonempty(data.get("platform")):
            result["platform"] = data["platform"]
        if _nonempty(data.get("shortLink")):
            link = data["shortLink"]
            parsed = urlsplit(link)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                raise _bad_response("AiToEarn 返回了无效的手机操作链接")
            result["shortLink"] = link
        if _nonempty(data.get("expiresAt")):
            result["expiresAt"] = data["expiresAt"]
        return result
