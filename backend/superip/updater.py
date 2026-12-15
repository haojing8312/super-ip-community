"""Community source builds have no hosted update channel. Coordinate local writes on exit."""
import asyncio
from contextlib import asynccontextmanager
from threading import RLock
from fastapi import Request
from fastapi.responses import JSONResponse
from .update_trust import UpdateError


def build_identity(settings):
    return None


class UpdateManager:
    installing = scheduled = False
    def __init__(self, settings, store, transport=None):
        self.lock = RLock()
    def close(self):
        pass


class WriteGate:
    """Coordinate writes, update preparation, and graceful service shutdown."""
    def __init__(self):
        self.condition = asyncio.Condition()
        self.writers = 0
        self.preparing = False
        self.shutting_down = False

    @asynccontextmanager
    async def drain(self):
        async with self.condition:
            if self.shutting_down:
                raise UpdateError("service_shutting_down", "工作台后台正在退出，请重新打开后再安装更新")
            if self.preparing:
                raise UpdateError("update_busy", "正在准备安装")
            self.preparing = True
            try:
                await asyncio.wait_for(self.condition.wait_for(lambda: self.writers == 0), 20)
            except BaseException:
                self.preparing = False
                self.condition.notify_all()
                raise
        try:
            yield
        finally:
            async with self.condition:
                self.preparing = False
                self.condition.notify_all()


def register_updates(app, authenticated, error):
    gate = app.state.update_gate = WriteGate()

    @app.middleware("http")
    async def protect_writes(request: Request, call_next):
        if request.method in ("GET", "HEAD", "OPTIONS") or request.url.path == "/api/service/shutdown":
            return await call_next(request)
        async with gate.condition:
            if gate.preparing or gate.shutting_down:
                return JSONResponse({"error":{"code":"service_shutting_down","message":"工作台正在退出"}},status_code=503)
            gate.writers += 1
        try:
            return await call_next(request)
        finally:
            async with gate.condition:
                gate.writers -= 1
                gate.condition.notify_all()

    @app.exception_handler(UpdateError)
    async def update_error(request, exc):
        return JSONResponse({"error":{"code":exc.code,"message":exc.message}},status_code=exc.status)
