"""Cloud speech status and read-only compatibility for retired installer URLs."""
from pathlib import Path
from typing import Literal
from fastapi import APIRouter, Depends
from .media import load_config
from .speech_history import RETIRED_MESSAGE, installation_record, preparation_directory
from .video_asr import readiness


def create_ai_edit_setup_router(app, authenticated, error, data_dir: Path, *, workdir_status=None,
                                preparation_lock=None):
    router = APIRouter(prefix="/api/ai-edit/alignment-setup")

    def directory():
        try:
            return preparation_directory(workdir_status() if workdir_status else {"data_dir": str(data_dir)}, data_dir)
        except Exception:
            return {"workdir_ready": False, "workdir_message": "暂时无法检查工作目录，请到设置中心重新检查。"}

    @router.get("")
    def status(auth=Depends(authenticated), capability: Literal["asr", "alignment"] = "alignment"):
        owner = str(auth["user"]["id"])
        state = readiness(load_config(app.state.store, owner))
        return {**state, **directory(), "status": "ready" if state["available"] else "unavailable",
                "capability": capability, "config": {}, "asr_ready": state["available"],
                "alignment_ready": state["available"], "job": None,
                "history": installation_record(data_dir, owner), "local_installation_supported": False}

    @router.get("/onboarding")
    def onboarding(auth=Depends(authenticated)):
        return {**status(auth, "asr"), "enabled": False, "decided": True}

    @router.post("", status_code=410)
    @router.post("/startup", status_code=410)
    @router.put("/preferences", status_code=410)
    def retired(auth=Depends(authenticated)):
        raise error(410, "local_speech_retired", RETIRED_MESSAGE)

    @router.get("/{run_id}")
    def job(run_id: str, auth=Depends(authenticated)):
        value = installation_record(data_dir, str(auth["user"]["id"]), run_id)
        if value is None:
            raise error(404, "job_not_found", "未找到此语音组件历史记录")
        return {"job": value}

    @router.post("/{run_id}/cancel", status_code=410)
    def cancel(run_id: str, auth=Depends(authenticated)):
        job(run_id, auth)
        raise error(410, "local_speech_retired", RETIRED_MESSAGE)

    app.state.speech_setup_status = lambda auth, capability: status(auth, capability)
    app.state.speech_setup_directory = directory
    return router
