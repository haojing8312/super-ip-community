"""Bounded candidate search around ADu's unmodified native timing validator.

Mechanical feasibility is not semantic approval. This module never changes
audio, source code, measured timestamps, or native timing tolerances.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import hashlib
import itertools
import json
import math
from pathlib import Path
import sys


def evidence(rows):
    """Exact text spans at measured word granularity, or whole unaligned rows."""
    text = "".join(row["text"] for row in rows)
    digest = hashlib.sha256(text.encode()).hexdigest()
    units, offset = [], 0
    for row in rows:
        raw = row["text"]
        words, spans, cursor = row.get("words", []), [], 0
        for word in words:
            token = word["text"].strip()
            found = raw.find(token, cursor) if token else -1
            if found < 0:
                spans = []; break
            end = found + len(token)
            spans.append((cursor, end, word["start"], word["end"]))
            cursor = end
        if spans:
            first, _, start, end = spans[-1]
            spans[-1] = (first, len(raw), start, end)
        else:
            spans = [(0, len(raw), row["start"], row["end"])]
        for left, right, start, end in spans:
            a, b = offset + left, offset + right
            units.append({"id": f"{digest[:16]}:{a}:{b}", "start": a, "end": b, "text": text[a:b],
                          "time": {"clock": "edited-narration", "start": start, "end": end},
                          "timing": "model-word" if words and len(spans) > 1 else "sentence"})
        offset += len(raw)
    return {"schema": "adu-content-evidence/1", "text": text, "textSha256": digest,
            "sourceKind": "exact-text-spans-with-measured-timing", "units": units}


def _boundary_penalty(frame, rows, fps):
    at = frame / fps
    if frame == 0: return 0
    for row in rows:
        if abs(at - row["start"]) <= .04 or abs(at - row["end"]) <= .04: return 0
        if row["start"] < at < row["end"]:
            words = row.get("words", [])
            for word in words:
                if word["start"] + .035 < at < word["end"] - .035: return 40
            # A measured pause is preferable to adjacent syllable onsets.
            if any(left["end"] <= at <= right["start"] and right["start"] - left["end"] >= .12
                   for left, right in zip(words, words[1:])): return 1
            return 8
    return 0


def measured_anchors(rows, native, fps, total_frames):
    """Visual event candidates, with immutable measured speech intervals.

    A frame selected inside a measured word is an authored visual trigger,
    never a claimed newly measured word onset. Sentence-only input gets its
    measured onset only; no word interval is invented from a sentence span.
    """
    by_frame, representatives, words = defaultdict(list), [], []
    for row in rows:
        if not row.get("words"):
            point = {"text": row["text"], "start": row["start"], "end": row["end"],
                     "line": row["id"], "sentence": row["text"], "anchor_kind": "measured-sentence-onset",
                     "chosen_at": row["start"], "chosen_frame": native.frame_of(row["start"], fps, "sentence")}
            by_frame[point["chosen_frame"]].append(point)
            representatives.append(point)
            continue
        for original in row["words"]:
            word = {**original, "line": row["id"], "sentence": row["text"]}
            words.append(word)
            onset_frame = native.frame_of(word["start"], fps, "word")
            onset = {**word, "anchor_kind": "measured-word-onset", "chosen_at": word["start"], "chosen_frame": onset_frame}
            by_frame[onset_frame].append(onset)
            representatives.append(onset)
            end_frame = native.frame_of(word["end"], fps, "word end")
            if end_frame < total_frames:
                ending = {**word, "anchor_kind": "measured-word-end", "chosen_at": word["end"], "chosen_frame": end_frame}
                by_frame[end_frame].append(ending)
                representatives.append(ending)
            left = max(0, math.ceil(word["start"] * fps - 1e-9))
            right = min(total_frames - 1, math.ceil(word["end"] * fps - 1e-9) - 1)
            for frame in range(left, right + 1):
                if frame == onset_frame: continue
                point = {**word, "anchor_kind": "within-measured-word", "chosen_at": frame / fps, "chosen_frame": frame}
                by_frame[frame].append(point)
                if frame in {left, right, (left + right) // 2}:
                    representatives.append(point)
    return words, by_frame, representatives


def _nearby(by_frame, expected):
    # Prioritize the exact protected-window frame. Nearby alternatives retain
    # native's own rounding tolerance and are still checked by timed_scene.
    return [word for frame in (expected, expected - 1, expected + 1, expected - 2, expected + 2)
            for word in by_frame.get(frame, [])][:5]


def _hold_vectors(scene, source_index, rows, words, by_frame, start, end, native, fps, source_fps, budget):
    """Vary only holds between protected native windows, never their speed."""
    cues = sorted(scene.get("cues", []), key=lambda cue: cue["at"])
    values = [{"id": cue["id"], "sourceAt": cue["at"]} for cue in cues]
    windows = native.motion_windows(scene, scene["source"]["start"], scene["source"]["end"], values, source_fps)
    grouped, assigned = [], set()
    for window in windows:
        group = [cue for cue in cues if window["start"] - 1e-8 <= cue["at"] <= window["end"] + 1e-8]
        if group:
            grouped.append((window, group)); assigned.update(cue["id"] for cue in group)
    grouped.extend((None, [cue]) for cue in cues if cue["id"] not in assigned)
    if not any(window is None or window["start"] > scene["source"]["start"] + 1e-8
               and window["end"] < scene["source"]["end"] - 1e-8 for window, _ in grouped):
        return
    grouped.sort(key=lambda item: item[1][0]["at"])
    domains = []
    for window, group in grouped:
        first = group[0]
        if window is not None and abs(window["start"] - scene["source"]["start"]) < 1e-8:
            anchor = start + native.frame_of(first["at"], fps, "cue") - native.frame_of(scene["source"]["start"], fps, "start")
            first_words = _nearby(by_frame, anchor)
        elif window is not None and abs(window["end"] - scene["source"]["end"]) < 1e-8:
            anchor = end + native.frame_of(first["at"], fps, "cue") - native.frame_of(scene["source"]["end"], fps, "end")
            first_words = _nearby(by_frame, anchor)
        else:
            first_words = [word for word in words if start <= word["chosen_frame"] < end]
        variants = []
        for first_word in first_words:
            first_frame = first_word["chosen_frame"]
            candidates = [[first_word]]
            for cue in group[1:]:
                expected = first_frame + native.frame_of(cue["at"], fps, "cue") - native.frame_of(first["at"], fps, "first cue")
                candidates.append(_nearby(by_frame, expected))
            for selected in itertools.islice(itertools.product(*candidates), 64):
                variants.append({cue["id"]: word for cue, word in zip(group, selected)})
        if not variants: return
        domains.append(variants)
    accepted = 0
    for groups in itertools.product(*domains):
        if budget[0] <= 0: return
        budget[0] -= 1
        selected = {key: word for group in groups for key, word in group.items()}
        times = [selected[cue["id"]]["chosen_at"] for cue in cues]
        if any(a >= b for a, b in zip(times, times[1:])): continue
        target = {"cues": {key: {"at": word["chosen_at"]} for key, word in selected.items()}}
        try: checked = native.timed_scene(scene, target, source_index, start, end, fps, source_fps, rows, {}, [])
        except (ValueError, native.AdaptError): continue
        yield {"start": start, "end": end, "source_index": source_index, "scene_id": scene["id"],
               "target": target, "cue_words": selected, "hold_search": True}
        accepted += 1
        if accepted >= 256: return


def solve(manifest, profile, rows, total_frames, native, *, fps=60, max_paths=8, max_bases=1200):
    """Search nominal 1x cue vectors, then test every proposed span natively.

    It deliberately reports bounded search: multi-window alternative hold
    placements are not claimed to be exhaustively enumerated.
    """
    source_fps = manifest.get("fps", 60)
    words, by_frame, representatives = measured_anchors(rows, native, fps, total_frames)
    contracts = {item["sceneId"]: item for item in profile["scenes"]}
    bases, attempts, truncated = [], 0, False
    per_scene_limit = max(48, max_bases // max(1, len(manifest["scenes"])))
    for source_index, scene in enumerate(manifest["scenes"]):
        if scene["id"] not in contracts: continue
        cues = sorted(scene.get("cues", []), key=lambda cue: cue["at"])
        if not cues: continue
        origin = native.frame_of(scene["source"]["start"], fps, "source start")
        offsets = [native.frame_of(cue["at"], fps, "source cue") - origin for cue in cues]
        starts = {0}
        # Intersections change at shifted interval boundaries. Midpoints and
        # measured onsets provide bounded interior alternatives as well.
        for point in representatives:
            for offset in offsets:
                starts.update(point["chosen_frame"] - offset + delta for delta in (-1, 0, 1))
        starts = [start for start in starts if 0 <= start and start + scene.get("minFrames", 1) <= total_frames]
        # Distribute the bounded quota over the whole episode, rather than
        # exhausting it on the opening seconds of the first template group.
        buckets = defaultdict(list)
        for start in starts: buckets[min(23, start * 24 // max(1, total_frames))].append(start)
        for bucket in buckets.values(): bucket.sort(key=lambda frame: (_boundary_penalty(frame, rows, fps), frame))
        ordered = [0] if 0 in starts else []
        for rank in range(max((len(bucket) for bucket in buckets.values()), default=0)):
            ordered.extend(bucket[rank] for _, bucket in sorted(buckets.items()) if rank < len(bucket) and bucket[rank] != 0)
        scene_bases = 0
        for start in ordered:
            if start < 0 or start + scene.get("minFrames", 1) > total_frames: continue
            domains = [_nearby(by_frame, start + offset) for offset in offsets]
            if any(not domain for domain in domains): continue
            for selected in itertools.islice(itertools.product(*domains), 128):
                target = {"cues": {cue["id"]: {"at": word["chosen_at"]} for cue, word in zip(cues, selected)}}
                attempts += 1
                try:
                    native.timed_scene(scene, target, source_index, start, start + scene["minFrames"],
                                       fps, source_fps, rows, {}, [])
                except (ValueError, native.AdaptError): continue
                bases.append({"start": start, "source_index": source_index, "scene_id": scene["id"],
                              "target": target, "cue_words": {cue["id"]: word for cue, word in zip(cues, selected)}})
                scene_bases += 1
                break
            if scene_bases >= per_scene_limit:
                truncated = True; break
    hold_budget = [20000]
    meaningful = {0, total_frames}
    meaningful.update(native.frame_of(row[key], fps, "sentence boundary") for row in rows for key in ("start", "end"))
    meaningful.update(native.frame_of((left["end"] + right["start"]) / 2, fps, "measured pause")
                      for left, right in zip(words, words[1:]) if right["start"] - left["end"] >= .12)
    meaningful = sorted(frame for frame in meaningful if 0 <= frame <= total_frames)
    spans = [(0, total_frames)] + [(start, end) for start in meaningful for end in meaningful
                                  if start < end and (start == 0 or end == total_frames) and (start, end) != (0, total_frames)]
    for source_index, scene in enumerate(manifest["scenes"]):
        if scene["id"] not in contracts: continue
        normal = native.frame_of(scene["source"]["end"] - scene["source"]["start"], fps, "duration")
        for start, end in spans:
            if not scene["minFrames"] <= end - start <= normal + scene.get("maxHoldFrames", total_frames): continue
            if native.following_tail_issue(scene, end, total_frames, fps, source_fps, "candidate"): continue
            bases.extend(_hold_vectors(scene, source_index, rows, representatives, by_frame, start, end, native, fps, source_fps, hold_budget))
            if hold_budget[0] <= 0: break
        if hold_budget[0] <= 0: break
    starts = sorted({base["start"] for base in bases} | {base["end"] for base in bases if "end" in base} | {total_frames})
    grouped = defaultdict(list)
    for base in bases: grouped[base["start"]].append(base)
    paths = {0: [(0.0, [])]}
    edges = {}
    for start in starts:
        if start not in paths: continue
        for base in grouped[start]:
            scene = manifest["scenes"][base["source_index"]]
            contract = contracts[scene["id"]]
            natural_length = native.frame_of(scene["source"]["end"] - scene["source"]["start"], fps, "source duration")
            for end in starts:
                if "end" in base and end != base["end"]: continue
                if end <= start or end - start < scene["minFrames"]: continue
                if end - start > natural_length + scene.get("maxHoldFrames", total_frames): continue
                if native.following_tail_issue(scene, end, total_frames, fps, source_fps, "candidate"): continue
                try:
                    checked = native.timed_scene(scene, base["target"], base["source_index"], start, end,
                                                 fps, source_fps, rows, {}, [])
                except (ValueError, native.AdaptError): continue
                key = json.dumps([scene["id"], start, end, base["target"]], sort_keys=True)
                identifier = "c-" + hashlib.sha256(key.encode()).hexdigest()[:12]
                edge = {"id": identifier, "scene_id": scene["id"], "start_frame": start, "end_frame": end,
                        "cues": base["target"]["cues"], "cue_words": base["cue_words"],
                        "native_windows": checked["motionWindows"], "mechanical_only": True}
                edges[identifier] = edge
                for cost, path in list(paths[start]):
                    previous = edges[path[-1]]["scene_id"] if path else None
                    entry = contract.get("entry", {})
                    if entry.get("requiresPrevious") and previous not in entry["requiresPrevious"]: continue
                    if previous:
                        nexts = contracts[previous].get("exit", {}).get("requiresNext", [])
                        if nexts and scene["id"] not in nexts: continue
                    elif entry.get("mode") not in {"independent", "native-transition"}: continue
                    if end == total_frames and contract.get("exit", {}).get("requiresNext"): continue
                    score = cost + 3 + _boundary_penalty(start, rows, fps)
                    score += (10 if previous == scene["id"] else 0) + max(0, end - start - natural_length) / fps * .2
                    next_path = path + [identifier]
                    existing = paths.setdefault(end, [])
                    if any(item[1] == next_path for item in existing): continue
                    existing.append((score, next_path))
                    existing.sort(key=lambda item: (item[0], len(item[1]), item[1]))
                    del existing[24:]
    # Keep alternatives with distinct scene/boundary structure; one-frame
    # equivalent paths should not consume the entire semantic choice budget.
    shortlist, signatures = [], set()
    for score, path in paths.get(total_frames, []):
        signature = tuple((edges[key]["scene_id"], round(edges[key]["start_frame"] / 12),
                           tuple((name, round(word["start"] * fps)) for name, word in edges[key]["cue_words"].items())) for key in path)
        if signature in signatures: continue
        signatures.add(signature)
        shortlist.append({"id": "path-" + str(len(shortlist) + 1), "score": round(score, 3), "candidate_ids": path,
                          "semantic_review_required": True})
        if len(shortlist) == max_paths: break
    used = {key for path in shortlist for key in path["candidate_ids"]}
    units = evidence(rows)
    for edge in edges.values():
        edge["ownership_refs"] = [unit["id"] for unit in units["units"]
            if edge["start_frame"] <= min(total_frames - 1, native.frame_of(unit["time"]["start"], fps, "unit")) < edge["end_frame"]]
        edge["source_text"] = "".join(unit["text"] for unit in units["units"] if unit["id"] in edge["ownership_refs"])
        edge["context_text"] = "".join(row["text"] for row in rows
            if row["start"] < edge["end_frame"] / fps and edge["start_frame"] / fps < row["end"])
    shortlist = [path for path in shortlist if all(edges[key]["ownership_refs"] for key in path["candidate_ids"])]
    return {"schema": "adu-native-timing-candidates/1", "fps": fps, "total_frames": total_frames,
            "contentEvidence": units, "paths": shortlist, "candidates": [edges[key] for key in sorted(used)],
            "search": {"mode": "bounded-native-windows-and-independent-holds", "exhaustive": False,
                       "base_candidates": len(bases), "timing_attempts": attempts, "truncated": truncated,
                       "hold_combinations_checked": 20000 - hold_budget[0], "hold_budget_exhausted": hold_budget[0] <= 0,
                       "maximum_hold_vectors_per_span": 256, "anchor_domain": "measured word intervals; sentence onset only without words",
                       "base_limit_per_scene": per_scene_limit},
            "scope": "Native timing and elementary adjacency only. Slots, facts, semantics and all native planner/compiler checks still required."}


def main():
    native_dir, input_file, output_file = map(Path, sys.argv[1:4])
    sys.path.insert(0, str(native_dir))
    import adapt_project
    request = json.loads(input_file.read_text(encoding="utf-8"))
    result = solve(request["manifest"], request["profile"], request["rows"], request["total_frames"], adapt_project)
    output_file.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__": main()
