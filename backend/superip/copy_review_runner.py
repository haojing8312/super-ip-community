"""Bounded, account-scoped CodeBuddy execution for frozen copy reviews."""
from __future__ import annotations
from .task_concurrency import task_key

import asyncio
from .ai_policies import stored_scope
import json
import os
import threading

from .creator import timestamp
from .ip_profile import encoded
from .local_agent import stop_process_before_release


ACTIVE = ("queued", "running")
MCP_CONTEXT_TIMEOUT_SECONDS = 180
REVIEW_TIMEOUT_SECONDS = 1800
ALLOWED_TOOLS = (
    "ToolSearch", "DeferExecuteTool",
    "mcp__superip__copy_review_context_get", "mcp__superip__copy_review_result_submit",
)


class CopyReviewManager:
    def __init__(self, app, error):
        self.app, self.error = app, error
        self.tasks, self.processes, self.tokens, self.stops = {}, {}, {}, {}
        self.context_seen = set()

    def recover(self):
        with self.app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            for row in db.execute("SELECT value FROM copy_review_runs WHERE status IN ('queued','running')").fetchall():
                review = json.loads(row["value"])
                review.update(status="interrupted", updated_at=timestamp(), finished_at=timestamp(),
                              error={"code": "interrupted", "message": "工作台已停止，本次检查已中断，请重新检查"})
                db.execute("UPDATE copy_review_runs SET status=?,value=? WHERE id=?",
                           (review["status"], encoded(review), review["id"]))

    async def shutdown(self):
        self.recover()
        for stop in self.stops.values():
            stop.set()
        for review_id in list(self.tokens):
            self.revoke(review_id)
        for process in list(self.processes.values()):
            await stop_process_before_release(process)
        if self.tasks:
            await asyncio.gather(*list(self.tasks.values()), return_exceptions=True)

    def register_token(self, review_id, user, token, stamp):
        base = f"/api/copy-reviews/{review_id}"
        self.app.state.local_agent_tokens[token] = {
            "stamp": stamp, "scope": {"review_id": review_id, "user_id": user, "scene": "copy_review",
                "allowed": [["GET", base + "/context"], ["POST", base + "/result"]]}}
        self.tokens[review_id] = token
        self.stops[review_id] = threading.Event()
        self.context_seen.discard(review_id)

    def revoke(self, review_id):
        token = self.tokens.pop(review_id, None)
        if token:
            self.app.state.local_agent_tokens.pop(token, None)

    def check_token(self, request, review, user):
        token = request.headers.get("x-superip-agent", "")
        if not token or self.tokens.get(review["id"]) != token:
            raise self.error(403, "agent_scope_denied", "文案检查任务令牌无效")
        record = self.app.state.local_agent_tokens.get(token)
        if not isinstance(record, dict) or record.get("stamp") != self.app.state.local_agent_session_stamp():
            raise self.error(403, "agent_session_changed", "文案检查所属登录会话已结束")
        scope = record.get("scope", {})
        if scope.get("user_id") != user or [request.method, request.url.path] not in scope.get("allowed", []):
            raise self.error(403, "agent_scope_denied", "此操作不属于当前文案检查任务")
        if review["status"] != "running":
            raise self.error(409, "review_not_active", "本次检查已结束或取消")

    def set_status(self, review_id, status, message=None):
        with self.app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM copy_review_runs WHERE id=?", (review_id,)).fetchone()
            if not row:
                return
            review = json.loads(row["value"])
            if review["status"] not in ACTIVE:
                return
            previous = dict(review)
            review.update(status=status, updated_at=timestamp())
            from .task_timing import record_transition
            record_transition(review, previous, review["updated_at"])
            if status in ("failed", "interrupted"):
                review.update(finished_at=timestamp(), error={"code": status, "message": message or "文案检查未完成"})
            db.execute("UPDATE copy_review_runs SET status=?,value=? WHERE id=?", (status, encoded(review), review_id))

    @stored_scope("copy_review_runs")
    async def execute(self, review_id, user, command, prompt, env, workdir, model, stamp, *, manage_gate=True):
        process = None
        evidence = None
        try:
            row = self.app.state.store.one("SELECT status FROM copy_review_runs WHERE id=?", (review_id,))
            if not row or row["status"] != "queued":
                return
            if stamp != self.app.state.local_agent_session_stamp():
                raise ValueError("登录会话已变化，本次检查已停止")
            self.set_status(review_id, "running")
            stored = self.app.state.store.one("SELECT value FROM copy_review_runs WHERE id=? AND user_id=?", (review_id, user))
            if json.loads(stored["value"]).get("_execution_strategy") == "direct":
                from .direct_text_tasks import review_text
                await review_text(self, review_id, user, command, workdir, model, stamp)
                return
            from .diagnostics.agent_evidence import AgentEvidence
            evidence = AgentEvidence(workdir, model=model, owner=user, log=getattr(self.app.state, 'support_diagnostics', None))
            codex=getattr(command,"provider",None)=="codex"
            if codex:
                from .channel_protocol import codex_tools
                command,env=codex_tools(command,model,env.pop("_SUPERIP_MCP_CONFIG"),ALLOWED_TOOLS)
                command.append("-")
            else:
                command = [*command, "-p", "--verbose", "--output-format", "stream-json",
                           "--setting-sources", "project,local", "--strict-mcp-config",
                           "--mcp-config", env.pop("_SUPERIP_MCP_CONFIG"),
                           "--tools", "ToolSearch,DeferExecuteTool", "--allowedTools", ",".join(ALLOWED_TOOLS),
                           "--settings", json.dumps({"permissions": {"allow": list(ALLOWED_TOOLS)}}),
                           "--model", model, prompt]
            process = await asyncio.create_subprocess_exec(*command, cwd=str(workdir), env=env, stdin=asyncio.subprocess.PIPE if codex else None,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=2**22,
                **({"creationflags": 0x08000000} if os.name == "nt" else {}))
            self.processes[review_id] = process
            if codex:
                process.stdin.write((prompt+"\n").encode())
                await process.stdin.drain()
                process.stdin.close()
            deadline = asyncio.get_running_loop().time() + MCP_CONTEXT_TIMEOUT_SECONDS
            async with asyncio.timeout(REVIEW_TIMEOUT_SECONDS):
                while True:
                    if stamp != self.app.state.local_agent_session_stamp():
                        raise ValueError("登录会话已变化，本次检查已停止")
                    row = self.app.state.store.one("SELECT status FROM copy_review_runs WHERE id=?", (review_id,))
                    if not row or row["status"] not in ACTIVE:
                        return
                    # The initial CLI inventory may legitimately be empty. The
                    # authenticated context callback establishes readiness.
                    if review_id not in self.context_seen and asyncio.get_running_loop().time() >= deadline:
                        raise ValueError("WorkBuddy 未在限定时间内读取检查任务，请检查 MCP 连接后重试")
                    try:
                        line = await asyncio.wait_for(process.stdout.readline(), 1)
                    except asyncio.TimeoutError:
                        continue
                    if not line:
                        break
                    try:
                        event = json.loads(line)
                        evidence.feed(event)
                        from .model_output import retain_agent_event
                        retain_agent_event(self.app.state.store, "copy_review_runs", user, review_id, event, "copy_review_result_submit")
                    except ValueError:
                        continue
                    if isinstance(event, dict) and (event.get("is_error") or event.get("type") in ("error", "turn.failed")):
                        raise ValueError("WorkBuddy 检查失败，请检查本机登录、模型与工具配置")
                await process.wait()
            row = self.app.state.store.one("SELECT status FROM copy_review_runs WHERE id=?", (review_id,))
            if row and row["status"] not in ACTIVE:
                return
            raise ValueError("WorkBuddy 未保存检查报告" if review_id in self.context_seen else "WorkBuddy 未读取检查任务")
        except asyncio.CancelledError:
            self.set_status(review_id, "interrupted", "工作台已停止，本次检查已中断")
            raise
        except Exception as exc:
            self.set_status(review_id, "failed", "WorkBuddy 检查超时" if isinstance(exc, TimeoutError) else str(exc))
        finally:
            if evidence is not None:
                evidence.finish(exit_code=process.returncode if process else None)
            self.revoke(review_id)
            try:
                if process:
                    await stop_process_before_release(process)
            finally:
                self.processes.pop(review_id, None)
                self.tasks.pop(review_id, None)
                self.context_seen.discard(review_id)
                self.stops.pop(review_id, None)
                if manage_gate:
                    self.app.state.codebuddy_installer.release_agent(self.app.state.local_agent_busy, task_key(user, "copy_review_runs", review_id))
