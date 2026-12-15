"""Read-only, transcript-grounded model suggestions for existing-video editing."""
from __future__ import annotations
from .ai_policies import render_policy

import json
import hashlib
import re
import subprocess

from fastapi import APIRouter, Depends
from pydantic import Field

from .ai_edit import AiEditFailure, get_ai_edit_service
from .ai_edit_publishing import run_agent_json
from .ip_profile import StrictInput


class AnalyzeInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)


# A whole ASR segment containing these words can carry the proposition or its
# condition. The assistant may still discuss it, but we do not offer its removal.
PROTECTED_WORDS = ("不", "没", "不是", "没有", "不会", "不能", "不可以", "除非", "只有", "仅当",
                   "但是", "然而", "不过", "前提", "条件", "必须", "至少", "最多",
                   "不一定", "并非", "风险", "注意", "例外")


def grounded_suggestions(result: dict, rows: list[dict], total_duration: float) -> list[dict]:
    """Accept only exact, whole source segments; never ask a model for cut points."""
    candidates = result.get("suggestions")
    if not isinstance(candidates, list) or len(candidates) > 12:
        raise ValueError("invalid suggestion count")
    by_id = {str(row["id"]): row for row in rows if isinstance(row, dict) and row.get("id")}
    seen, selected, removed_duration = set(), [], 0.0
    for value in candidates:
        if not isinstance(value, dict):
            continue
        identifier, reason = str(value.get("id") or ""), value.get("reason")
        row = by_id.get(identifier)
        if (identifier in seen or row is None or not isinstance(reason, str)
                or not 4 <= len(reason.strip()) <= 160):
            continue
        text = str(row.get("text") or "")
        length = float(row["source_end"]) - float(row["source_start"])
        if (length <= 0 or length > 15 or any(word in text for word in PROTECTED_WORDS)
                or re.search(r"\d|[%％元]|[零一二三四五六七八九十百千万亿]", text)
                or removed_duration + length > total_duration * .2):
            continue
        seen.add(identifier)
        removed_duration += length
        selected.append({"start": row["source_start"], "end": row["source_end"],
                         "reason": reason.strip() + "（仅据转写建议；请预听原片）"})
        if len(selected) >= 8:
            break
    return selected


def create_ai_edit_advisor_router(app, authenticated, error):
    router = APIRouter(prefix="/api/ai-edit")

    def setup():
        with app.state.store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS ai_edit_advisor_requests (
                user_id TEXT NOT NULL, request_id TEXT NOT NULL, project_id TEXT NOT NULL,
                source_version INTEGER NOT NULL, status TEXT NOT NULL,
                PRIMARY KEY(user_id,request_id))""")

    @router.post("/projects/{project_id}/model-suggestions")
    def suggest(project_id: str, body: AnalyzeInput, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        service = get_ai_edit_service(app)
        try:
            project = service.get_project(user, project_id)
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None
        if project.get("caption_review_ids"):
            raise error(409, "transcript_incomplete", "剪切点截断了口播段；请调整切点后再分析完整转写")
        setup()
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT project_id,source_version,status FROM ai_edit_advisor_requests WHERE user_id=? AND request_id=?",
                               (user, body.request_id)).fetchone()
            if prior:
                if prior["project_id"] != project_id or prior["source_version"] != project["current_version"]:
                    raise error(409, "request_conflict", "此分析请求属于另一剪辑版本")
                if prior["status"] == "succeeded":
                    return {"project": project}
                raise error(409, "analysis_running", "同一分析请求正在处理，请稍后读取项目")
            db.execute("INSERT INTO ai_edit_advisor_requests VALUES(?,?,?,?,?)",
                       (user, body.request_id, project_id, project["current_version"], "running"))
        rows = project.get("final_transcript") or []
        if not isinstance(rows, list) or not rows:
            with app.state.store.transaction() as db:
                db.execute("DELETE FROM ai_edit_advisor_requests WHERE user_id=? AND request_id=?",
                           (user, body.request_id))
            raise error(409, "transcript_required", "请先完成转写；部分剪切段落需校对后再分析")
        source = []
        for row in rows[:80]:
            source.append({"id": row["id"], "start": row["source_start"],
                           "end": row["source_end"], "text": row["text"]})
            if len(json.dumps(source, ensure_ascii=False)) > 13000:
                source.pop()
                break
        if not source:
            with app.state.store.transaction() as db:
                db.execute("DELETE FROM ai_edit_advisor_requests WHERE user_id=? AND request_id=?",
                           (user, body.request_id))
            raise error(409, "transcript_too_long", "转写段过长，无法生成可靠建议")
        prompt = (
            render_policy('ai-edit-advisor.suggest.1', None, {'v0': json.dumps(source, ensure_ascii=False)})
        )
        try:
            stamp = app.state.local_agent_session_stamp()
            frozen_version = project['current_version']
            class Guard:
                def is_set(self):
                    if stamp != app.state.local_agent_session_stamp():
                        raise RuntimeError('登录状态已变化，分析已停止')
                    latest = service.get_project(user, project_id)
                    if latest['current_version'] != frozen_version:
                        raise RuntimeError('视频版本已变化，分析已停止，请按当前版本重新分析')
                    return False
            from .local_text_results import cached_result
            directory = app.state.settings.data_dir / 'edit-advice' / hashlib.sha256(
                (user + ':' + project_id + ':' + body.request_id).encode()).hexdigest()
            config = app.state.local_agent_config(user)
            result = cached_result(directory, 'suggestions', {'project':project_id, 'version':frozen_version,
                'source':source, 'model':config.model}, lambda:run_agent_json(config, prompt,
                    directory, app=app, user=user, stop=Guard()), check=Guard().is_set)
            if stamp != app.state.local_agent_session_stamp():
                raise RuntimeError("登录会话已变化，请重新进入剪辑项目")
            suggestions = grounded_suggestions(result, rows[:len(source)], project["output_duration"])
            updated = service.add_review_suggestions(user, project_id, project["current_version"],
                                                      suggestions, provider="transcript_model")
        except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            from .local_text_runner import LocalTextError
            with app.state.store.transaction() as db:
                db.execute("DELETE FROM ai_edit_advisor_requests WHERE user_id=? AND request_id=?",
                           (user, body.request_id))
            message = ('模型分析等待较久，已停止并保留原片，请重试' if isinstance(exc, TimeoutError)
                else str(exc) if isinstance(exc, (RuntimeError, LocalTextError)) else '模型建议无效，请重试')
            raise error(409, "analysis_unavailable", message) from exc
        except AiEditFailure as exc:
            with app.state.store.transaction() as db:
                db.execute("DELETE FROM ai_edit_advisor_requests WHERE user_id=? AND request_id=?",
                           (user, body.request_id))
            raise error(exc.status, exc.code, exc.message) from None
        with app.state.store.transaction() as db:
            db.execute("UPDATE ai_edit_advisor_requests SET status='succeeded' WHERE user_id=? AND request_id=?",
                       (user, body.request_id))
        return {"project": updated}

    return router
