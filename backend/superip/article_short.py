"""Owned article images for the verified 605 short-video template."""
import json
from .media_runner import MediaFailure

TEMPLATE = "tpl.motiongit-605.r1097p1c2"
REVISION = "43062277ad620994f802e646167bf4c2a2c618aa5f6f0be31bd87f0a7dab131a"
LONG_AFTER_SECONDS = 120
UNSUPPORTED = "指定画面只适用于当前文章讲解稿和这一版「现代图文 · 口播讲解」模板。"


def article_context(db, user, creation_id):
    if not creation_id:
        return None
    row = db.execute("SELECT value FROM creations WHERE id=? AND user_id=?", (creation_id, user)).fetchone()
    if not row:
        return None
    origin = next((item["article_source"] for item in json.loads(row["value"]).get("materials", [])
                   if isinstance(item.get("article_source"), dict)), None)
    if not origin:
        return None
    article = db.execute("SELECT value FROM article_sources WHERE id=? AND user_id=?", (origin["id"], user)).fetchone()
    snapshot = json.loads(article["value"]).get("snapshot") if article else None
    if not snapshot or snapshot.get("sha256") != origin["sha256"]:
        return None
    images = {}
    for media in snapshot.get("media", []):
        ref = media.get("material")
        if media["kind"] != "image" or not ref or ref["id"] in images:
            continue
        current = db.execute("SELECT id,version,name FROM material_items WHERE id=? AND user_id=?",
                             (ref["id"], user)).fetchone()
        if current and current["version"] == ref["version"]:
            images[ref["id"]] = dict(current)
    return {"id": origin["id"], "sha256": origin["sha256"], "title": snapshot["title"],
            "url": origin["url"], "images": list(images.values())}


def freeze_article(app, db, user, creation, effects, materials, required):
    """Freeze one input set and remember which images must be visible on delivery."""
    from .material_library import freeze_materials
    pinned = len(effects) == 1 and effects[0].get("id") == TEMPLATE and effects[0].get("revision") == REVISION
    article = article_context(db, user, creation.get("id")) if pinned else None
    if required and not article:
        raise MediaFailure("article_pictures_unsupported", UNSUPPORTED)
    if not article:
        return None
    refs = {item["id"]: {"id": item["id"], "version": item["version"]} for item in article["images"]}
    if len(required) != len(set(required)) or not set(required) <= refs.keys():
        raise MediaFailure("article_picture_changed", "指定的原文图片已变化或已移除，请核对原文后重新选择。")
    selected = materials or []
    seen = {item["id"] for item in selected}
    combined = [*selected, *(refs[identifier] for identifier in required if identifier not in seen)]
    body = creation.get("body", "")
    frozen = freeze_materials(app, db, user, combined, body)
    already_frozen = {item["id"] for item in frozen}
    for identifier, ref in refs.items():
        if identifier in already_frozen:
            continue
        try:
            frozen.extend(freeze_materials(app, db, user, [ref], body))
        except MediaFailure as exc:
            if exc.code not in {"material_missing", "material_changed", "material_not_ready"}:
                raise
    for item in frozen:
        if item["id"] in refs:
            item["article_usage"] = "required" if item["id"] in required else "candidate"
            if item["id"] in required and (item["kind"] != "image" or item["version"] != refs[item["id"]]["version"]):
                raise MediaFailure("article_picture_changed", "指定的原文图片已变化，请重新选择。")
    return {key: article[key] for key in ("id", "sha256", "title", "url")}, frozen
