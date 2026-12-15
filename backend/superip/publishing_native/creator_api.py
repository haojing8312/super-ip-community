"""Explicit Bilibili/Kuaishou clients sharing the host's durable submit boundary."""
from pathlib import Path
from urllib.parse import urlsplit
import base64
import hashlib
import json
import time

from ..browser_publish_platforms import (BrowserPublishError, PLATFORMS, BILIBILI_STATEMENTS,
    observe_identity, open_creator, wait_identity)
from .bridge import CreatorBridge
from .response import receipt_from_response


REVISION = "creator-five-v1"
ROUTES = {
    "bilibili": {"types": ("GET", "/x/vupre/web/archive/pre"),
        "human_types": ("GET", "/x/vupre/web/archive/human/type2/list"),
        "permit": ("GET", "/preupload"), "cover": ("POST", "/x/vu/web/cover/up"),
        "submit": ("POST", "/x/vu/web/add/v3"), "list": ("GET", "/x/web/archives")},
    "kuaishou": {"permit": ("POST", "/rest/cp/works/v2/video/pc/upload/pre"),
        "config": ("POST", "/rest/cp/works/v2/video/pc/upload/config"),
        "finish": ("POST", "/rest/cp/works/v2/video/pc/upload/finish"),
        "cover": ("POST", "/rest/cp/works/v2/video/pc/upload/cover/upload"),
        "submit": ("POST", "/rest/cp/works/v2/video/pc/submit"),
        "list": ("POST", "/rest/cp/works/v2/video/pc/photo/list")}}


SIGNED_REQUEST = """async ({url,method,body,file}) => {
 let client=window.$http;
 if(!client?.post){const chunks=window.webpackChunkks_fe_creator_platform;let req;
  if(Array.isArray(chunks))chunks.push([['superip-'+crypto.randomUUID()],{},r=>req=r]);
  client=req?.(37282)?.K;}
 if(!client?.post)throw Error('creator runtime unavailable');
 let data=body;
 if(file){data=new FormData();for(const [k,v]of Object.entries(body))data.append(k,String(v));
  const raw=Uint8Array.from(atob(file.data),c=>c.charCodeAt(0));
  data.append(file.field,new Blob([raw],{type:file.mime}),file.name);}
 const opts={timeout:25000,universalLoading:false,universalErrorHandler:false};
 const result=method==='GET'?await client.get(url,{params:body,...opts}):await client.post(url,data,opts);
 return typeof result?.status==='number'&&result.config?{status:result.status,data:result.data}:{status:200,data:result};
}"""


class CreatorHTTP:
    def __init__(self, page, platform, guard):
        self.page, self.platform, self.guard = page, platform, guard
        self.origin = "https://member.bilibili.com" if platform == "bilibili" else "https://cp.kuaishou.com"

    def request(self, operation, body=None, *, file=None):
        method, path = ROUTES[self.platform][operation]
        self.guard()
        if urlsplit(self.page.url).hostname != urlsplit(self.origin).hostname:
            raise BrowserPublishError("platform_login_required", "请在官方窗口重新登录此平台账号")
        body = dict(body or {})
        url = self.origin + path
        try:
            if self.platform == "bilibili":
                if method == "POST":
                    csrf = next((c["value"] for c in self.page.context.cookies([self.origin]) if c["name"] == "bili_jct"), None)
                    if not csrf:
                        raise BrowserPublishError("platform_login_required", "请重新授权B站账号后再发布")
                    body["csrf"] = csrf
                if file:
                    blob = Path(file)
                    response = self.page.context.request.post(url, multipart={**body, "cover": {
                        "name": blob.name, "mimeType": "image/png" if blob.suffix.lower() == ".png" else "image/jpeg", "buffer": blob.read_bytes()}}, timeout=30000)
                elif method == "GET":
                    response = self.page.context.request.get(url, params=body, timeout=25000)
                else:
                    response = self.page.context.request.post(url, data=body, timeout=25000)
                result = {"status": response.status, "data": json.loads(response.text())}
            else:
                blob = Path(file) if file else None
                args = {"url": path, "method": method, "body": body, "file": None}
                if blob:
                    args["file"] = {"field": "file", "name": blob.name,
                        "mime": "image/png" if blob.suffix.lower() == ".png" else "image/jpeg",
                        "data": base64.b64encode(blob.read_bytes()).decode()}
                observer = CreatorBridge.__new__(CreatorBridge)
                observer.page = self.page
                result = observer._evaluate_with_response(SIGNED_REQUEST, args, url, method)
        except BrowserPublishError:
            raise
        except Exception:
            raise BrowserPublishError("platform_response_unavailable", "暂时无法取得平台返回结果，请稍后核对", uncertain=operation == "submit") from None
        if not isinstance(result, dict) or not isinstance(result.get("data"), dict) or not 200 <= result.get("status", 0) < 300:
            raise BrowserPublishError("platform_response_unavailable", "暂时无法取得平台返回结果，请稍后核对", uncertain=operation == "submit")
        value = result["data"]
        if operation != "submit":
            code = value.get("code") if self.platform == "bilibili" else value.get("result")
            # The UPOS grant itself does not carry the creator API's code field.
            accepted = (self.platform == "bilibili" and operation == "permit" and value.get("auth")) or (
                type(code) is int and code == (0 if self.platform == "bilibili" else 1))
            if not accepted:
                if code in (-101, -111, 401, 403):
                    raise BrowserPublishError("platform_login_required", "平台登录已失效，请重新授权后再试")
                from ..diagnostics.error_details import redact_error
                message = next((value[k] for k in ("error_msg", "message", "msg") if isinstance(value.get(k), str) and value[k].strip()), "")
                error = BrowserPublishError("platform_preparation_failed", "平台未完成" +
                    {"list": "作品状态读取", "config": "发布设置读取"}.get(operation, "发布准备") +
                    ("：" + redact_error(message) if message else "，请检查官方页面提示后重试"))
                error.diagnostic = {"operation": operation, "http_status": result["status"], "platform_code": code if type(code) is int else None}
                raise error
        return value


