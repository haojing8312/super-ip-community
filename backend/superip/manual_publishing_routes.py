from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from .manual_publishing_models import ManualAccountInput, ManualPlanInput, ManualAction, ManualCopyPreview, SurfaceAction
from .publishing import PublishingError
from .browser_publish_platforms import BrowserPublishError
from .local_files import file_route


def register(app, authenticated, error):
    router = APIRouter(prefix='/api/manual-publishing')

    def invoke(auth, fn, *args):
        try: return fn(str(auth['user']['id']), *args)
        except (PublishingError, BrowserPublishError) as exc:
            failure = error(getattr(exc, 'status', 409), exc.code, exc.message)
            failure.details = getattr(exc, 'details', None)
            raise failure from None

    def service(): return app.state.manual_publishing

    @router.get('/accounts')
    def accounts(auth=Depends(authenticated)):
        return invoke(auth, service().accounts)

    @router.post('/accounts')
    def account(body: ManualAccountInput, auth=Depends(authenticated)):
        return {'account': invoke(auth, service().create_account, body)}

    @router.post('/accounts/{account_id}/open')
    def open_account(account_id: str, auth=Depends(authenticated)):
        return {'surface': invoke(auth, service().open_account, account_id)}

    @router.post('/plans')
    def create(body: ManualPlanInput, auth=Depends(authenticated)):
        return {'plan': invoke(auth, service().create, body)}

    @router.get('/plans')
    def listing(limit: int = 50, offset: int = 0, auth=Depends(authenticated)):
        return invoke(auth, service().listing, limit, offset)

    @router.get('/plans/{plan_id}')
    def get(plan_id: str, auth=Depends(authenticated)):
        return {'plan': invoke(auth, service().get, plan_id)}

    @router.post('/plans/{plan_id}/targets/{target_id}/open', status_code=202)
    def open_page(plan_id: str, target_id: str, body: ManualAction, auth=Depends(authenticated)):
        return {'surface': invoke(auth, service().open, plan_id, target_id, body)}

    @router.post('/plans/{plan_id}/targets/{target_id}/copy-preview')
    def preview_copy(plan_id: str, target_id: str, body: ManualCopyPreview, auth=Depends(authenticated)):
        return {'copy': invoke(auth, service().preview_copy, plan_id, target_id, body)}

    @router.post('/plans/{plan_id}/targets/{target_id}/{action}')
    def action(plan_id: str, target_id: str, action: str, body: ManualAction, auth=Depends(authenticated)):
        return {'plan': invoke(auth, service().mutate, plan_id, target_id, action, body)}

    @router.get('/surfaces')
    def surfaces(auth=Depends(authenticated)):
        return invoke(auth, service().browser.sessions.surfaces.listing)

    @router.get('/surfaces/{surface_id}')
    def surface(surface_id: str, auth=Depends(authenticated)):
        return {'surface': invoke(auth, service().browser.sessions.surfaces.get, surface_id)}

    @router.post('/surfaces/{surface_id}')
    def surface_action(surface_id: str, body: SurfaceAction, auth=Depends(authenticated)):
        return {'surface': invoke(auth, service().browser.sessions.surfaces.action, surface_id, body.command, body.confirm)}

    @router.post('/legacy/{batch_id}/{target_id}/adopt')
    def adopt(batch_id: str, target_id: str, auth=Depends(authenticated)):
        return {'plan': invoke(auth, service().adopt, batch_id, target_id)}

    @file_route(router, app, '/plans/{plan_id}/video')
    def video(plan_id: str, auth=Depends(authenticated)):
        path = invoke(auth, service().asset, plan_id)
        return FileResponse(path, media_type='video/mp4', filename='本次视频.mp4', headers={'Cache-Control': 'private, no-store'})

    @file_route(router, app, '/plans/{plan_id}/targets/{target_id}/cover')
    def cover(plan_id: str, target_id: str, usage: str | None = None, auth=Depends(authenticated)):
        path = invoke(auth, service().asset, plan_id, target_id, usage)
        name = '本次封面'
        plan = invoke(auth, service().get, plan_id)
        target = next(t for t in plan['targets'] if t['id'] == target_id)
        image = next((c for c in target.get('covers', []) if c['key'] == usage), None) if usage else next(iter(target.get('covers', [])), None)
        if image:
            name = image['name']
        filename = path.name if image and image.get('directory_label') else name + path.suffix
        return FileResponse(path, media_type='image/png' if path.suffix == '.png' else 'image/jpeg',
                            filename=filename, headers={'Cache-Control': 'private, no-store'})

    @file_route(router, app, '/plans/{plan_id}/targets/{target_id}/covers/{usage}')
    def cover_purpose(plan_id: str, target_id: str, usage: str, auth=Depends(authenticated)):
        return cover(plan_id, target_id, usage, auth)
    app.include_router(router)
