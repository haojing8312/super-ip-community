"""Frame-align a native talking-head input while preserving every original audio packet."""
import math
from fractions import Fraction

from .edit_media_clock import probe, rational
from .edit_execution_host import derived_file
from .media_runner import MediaFailure, run_command
from .read_verification import file_digest


def prepare_tail(instance, clock, output_rate, runtime):
    video=clock['tracks']['video'];audio=clock['tracks']['audio']
    def end(track):return rational(track['start_q'])+rational(track['duration_q'])
    gap=end(audio)-end(video)
    if gap<=0:return 'source.mp4'
    rate=Fraction(output_rate['num'],output_rate['den'])
    source_rate=rational(video['rate'])
    # At most two input frames of end-of-stream skew. A longer gap, or a
    # nonzero track offset, needs its own media decision before planning.
    if (source_rate<=0 or gap>min(Fraction(1,10),2/source_rate) or
            rational(video['start_q'])!=0 or rational(audio['start_q'])!=0):
        raise MediaFailure('edit_video_coverage','人物视频没有覆盖完整口播，请选用覆盖到最后一句的人物视频。原声已保留。',
                           details={'video_end':float(end(video)),'audio_end':float(end(audio))})
    source=instance/'inputs/source.mp4';target=instance/'inputs/source-tail-aligned.mp4'
    frames=math.ceil(end(audio)*rate)
    # Enough cloned frames for the uncovered tail and rate conversion, even
    # when the source has fewer output ticks than a rounded stream duration.
    padding=math.ceil(gap*rate)+math.ceil(rate/source_rate)+2
    def produce(tmp):
        run_command([runtime.config['ffmpeg'],'-v','error','-nostdin','-n','-i',source,'-map','0:v:0','-map','0:a:0',
                     '-vf',f'fps={rate},tpad=stop_mode=clone:stop={padding},trim=end_frame={frames}',
                     '-c:v','libx264','-preset','veryfast','-crf','17','-c:a','copy','-movflags','+faststart',tmp],
                    cwd=instance,env=runtime.env,log=instance/'presenter-tail.log',stop=runtime.stop,timeout=1800,owned_tree=True)
    def validate(path):
        tracks=probe(path,runtime.config['ffprobe'])['tracks']
        if (int(tracks['video'].get('frames') or 0)!=frames or end(tracks['video'])<end(audio)
                or abs(end(tracks['audio'])-end(audio))>Fraction(1,int(audio['sample_rate']))):
            raise MediaFailure('edit_output_coverage','片尾画面或原声音轨未通过核验。')
    identity={'operation':'native-presenter-tail/1','source':file_digest(source),
              'output_fps':str(rate),'frames':frames,'tail_seconds':float(gap),'audio_codec':'copy'}
    derived_file(target,identity,produce,validate,instance/'prepared-materials')
    return target.name
