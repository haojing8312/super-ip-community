"""Task-scoped rewrite intent; saved business settings never imply adaptation."""
from .ai_policies import render_policy
import json
from .text_script import SIMPLIFIED_PROMPT
from typing import Literal

RewriteMode = Literal["preserve", "persona", "business"]
RewriteModelPolicy = Literal["fast", "configured"]
FAST_REWRITE_MODEL = "glm-5.3-flash"
REWRITE_POLICY_VERSION = "single-pass-rewrite-v1"
REWRITE_POLICY_REVISION = "single-pass-v1"
PROFILE_FIELDS = ("display_name", "background", "business", "audience", "positioning",
                  "voice", "boundaries", "evidence", "goals", "columns")


def rewrite_length_policy(target: int, *, priority=False) -> dict:
    return {"target": target,
            "guidance": ("优先按目标篇幅改写，保留核心意思和事实；不硬截断、不因字数偏差自动重写或拒收。" if priority else
                         "字数仅作改写参考，优先保留完整文案；不因偏离目标而截断、反复改写或拒收。")}


def rewrite_outline_prompt() -> str:
    return (
        render_policy('rewrite-policy.rewrite-outline-prompt.1', None, {'v0': SIMPLIFIED_PROMPT})
    )


def legacy_rewrite_prompt() -> str:
    return (
        render_policy('rewrite-policy.legacy-rewrite-prompt.1', None, {'v0': SIMPLIFIED_PROMPT})
    )


def rewrite_prompt() -> str:
    return (
        render_policy('rewrite-policy.rewrite-prompt.1', None, {'v0': SIMPLIFIED_PROMPT})
    )


def rewrite_review_prompt() -> str:
    return (
        render_policy('rewrite-policy.rewrite-review-prompt.1', None, {'v0': SIMPLIFIED_PROMPT})
    )


def meaning_review_prompt() -> str:
    return (
        render_policy('rewrite-policy.meaning-review-prompt.1', None, {'v0': SIMPLIFIED_PROMPT})
    )


def get_policy_snapshot(app):
    from .ai_policies import capture
    managed = capture()["entries"].get("rewrite-policy.rewrite-prompt.1")
    if managed and managed["version"] > 0:
        return {"version": "single-pass-rewrite-v1", "revision": str(managed["version"]),
                "prompt": rewrite_prompt(), "model": managed["model"], "outline_prompt": "", "review_prompt": "",
                "distribution": {"revision": managed["version"], "source": "ai-policy-v1"}}
    manager = getattr(app.state, "feature_updates", None)
    active = manager.policy_snapshot() if manager is not None else None
    if active is not None:
        return active
    from pathlib import Path
    import hashlib
    import sys
    from .feature_trust import FeatureError, validate_policy
    from . import __version__
    source = (Path(sys._MEIPASS) / "policies/rewrite.json" if getattr(sys, "frozen", False)
              else Path(__file__).resolve().parents[2] / "integrations/policies/rewrite.json")
    try:
        if source.stat().st_size > 2 * 1024 * 1024:
            return None
        raw = source.read_bytes()
        value = validate_policy(raw)
    except (OSError, ValueError, FeatureError):
        return None
    return {"version": value["semantics"], "prompt": value["prompt"],
            "outline_prompt": value["outline_prompt"], "review_prompt": value["review_prompt"],
            **({"review_execution": "semantic", "review_model": "hy3"} if value["review_prompt"] else {}),
            "distribution": {"sequence": 0, "revision": value["revision"], "host_version": __version__,
                             "sha256": hashlib.sha256(raw).hexdigest(), "baseline": True}}


def capture_rewrite(db, user, mode, error, expected_profile_version=None, *, policy_snapshot=None):
    """Read only the caller's confirmed profile; drafts and suggestions stay out."""
    from .creator import current_profile
    profile = current_profile(db, user) if mode in {"persona", "business"} else None
    if mode == "persona" and not profile:
        raise error(409, "profile_required", "请先保存我的人设，或选择保留原意改写。")
    if expected_profile_version is not None and (profile or {}).get("version", 0) != expected_profile_version:
        raise error(409, "profile_version_conflict", "我的人设已更新，请重新读取后再开始改写。")
    if profile:
        profile = {"version": profile["version"], "fields": {
            key: profile["fields"].get(key, "") for key in PROFILE_FIELDS}}
    return {"owner_id": str(user), "mode": mode, "profile": profile,
            "policy": policy_snapshot or {"version": REWRITE_POLICY_VERSION, "revision": REWRITE_POLICY_REVISION, "prompt": rewrite_prompt(),
                       "outline_prompt": "", "review_prompt": ""}}


