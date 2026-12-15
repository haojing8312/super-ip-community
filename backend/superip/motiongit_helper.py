"""Local MotionGit runtime. Catalog data is shared; personal archives stay owned.

The helper performs upstream signature/core handling. CodeBuddy only plans JSON;
the host owns commands, files, cancellation and verification.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import threading
import uuid
import zipfile

from jsonschema import Draft202012Validator, ValidationError
from .media_runner import MediaFailure, run_command, probe_media, verify_video_decode
from .read_verification import file_digest, once_per_read

PROFILE = "motiongit-helper-v1"
VERSION = "1.0.0-rc.54"
HELPER_SHA = "90f00d37cafdc9a204babce24b86b683c097c8a60b74b862b28cfe1a081b2a3f"
HELPER_BYTES = 852945
MAX_BYTES = 128 * 1024 * 1024


def fail(code="motion_template_invalid", message="模板未通过检查，请重新同步正确版本。"):
    return MediaFailure(code, message)


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def json_result(raw):
    decoder = json.JSONDecoder()
    for match in re.finditer(r"(?m)^\s*\{", raw):
        try:
            value, _ = decoder.raw_decode(raw[match.start():].lstrip())
            if isinstance(value, dict): return value
        except ValueError:
            pass
    raise fail("motion_result_invalid", "模板组件没有返回完整结果，请重试。")


def write(path, value):
    from .edit_template_library import _write
    _write(Path(path), value)


def descriptor(root, item):
    """A distributable descriptor contains no code, protected core or credentials."""
    try:
        value = read(Path(root) / "motiongit.json")
        if set(value) != {"schema", "helper", "content_sha256", "geometry", "template"} or value["schema"] != 1 or value["helper"] != VERSION:
            raise ValueError()
        if not re.fullmatch("[a-f0-9]{64}", value["content_sha256"]):
            raise ValueError()
        if not isinstance(value["template"], dict) or set(value["template"]) != {"id", "version"} or any(not isinstance(v, str) or not v or len(v) > 160 for v in value["template"].values()):
            raise ValueError()
        geo = value["geometry"]
        if set(geo) != {"width", "height", "fps", "frames", "duration"}:
            raise ValueError()
        w, h, fps, count, duration = (geo[k] for k in ("width", "height", "fps", "frames", "duration"))
        if type(w) is not int or type(h) is not int or min(w, h) < 64 or max(w, h) > 4096 or w % 2 or h % 2:
            raise ValueError()
        if set(fps) != {"num", "den"} or any(type(v) is not int or v <= 0 for v in fps.values()) or not 1 <= fps["num"] / fps["den"] <= 120:
            raise ValueError()
        if type(count) is not int or not 1 <= count <= 36000 or type(duration) not in (int, float) or not math.isfinite(duration) or not .25 <= duration <= 600 or abs(count * fps["den"] / fps["num"] - duration) > .001:
            raise ValueError()
        if item["aspect"] != ("landscape" if w > h else "portrait") or abs(item["duration"] - duration) > .01:
            raise ValueError()
        if item.get("limits", {}).get("max_seconds", duration) > duration:
            raise ValueError()
        files = {p.relative_to(root).as_posix() for p in Path(root).rglob("*") if p.is_file()}
        if files - {"motiongit.json", ".verified.json"}:
            raise ValueError()
        return value
    except (OSError, ValueError, KeyError, TypeError):
        raise fail() from None


def helper_path(data_dir):
    from .runtime_paths import component_root, bundle_root
    roots = [component_root("native-edit", Path(data_dir)) / "motiongit-helper"]
    for root in roots:
        path = root / "scripts/motion.mjs"
        if path.is_file() and path.stat().st_size == HELPER_BYTES and file_digest(path) == HELPER_SHA:
            return path
    raise fail("motion_runtime_missing", "请到环境中心准备剪辑组件，再使用此模板。")


@once_per_read
def runtime(data_dir, config):
    from .runtime_paths import shared_node
    from .render_browser import pinned_browser
    from .render_runtime import render_root
    from .motiongit_native import runtime as native_runtime, runtime_config
    root, _, _ = native_runtime(data_dir)
    result = runtime_config(root, config)
    return helper_path(data_dir), shared_node(render_root() / "runtime"), pinned_browser(render_root() / "runtime"), result


def browser_cache(data_dir):
    """SDK revision folders are shared; task scratch and protected core are not."""
    from .edit_task_support import safe_path
    root = Path(data_dir).resolve()
    target = root / 'motion-runtime' / 'browsers'
    if not safe_path(root, target):
        raise fail('motion_runtime_path_invalid', '模板运行目录暂时无法使用，请检查工作目录后继续。')
    target.mkdir(parents=True, exist_ok=True)
    return target


class Helper:
    def __init__(self, data_dir, config, work, stop):
        self.script, self.node, self.browser, self.config = runtime(data_dir, config)
        self.browser_identity = ({'path': str(Path(self.browser).resolve()), 'sha256': file_digest(self.browser)}
                                 if Path(self.browser).is_file() else None)
        self.work, self.stop = Path(work).resolve(), stop
        self.work.mkdir(parents=True, exist_ok=True)
        self.cwd = Path(data_dir).resolve() / "motion-runtime" / uuid.uuid4().hex[:12]
        self.cwd.mkdir(parents=True, exist_ok=True)
        scratch = self.cwd / "tmp"
        scratch.mkdir()
        allowed = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "LANG", "LC_ALL"}
        self.env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
        self.env.update({k: str(scratch) for k in ("TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "NODE_COMPILE_CACHE")})
        self.env.update(CHROME_PATH=str(self.browser), PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
        self.env.update(PLAYWRIGHT_BROWSERS_PATH=str(browser_cache(data_dir)), PLAYWRIGHT_SKIP_BROWSER_GC='1')
        self.env["PATH"] = os.pathsep.join([str(Path(self.config["ffmpeg"]).parent), str(Path(self.node).parent), self.env.get("PATH", "")])

    def call(self, package, operation, *args, timeout=180):
        log = self.work / (operation + "-" + uuid.uuid4().hex + ".log")
        try:
            command = [str(self.node)]
            if os.name == "nt":
                command += ["--require", str(Path(__file__).with_name("motiongit_browser.cjs"))]
            command += [str(x) for x in (self.script, operation, package, *args)]
            run_command(command, cwd=self.cwd,
                        env=self.env, log=log, stop=self.stop, timeout=timeout, owned_tree=True)
        except MediaFailure as exc:
            # Do not expose vendor credentials in public exception details.
            raw = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
            # Windows may lock the private browser log AFTER the helper reports
            # a fully encoded result. Accept only that exact cleanup failure,
            # verified output location and digest; preserve the failed log.
            cleanup = re.search(r"EBUSY: resource busy or locked, unlink '([^']+)'\s*$", raw)
            if os.name == "nt" and cleanup and operation == "run" and len(args) > 4 and args[0] == "--instance" and args[2] == "render" and args[-2] == "--out":
                locked = Path(cleanup[1]).resolve()
                if locked.is_relative_to(self.cwd / "tmp") and locked.parts[-3:] == ("browser", "Default", "chrome_debug.log"):
                    value = json_result(raw)
                    expected = (Path(args[1]) / args[-1]).resolve()
                    if value.get("status") == "rendered" and Path(value.get("output", "")).resolve() == expected and expected.is_relative_to(self.work) and expected.is_file():
                        with expected.open("rb") as stream: actual = hashlib.file_digest(stream, "sha256").hexdigest()
                        if actual == value.get("sha256"):
                            return {**value, "hostCleanupWarning": "browser_log_locked"}
            retryable = "BROWSER_COMMAND_TIMEOUT: Page.captureScreenshot" in raw
            from .diagnostics.error_details import error_excerpt
            from .edit_execution_errors import native_parameter_reason
            public_raw=re.sub(r"mgk_[A-Za-z0-9_-]+","[credential]",raw)
            details={"retryable_capture":retryable}
            excerpt=error_excerpt(public_raw)
            if excerpt['error_observed']:details['error']=excerpt
            reason=native_parameter_reason(public_raw)
            if reason:details['validation']=reason
            code='motion_parameters_invalid' if reason else exc.code
            raise MediaFailure(code, "模板制作步骤未完成，已有素材和结果会保留。", details=details) from None
        finally:
            if log.exists():
                log.write_text(re.sub(r"mgk_[A-Za-z0-9_-]+", "[redacted]", log.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
        return json_result(log.read_text(encoding="utf-8"))


def inspect_personal(helper, archive):
    """No extraction of the personal envelope; official helper verifies it."""
    if archive.stat().st_size > MAX_BYTES:
        raise fail()
    try:
        with zipfile.ZipFile(archive) as z:
            if len(z.infolist()) > 4000 or sum(i.file_size for i in z.infolist()) > 384 * 1024 * 1024:
                raise ValueError()
            if z.getinfo("motion.json").file_size > 1024 * 1024:
                raise ValueError()
            outer = json.loads(z.read("motion.json"))
            if outer.get("packageProfile") != "personal-download-v1":
                raise ValueError()
    except (ValueError, KeyError, zipfile.BadZipFile):
        raise fail() from None
    start = helper.call(archive, "start")
    if start.get("verified") is not True:
        raise fail()
    delivery = start.get("templateGuide", {}).get("deliveryIdentity", {})
    content_sha = delivery.get("releaseArchiveSha256")
    version = delivery.get("templateVersion")
    if not isinstance(content_sha, str) or not re.fullmatch("[a-f0-9]{64}", content_sha) or content_sha != outer.get("content", {}).get("sha256") or not isinstance(version, str) or not version:
        raise fail("motion_identity_invalid", "模板没有返回一致的已验证发布包身份。")
    manifest = helper.call(archive, "read", "motion.json")["content"]
    rt = manifest.get("runtime", {})
    if rt.get("profile") != "html-canvas/1" or not str(rt.get("entry", "")).endswith(".html") or not start.get("assistantGuide", {}).get("execution", {}).get("htmlCanvas"):
        raise fail("motion_profile_unsupported", "此模板需要的原生制作流程尚未接入，请选择其他模板。")
    entry = start["productionEntry"]
    schema = helper.call(archive, "read", entry["parameterSchema"])["content"]
    guide = helper.call(archive, "read", entry["guide"])["content"]
    def local_refs(value):
        if isinstance(value, dict):
            for k, v in value.items():
                if k in {"$ref", "$dynamicRef"} and (not isinstance(v, str) or not v.startswith("#")):
                    raise fail()
                local_refs(v)
        elif isinstance(value, list):
            for v in value: local_refs(v)
    local_refs(schema)
    Draft202012Validator.check_schema(schema)
    if guide.get("materials"):
        raise fail("motion_materials_unsupported", "此模板需要素材绑定，当前版本暂未支持。")
    caps = helper.call(archive, "run", "capabilities")["geometry"]
    geo = {"width": caps["width"], "height": caps["height"], "fps": caps["fps"], "frames": caps["frameCount"], "duration": caps["durationSeconds"]}
    return {"schema": 1, "helper": VERSION, "content_sha256": content_sha, "geometry": geo,
            "template": {"id": str(manifest["template"]["id"]), "version": version}}, schema, guide


def owned_root(data_dir, user, revision):
    # One digest preserves owner+revision separation without exhausting Win32 paths.
    identity = json.dumps([str(user), revision], separators=(",", ":")).encode()
    return Path(data_dir) / "editing-templates/personal" / hashlib.sha256(identity).hexdigest()


def bound_package(data_dir, user, item, expected_sha=None):
    root = owned_root(data_dir, user, item["revision"])
    try:
        record = read(root / "binding.json")
        sha = expected_sha or record["sha256"]
        if not re.fullmatch("[a-f0-9]{64}", sha): raise ValueError()
        archive = root / (sha + ".motion")
        if file_digest(archive) != sha: raise ValueError()
        return archive
    except (OSError, KeyError, TypeError, ValueError):
        raise fail("motion_personal_required", "请先导入你下载的对应版本个人模板包；文件仅保存在本机当前账号下。") from None


def bind(data_dir, user, item, root, archive, config):
    expected = descriptor(root, item)
    target = owned_root(data_dir, user, item["revision"])
    target.mkdir(parents=True, exist_ok=True)
    helper = Helper(data_dir, config, Path(data_dir) / "motion-checks" / uuid.uuid4().hex[:12], threading.Event())
    actual, _, _ = inspect_personal(helper, archive)
    if actual != expected:
        raise fail("motion_template_mismatch", "个人模板包与所选模板版本不一致，请选择对应版本。")
    if helper.call(archive, "run", "doctor").get("ready") is not True:
        raise fail("motion_runtime_missing", "请先到环境中心准备剪辑组件。")
    sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    destination = target / (sha + ".motion")
    if not destination.exists():
        staging = target / (uuid.uuid4().hex + ".tmp")
        shutil.copyfile(archive, staging)
        staging.replace(destination)
    write(target / "binding.json", {"sha256": sha})
    return {"ready": True, "id": item["id"]}


def capability(data_dir, user, item, config):
    try:
        runtime(data_dir, config)
        bound_package(data_dir, user, item)
        return {"available": True, "message": "", "max_seconds": item["duration"], "supports_segmentation": False}
    except MediaFailure as exc:
        return {"available": False, "message": exc.message, "max_seconds": item["duration"], "supports_segmentation": False}


from .edit_execution_host import tracked,phase

@tracked('motiongit-helper')
def render(app, user, job, directory, stop, progress, template):
    from .edit_execution_host import lease as _process_lock
    from .feature_trust import FeatureError
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    try:
        with _process_lock(directory/'motion-execution.lock'):
            return _render(app,user,job,directory,stop,progress,template)
    except FeatureError as exc:
        raise MediaFailure('motion_prepare_busy','原任务正在制作或核对，请等待当前操作结束。') from exc


def _render(app, user, job, directory, stop, progress, template):
    from .edit_template_library import library
    from .local_text_results import generate_json, cached_result
    from .production_edit import _freeze
    from .ai_policies import render_policy
    inputs = job["_runner_inputs"]
    if inputs.get("presenter_mode") != "narration" or inputs.get("materials") or inputs.get("bgm") or inputs.get("remove_silence") or inputs.get("voice_volume", 1) != 1:
        raise fail("motion_options_unsupported", "此模板支持无人物图文及原配音，请取消额外素材、配乐和声音调整。")
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    root = library(app.state.settings.data_dir).package(template)
    expected = descriptor(root, template)
    helper = Helper(app.state.settings.data_dir, job["_config"], directory, stop)
    frozen = directory / "personal.motion"
    if not frozen.exists():
        source = bound_package(app.state.settings.data_dir, user, template, inputs.get("motion_package_sha256"))
        shutil.copyfile(source, frozen)
    if inputs.get("motion_package_sha256") and hashlib.sha256(frozen.read_bytes()).hexdigest() != inputs["motion_package_sha256"]:
        raise fail()
    actual, schema, guide = inspect_personal(helper, frozen)
    if actual != expected: raise fail("motion_template_mismatch", "模板与原任务版本不一致，原输入已保留。")
    audio, source_sha = _freeze(inputs["video"], directory, "original-voice", stop)
    info = probe_media(audio, helper.config["ffprobe"])
    from .edit_media_clock import probe as probe_clock
    clock=probe_clock(audio,helper.config['ffprobe']);info={**info,'duration':clock['duration']}
    geo = expected["geometry"]
    if not info["has_audio"] or not .25 <= info["duration"] <= geo["duration"] + .05:
        raise fail("motion_duration_unsupported", f"此模板固定为{geo['duration']:g}秒，配音不能超过此时长；原配音会保留。")
    progress("正在规划剪辑内容", 10)
    request = {"script": inputs["text"], "instruction": inputs.get("instruction", ""), "title": inputs.get("source_title", ""),
               "schema": schema, "guide": {k: guide[k] for k in ("fit", "duration", "copy", "parameters") if k in guide}}
    def check():
        if stop.is_set(): raise fail("cancelled", "制作任务已取消。")
    from .motiongit_session import Session,instance_for
    from .motiongit_agent import run as run_agent
    from types import SimpleNamespace
    class Adapter:
        def call(self,operation,*,instance):
            return helper.call(frozen,operation,instance)
    identity=hashlib.sha256(json.dumps({'owner':str(user),'task':job['id'],'request':request,'package':expected['content_sha256'],'source':source_sha},sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    checkpoint=directory/'motion-agent-state.json'
    if not checkpoint.exists() or read(checkpoint).get('identity','').startswith('v2:'):identity='v2:'+identity
    # Preserve the historical identity calculation while exposing the complete
    # verified public guide through paged tools, not a one-shot prompt.
    request['public_guide']=guide
    instance=instance_for(directory,identity,Adapter())
    runtime=SimpleNamespace(data_dir=app.state.settings.data_dir,meta={'content':{'sha256':expected['content_sha256']}},stop=stop)
    def validate(values):
        helper.stop=controller.stop
        if values.get('unsupported'):raise fail('motion_request_unsupported','此模板无法完整表达这份内容，请更换模板；原稿已保留。')
        Draft202012Validator(schema).validate(values)
        write(instance/'inputs.json',values)
        helper.call(frozen,'run','--instance',instance,'check-params','--inputs','inputs.json',timeout=1800)
        return {'parameters':values}
    cleanup_warning=None;prepared=None;silent=instance/'output.mp4'
    def execute_step(stage,planned):
        nonlocal cleanup_warning,prepared,silent
        helper.stop=controller.stop
        args={'plan':['--inputs','inputs.json','--out','plan.json'],
              'prepare':['--plan','plan.json','--out','checks'],'render':['--plan','plan.json','--out','output.mp4']}[stage]
        percent={'plan':25,'prepare':30,'render':40}[stage]
        message={'plan':'正在规划剪辑画面','prepare':'正在准备画面素材','render':'正在渲染视频'}[stage]
        progress(message,percent)
        for attempt in range(2):
            current = list(args)
            if attempt:
                current[-1] = "checks-retry" if stage == "prepare" else "output-retry.mp4"
                progress("正在重新准备画面素材，已保留原规划" if stage=="prepare" else "正在恢复视频渲染，已保留原规划", percent)
            try:
                from .motiongit_session import preserve_partial_output
                preserve_partial_output(instance,current)
                completed = helper.call(frozen, "run", "--instance", instance, stage, *current, timeout=1800)
                if stage in {"prepare", "render"} and completed.get("source", {}).get("releaseArchiveSha256") != expected["content_sha256"]:
                    raise fail("motion_template_mismatch", "制作结果与任务冻结的模板发布版本不一致。")
                cleanup_warning = completed.get("hostCleanupWarning", cleanup_warning)
                if stage == "prepare": prepared = completed
                if stage == "render": silent = instance / current[-1]
                break
            except MediaFailure as exc:
                if stop.is_set() or stage not in {"prepare", "render"} or attempt or not exc.details.get("retryable_capture"):
                    raise
                with (directory / "browser-retries.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({"stage": stage, "attempt": 1, "reason": "capture_timeout"}) + "\n")
        return {**completed, **({'host_output_name':silent.name} if stage=='render' else {})}
    controller=Session(directory,identity,runtime,instance,request,validate,['parameters','plan','prepare','render'],execute_step,progress,stop,
                       session_current=lambda:job['_session_stamp']==app.state.local_agent_session_stamp())
    from .edit_execution_tools import attach_image_observer
    attach_image_observer(controller,app,user,job)
    controller.apply_continuation(job.get('_edit_continuation_id'))
    original_stop=helper.stop;helper.stop=controller.stop
    from .edit_execution_host import run_phases
    try:run_phases(app,user,job,directory,controller,run_agent,stop,lambda:job['_session_stamp']==app.state.local_agent_session_stamp(),host_after_parameters=True)
    finally:helper.stop=original_stop
    from .edit_execution_state import host_acceptance
    with host_acceptance(controller):
        prepared=controller.state['results']['prepare']
        output_name=controller.state['results']['render'].get('host_output_name','output.mp4')
        if output_name not in {'output.mp4','output-retry.mp4'}:raise fail('invalid_output','模板输出记录不正确，已有工程保留。')
        silent=instance/output_name
        video = probe_media(silent, helper.config["ffprobe"])
        if not video["has_video"] or abs(video["duration"] - geo["duration"]) > .1 or [video["width"], video["height"]] != [geo["width"], geo["height"]]:
            raise fail("invalid_output", "模板成片画幅或时长不符，已有文件已保留。")
        from .motiongit_frames import verify as verify_frames
        frame_checks = verify_frames(silent, prepared, instance, helper, geo)
        progress("正在合成原配音并检查成片", 90)
        final = instance / "final.mp4"
        from .edit_media_clock import narration_mix
        audio_filter = narration_mix(video["has_audio"])
        if final.exists():
            try:verify_video_decode(final,helper.config['ffmpeg'])
            except MediaFailure:
                from .motiongit_session import preserve_partial_output
                preserve_partial_output(instance,['--out',str(final)])
        if not final.exists():run_command([helper.config["ffmpeg"], "-v", "error", "-n", "-i", str(silent), "-i", str(audio), "-filter_complex", audio_filter,
                     "-map", "0:v:0", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-t", str(geo["duration"]), "-movflags", "+faststart", str(final)],
                    cwd=directory, env=helper.env, log=instance / "mix.log", stop=stop, timeout=180, owned_tree=True)
        check()
        verify_video_decode(final, helper.config["ffmpeg"])
        result = probe_media(final, helper.config["ffprobe"])
        from .edit_media_clock import verify_output
        verify_output(final,helper.config['ffprobe'],geo['duration'],fps=geo['fps']['num']/geo['fps']['den'])
        if not result["has_video"] or not result["has_audio"] or abs(result["duration"] - geo["duration"]) > .1:
            raise fail("invalid_output", "成片未通过检查，原配音和已有文件已保留。")
        final_result={"path": str(final), "engine": "motiongit-helper", "effect_id": template["id"], "effect_revision": template["revision"],
                "source_sha256": source_sha, "template_profile": PROFILE, "helper_version": VERSION, "cleanup_warning": cleanup_warning, "frame_checks": frame_checks, **result}
    return final_result
