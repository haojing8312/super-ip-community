"""Account-scoped enterprise knowledge and assisted replies; no IM writes."""
from .ai_policies import render_policy
import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import uuid

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .customer_runtime import CustomerRuntimeError


def now():
    return datetime.now(timezone.utc).isoformat()


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DocumentInput(Strict):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=1_000_000)
    expires_at: datetime | None = None
    expected_version: int = Field(default=0, ge=0)

    @field_validator("title", "content")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("blank")
        return value.strip()

    @field_validator("expires_at")
    @classmethod
    def with_timezone(cls, value):
        if value and value.tzinfo is None:
            raise ValueError("timezone required")
        return value.astimezone(timezone.utc) if value else None


class VersionInput(Strict):
    expected_version: int = Field(ge=1)


class PolicyInput(Strict):
    expected_version: int = Field(ge=0)
    name: str = Field(default="企业客服", min_length=1, max_length=100)
    instructions: str = Field(default="礼貌、简洁地回答；信息不足时转交人工。", max_length=3000)
    document_ids: list[str] = Field(default_factory=list, max_length=20)


class InquiryInput(Strict):
    label: str = Field(default="客户咨询", min_length=1, max_length=100)
    incoming: str = Field(min_length=1, max_length=8000)

    @field_validator("label", "incoming")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("blank")
        return value.strip()


class ReplyInput(Strict):
    expected_version: int = Field(ge=1)
    request_id: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")


