"""Authenticated catalog sync; no generation or implicit dependency installation."""
from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool
from .edit_template_library import library, download, PROFILES
from .media_runner import MediaFailure
from .cloud_media import CloudMediaError


def create_template_library_router(app, authenticated, error):
    router = APIRouter(prefix="/api/production/template-library")

    if getattr(app.state.settings,"auth_protocol",None)=="community":
        from .community_runtime.motion_routes import register
        register(router,app,authenticated,error)

    @router.get("/{identifier}/inputs")
    def template_inputs(identifier: str, auth=Depends(authenticated)):
        from .motiongit_template_inputs import snapshot,public
        try:
            item=library(app.state.settings.data_dir).resolve(identifier,new_task=True)
            return {'items':public(snapshot(app.state.settings.data_dir,str(auth['user']['id']),item))}
        except MediaFailure as exc:raise error(409,exc.code,exc.message) from None

    @router.post("/{identifier}/inputs")
    async def upload_template_input(identifier: str, name: str, request: Request, auth=Depends(authenticated)):
        from .motiongit_template_inputs import upload,LIMIT,fail
        try:
            item=library(app.state.settings.data_dir).resolve(identifier,new_task=True);raw=bytearray()
            async for chunk in request.stream():
                raw.extend(chunk)
                if len(raw)>LIMIT:raise fail()
            return {'items':await run_in_threadpool(upload,app.state.settings.data_dir,str(auth['user']['id']),item,name,bytes(raw))}
        except MediaFailure as exc:raise error(409,exc.code,exc.message) from None

    @router.delete("/{identifier}/inputs")
    def clear_template_inputs(identifier: str, auth=Depends(authenticated)):
        from .motiongit_template_inputs import clear
        try:
            item=library(app.state.settings.data_dir).resolve(identifier,new_task=True)
            clear(app.state.settings.data_dir,str(auth['user']['id']),item);return {'items':[]}
        except MediaFailure as exc:raise error(409,exc.code,exc.message) from None

    @router.post("/sync")
    def sync(auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        cloud = app.state.cloud_media
        if app.state.settings.auth_protocol == "community":
            local=library(app.state.settings.data_dir).state()
            return {"revision":local.get("revision",0),"count":len(local.get("items",[]))}
        try:
            envelope = cloud._json_request(user, "GET", "/api/v1/editing-templates/catalog", params={"profiles": ",".join(sorted(PROFILES))})
            value = library(app.state.settings.data_dir).sync(envelope)
            return {"revision": value["revision"], "count": len(value["items"])}
        except CloudMediaError as exc:
            raise error(exc.status, exc.code, exc.message) from None
        except MediaFailure as exc:
            raise error(409, exc.code, exc.message) from None

    @router.post("/{identifier}/prepare")
    def prepare(identifier: str, auth=Depends(authenticated)):
        # Revalidate the cloud session before obtaining executable content.
        try:
            app.state.cloud_media._request_credentials(str(auth["user"]["id"]))
            from .edit_harness import require_entry
            from .motiongit_content_render import prepare_template
            service = library(app.state.settings.data_dir)
            item = service.resolve(identifier, new_task=True)
            if item.get("profile") in ("community-native-v1","motiongit-personal-v1"):
                return {"ready":True,"id":identifier}
            require_entry(item)
            fetch = lambda spec: download(spec, app=app, user=auth["user"]["id"])
            service.install(identifier, fetch)
            prepare_template(app, str(auth["user"]["id"]), item)
            from .edit_template_library import sample_path
            sample_path(identifier, "poster", app.state.settings.data_dir, fetch=True, downloader=fetch)
            return {"ready": True, "id": identifier}
        except CloudMediaError as exc:
            raise error(exc.status, exc.code, exc.message) from None
        except MediaFailure as exc:
            raise error(409, exc.code, exc.message) from None

    @router.post("/{identifier}/personal-package")
    def personal_package(identifier: str, auth=Depends(authenticated)):
        raise error(410, "editing_engine_retired", "此剪辑方式已停止使用，请选择当前目录中的模板。")

    return router
