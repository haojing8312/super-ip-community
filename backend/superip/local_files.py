"""Shared file operations reuse each module's authenticated preview resolver."""
from __future__ import annotations

from pathlib import Path
import inspect
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from starlette.routing import compile_path


def file_route(router, app, path):
    """Register a persistent file once for preview, export and desktop actions.

    Handlers accept path parameters and auth, retaining their own ownership,
    readiness and integrity checks. Temporary previews use ordinary routes.
    """
    def register(handler):
        template = router.prefix + path
        pattern, _, converters = compile_path(template)
        if not hasattr(app.state, "local_file_routes"):
            app.state.local_file_routes = {}
        app.state.local_file_routes[template] = (pattern, converters, handler)
        return router.get(path)(handler)
    return register


def file_response(app, auth, file_url, error):
    if not isinstance(file_url, str) or len(file_url) > 2048:
        raise error(400, "invalid_file", "请选择工作台中已保存的文件")
    try:
        url = urlsplit(file_url)
    except ValueError:
        raise error(400, "invalid_file", "文件地址无效，请重新选择") from None
    # v is the cache buster used by existing previews, never a path.
    query = parse_qs(url.query, keep_blank_values=True)
    if (url.scheme or url.netloc or url.fragment or not url.path.startswith("/api/") or
            query and (set(query) != {"v"} or len(query["v"]) != 1 or not query["v"][0].isascii()
                       or not query["v"][0].isdigit())):
        raise error(400, "invalid_file", "请选择工作台中已保存的文件")
    for pattern, converters, handler in getattr(app.state, "local_file_routes", {}).values():
        match = pattern.fullmatch(url.path)
        if not match:
            continue
        try:
            parameters = {key: converters[key].convert(value) for key, value in match.groupdict().items()}
            if any(value in {".", ".."} or "%" in str(value) or "\\" in str(value) for value in parameters.values()):
                break
            signature = inspect.signature(handler)
            for key, value in parameters.items():
                if signature.parameters[key].annotation in (int, "int"):
                    parameters[key] = int(value)
        except ValueError:
            raise error(400, "invalid_file", "文件地址无效，请重新选择") from None
        response = handler(**parameters, auth=auth)
        if not isinstance(response, FileResponse):
            raise error(404, "not_found", "文件暂不可用，请刷新后重试")
        raw = Path(response.path)
        path = raw.resolve()
        # Modules can also own explicitly imported files outside the workdir.
        # Only their authenticated handler can authorize such a file.
        if not raw.is_absolute() or not path.is_file():
            raise error(404, "not_found", "文件已移动或删除，请刷新后重试")
        return response
    raise error(400, "invalid_file", "请选择工作台中已保存的文件")


def create_local_files_router(app, authenticated, error):
    router = APIRouter(prefix="/api/local-files")

    @router.get("/routes")
    def routes(auth=Depends(authenticated)):
        return {"routes": list(getattr(app.state, "local_file_routes", {}))}

    @router.get("/location")
    def location(file_url: str, auth=Depends(authenticated)):
        response = file_response(app, auth, file_url, error)
        path = Path(response.path).resolve()
        return {"path": str(path), "directory": str(path.parent), "name": response.filename or path.name}

    @router.get("/download")
    def download(file_url: str, auth=Depends(authenticated)):
        response = file_response(app, auth, file_url, error)
        return FileResponse(response.path, media_type=response.media_type,
                            filename=response.filename or Path(response.path).name,
                            headers={"Cache-Control": "private, no-store"})

    return router
