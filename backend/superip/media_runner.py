"""External Easegen Skill adapter. No inference dependencies or private defaults."""
import json
from contextlib import ExitStack
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time

from .media_paths import media_input_path
from .process_primitives import child_options, terminate_tree


class MediaFailure(Exception):
    def __init__(self, code, message, *, details=None):
        self.code, self.message = code, message
        self.details = details or {}
        super().__init__(message)


def run_command(args, *, cwd, env, log, stop, timeout, startup_marker=None, startup_timeout=45, stdout_path=None, owned_tree=False, output_callback=None):
    """Log to disk to avoid pipe backpressure; bound and reclaim our child tree."""
    from .diagnostics.process_events import ProcessEvents
    diagnostic = ProcessEvents(cwd, operation=Path(log).stem)
    with Path(log).open("ab") as output, ExitStack() as files:
        captured = files.enter_context(Path(stdout_path).open("xb")) if stdout_path is not None else output
        marker_offset = output.tell()
        diagnostic_offset = marker_offset
        progress_offset = marker_offset
        marker_tail = b""
        initialized = startup_marker is None
        owned_job = None
        try:
            options = dict(cwd=str(cwd), env=env,
                stdin=subprocess.DEVNULL, stdout=captured, stderr=output if stdout_path is not None else subprocess.STDOUT,
                shell=False)
            if owned_tree:
                from .render_process import spawn_owned
                process, owned_job = spawn_owned([str(item) for item in args], **options)
            else:
                process = subprocess.Popen([str(item) for item in args], **options, **child_options())
        except OSError as exc:
            diagnostic.finish(status='failed', error_type=type(exc).__name__, code='runtime_unavailable')
            raise MediaFailure("runtime_unavailable", "无法启动配置的媒体运行环境") from exc
        started = time.monotonic()
        outcome = 'failed'
        failure_code = None
        failure_details = None
        try:
            diagnostic.start(process.pid)
            while process.poll() is None:
                if stop.wait(0.25):
                    raise MediaFailure("interrupted", "服务退出，数字人任务已中断")
                if output_callback is not None:
                    with Path(log).open('rb') as trace:
                        trace.seek(progress_offset)
                        chunk = trace.read(65536)
                        progress_offset = trace.tell()
                    if chunk:
                        output_callback(chunk.decode('utf-8', errors='replace'))
                if not initialized:
                    with Path(log).open("rb") as trace:
                        trace.seek(marker_offset)
                        chunk = trace.read(512 * 1024)
                        marker_offset = trace.tell()
                    marker_tail += chunk
                    initialized = startup_marker in marker_tail
                    marker_tail = marker_tail[-max(1, len(startup_marker)):]
                    if not initialized and time.monotonic() - started > startup_timeout:
                        raise MediaFailure("runtime_startup_timeout", "本机媒体运行环境初始化超时，已停止本次任务。请检查运行环境，或明确选择云端模式后重试。")
                if time.monotonic() - started > timeout:
                    raise MediaFailure("runtime_timeout", "媒体生成超时，请检查任务日志后重试")
            if process.returncode != 0:
                raise MediaFailure("runtime_failed", f"媒体运行步骤失败（退出码 {process.returncode}），请检查任务日志")
            outcome = 'succeeded'
        except MediaFailure as exc:
            failure_code = exc.code
            exc.details.update(exit_code=process.returncode, duration_ms=round((time.monotonic() - started) * 1000))
            try:
                from .diagnostics.error_details import error_excerpt
                with Path(log).open('rb') as evidence:
                    evidence.seek(diagnostic_offset)
                    first = evidence.read(65536)
                    evidence.seek(max(diagnostic_offset + len(first), Path(log).stat().st_size - 65536))
                    exc.details['error'] = error_excerpt((first + b'\n' + evidence.read(65536)).decode('utf-8', errors='replace'))
            except OSError:
                pass
            if exc.code == 'interrupted':
                outcome = 'cancelled'
            failure_details = {**exc.details, 'code': exc.code}
            raise
        finally:
            if owned_tree:
                from .render_process import reap_owned
                try:
                    reap_owned(process, owned_job)
                except OSError as exc:
                    details = {"original_code": failure_code, "original_details": failure_details,
                               "cleanup_error": type(exc).__name__}
                    diagnostic.finish(status='failed', exit_code=process.returncode, code='render_cleanup_failed', details=details)
                    raise MediaFailure("render_cleanup_failed", "剪辑进程未能完成退出回收，请导出故障资料后重试。", details=details) from exc
            else:
                terminate_tree(process)
            diagnostic.finish(status=outcome, exit_code=process.returncode, code=failure_code, details=failure_details)


