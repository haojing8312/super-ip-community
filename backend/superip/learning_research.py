"""Deterministic research aids: auditable quotes, missing-aware account metrics.

Analytical ideas informed by cheat-on-content, social-account-doctor and
blogger-distiller; independently implemented for the workbench's frozen runs.
See docs/research/learning-skills-20261006.md for pinned upstream references.
"""
from __future__ import annotations

import hashlib
import math
import re
import statistics

from .learning_catalog import plan_samples


def merge_limitations(model_notes, system_notes):
    """Keep detailed model observations; do not append generic repeats of them."""
    notes = list(dict.fromkeys(model_notes))
    def category(note):
        if ("样本" in note or "口播" in note) and any(word in note for word in ("目标", "覆盖不足", "覆盖度")):
            return "coverage"
        if "归属" in note and any(word in note for word in ("未核实", "未自动核验", "未核验")):
            return "ownership"
        if ("复用" in note or "缓存" in note) and "样本" in note:
            return "cached"
        if ("ASR" in note or "语音识别" in note) and "误差" in note:
            return "asr"
        return None
    observed = {category(note) for note in notes} - {None}
    for note in system_notes:
        key = category(note)
        if note not in notes and (key is None or key not in observed):
            notes.append(note)
            if key:
                observed.add(key)
    return notes


def evidence_bank(samples, *, per_sample=12):
    """Quote IDs bind to the exact sample content and offsets, including ASR."""
    bank = []
    for sample in samples[:20]:
        text, sample_id = sample.get("text", ""), sample.get("id")
        if not isinstance(text, str) or not isinstance(sample_id, str) or not text.strip():
            continue
        text = text[:60000]
        spans, start = [], 0
        # Preserve punctuation, whitespace and offsets; do not rewrite excerpts.
        for match in re.finditer(r"[。！？!?；;\n]+|$", text):
            end = match.end()
            if end <= start:
                continue
            while end - start > 240:
                spans.append((start, start + 220))
                start += 220
            if text[start:end].strip():
                spans.append((start, end))
            start = end
        if not spans:
            continue
        count = min(per_sample, len(spans))
        selected = sorted({round(index * (len(spans) - 1) / max(1, count - 1)) for index in range(count)})
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        for index in selected:
            begin, end = spans[index]
            quote_id = "q_" + hashlib.sha256(f"{sample_id}:{digest}:{begin}:{end}".encode()).hexdigest()[:20]
            bank.append({"quote_id": quote_id, "sample_id": sample_id, "excerpt": text[begin:end],
                         "start": begin, "end": end, "source_sha256": digest})
    return bank


def resolve_findings(findings, samples):
    """Expand quote IDs, rejecting invented IDs or contradictory explicit text."""
    bank = {item["quote_id"]: item for item in evidence_bank(samples)}
    resolved = []
    for index, finding in enumerate(findings):
        quote_id = finding.get("quote_id")
        if quote_id:
            quote = bank.get(quote_id)
            if quote is None:
                raise ValueError(f"findings[{index}].quote_id 不属于本轮证据，请重新读取 context.evidence_bank")
            if (finding.get("sample_id") and finding["sample_id"] != quote["sample_id"]
                    or finding.get("excerpt") and finding["excerpt"] != quote["excerpt"]):
                raise ValueError(f"findings[{index}] 的引用编号与显式原文不一致")
            resolved.append({"sample_id": quote["sample_id"], "excerpt": quote["excerpt"],
                             "observation": finding["observation"]})
        else:
            resolved.append({key: finding[key] for key in ("sample_id", "excerpt", "observation")})
    return resolved


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def metric_brief(items):
    rows = []
    for item in items[:30]:
        metrics = item.get("metrics", {})
        metrics = {key: _number(metrics.get(key)) for key in ("views", "likes", "comments", "shares", "saves")}
        interactions = [metrics[key] for key in ("likes", "comments", "shares", "saves")]
        rate = (sum(interactions) / metrics["views"] if metrics["views"] and
                all(value is not None for value in interactions) else None)
        rows.append({"id": item["id"], "metrics": metrics, "interaction_rate": rate})
    likes = [row["metrics"]["likes"] for row in rows if row["metrics"]["likes"] is not None]
    median = statistics.median(likes) if likes else None
    for row in rows:
        value = row["metrics"]["likes"]
        row["likes_vs_pool_median"] = round(value / median, 4) if value is not None and median else None
    return {"pool_count": len(rows), "likes_observed_count": len(likes), "median_likes": median,
            "comparison_available": len(likes) >= 6, "items": rows,
            "limitations": ["未知指标保留为空，不按零处理；没有播放量或分子缺项时不计算互动率。",
                            "仅描述当前账号候选池；不同发布时间、主题和样本选择可能影响互动，不能据此推断算法或因果。"]}


def research_packet(run):
    samples = run.get("samples", [])
    catalog = run.get("source_catalog") or {}
    items = catalog.get("items", [])
    return {"evidence_bank": evidence_bank(samples),
            "sampling_plan": plan_samples(items, 5 if (run.get("brain_snapshot") or {}).get("mode") == "deep" else 3),
            "metrics": metric_brief(items),
            "quality_contract": {
                "subject": "仅分析对标账号：行业领域、内容受众、产品/服务与变现线索、人设定位。无需用户自身业务信息。",
                "account_profile": "每项写conclusion、certainty(observed/inferred/unknown)、source_refs；所有引用样本要有finding。没有产品证据时写未观察到，不补造。",
                "cross_sample_claim_min_sources": 2,
                "single_sample_conclusions": "只能写单作品观察或待验证假设",
                "audience_inference": "内容面向的受众是假设，不等于平台粉丝画像",
                "causal_claims": "观察相关性不能证明涨粉、成交或推荐算法机制",
                "missing_modalities": "只有转写时不能判断画面、音色、封面、完播或评论态度",
                "adaptation": "本阶段只提炼对标账号方法与同领域选题方向；迁移到用户业务属于后续写稿，不将用户业务为空列为本轮问题。",
                "title_and_hook_check": "用户没提供同样经历时，标题/开头也不能用第一人称宣称作者的收入或成果；改成问题或方法，不能只在limitations中免责",
            }}
