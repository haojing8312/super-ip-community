"""MotionGit kinetic-user-core/1 adapter. Original package code stays intact."""
from __future__ import annotations
from .ai_policies import render_policy

import hashlib
import ast
import itertools
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys

from .media_runner import MediaFailure, probe_media, run_command, verify_video_decode

PROFILE = "kinetic-user-core-v1"


def timed_scene_plan(groups, duration, fps, max_scenes=30):
    """Choose legal source windows and distribute only bounded reading holds."""
    target = round(duration * fps)
    specs = [(g, round(g['end'] * fps) - round(g['start'] * fps), math.floor(g.get('maxReadingHold', 0) * fps)) for g in groups]
    attempts = 0
    for count in range(min(len(specs), max_scenes), 0, -1):
        for selected in itertools.combinations(specs, count):
            attempts += 1
            if attempts > 10000:
                raise MediaFailure('motion_duration_unsupported', '此模板镜头组合过多，请选择更明确的模板范围。')
            base = sum(x[1] for x in selected)
            if base <= target <= base + sum(x[2] for x in selected):
                extra = target - base
                result = []
                for group, frames, hold in selected:
                    added = min(extra, hold)
                    extra -= added
                    result.append({'id': group['id'], 'duration': (frames + added) / fps})
                return result
    raise MediaFailure('motion_duration_unsupported', '此配音时长无法匹配模板的原生镜头，请选择其他模板。')


def planning_validation_reference(root):
    """Read literal text constraints from the original adapter without executing it."""
    source = (Path(root) / "adapter.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    segments = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "plan":
            active = False
            for statement in node.body:
                if isinstance(statement, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "requirements" for t in statement.targets):
                    active = True
                if active:
                    # Media binding is supplied by the host, not the text planner.
                    if isinstance(statement, ast.For) and isinstance(statement.iter, (ast.List, ast.Tuple)):
                        break
                    segments.append(ast.get_source_segment(source, statement) or "")
    if not segments:
        # Internal variable names are not the upstream CLI contract. Compatible
        # updates may reorganize validation; retain their source as reference
        # data rather than requiring a host upgrade just for a renamed variable.
        if len(source.encode("utf-8")) > 65536:
            raise MediaFailure("motion_profile_unsupported", "此模板的规划规则超过当前支持范围。")
        return source
    return "\n".join(segments)


def inspect_package(root):
    root = Path(root)
    value = json.loads((root / "motion.json").read_text(encoding="utf-8"))
    if (value.get("format") != "motiongit-template" or value.get("specVersion") != "0.1.0-draft.1"
            or value.get("runtime", {}).get("profile") != "kinetic-user-core/1"
            or value["runtime"].get("entry") != "adapter.py" or value.get("permissions", {}).get("network") is not False):
        raise MediaFailure("motion_profile_unsupported", "此模板运行方式尚未接入，请选择其他模板。")
    output = value.get("output", {})
    fps = output.get("fps", {})
    if (type(output.get("width")) is not int or type(output.get("height")) is not int or not 64 <= output["width"] <= 4096 or not 64 <= output["height"] <= 4096 or output["width"] * output["height"] > 12_000_000
            or not isinstance(fps, dict) or type(fps.get("num")) is not int or type(fps.get("den")) is not int or fps["den"] <= 0 or not 1 <= fps["num"] / fps["den"] <= 120):
        raise MediaFailure("motion_profile_unsupported", "此模板的画面规格尚未接入。")
    integrity = json.loads((root / "integrity.json").read_text(encoding="utf-8"))
    members = integrity["files"]
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() and p.name != ".verified.json" and "node_modules" not in p.relative_to(root).parts and p != root / "integrity.json"}
    if integrity.get("algorithm") != "sha256" or actual != set(members):
        raise MediaFailure("motion_package_changed", "模板文件清单不一致，请重新同步。")
    for name, digest in members.items():
        path = root / name
        if not path.resolve().is_relative_to(root.resolve()) or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise MediaFailure("motion_package_changed", "模板内容与已发布版本不一致，请重新同步。")
    if not all((root / name).is_file() for name in ("adapter.py", "render.mjs", "mix.py", "guide.json", "params.schema.json", "motion.lock.json", "core/catalog.json")):
        raise MediaFailure("motion_package_incomplete", "模板制作文件不完整，请重新同步。")
    lock = json.loads((root / "motion.lock.json").read_text(encoding="utf-8"))
    minimum = tuple(int(part) for part in lock.get("pythonMinimum", "3.11").split(".")[:2])
    if lock.get("nodeDependency") != "playwright-core@1.64.0" or minimum > (3, 12):
        raise MediaFailure("motion_runtime_incompatible", "此模板依赖已更新，请先更新剪辑组件。")
    schema = json.loads((root / "params.schema.json").read_text(encoding="utf-8"))
    from jsonschema import Draft202012Validator
    if not Draft202012Validator(schema.get("properties", {}).get("language", {})).is_valid("zh"):
        raise MediaFailure("motion_language_unsupported", "此版本模板语言尚未接入，请选择中文版本。")
    return value


