"""Source-specific technical projections, never a generic raw-log redactor."""
from __future__ import annotations

import re


STAGES = frozenset({"imports", "asr_model", "asr_transcribe", "alignment_model", "alignment_generate",
                    "vad_load", "validate", "complete"})
STATUSES = frozenset({"queued", "running", "succeeded", "failed", "interrupted", "cancelled",
                      "cancelling", "needs_attention", "needs_check", "ready", "not_started"})
SPEECH_PROCESS_STAGES = ("venv", "dependencies", "install", "verify")
JOB_STAGES = STAGES | set(SPEECH_PROCESS_STAGES) | {"python", "resources", "ready", "download", "preflight", "queued", "done", "failed", "interrupted", "cancelled"}
TECH_CODES = frozenset({"selftest_failed", "setup_timeout", "install_failed", "runtime_launch_failed", "interrupted",
                       "download_failed", "download_hash_invalid", "disk_space_low", "platform_unsupported",
                       "native_runtime_invalid", "native_runtime_busy", "install_incomplete"})


def choice(value, allowed, fallback="unknown"):
    return value if isinstance(value, str) and value in allowed else fallback


def identifier(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) else None


def native_runtime_identifier(value):
    return value if isinstance(value, str) and re.fullmatch(r'msvc-x64-\d+\.\d+\.\d+\.\d+-[a-f0-9]{12}', value) else None


def timestamp(value):
    return value if isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:.+Z-]{8,25}", value) else None


def version(value):
    return value if isinstance(value, str) and re.fullmatch(r"[0-9][A-Za-z0-9.+_-]{0,63}", value) else None


def exit_details(value):
    if type(value) is not int or not -(2**31) <= value < 2**32:
        return {}
    unsigned = value & 0xffffffff
    return {"exit_code": value, "exit_hex": f"0x{unsigned:08X}",
            "exit_kind": "access_violation" if unsigned == 0xc0000005 else "process_exit"}


def speech_job(value):
    out = {key: timestamp(value.get(key)) for key in ("created_at", "updated_at", "started_at", "finished_at")}
    out["run_id"] = identifier(value.get("id"))
    out["status"] = choice(value.get("status"), STATUSES)
    if value.get("failure_code") is not None:
        out["failure_code"] = choice(value["failure_code"], TECH_CODES, "other")
    out["stage"] = value.get("failure_stage") or value.get("stage")
    out["stage"] = choice(out["stage"], JOB_STAGES)
    out["capability"] = choice(value.get("capability"), {"asr", "alignment"})
    error = value.get("error") if isinstance(value.get("error"), dict) else {}
    out["error_code"] = choice(error.get("code"), TECH_CODES, "other" if error else None)
    details = error.get("details") if isinstance(error.get("details"), dict) else {}
    out.update(exit_details(details.get("exit_code")))
    return {k: v for k, v in out.items() if v is not None}


def process_log(raw: bytes):
    text = raw.decode("utf-8", errors="replace")
    stages, frames, exceptions, signatures = [], [], [], set()
    os_codes = set()
    for line in text.splitlines():
        # uv emits Rust OS errors, not Python exception names. Keep numeric
        # evidence without copying paths, URLs or arbitrary installer output.
        os_codes.update(int(match[1]) for match in re.finditer(
            r"(?:\(os error |\[WinError )(\d{1,5})(?:\)|\])", line, re.I))
        marker = re.search(r"SUPERIP_DIAGNOSTIC_STAGE (\w+)(?:\s|$)", line)
        if marker and marker[1] in STAGES:
            stages.append(marker[1])
        frame = re.search(r'File "([^"\r\n]{1,2048})", line (\d{1,7})(?:, in ([A-Za-z0-9_<>.]{1,100}))?', line)
        if frame:
            # Preserve engine code locations, never arbitrary user filenames or source text.
            normalized = frame[1].replace("\\", "/")
            package = next((p for p in ("superip", "faster_whisper", "ctranslate2", "onnxruntime", "funasr", "torch")
                            if f"/{p}/" in normalized), None)
            module = normalized.rsplit("/", 1)[-1]
            if not package or not re.fullmatch(r"[a-zA-Z0-9_]{1,70}\.py", module):
                module, function = "external.py", "unknown"
            else:
                function = frame[3] or "unknown"
            frames.append({"package": package or "external", "module": module,
                           "line": int(frame[2]), "function": function})
        exception = re.match(r"^([A-Za-z_][A-Za-z0-9_.]{0,90}(?:Error|Exception))(?::|$)", line)
        if exception:
            exceptions.append(exception[1])
        for name, pattern in (
            ("access_violation", r"Windows fatal exception: access violation|0xc0000005"),
            ("missing_module", r"ModuleNotFoundError|No module named"),
            ("dll_load_failed", r"DLL load failed|WinError 126|WinError 127"),
            ("disk_full", r"ENOSPC|\[Errno 28\]"),
            ("access_denied", r"\[WinError 5\]|\[Errno 13\]"),
            ("missing_file", r"FileNotFoundError|\[WinError 2\]"),
            ("memory_error", r"^MemoryError|out of memory"),
            ("selftest_failed", r"failed:selftest_failed"),
        ):
            if re.search(pattern, line, re.I):
                signatures.add(name)
    for codes, signature in (({2, 3}, 'missing_file'), ({5}, 'access_denied'),
                             ({32, 33}, 'file_in_use'), ({112}, 'disk_full'),
                             ({206}, 'path_too_long'), ({8, 14, 1455}, 'memory_error')):
        if os_codes & codes:
            signatures.add(signature)
    return {"stages": stages[-64:], "last_observed_stage": stages[-1] if stages else None,
            "frames": frames[-60:], "exception_types": list(dict.fromkeys(exceptions))[-10:],
            "signatures": sorted(signatures), "os_error_codes": sorted(os_codes)[:32], "raw_output_included": False,
            "unclassified": not bool(stages or frames or exceptions or signatures or os_codes)}


def process_record(value):
    out = {k: value[k] for k in ("pid", "duration_ms") if type(value.get(k)) is int and value[k] >= 0}
    for key in ("run_id", "execution_id"):
        if identifier(value.get(key)):
            out[key] = value[key]
    for key in ("started_at", "finished_at"):
        if timestamp(value.get(key)):
            out[key] = value[key]
    out["stage"] = choice(value.get("stage"), JOB_STAGES)
    out["status"] = choice(value.get("status"), STATUSES)
    if value.get("failure_code") is not None:
        out["failure_code"] = choice(value["failure_code"], TECH_CODES, "other")
    if type(value.get("output_truncated")) is bool:
        out["output_truncated"] = value["output_truncated"]
    if isinstance(value.get("observed_stages"), list):
        out["observed_stages"] = [step for step in value["observed_stages"][-64:] if isinstance(step, str) and step in STAGES]
    out.update(exit_details(value.get("exit_code")))
    out["device"] = "cpu"
    out['version'] = version(value.get('version'))
    out['component_id'] = identifier(value.get('component_id'))
    out['expected_native_runtime_id'] = native_runtime_identifier(value.get('expected_native_runtime_id'))
    out['expected_native_runtime_version'] = version(value.get('expected_native_runtime_version'))
    packages = value.get('packages')
    if isinstance(packages, list):
        names = {'faster_whisper', 'ctranslate2', 'onnxruntime', 'torch', 'funasr', 'kaldi_native_fbank', 'av'}
        out['packages'] = [{'name': p['name'], 'version': version(p.get('version'))} for p in packages[:16]
                           if isinstance(p, dict) and choice(p.get('name'), names, None) is not None]
    return out
