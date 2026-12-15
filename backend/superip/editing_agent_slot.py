"""Cancelable member-level AI reservation shared by native editing engines."""
from .task_concurrency import task_key
from .media_runner import MediaFailure


def reserve_editing_agent(app, user, job, stop, event):
    installer, busy = app.state.codebuddy_installer, app.state.local_agent_busy

    def check():
        if job["_session_stamp"] != app.state.local_agent_session_stamp():
            raise MediaFailure("session_changed", "登录状态已变化，剪辑已停止，请重新登录后继续")
        if stop.is_set():
            raise MediaFailure("cancelled", "剪辑已停止，原视频和已有结果已保留")

    announced = False
    while True:
        check()
        try:
            installer.reserve_agent(busy, task_key(user, "production", job["id"]), getattr(app.state.local_agent_config(user), "provider","codebuddy") if hasattr(app.state,"local_agent_config") else "codebuddy")
        except ValueError:
            if not announced:
                event("waiting", "正在等待当前本机 AI 任务完成", 24)
                announced = True
            stop.wait(.25)
            continue
        except RuntimeError as exc:
            raise MediaFailure("agent_unavailable", str(exc)) from None
        try:
            check()
        except BaseException:
            installer.release_agent(busy, task_key(user, "production", job["id"]))
            raise
        return
