"""Use the authenticated creator runtime for per-request platform signatures.

Requests are assembled by our clients, not by filling or clicking a form. The
page supplies its own current SDK and session material; no static token replay.
"""
from __future__ import annotations

from urllib.parse import urlsplit
import json
import time

from ..browser_publish_platforms import BrowserPublishError, PLATFORMS
from .defaults import BUILTIN


XHR = """async ({url,method,body}) => await new Promise(resolve => {
 const x=new XMLHttpRequest();x.open(method,url);x.withCredentials=true;x.timeout=25000;
 x.setRequestHeader('Content-Type','application/json;charset=UTF-8');
 x.onload=()=>{let data;try{data=JSON.parse(x.responseText)}catch{data=null}
   resolve({status:x.status,data})};
 x.onerror=()=>resolve({status:0,data:null});x.ontimeout=x.onerror;
 x.send(body===null?null:JSON.stringify(body));
})"""

XHS_PERMIT = """async ({params,module}) => {
 const key=Symbol.for('superip.creator.require.webpackChunkugc');
 let req=window[key];const chunk=window.webpackChunkugc;
if(!Array.isArray(chunk))return {status:0,data:null,runtime_pending:true};
 if(typeof req!=='function')chunk.push([['superip-'+crypto.randomUUID()],{},r=>window[key]=req=r]);
if(typeof req!=='function')return {status:0,data:null,runtime_pending:true};
if(req.m && typeof req.m[module]!=='function')return {status:0,data:null,runtime_pending:true};
let client;try{client=req(module)}catch{return {status:0,data:null,runtime_pending:true}}
if(typeof client?.g!=='function')return {status:0,data:null,runtime_pending:true};
 const data=await client.g(params);return {status:200,data:{success:true,data}};
}"""


