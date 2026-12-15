"""Lossless, sample-counted extraction of one bounded source-clock window."""
from pathlib import Path
import wave

from .media_runner import MediaFailure,probe_media,run_command
from .prepared_speech import digest_file
from .speech_segments import SAMPLE_RATE,analysis_key


def prepare(source,window,folder,stop,config):
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    wav=folder/'source.wav';audio=folder/'source.flac'
    count=window['end_sample']-window['start_sample']
    start=window['start_sample']/SAMPLE_RATE
    run_command([config.get('ffmpeg') or 'ffmpeg','-y','-v','error','-nostdin',
                 '-ss',format(start,'.8f'),'-i',source,'-map','0:a:0','-vn',
                 '-af',f'aresample=async=1:first_pts=0,apad,atrim=end_sample={count},asetpts=PTS-STARTPTS',
                 '-ac','1','-ar',str(SAMPLE_RATE),'-c:a','pcm_s16le',wav],
                cwd=folder,env=None,log=folder/'extract.log',stop=stop,timeout=7200)
    silent=True
    with wave.open(str(wav),'rb') as stream:
        if stream.getnchannels()!=1 or stream.getsampwidth()!=2 or stream.getframerate()!=SAMPLE_RATE or stream.getnframes()!=count:
            raise MediaFailure('speech_audio_incomplete','分段音轨没有覆盖计划时长，原素材与已有结果保留')
        while chunk:=stream.readframes(65536):
            if chunk!=bytes(len(chunk)):silent=False
    run_command([config.get('ffmpeg') or 'ffmpeg','-y','-v','error','-nostdin','-i',wav,
                 '-map','0:a:0','-c:a','flac',audio],cwd=folder,env=None,
                log=folder/'compress.log',stop=stop,timeout=7200)
    actual=probe_media(audio,config.get('ffprobe') or 'ffprobe')
    if not actual['has_audio'] or abs(actual['duration']-window['duration_seconds'])>1/SAMPLE_RATE:
        raise MediaFailure('speech_audio_incomplete','分段音轨时长不完整，尚未提交识别')
    if audio.stat().st_size>100*1024*1024:
        raise MediaFailure('speech_audio_too_large','分段音轨超过供应商上限，尚未提交识别')
    sha=digest_file(audio)
    # This exact temporary file was created by this invocation under its owned
    # chunk directory. Keep the FLAC and identities for durable continuation.
    if wav.is_symlink() or not wav.resolve().is_relative_to(folder.resolve()):
        raise MediaFailure('speech_scope_changed','分段临时路径发生变化，已停止处理')
    wav.unlink()
    return {'source_sha256':sha,'analysis_id':analysis_key(sha),'audio_path':str(audio),
            'duration_seconds':window['duration_seconds'],'silence_verified':silent,'status':'prepared'}