def probe_media(path, ffprobe="ffprobe", *, geometry=False):
    target = Path(path).expanduser()
    if not target.is_absolute() or not target.is_file():
        raise MediaFailure("invalid_asset", "请选择存在的本地音视频文件（绝对路径）")
    try:
        result = subprocess.run([ffprobe or "ffprobe", "-v", "error", "-show_streams", "-show_format", "-show_data",
            "-of", "json", media_input_path(target)], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=30, check=False, **child_options())
        if result.returncode:
            raise ValueError()
        info = json.loads(result.stdout)
        streams = info.get("streams", [])
        durations = [float(v) for v in [info.get("format", {}).get("duration"),
            *[s.get("duration") for s in streams]] if v not in (None, "N/A", "")]
        duration = max(durations, default=0)
        from .opus_clock import opus_playback_duration
        playback = opus_playback_duration(info)
        if playback is not None:
            duration = float(playback)
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError()
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        result={"duration": duration, "width": int(video.get("width", 0)), "height": int(video.get("height", 0)),
                "has_video": bool(video), "has_audio": any(s.get("codec_type") == "audio" for s in streams)}
        if geometry:result['sample_aspect_ratio']=video.get('sample_aspect_ratio','1:1')
        return result
    except FileNotFoundError as exc:
        raise MediaFailure("runtime_unavailable", "音视频读写组件尚未准备好，请先到“环境中心”完成“视频读写”准备，再重新导入文件。") from exc
    except OSError as exc:
        raise MediaFailure("runtime_unavailable", "音视频读写组件暂时无法运行，请到“环境中心”重新检查“视频读写”，完成准备后再试。") from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaFailure("media_probe_timeout", "读取音视频用时较长，请重试或更换文件。") from exc
    except (ValueError, TypeError) as exc:
        raise MediaFailure("invalid_asset", "无法读取音视频内容，文件可能不完整或格式不受支持，请更换文件后重试。") from exc


def verify_video_decode(path, ffmpeg="ffmpeg"):
    """Decode both complete streams; container metadata alone cannot detect truncated MP4s."""
    try:
        result = subprocess.run([ffmpeg or "ffmpeg", "-v", "error", "-xerror", "-err_detect", "explode",
            "-i", media_input_path(path), "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=300, check=False, shell=False, **child_options())
        if result.returncode:
            raise MediaFailure("invalid_output", "成片无法完整播放，文件可能损坏或尚未生成完毕，请重新生成后归档")
    except subprocess.TimeoutExpired as exc:
        raise MediaFailure("validation_timeout", "成片完整性检查超时，请检查文件后重试") from exc
    except OSError as exc:
        raise MediaFailure("runtime_unavailable", "无法启动成片检查，请检查 ffmpeg 设置") from exc


def timestamp(value):
    milliseconds = round(float(value) * 1000)
    hours, milliseconds = divmod(milliseconds, 3600000)
    minutes, milliseconds = divmod(milliseconds, 60000)
    seconds, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{milliseconds:03d}"


def make_subtitles(source, target):
    data = json.loads(Path(source).read_text(encoding="utf-8"))
    captions = []
    for sentence in data.get("sentences", []):
        start, end = float(sentence["start"]), float(sentence["end"])
        text = str(sentence["text"]).strip().replace("\r", " ").replace("\n", " ")
        if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end) or not text:
            raise MediaFailure("invalid_alignment", "字幕时间戳不完整，未交付成片")
        captions.append(f"{len(captions) + 1}\n{timestamp(start)} --> {timestamp(end)}\n{text}\n")
    if not captions:
        raise MediaFailure("invalid_alignment", "未找到有效字幕时间戳，未交付成片")
    Path(target).write_text("\n".join(captions), encoding="utf-8")


def child_environment(config, jobdir):
    """Media-only environment for historical callers; never configure a speech model."""
    env = dict(os.environ)
    ffmpeg = config.get("ffmpeg") or "ffmpeg"
    if Path(ffmpeg).is_absolute():
        env["PATH"] = str(Path(ffmpeg).parent) + os.pathsep + env.get("PATH", "")
    return env



def run_easegen(config, job, jobdir, progress, stop):
    if stop.is_set():
        raise MediaFailure("cancelled", "制作任务已取消")
    raise MediaFailure("local_speech_retired", "旧版本机配音与视频生成已停止支持；历史结果仍可使用。请在云端制作中重新确认生成。")