def validate_binding(root, template):
    from jsonschema import Draft202012Validator
    manifest = inspect_package(root)
    schema = json.loads((Path(root) / "params.schema.json").read_text(encoding="utf-8"))
    if not Draft202012Validator(schema.get("properties", {}).get("layout", {})).is_valid(template["aspect"]):
        raise MediaFailure("motion_layout_unsupported", "此模板版本不支持所选画幅。")
    guide = json.loads((Path(root) / "guide.json").read_text(encoding="utf-8"))
    catalog = json.loads((Path(root) / "core/catalog.json").read_text(encoding="utf-8"))
    limits = template.get("limits", {})
    bounds = guide.get("duration", {})
    if limits.get("min_seconds", bounds.get("min", .8)) < bounds.get("min", .8) or limits.get("max_seconds", bounds.get("max", 600)) > bounds.get("max", 600):
        raise MediaFailure("motion_limits_invalid", "模板发布范围超出原包支持范围。")
    allowed = {g["id"] for g in catalog["groups"] if not g.get("media")}
    if not allowed or not set(limits.get("scene_ids", allowed)) <= allowed:
        raise MediaFailure("motion_scene_unsupported", "所选镜头需要额外素材，当前制作方式不支持。")
    return manifest


def runtime(data_dir):
    from .runtime_paths import bundle_root, component_root
    bundled = bundle_root() / "motiongit-kinetic"
    managed = component_root("native-edit", Path(data_dir))
    root = Path(os.environ.get("SUPERIP_KINETIC_RUNTIME_ROOT") or (managed if (managed / "kinetic/node_modules/playwright-core/package.json").is_file() else bundled if bundled.is_dir() else Path(data_dir) / "components/motiongit-kinetic"))
    portable = root / "python/python.exe"
    python = portable if os.name == "nt" and portable.is_file() else root / ("python/Scripts/python.exe" if os.name == "nt" else "python/bin/python")
    module = root / "kinetic/node_modules/playwright-core" if (root / "kinetic").is_dir() else root / "node_modules/playwright-core"
    try:
        if not python.is_file() or json.loads((module / "package.json").read_text())["version"] != "1.64.0":
            raise ValueError()
    except (OSError, ValueError, KeyError):
        raise MediaFailure("motion_runtime_missing", "此模板的剪辑组件尚未准备好。") from None
    return root, python, module


def runtime_config(root, config):
    # This profile needs FFmpeg 9 filters. Do not replace the user's saved tools
    # or change the tools used by legacy edits and jobs already running.
    result = dict(config)
    for name in ("ffmpeg", "ffprobe"):
        executable = Path(root) / "bin" / (name + (".exe" if os.name == "nt" else ""))
        if executable.is_file():
            result[name] = str(executable)
    return result