def text_request(context: dict) -> str:
    template = context.get("prompt_template_snapshot") or {}
    data = {"mode": context["rewrite_mode"], "source": context["selected_text"]["text"],
            "target_words": (context.get("length_policy") or {}).get("target"),
            "style": template.get("content") or context["inputs"].get("style", ""),
            "requirements": context["inputs"].get("style", ""),
            "source_owner": "user" if context.get("source_is_user_script") else "reference"}
    if context["rewrite_mode"] == "business":
        data["business"] = {key: context["inputs"].get(key, "") for key in ("product", "selling_points", "audience")}
    if context["rewrite_mode"] in {"persona", "business"}:
        data["profile"] = context.get("profile")
        data["audience"] = context["inputs"].get("audience", "")
    if context.get("rewrite_policy_version") == REWRITE_POLICY_VERSION:
        from .text_length import count_text
        data["source_words"] = count_text(data["source"])
        data["target_words"] = data["target_words"] or data["source_words"]
        data["length_intent"] = rewrite_length_intent(data["target_words"], data["source_words"])
        # The complete source and explicit instructions travel together in one
        # request. There is no model-generated plan or Python semantic gate.
        data["length_intent"].pop("planning", None)
        if context["rewrite_mode"] == "persona" and data.get("profile"):
            data["profile"] = {"version": data["profile"]["version"], "fields": {
                key: data["profile"]["fields"].get(key, "") for key in ("positioning", "voice", "audience", "boundaries")}}
        return json.dumps(data, ensure_ascii=False)
    if context.get("rewrite_policy_version") == "natural-persona-v3":
        data["output_contract"] = {
            "facts": "只使用已给出的事实。不新增原文没有的省时数字、返工降幅或效果保证；不写花几分钟省几天这类修辞。",
            "identity": "资料姓名不代表要求自我介绍。参考来源不自动添加用户的我是、我叫或关注引导。",
            "proper_names": "保留论述相关第三方姓名的完整原词，不只写姓氏或简称；清理原主播引流不等于删改第三方专名。",
            "topic": "人设影响受众视角和表达，不能把无关主题变成另一类话题。",
        }
    if context.get("rewrite_policy_version") == "light-rewrite-v4":
        from .text_length import count_text
        data["source_words"] = count_text(data["source"])
        data["editing_scope"] = "轻度润色，保持原顺序和信息密度；参考原文字数，不补例子、解释或总结。保留原有自我介绍和姓名供用户编辑。"
    if context.get("rewrite_policy_version") in {"meaning-rewrite-v5", "meaning-rewrite-v6", "meaning-rewrite-v7", "meaning-rewrite-v8", "meaning-rewrite-v9", "meaning-rewrite-v10", "meaning-rewrite-v11", "meaning-rewrite-v12"}:
        from .text_length import count_text
        data["source_words"] = count_text(data["source"])
        data["editing_scope"] = "保意重写：理解意群后重组主体句式和局部讲述顺序，保留事实与信息密度。原有身份介绍和引导句段保留。字数只作参考。"
    if context.get("rewrite_policy_version") in {"meaning-rewrite-v8", "meaning-rewrite-v9", "meaning-rewrite-v10", "meaning-rewrite-v11", "meaning-rewrite-v12"} and context["rewrite_mode"] == "persona" and data.get("profile"):
        # Keep the full confirmed profile in the task snapshot. The model only
        # needs voice/audience, not a second speaker's biography or business plan.
        data["profile"] = {"version": data["profile"]["version"], "fields": {
            key: data["profile"]["fields"].get(key, "") for key in ("positioning", "voice", "audience", "boundaries")}}
    if str(context.get("rewrite_policy_revision", "")).startswith("length-priority-"):
        data["length_intent"] = rewrite_length_intent(data["target_words"], data["source_words"])
        data["editing_scope"] = "按目标篇幅重写，保留核心意思与事实；短稿提炼核心，长稿解释已有内容，不编造新事实。"
        if context.get("rewrite_policy_revision") in {"length-priority-v6", "length-priority-v7"}:
            data["sectioned_length"] = True
        if context.get("rewrite_policy_revision") == "length-priority-v7":
            data["remaining_length_budget"] = True
    return json.dumps(data, ensure_ascii=False)


def rewrite_length_intent(target: int, source: int) -> dict:
    """Planning guidance only. Never an output gate, retry trigger or truncation."""
    paragraphs = max(1, (target + 349) // 350)
    mode = "缩短提炼" if target < source * .8 else "展开讲清" if target > source * 1.2 else "保持大致篇幅"
    points = max(1, min(10, (target + 99) // 100))
    planning = (f"这是缩写任务。points最多{points}条，每条一句完整短句，全部points合计约{max(1, target//2)}字。"
                "把相近阶段归组，保留核心意思和必要事实，舍去次要例证和重复提醒；不要把原文每一项细节塞进清单。"
                if mode == "缩短提炼" else "整理已有观点、事实、条件与操作关系，保留足够内容供目标篇幅展开，不新增事实。")
    return {"mode": mode, "target_words": target, "paragraphs": paragraphs,
            "planning": planning,
            "guidance": f"请写约{target}字的完整中文正文，可安排{paragraphs}段、每段约{round(target/paragraphs)}字。"
            f"写作时争取落在{max(1, round(target*.9))}至{round(target*1.1)}字附近，不要明显超出或不足。"
            "字数包含标点、英文和数字，不计空白。这是本次主要篇幅要求，不能用原文字数替代。"
            "缩短时提炼核心，不逐条塞入所有枝节；展开时按段充分解释已有信息，不只写摘要。"
            "每段都用自然完整的句子；不硬截断、不捏造事实，也不循环生成。"}


def context_for_mode(context: dict, mode: str) -> dict:
    """Project/run retain original settings; only the model view is narrowed."""
    context["rewrite_mode"] = mode
    # Older runs can contain strict bounds; the model only receives a reference
    # target, and saving no longer enforces those historical bounds.
    policy = context.get("length_policy")
    if policy:
        context["length_policy"] = rewrite_length_policy(policy["target"], priority=context.get("rewrite_policy_version") == REWRITE_POLICY_VERSION or str(context.get("rewrite_policy_revision", "")).startswith("length-priority-"))
    if mode != "business":
        if mode == "preserve":
            context["profile"] = None
        context["current_draft"] = None
        context["inputs"] = {key: value for key, value in context["inputs"].items()
                             if key in (("style", "target_seconds", "audience") if mode == "persona" else ("style", "target_seconds"))}
    return context