def validate_target(platform, target):
    from .bilibili import split_tags
    from ..publishing_rules import rule_for, body_length
    title, body, option = target.get("title"), target.get("body"), target.get("option")
    if not isinstance(title, str) or not isinstance(body, str) or not isinstance(option, dict):
        raise BrowserPublishError("invalid_text", "发布内容格式不正确，请重新填写")
    length = lambda text: len(text.encode("utf-16-le", errors="surrogatepass")) // 2
    if platform == "bilibili":
        rule = rule_for(platform)
        allowed = {"category", "human_type2", "copyright", "source", "tags", "creation_statement"}
        category = option.get("category")
        if not title.strip() or length(title) > rule["title_max"] or body_length(platform, body) > rule["body_max"]:
            raise BrowserPublishError("invalid_text", "请填写B站标题，并检查标题和简介长度")
        if type(category) not in (str, int) or not str(category).isascii() or not str(category).isdigit() or int(category) <= 0:
            raise BrowserPublishError("category_required", "请选择有效的B站投稿分区")
        if str(option.get("copyright")) not in {"1", "2"}:
            raise BrowserPublishError("copyright_required", "请选择B站视频类型")
        if str(option["copyright"]) == "2" and (not isinstance(option.get("source"), str) or not option["source"].strip()):
            raise BrowserPublishError("source_required", "转载视频请填写来源")
        if not isinstance(option.get("tags"), str) or not rule["tag_min"] <= len(split_tags(option["tags"])) <= rule["tag_max"]:
            raise BrowserPublishError("tags_required", "请填写1至10个B站投稿标签")
        if length(option["tags"]) > rule["tag_text_max"]:
            raise BrowserPublishError("tags_required", "B站投稿标签文字合计最多200个字符")
        if not isinstance(option.get("creation_statement"), str) or not option["creation_statement"].strip() or len(option["creation_statement"]) > 200:
            raise BrowserPublishError("statement_required", "请选择B站创作声明")
    elif platform == "kuaishou":
        allowed = {"visibility", "creation_statement"}
        if not body.strip() or body_length(platform, body) > rule_for(platform)["body_max"]:
            raise BrowserPublishError("invalid_text", "请填写快手作品描述，最多500字")
        if option.get("visibility") not in {"public", "friends", "private"}:
            raise BrowserPublishError("visibility_required", "请选择快手作品可见范围")
        declaration = option.get("creation_statement")
        if not isinstance(declaration, str) or (declaration not in {"none", "ai", "fiction", "opinion"} and not declaration.isdecimal()):
            raise BrowserPublishError("statement_required", "请选择快手创作声明")
    else:
        raise BrowserPublishError("platform_unsupported", "此平台暂未开放自动视频发布")
    if set(option) - allowed:
        raise BrowserPublishError("platform_option_unsupported", "当前发布方式暂不支持所选设置，请修改后重试")