def capability(data_dir, config=None):
    try:
        root, python, _ = runtime(data_dir)
        if config is not None:
            config = runtime_config(root, config)
            probe_env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1"}
            subprocess.run([str(python), "-I", "-B", "-c", "import numpy,scipy,soundfile,pyloudnorm,jsonschema"], env=probe_env, check=True, capture_output=True, timeout=12, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            ffmpeg = config.get("ffmpeg") or "ffmpeg"
            scale = subprocess.run([ffmpeg, "-hide_banner", "-h", "filter=scale"], capture_output=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            limiter = subprocess.run([ffmpeg, "-hide_banner", "-h", "filter=alimiter"], capture_output=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            if b"in_primaries" not in scale or b"latency" not in limiter:
                raise MediaFailure("motion_ffmpeg_incompatible", "此模板需要更新视频组件后使用。")
        return {"available": True, "message": "", "max_seconds": 84, "supports_segmentation": False}
    except (OSError, TimeoutError, subprocess.SubprocessError) as exc:
        return {"available": False, "message": "此模板的剪辑组件尚未准备好。", "max_seconds": 84, "supports_segmentation": False}
    except MediaFailure as exc:
        return {"available": False, "message": exc.message, "max_seconds": 84, "supports_segmentation": False}


from .edit_execution_host import tracked,phase

@tracked('motiongit-kinetic')
def render(app, user, job, directory, stop, progress, template):
    from .edit_template_library import library
    from .production_edit import _freeze
    from .local_text_results import generate_json
    from .runtime_paths import shared_node
    from .render_browser import pinned_browser
    from .render_runtime import render_root
    from jsonschema import Draft202012Validator

    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    inputs, config = job["_runner_inputs"], job["_config"]
    if inputs.get("presenter_mode") != "narration":
        raise MediaFailure("motion_input_unsupported", "此模板当前支持无数字人制作。")
    if inputs.get("materials") or inputs.get("bgm") or inputs.get("remove_silence") or inputs.get("voice_volume", 1) != 1:
        raise MediaFailure("motion_options_unsupported", "此模板当前支持纯图文和原生声音效果，请选择适合已选素材与声音设置的模板。")
    package = library(app.state.settings.data_dir).package(template)
    manifest = validate_binding(package, template)
    guide = json.loads((package / "guide.json").read_text(encoding="utf-8"))
    scene_catalog = json.loads((package / "core/catalog.json").read_text(encoding="utf-8"))
    media_free = [g for g in scene_catalog["groups"] if not g.get("media")]
    limits = template.get("limits", {})
    low = limits.get("min_seconds", guide.get("duration", {}).get("min", .8))
    high = min(limits.get("max_seconds", guide.get("duration", {}).get("max", 600)), 600)
    scene_ids = limits.get("scene_ids", [g["id"] for g in media_free])
    if not set(scene_ids) <= {g["id"] for g in media_free}:
        raise MediaFailure("motion_scene_unsupported", "此模板的镜头需要额外素材，当前制作方式不支持。")
    fps_data = manifest.get("output", {}).get("fps", {"num":60,"den":1})
    fps = fps_data["num"] / fps_data["den"] if isinstance(fps_data, dict) else float(fps_data)
    if not 1 <= fps <= 120:
        raise MediaFailure("motion_profile_unsupported", "此模板的帧率暂未接入。")
    runtime_root, python, module = runtime(app.state.settings.data_dir)
    config = runtime_config(runtime_root, config)
    source, source_sha = _freeze(inputs["video"], directory, "original-voice", stop)
    info = probe_media(source, config.get("ffprobe") or "ffprobe")
    from .edit_media_clock import probe as probe_clock
    clock=probe_clock(source,config.get('ffprobe') or 'ffprobe');info={**info,'duration':clock['duration']}
    if not info["has_audio"] or not low <= info["duration"] <= high:
        raise MediaFailure("motion_duration_unsupported", f"此模板当前支持{low:g}至{high:g}秒的完整配音，请选择适合的模板。")
    from fractions import Fraction
    duration = float(Fraction(math.ceil(Fraction(clock['duration_q'])*Fraction(str(fps))),1)/Fraction(str(fps)))
    timing_plan = timed_scene_plan([g for g in media_free if g['id'] in scene_ids], duration, fps, limits.get('max_scenes', 30))
    target = directory / "native-source"
    if not target.exists():
        shutil.copytree(package, target)
    inspect_package(target)
    modules = target / "node_modules/playwright-core"
    if not modules.exists():
        shutil.copytree(module, modules)
    node = shared_node(render_root() / "runtime")
    ffmpeg = Path(config.get("ffmpeg") or shutil.which("ffmpeg") or "ffmpeg").resolve()
    allowed_env = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "TEMP", "TMP", "LOCALAPPDATA", "APPDATA", "USERPROFILE", "SYSTEMROOT", "WINDIR", "COMSPEC", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "HOME", "LANG", "LC_ALL"}}
    env = {**allowed_env, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
           "PATH": os.pathsep.join([str(ffmpeg.parent), str(Path(node).parent), os.environ.get("PATH", "")]),
           "CHROME": str(pinned_browser(render_root() / "runtime"))}
    for key in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
        env.pop(key, None)
    def run(args, log, timeout=1800):
        run_command([str(x) for x in args], cwd=directory, env=env, log=directory / log, stop=stop, timeout=timeout)

    progress("正在规划无人物镜头", 10)
    phase('authoring')
    schema = json.loads((target / "params.schema.json").read_text(encoding="utf-8"))
    parameters_file = directory / "parameters.json"
    if parameters_file.exists():
        parameters = json.loads(parameters_file.read_text(encoding="utf-8"))
    else:
        request = {"instruction": inputs.get("instruction", ""), "script": inputs["text"], "title": inputs.get("source_title", ""), "duration": duration,
                   "schema": schema, "guide": guide, "allowed_scenes": [g for g in media_free if g["id"] in scene_ids], "limits": limits,
                   "upstream_validation_reference": planning_validation_reference(target),
                   "fixed_scene_timing": timing_plan,
                   "constraints": "仅选择allowed_scenes。按每镜头的原生起止时间及maxReadingHold规划，遵守limits，总时长必须与真实duration一致。只规划语义文字，不生成声音、人物或调用工具。无法满足要求时返回unsupported。"}
        (directory / "planner").mkdir(exist_ok=True)
        parameters = generate_json(app.state.local_agent_config(user),
            render_policy('motiongit-native.instruction.1', None),
            request, directory / "planner", app=app, user=user, stop=stop, task="motiongit-plan")
    if parameters.get("unsupported"):
        raise MediaFailure("motion_request_unsupported", "此模板暂时无法实现这项要求，请更换模板；原稿与配音会保留。")
    if not parameters_file.exists():
        selected = parameters.get('scenes', [])
        if not isinstance(selected, list) or [x.get('id') for x in selected if isinstance(x, dict)] != [x['id'] for x in timing_plan]:
            raise MediaFailure('motion_plan_invalid', '镜头规划未遵循模板的时间安排，请重试；原配音会保留。')
        for scene, timing in zip(selected, timing_plan):
            scene['duration'] = timing['duration']
    # The host, not model/template text, supplies all owned files and actual timing.
    voice = directory / "frame-aligned-voice.wav"
    if not voice.exists():
        run([ffmpeg, "-v", "error", "-n", "-i", source, "-af", "apad=pad_dur=" + str(1 / fps), "-t", str(duration), "-c:a", "pcm_s16le", voice], "voice-clock.log")
    parameters.update(mode="user-media", language="zh", layout=template["aspect"], duration=duration, presenterLabel="",
                      media={"presenter": {"mode": "none"}, "voice": {"mode": "file", "file": str(voice)}, "music": {"mode": "none"}},
                      soundEffects="native", captions=[{"start": s["start"], "end": s["end"], "text": s["text"]} for s in inputs.get("timed_sentences", [])])
    try:
        Draft202012Validator(schema).validate(parameters)
    except Exception as exc:
        raise MediaFailure("motion_plan_invalid", "镜头参数未通过模板检查，原稿与配音会保留。") from exc
    scenes = parameters.get("scenes", [])
    if not scenes or len(scenes) > limits.get("max_scenes", 30) or limits.get("unique_scenes", False) and len({s["id"] for s in scenes}) != len(scenes) or any(s["id"] not in scene_ids for s in scenes):
        raise MediaFailure("motion_plan_invalid", "此模板镜头规划未通过检查，配音和原任务已保留。")
    parameters_file.write_text(json.dumps(parameters, ensure_ascii=False), encoding="utf-8")
    instance = directory / "instance"
    phase('native_preparation')
    if not instance.exists():
        run([python, target / "adapter.py", "prepare", "--input", parameters_file, "--out", instance], "prepare.log", 180)
    progress("正在渲染原生模板画面", 35)
    phase('render')
    silent = directory / "native.mp4"
    if not (directory / "native.mp4.json").exists():
        if silent.exists():
            silent.rename(directory / ("incomplete-" + str(silent.stat().st_mtime_ns) + ".mp4"))
        run([python, target / "adapter.py", "render", "--instance", instance, "--out", silent], "render.log")
    progress("正在合成配音与原生音效", 85)
    phase('mix')
    final = directory / "native-with-audio.mp4"
    if not final.exists():
        run([python, target / "mix.py", "--instance", instance, "--silent-video", silent], "mix.log", 300)
    verify_video_decode(final, str(ffmpeg))
    phase('acceptance')
    from .edit_media_clock import verify_output
    verify_output(final,config.get('ffprobe') or 'ffprobe',duration,fps=fps)
    result = probe_media(final, config.get("ffprobe") or "ffprobe")
    layouts = manifest.get("output", {}).get("layouts", {})
    expected = layouts.get(template["aspect"], [manifest.get("output", {}).get("width"), manifest.get("output", {}).get("height")])
    if not result["has_video"] or not result["has_audio"] or abs(result["duration"] - duration) > .1 or [result["width"], result["height"]] != expected:
        raise MediaFailure("invalid_output", "模板成片未通过检查，原配音和已有文件已保留。")
    return {"path": str(final), "engine": "motiongit-kinetic", "effect_id": template["id"], "effect_revision": template["revision"],
            "source_sha256": source_sha, "template_profile": PROFILE, **result}