def setup_customer_tables(store):
    with store.transaction() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS cs_documents (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, version INTEGER NOT NULL,
            published_version INTEGER, enabled INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS cs_document_versions (
            document_id TEXT NOT NULL REFERENCES cs_documents(id), version INTEGER NOT NULL,
            title TEXT NOT NULL, content TEXT NOT NULL, expires_at TEXT, source TEXT NOT NULL,
            created_at TEXT NOT NULL, PRIMARY KEY(document_id,version))""")
        db.execute("CREATE INDEX IF NOT EXISTS cs_document_owner ON cs_documents(owner)")
        db.execute("CREATE TABLE IF NOT EXISTS cs_policies (owner TEXT PRIMARY KEY, version INTEGER NOT NULL, value TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS cs_inquiries (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, label TEXT NOT NULL, incoming TEXT NOT NULL,
            version INTEGER NOT NULL, latest_reply TEXT, created_at TEXT NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS cs_inquiry_owner ON cs_inquiries(owner,created_at)")
        db.execute("CREATE TABLE IF NOT EXISTS cs_import_runs (id TEXT PRIMARY KEY, owner TEXT NOT NULL, status TEXT NOT NULL)")
        db.execute("UPDATE cs_import_runs SET status='interrupted' WHERE status='running'")
        db.execute("""CREATE TABLE IF NOT EXISTS cs_reply_runs (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, inquiry_id TEXT NOT NULL REFERENCES cs_inquiries(id),
            request_id TEXT NOT NULL, status TEXT NOT NULL, result TEXT, created_at TEXT NOT NULL,
            UNIQUE(owner,inquiry_id,request_id))""")
        db.execute("UPDATE cs_reply_runs SET status='interrupted' WHERE status='running'")


def query_terms(text):
    terms = set(re.findall(r"[a-z0-9_]{2,}", text.lower()))
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        terms.update(run[i:i+2] for i in range(len(run)-1))
    return list(sorted(terms))[:80]


def knowledge_chunks(documents, question):
    terms = query_terms(question)
    ranked = []
    for doc in documents:
        index = 0
        for paragraph in re.split(r"\n\s*\n", doc["content"]):
            for offset in range(0, len(paragraph), 1200):
                text = paragraph[offset:offset+1200]
                index += 1
                score = sum(min(len(term), 8) for term in terms if term in text.lower())
                if score:
                    ranked.append({"id": f"K{len(ranked)+1}", "document_id": doc["id"],
                        "version": doc["published_version"], "title": doc["title"],
                        "paragraph": index, "text": text, "score": score})
    return sorted(ranked, key=lambda item: -item["score"])[:8]


def validate_reply(text, chunks):
    value = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip()))
    if not isinstance(value, dict) or type(value.get("handoff")) is not bool:
        raise ValueError("format")
    if not isinstance(value.get("answer"), str) or not 1 <= len(value["answer"].strip()) <= 8000:
        raise ValueError("answer")
    references = value.get("references")
    if not isinstance(references, list) or len(references) > 8:
        raise ValueError("references")
    by_id = {item["id"]: item for item in chunks}
    verified = []
    for reference in references:
        if not isinstance(reference, dict) or reference.get("id") not in by_id:
            raise ValueError("source")
        chunk = by_id[reference["id"]]
        quote = reference.get("quote")
        if not isinstance(quote, str) or not quote.strip() or quote not in chunk["text"]:
            raise ValueError("quote")
        verified.append({key: chunk[key] for key in ("id", "document_id", "version", "title", "paragraph")} | {"quote": quote})
    if not value["handoff"] and not verified:
        raise ValueError("ungrounded")
    return {"answer": value["answer"].strip(), "handoff": value["handoff"], "references": verified}


def create_customer_service_router(app, authenticated, error, session_lock):
    router = APIRouter(prefix="/api/customer-service")
    store = lambda: app.state.store

    def identity(request, auth):
        if request.state.auth_session_stamp != app.state.local_agent_session_stamp():
            raise error(409, "session_changed", "登录状态已变化，请重新打开客户服务。")
        session = store().get_session() or {}
        return hashlib.sha256(json.dumps([app.state.settings.control_base_url,
            session.get("tenant_id", app.state.settings.tenant_id), str(auth["user"]["id"])], ensure_ascii=False).encode()).hexdigest()

    def documents(owner, *, published=False):
        selector = "published_version" if published else "version"
        rows = store().all(f"""SELECT d.*,v.title,v.content,v.expires_at,v.source FROM cs_documents d
            JOIN cs_document_versions v ON v.document_id=d.id AND v.version=d.{selector}
            WHERE d.owner=? ORDER BY d.created_at DESC""", (owner,))
        if published:
            rows = [row for row in rows if row["enabled"] and (not row["expires_at"] or row["expires_at"] > now())]
        return rows

    def public_document(row, *, content=False):
        return {key: value for key, value in row.items() if key != "owner" and (content or key != "content")} | {
            "expired": bool(row["expires_at"] and row["expires_at"] <= now()),
            "has_unpublished_changes": row["version"] != row["published_version"]}

    def document(owner, document_id):
        row = next((row for row in documents(owner) if row["id"] == document_id), None)
        if row is None:
            raise error(404, "not_found", "知识资料不存在。")
        return row

    def policy(owner):
        row = store().one("SELECT * FROM cs_policies WHERE owner=?", (owner,))
        return {"version": row["version"], **json.loads(row["value"])} if row else {
            "version": 0, "name": "企业客服", "instructions": "礼貌、简洁地回答；信息不足时转交人工。", "document_ids": []}

    def valid_refs(owner, reply):
        current = {row["id"]: row for row in documents(owner, published=True)}
        bound = policy(owner)["document_ids"]
        return all(ref["document_id"] in bound and ref["document_id"] in current and current[ref["document_id"]]["published_version"] == ref["version"]
                   for ref in reply.get("references", []))

    def inquiry(owner, inquiry_id):
        row = store().one("SELECT * FROM cs_inquiries WHERE owner=? AND id=?", (owner, inquiry_id))
        if not row:
            raise error(404, "not_found", "这条咨询不存在。")
        return row

    def public_inquiry(row):
        reply = json.loads(row["latest_reply"]) if row["latest_reply"] else None
        return {key: value for key, value in row.items() if key not in ("owner", "latest_reply")} | {
            "reply": reply, "knowledge_changed": bool(reply and not valid_refs(row["owner"], reply))}

    def save_document(owner, body, document_id=None, source="手工录入"):
        with store().transaction() as db:
            if document_id:
                row = document(owner, document_id)
                if body.expected_version != row["version"]:
                    raise error(409, "version_conflict", "知识资料已更新，请重新读取后保存。")
                version = row["version"] + 1
                db.execute("UPDATE cs_documents SET version=? WHERE id=? AND owner=?", (version, document_id, owner))
            else:
                if body.expected_version != 0:
                    raise error(409, "version_conflict", "新增知识资料的版本不正确。")
                document_id, version = uuid.uuid4().hex, 1
                db.execute("INSERT INTO cs_documents(id,owner,version,created_at) VALUES(?,?,?,?)", (document_id, owner, version, now()))
            db.execute("INSERT INTO cs_document_versions VALUES(?,?,?,?,?,?,?)", (document_id, version,
                body.title, body.content, body.expires_at.isoformat() if body.expires_at else None, source, now()))
        return public_document(document(owner, document_id), content=True)

    @router.get("/status")
    def status(request: Request, auth=Depends(authenticated)):
        with session_lock:
            identity(request, auth)
            return {"mode": "assist", "channels": [{"id": "wechat_desktop", "connected": False,
                "message": "尚未连接微信。可先粘贴客户咨询，生成回复建议。"}], "automatic_reply_available": False,
                "runtime_present": bool(app.state.customer_runtime.node and app.state.customer_runtime.worker.is_file())}

    @router.get("/documents")
    def list_documents(request: Request, auth=Depends(authenticated)):
        with session_lock:
            return {"items": [public_document(row) for row in documents(identity(request, auth))]}

    @router.get("/documents/{document_id}")
    def get_document(document_id: str, request: Request, auth=Depends(authenticated)):
        with session_lock:
            return public_document(document(identity(request, auth), document_id), content=True)

    @router.post("/documents", status_code=201)
    def create_document(body: DocumentInput, request: Request, auth=Depends(authenticated)):
        with session_lock:
            return save_document(identity(request, auth), body)

    @router.put("/documents/{document_id}")
    def update_document(document_id: str, body: DocumentInput, request: Request, auth=Depends(authenticated)):
        with session_lock:
            return save_document(identity(request, auth), body, document_id)

    @router.post("/documents/{document_id}/{action}")
    def publish_document(document_id: str, action: str, body: VersionInput, request: Request, auth=Depends(authenticated)):
        if action not in ("publish", "withdraw"):
            raise error(404, "not_found", "操作不存在。")
        with session_lock, store().transaction() as db:
            owner = identity(request, auth)
            row = document(owner, document_id)
            if row["version"] != body.expected_version:
                raise error(409, "version_conflict", "知识资料已更新，请重新读取后操作。")
            if action == "publish" and row["expires_at"] and row["expires_at"] <= now():
                raise error(400, "knowledge_expired", "资料已过期，请更新有效期后再启用。")
            db.execute("UPDATE cs_documents SET enabled=?,published_version=? WHERE id=? AND owner=?",
                (int(action == "publish"), row["version"] if action == "publish" else row["published_version"], document_id, owner))
            return public_document(document(owner, document_id), content=True)

    @router.post("/imports", status_code=201)
    async def import_document(request: Request, file: UploadFile = File(...), auth=Depends(authenticated)):
        with session_lock:
            owner = identity(request, auth)
        filename = Path(file.filename or "").name
        extension = Path(filename).suffix.lower()
        if extension not in {".pdf", ".docx", ".txt", ".md", ".csv"}:
            raise error(400, "unsupported_document", "请上传 PDF、DOCX、TXT、Markdown 或 CSV；扫描件请先转成文字。")
        folder = app.state.settings.data_dir / "customer-service" / owner / "imports"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / (uuid.uuid4().hex + extension)
        import_id, import_status = uuid.uuid4().hex, "failed"
        with session_lock, store().transaction() as db:
            identity(request, auth)
            db.execute("INSERT INTO cs_import_runs VALUES(?,?,'running')", (import_id, owner))
        try:
            size = 0
            with target.open("xb") as handle:
                while chunk := await file.read(64 * 1024):
                    size += len(chunk)
                    if size > 20 * 1024 * 1024:
                        raise error(400, "document_too_large", "资料超过 20 MB，请拆分后上传。")
                    handle.write(chunk)
            if not size:
                raise error(400, "empty_document", "文件为空，请重新选择。")
            result = await app.state.customer_runtime.result(owner, "extract", filename=str(target))
            if result.get("truncated"):
                raise error(400, "document_truncated", "资料过长，未完整读取，请拆分后上传。")
            if not str(result.get("text", "")).strip():
                raise error(400, "document_empty", "没有读取到文字，扫描件请先转换成文字资料。")
            with session_lock:
                identity(request, auth)
                body = DocumentInput(title=filename[:200], content=result["text"])
                saved = save_document(owner, body, source=filename)
                import_status = "succeeded"
                return {"document": saved, "warnings": result.get("warnings", [])}
        except asyncio.CancelledError:
            import_status = "interrupted"
            raise
        except CustomerRuntimeError as exc:
            messages = {"SCANNED_PDF": "没有读取到文字，扫描件请先转换成文字资料。",
                "ENCRYPTED_PDF": "PDF 已加密，请去除密码后上传。", "INVALID_DOCX": "DOCX 文件无法解析，请重新保存后上传。"}
            raise error(422, "document_parse_failed", messages.get(exc.code, "资料解析未完成，请重新保存或转成文字后上传。")) from None
        finally:
            target.unlink(missing_ok=True)
            await file.close()
            with store().transaction() as db:
                db.execute("UPDATE cs_import_runs SET status=? WHERE id=? AND owner=?", (import_status, import_id, owner))

    @router.get("/policy")
    def get_policy(request: Request, auth=Depends(authenticated)):
        with session_lock:
            return policy(identity(request, auth))

    @router.put("/policy")
    def save_policy(body: PolicyInput, request: Request, auth=Depends(authenticated)):
        with session_lock, store().transaction() as db:
            owner = identity(request, auth)
            if body.expected_version != policy(owner)["version"]:
                raise error(409, "version_conflict", "接待设置已更新，请重新读取后保存。")
            for document_id in body.document_ids:
                document(owner, document_id)
            value = body.model_dump(exclude={"expected_version"})
            value["document_ids"] = list(dict.fromkeys(value["document_ids"]))
            db.execute("INSERT INTO cs_policies VALUES(?,?,?) ON CONFLICT(owner) DO UPDATE SET version=excluded.version,value=excluded.value",
                (owner, body.expected_version+1, json.dumps(value, ensure_ascii=False)))
            return policy(owner)

    @router.get("/inquiries")
    def list_inquiries(request: Request, auth=Depends(authenticated)):
        with session_lock:
            owner = identity(request, auth)
            return {"items": [public_inquiry(row) for row in store().all(
                "SELECT * FROM cs_inquiries WHERE owner=? ORDER BY created_at DESC LIMIT 100", (owner,))]}

    @router.post("/inquiries", status_code=201)
    def create_inquiry(body: InquiryInput, request: Request, auth=Depends(authenticated)):
        with session_lock, store().transaction() as db:
            owner, inquiry_id = identity(request, auth), uuid.uuid4().hex
            db.execute("INSERT INTO cs_inquiries(id,owner,label,incoming,version,created_at) VALUES(?,?,?,?,?,?)",
                (inquiry_id, owner, body.label, body.incoming, 1, now()))
            return public_inquiry(inquiry(owner, inquiry_id))

    @router.get("/inquiries/{inquiry_id}")
    def get_inquiry(inquiry_id: str, request: Request, auth=Depends(authenticated)):
        with session_lock:
            return public_inquiry(inquiry(identity(request, auth), inquiry_id))

    @router.post("/inquiries/{inquiry_id}/reply")
    async def reply(inquiry_id: str, body: ReplyInput, request: Request, auth=Depends(authenticated)):
        with session_lock, store().transaction() as db:
            owner = identity(request, auth)
            item = inquiry(owner, inquiry_id)
            existing = store().one("SELECT * FROM cs_reply_runs WHERE owner=? AND inquiry_id=? AND request_id=?", (owner, inquiry_id, body.request_id))
            if existing:
                if existing["status"] == "succeeded":
                    result = json.loads(existing["result"])
                    if not valid_refs(owner, result):
                        raise error(409, "knowledge_changed", "回复使用的知识已变化，请重新生成。")
                    replayed = public_inquiry(item)
                    replayed["reply"] = result
                    return StreamingResponse(iter([json.dumps({"type": "result", "inquiry": replayed}, ensure_ascii=False)+"\n"]), media_type="application/x-ndjson")
                raise error(409, "reply_already_requested", "这次回复已提交，请查看咨询记录；需要重试时重新生成。")
            if item["version"] != body.expected_version:
                raise error(409, "version_conflict", "咨询记录已更新，请重新读取后操作。")
            if store().one("SELECT id FROM cs_reply_runs WHERE owner=? AND status='running'", (owner,)):
                raise error(409, "reply_busy", "当前回复仍在生成，请完成或停止后重试。")
            chosen = policy(owner)
            docs = [row for row in documents(owner, published=True) if row["id"] in chosen["document_ids"]]
            chunks = knowledge_chunks(docs, item["incoming"])
            run_id = uuid.uuid4().hex
            db.execute("INSERT INTO cs_reply_runs VALUES(?,?,?,?,?,?,?)", (run_id, owner, inquiry_id, body.request_id, "running", None, now()))
            db.execute("UPDATE cs_inquiries SET version=version+1 WHERE id=?", (inquiry_id,))
            config = app.state.local_agent_config(str(auth["user"]["id"]))
            stamp = request.state.auth_session_stamp
            key = "customer-service:" + owner
            reserved = False
            if chunks:
                try:
                    app.state.codebuddy_installer.reserve_agent(app.state.local_agent_busy, key, config.provider)
                    reserved = True
                except (ValueError, RuntimeError) as exc:
                    raise error(409, "agent_busy", str(exc)) from None

        def event(value):
            return json.dumps(value, ensure_ascii=False) + "\n"

        async def stream():
            status_value = "interrupted"
            next_event = None
            iterator = None
            try:
                yield event({"type": "status", "message": "正在查找已启用的企业知识…"})
                answer = {"answer": "目前没有找到足够的企业资料，请补充相关知识或转交人工处理。", "handoff": True, "references": []}
                if chunks:
                    prompt = (render_policy('customer-service.stream.1', None, {'v0': json.dumps({'style': chosen['instructions'], 'question': item['incoming'], 'knowledge': chunks}, ensure_ascii=False)}))
                    yield event({"type": "status", "message": "正在生成回复建议…"})
                    iterator = app.state.customer_runtime.call(owner, "answer", prompt=prompt,
                        provider=config.provider, executable=config.executable, model=config.model).__aiter__()
                    raw = None
                    while True:
                        next_event = asyncio.create_task(anext(iterator))
                        while not next_event.done():
                            await asyncio.wait({next_event}, timeout=0.25)
                            if stamp != app.state.local_agent_session_stamp():
                                raise error(409, "session_changed", "登录状态已变化，本次回复已停止。")
                            if await request.is_disconnected():
                                raise asyncio.CancelledError()
                        try:
                            result = next_event.result()
                        except StopAsyncIteration:
                            break
                        finally:
                            next_event = None
                        if result["type"] == "error":
                            raise CustomerRuntimeError(result.get("code", "customer_runtime_failed"))
                        if result["type"] == "progress":
                            yield event({"type": "progress", "message": "正在生成回复建议…"})
                        if result["type"] == "result":
                            raw = result["result"]["text"]
                    answer = validate_reply(raw or "", chunks)
                # Recheck disabled accounts and the exact login before saving late results.
                await asyncio.to_thread(authenticated, request)
                with session_lock, store().transaction() as db:
                    if stamp != app.state.local_agent_session_stamp():
                        raise error(409, "session_changed", "登录状态已变化，本次回复已停止。")
                    current_policy = policy(owner)
                    current_docs = {row["id"]: row for row in documents(owner, published=True)}
                    if current_policy["version"] != chosen["version"] or any(
                        chunk["document_id"] not in current_docs or current_docs[chunk["document_id"]]["published_version"] != chunk["version"] for chunk in chunks):
                        raise error(409, "knowledge_changed", "企业知识或接待设置已更新，请重新生成回复。")
                    answer["created_at"] = now()
                    encoded = json.dumps(answer, ensure_ascii=False)
                    db.execute("UPDATE cs_inquiries SET latest_reply=? WHERE id=? AND owner=?", (encoded, inquiry_id, owner))
                    db.execute("UPDATE cs_reply_runs SET status='succeeded',result=? WHERE id=?", (encoded, run_id))
                    status_value = "succeeded"
                    final = public_inquiry(inquiry(owner, inquiry_id))
                yield event({"type": "result", "inquiry": final})
            except asyncio.CancelledError:
                raise
            except (ValueError, TypeError, KeyError) as exc:
                status_value = "failed"
                reason = str(exc.args[0]) if exc.args else "format"
                code = "reply_invalid_" + reason if reason in {"format", "answer", "references", "source", "quote", "ungrounded"} else "reply_invalid_format"
                yield event({"type": "error", "code": code, "message": "回复依据未通过核对，请转交人工或重新生成。"})
            except Exception as exc:
                status_value = "interrupted" if isinstance(exc, error) and exc.code == "session_changed" else "failed"
                yield event({"type": "error", "code": exc.code if isinstance(exc, (error, CustomerRuntimeError)) else "reply_failed", "message": exc.message if isinstance(exc, error) else str(exc) if isinstance(exc, CustomerRuntimeError) else "回复未完成，原咨询和已保存回复均保留，请重试。"})
            finally:
                if next_event is not None:
                    next_event.cancel()
                    await asyncio.gather(next_event, return_exceptions=True)
                if iterator is not None:
                    await iterator.aclose()
                if reserved:
                    app.state.codebuddy_installer.release_agent(app.state.local_agent_busy, key)
                if status_value != "succeeded":
                    with store().transaction() as db:
                        db.execute("UPDATE cs_reply_runs SET status=? WHERE id=?", (status_value, run_id))
        return StreamingResponse(stream(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})

    def native_documents(owner):
        active = {row["id"]: row for row in documents(owner, published=True)}
        return [{**public_document(row, content=True), "published_content": active.get(row["id"], {}).get("content", "")}
                for row in documents(owner)]

    def native_withdraw(owner, document_id):
        document(owner, document_id)
        with store().transaction() as db:
            db.execute("UPDATE cs_documents SET enabled=0 WHERE id=? AND owner=?", (document_id, owner))

    def reply_sources(request, auth, question):
        return knowledge_chunks(documents(identity(request, auth), published=True), question)

    app.state.customer_knowledge = {"reply_sources":reply_sources, "native_documents": native_documents, "save": save_document, "withdraw": native_withdraw}
    return router