class CreatorPublisher:
    def __init__(self, page, platform, account, user_id, journal, guard, *, connector_key):
        self.page, self.platform, self.account, self.user_id = page, platform, account, user_id
        self.journal, self.guard, self.connector_key = journal, guard, connector_key
        self.api = CreatorHTTP(page, platform, guard)

    def upload(self, path, progress):
        from .bilibili import BilibiliUpload
        from .kuaishou import KuaishouUpload
        path = Path(path)
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        key = self.journal.key(self.user_id, self.platform, self.account["uid"], digest, "video", [REVISION, self.connector_key])
        record = self.journal.load(self.user_id, key)
        def grant():
            params = ({"name": path.name, "size": path.stat().st_size, "r": "upos", "profile": "ugcupos/bup", "ssl": 0}
                if self.platform == "bilibili" else {"fileName": path.name, "fileSize": path.stat().st_size, "uploadType": 1})
            permit = self.api.request("permit", params)
            result = {"permit": permit if self.platform == "bilibili" else permit.get("data", permit),
                "checkpoint": {}, "created_at": time.time()}
            self.journal.save(self.user_id, key, result)
            return result
        if not record or (record.get("checkpoint", {}).get("complete") and time.time() - record.get("created_at", 0) > 1800):
            record = grant()
        def save(state):
            record["checkpoint"] = state
            self.journal.save(self.user_id, key, record)
        for generation in range(2):
            if self.platform == "kuaishou" and (type(record["permit"].get("fileId")) not in (str, int) or not str(record["permit"]["fileId"]).isdigit()):
                raise BrowserPublishError("upload_permit_unavailable", "快手没有返回有效的视频编号，请重新准备发布")
            client = (BilibiliUpload if self.platform == "bilibili" else KuaishouUpload)(record["permit"], self.guard)
            try:
                return client.upload(path, record["checkpoint"], save,
                    lambda done, total: progress("uploading", f"正在上传视频（{done * 100 / total:.1f}%）"))
            except BrowserPublishError as exc:
                if exc.code not in {"upload_permit_expired", "upload_session_missing"} or generation:
                    raise
            finally:
                client.close()
            # A new grant must use its own object/parts; only upload preparation is retried.
            record = grant()

    def prepare(self, target, video, cover, progress):
        from . import bilibili, kuaishou
        validate_target(self.platform, target)
        self.guard()
        observed = observe_identity(self.page, self.platform)
        open_creator(self.page, PLATFORMS[self.platform]["url"])
        actual = wait_identity(self.page, self.platform, observed, self.guard)
        if not actual or actual["uid"] != self.account["uid"]:
            raise BrowserPublishError("platform_login_required", "无法核验当前平台账号，请重新授权后重试")
        config = self.api.request("types" if self.platform == "bilibili" else "config").get("data", {})
        if not isinstance(config, dict):
            raise BrowserPublishError("platform_options_unavailable", "暂时无法读取平台发布设置，请稍后重试")
        if self.platform == "kuaishou":
            for path, limit, message in ((cover, config.get("coverMaxSize"), "封面大小超过快手当前限制，请压缩后重试"),
                                         (video, config.get("maxSize"), "视频大小超过快手当前限制，请调整后重试")):
                if type(limit) is int and limit > 0 and Path(path).stat().st_size > limit:
                    raise BrowserPublishError("invalid_media", message)
        if self.platform == "bilibili":
            def leaves(items):
                return [str(item["value"]) for item in items if not item.get("children")] + [v for item in items for v in leaves(item.get("children", []))]
            if str(target["option"]["category"]) not in leaves(bilibili.categories(config)):
                raise BrowserPublishError("category_required", "B站投稿分区已变化，请重新选择")
            if config.get("type_mode"):
                human = self.api.request("human_types").get("data")
                if str(target["option"].get("human_type2")) not in {str(item["value"]) for item in bilibili.human_categories(human)}:
                    raise BrowserPublishError("category_required", "B站内容分类已变化，请重新选择")
            marks = (config.get("neutral_mark") or {}).get("mark_list") or []
            if not any(m.get("content") == target["option"]["creation_statement"] for m in marks if isinstance(m, dict)):
                raise BrowserPublishError("statement_unavailable", "B站创作声明已变化，请重新选择")
        if self.platform == "bilibili" and config.get("type_mode") and not str(target["option"].get("human_type2", "")).isdecimal():
            raise BrowserPublishError("category_required", "请选择B站内容分类")
        uploaded = self.upload(video, progress)
        progress("uploading", "正在上传封面")
        cover_result = self.api.request("cover", file=cover)
        cover_data = cover_result.get("data", cover_result)
        if self.platform == "bilibili":
            payload = bilibili.payload(target, uploaded, cover_data, config)
        else:
            finished = self.api.request("finish", kuaishou.finish_body(uploaded, Path(video)))
            finished_data = {**finished.get("data", finished), "fileName": Path(video).name, "fileSize": str(Path(video).stat().st_size)}
            payload = kuaishou.payload(target, uploaded, finished_data, cover_data, config)
        self.guard()
        identity = ({"filename": uploaded["filename"], "cid": str(uploaded.get("cid") or "")}
                    if self.platform == "bilibili" else {"fileId": str(uploaded["fileId"])})
        return {"platform": self.platform, "revision": REVISION, "payload": payload, "result_identity": identity,
                "fingerprint": hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()}

    def submit(self, prepared, before_submit):
        if prepared.get("platform") != self.platform or prepared.get("revision") != REVISION or prepared.get("fingerprint") != hashlib.sha256(
                json.dumps(prepared.get("payload"), sort_keys=True, ensure_ascii=False).encode()).hexdigest():
            raise BrowserPublishError("publish_preparation_changed", "发布内容已变化，请重新准备")
        result = None
        def send():
            nonlocal result
            value = self.api.request("submit", prepared["payload"])
            result = receipt_from_response(self.platform, self.api.origin + ROUTES[self.platform]["submit"][1], "POST", value)
        self.guard()
        before_submit(send)
        if result is None:
            raise BrowserPublishError("result_unknown", "暂时无法确认发布结果，请先在平台核对，避免重复提交", uncertain=True)
        return result
