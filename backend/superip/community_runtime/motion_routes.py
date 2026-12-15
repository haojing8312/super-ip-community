"""Only the current local desktop user may change the personal catalog."""

from fastapi import Request, Depends
from starlette.concurrency import run_in_threadpool
from ..media_runner import MediaFailure
from . import motion_packages as packages


def register(router, app, authenticated, error):
    data = app.state.settings.data_dir

    def guard(request):
        if request.headers.get("x-superip-agent") or request.headers.get("x-community-settings") != "1":
            raise error(403, "local_only", "请在工作台中操作个人模板。")

    async def read(request, limit):
        guard(request)
        try:
            length = int(request.headers.get("content-length", "0"))
        except ValueError:
            length = -1
        if length <= 0 or length > limit:
            raise error(413, "motion_size", f"文件为空或超过 {limit // 1024**2} MB。")
        body = bytearray()
        async for part in request.stream():
            if len(body) + len(part) > length:
                raise error(413, "motion_size", "文件大小不符。")
            body.extend(part)
        if len(body) != length:
            raise error(400, "motion_incomplete", "文件未读取完整。")
        return bytes(body)

    def execute(fn, *args):
        try:
            return fn(data, *args)
        except MediaFailure as exc:
            raise error(422, exc.code, exc.message) from None
        except Exception:
            raise error(409, "motion_failed", "操作未完成，请检查本机模板文件和可用空间。") from None

    @router.get("/local-motion")
    def listing(request: Request, auth=Depends(authenticated)):
        guard(request)
        return {"items": execute(packages.list_public)}

    @router.post("/local-motion")
    async def create(request: Request, auth=Depends(authenticated)):
        body = await read(request, packages.LIMIT)
        result = await run_in_threadpool(execute, packages.install, body)
        return {**result, "items": await run_in_threadpool(execute, packages.list_public)}

    @router.put("/local-motion/{revision}/visibility")
    def visibility(revision: str, visible: bool, request: Request, auth=Depends(authenticated)):
        guard(request)
        return {"items": execute(packages.set_visible, revision, visible)}

    @router.post("/local-motion/{identifier}/preview")
    async def preview(identifier: str, request: Request, auth=Depends(authenticated)):
        body = await read(request, 128 * 1024**2)
        return await run_in_threadpool(execute, packages.add_preview, identifier, body)