class CreatorBridge:
    def __init__(self, page, platform, guard, *, rules=None):
        self.page, self.platform, self.guard = page, platform, guard
        self.rules = (rules or BUILTIN)["platforms"][platform]

    def _evaluate_with_response(self, script, args, url, method):
        """Keep the actual HTTP result even when a website SDK throws it away.

        Parse network JSON in Python so 64-bit work IDs never round-trip through
        JavaScript Number. This observes one request; it never repeats a write.
        """
        captured = []
        expected = urlsplit(url)
        def observe(response):
            actual = urlsplit(response.url)
            if (actual.scheme, actual.netloc, actual.path.rstrip('/'), response.request.method) == (
                    expected.scheme, expected.netloc, expected.path.rstrip('/'), method):
                captured.append(response)
        self.page.on("response", observe)
        result, failure = None, None
        try:
            try:
                result = self.page.evaluate(script, args)
            except Exception as exc:
                failure = exc
            for response in reversed(captured):
                try:
                    text = response.text()
                    if len(text) > 1024 * 1024:
                        continue
                    data = json.loads(text)
                    if isinstance(data, dict):
                        return {"status": response.status, "data": data}
                except Exception:
                    continue
            if failure:
                raise failure
            # SDK-only results cannot prove unsafe numeric identifiers. Keep
            # strings untouched; a missing ID remains pending, never guessed.
            def safe(value):
                if isinstance(value, dict):
                    return {key: None if key in {"aweme_id", "item_id", "itemId", "objectId", "object_id", "id", "aid", "photoId", "photo_id", "fileId"}
                        and type(item) is int and abs(item) > 2**53 - 1 else safe(item) for key, item in value.items()}
                return [safe(item) for item in value] if isinstance(value, list) else value
            return safe(result)
        finally:
            self.page.remove_listener("response", observe)

    def _permit_error(self, response):
        if not isinstance(response, dict):
            return
        status, value = response.get("status"), response.get("data")
        value = value if isinstance(value, dict) else {}
        code = value.get("code")
        if status in {401, 403} or (self.platform == "xhs" and code == 906):
            message = "小红书检测到登录风险，请在官方窗口重新登录此账号后重试" if self.platform == "xhs" and code == 906 else "平台要求重新登录，请在官方窗口重新授权此账号后重试"
            error = BrowserPublishError("platform_login_required", message)
        elif status == 429:
            error = BrowserPublishError("platform_rate_limited", "平台请求过于频繁，请稍后重试")
        else:
            return
        error.diagnostic = {"operation": "upload_permit", "http_status": status,
                            "platform_code": code if type(code) is int else None}
        raise error

    def upload_permit(self, *, image=False):
        self.guard()
        expected_host = urlsplit(PLATFORMS[self.platform]["url"]).hostname
        if urlsplit(self.page.url).hostname != expected_host:
            raise BrowserPublishError("account_login_required", "请重新登录此平台账号")
        deadline = time.monotonic() + 10
        while True:
            self.guard()
            try:
                if self.platform == "xhs":
                    response = self._evaluate_with_response(XHS_PERMIT, {"module": self.rules["permit_module"],
                        "params": {"biz_name": "spectrum", "scene": "image" if image else "video", "file_count": 1}},
                        "https://edith.xiaohongshu.com/api/media/v1/upload/web/permit", "GET")
                else:
                    url = {"douyin": "https://creator.douyin.com/web/api/media/upload/auth/v5/",
                           "wxSph": "https://channels.weixin.qq.com/cgi-bin/mmfinderassistant-bin/helper/helper_upload_params"}[self.platform]
                    response = self.page.evaluate(XHR, {"url": url, "method": "POST" if self.platform == "wxSph" else "GET",
                                                        "body": {} if self.platform == "wxSph" else None})
            except BrowserPublishError:
                raise
            except Exception:
                raise BrowserPublishError("upload_permit_unavailable", "暂时无法取得平台上传授权，请稍后重试；如持续出现，请重新登录该平台账号") from None
            if not isinstance(response, dict) or response.get("runtime_pending") is not True:
                break
            if time.monotonic() >= deadline:
                raise BrowserPublishError("platform_runtime_unavailable", "小红书发布页面尚未加载完成，请稍后重新准备发布")
            self.page.wait_for_timeout(500)
        self._permit_error(response)
        if not isinstance(response, dict) or not 200 <= response.get("status", 0) < 300 or not isinstance(response.get("data"), dict):
            raise BrowserPublishError("upload_permit_unavailable", "暂时无法取得上传凭证，请稍后重试")
        value = response["data"]
        if self.platform == "xhs":
            permits = (value.get("data") or {}).get("uploadTempPermits")
            if value.get("success") is not True or not isinstance(permits, list) or not permits:
                raise BrowserPublishError("upload_permit_unavailable", "暂时无法取得上传凭证，请稍后重试")
            return max(permits, key=lambda p: p.get("qos", 0))
        code = value.get("status_code") if self.platform == "douyin" else value.get("errCode")
        if type(code) is not int or code != 0:
            raise BrowserPublishError("upload_permit_unavailable", "暂时无法取得上传凭证，请重新登录后重试")
        return {**value, "_received_at_epoch": time.time()} if self.platform == "douyin" else value["data"]

    def request(self, operation, body=None):
        routes = {
            "douyin": {"submit": ("POST", self.rules["submit_path"]),
                       "transcode": ("GET", "/web/api/media/video/transend/")},
            "xhs": {"submit": ("POST", self.rules["submit_path"]),
                    "transcode": ("GET", "/web_api/sns/capa/postgw/query_transcode"),
                    "video_id": ("GET", "/web_api/sns/capa/postgw/videoid")},
            "wxSph": {"submit": ("POST", self.rules["submit_path"]),
                      "identity_check": ("POST", "/cgi-bin/mmfinderassistant-bin/post/check_finder_comm_face"),
                      "clip": ("POST", "/cgi-bin/mmfinderassistant-bin/post/post_clip_video"),
                      "clip_status": ("POST", "/cgi-bin/mmfinderassistant-bin/post/post_clip_video_result")}}
        method, path = routes[self.platform][operation]
        origin = {"douyin": "https://creator.douyin.com", "xhs": "https://edith.xiaohongshu.com", "wxSph": "https://channels.weixin.qq.com"}[self.platform]
        expected = urlsplit(PLATFORMS[self.platform]["url"]).hostname
        self.guard()
        if urlsplit(self.page.url).hostname != expected:
            raise BrowserPublishError("platform_login_required", "请重新登录此平台账号")
        args = {"platform": self.platform, "module": self.rules["request_module"], "exportName": self.rules["request_export"],
                "url": origin + path, "method": method, "body": body or {}}
        try:
            response = self._evaluate_with_response("""async a => {
                const names={douyin:'webpackChunkcreator_master',xhs:'webpackChunkugc',wxSph:'webpackChunkfinder_helper_web'};
                const key=Symbol.for('superip.creator.require.'+names[a.platform]);
                let req=window[key];const chunks=window[names[a.platform]];
                if(!Array.isArray(chunks))throw Error('creator runtime unavailable');
                if(typeof req!=='function')chunks.push([['superip-'+crypto.randomUUID()],{},r=>window[key]=req=r]);
                if(a.platform==='wxSph'){
                    const auth=await req(a.module)[a.exportName]();
                    return await new Promise(resolve=>{
                        const x=new XMLHttpRequest();x.open(a.method,a.url);x.timeout=25000;x.withCredentials=true;
                        x.setRequestHeader('Content-Type','application/json;charset=UTF-8');
                        x.setRequestHeader('X-WECHAT-UIN',window._store?.userStore?.fakeUin||'0000000000');
                        x.onload=()=>{let data;try{data=JSON.parse(x.responseText)}catch{data=null}resolve({status:x.status,data})};
                        x.onerror=()=>resolve({status:0,data:null});x.ontimeout=x.onerror;
                        x.send(JSON.stringify({...a.body,...auth}));
                    });
                }
                const client=req(a.module)[a.exportName];
                const r=a.method==='POST' ? await client.post(a.url,a.body,{transform:false,extractData:false,timeout:25000})
                    : await client.get(a.url,{params:a.body},{transform:false,extractData:false,timeout:25000});
                return typeof r?.status==='number' && r?.config ? {status:r.status,data:r.data} : {status:200,data:r};
            }""", args, origin + path, method)
        except Exception:
            raise BrowserPublishError("platform_response_unavailable", "暂时无法取得平台返回结果，请稍后核对", uncertain=operation == "submit") from None
        if not isinstance(response, dict) or not 200 <= response.get("status", 0) < 300 or not isinstance(response.get("data"), dict):
            raise BrowserPublishError("platform_response_unavailable", "暂时无法取得平台返回结果，请稍后核对", uncertain=operation == "submit")
        return origin + path, response["data"]
