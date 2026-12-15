import { api } from './api';
import { useConfirmDialog } from './ConfirmDialog';
import { useEffect, useRef } from 'react';

type FeeInput = { scope: 'video' | 'production' | 'ai-edit'; source_id: string; request_id: string;
  operations: ('speech_transcribe' | 'speech_align')[]; expected_version?: number };
type Fee = { id: string; points: string; duration_seconds: number; accepted: boolean;
  segment_count?: number; completed_segment_count?: number; billed_audio_seconds?: number };

/** Called by the originating action, before starting its background task. */
export function useTaskSpeechFees(active = true) {
  const confirm = useConfirmDialog(active);
  const lifetime = useRef(new AbortController());
  const available = useRef(active); available.current = active;
  useEffect(() => { const controller = new AbortController(); lifetime.current = controller; return () => controller.abort(); }, [active]);
  return async (input: FeeInput, label: string): Promise<boolean> => {
    if (!available.current) return false;
    const signal = lifetime.current.signal;
    const { fee } = await api<{ fee: Fee }>('/speech/task-fees', { method: 'POST', body: JSON.stringify({ ...input, settlement: 'actual_usage' }), signal });
    if (signal.aborted || !available.current) return false;
    if (fee.accepted) return true;
    const segmented = (fee.segment_count || 1) > 1;
    if (!await confirm({ title: `确认${label.replace(/^开始/, '')}`,
      message: segmented ? `视频最多分为 ${fee.segment_count} 段提取并合并完整文字稿。已完成 ${fee.completed_segment_count || 0} 段会直接复用；已提交的原请求会先核对。` : '本次所需的语音识别和字幕同步会随任务自动完成。',
      summary: [{ label: '视频时长', value: fee.duration_seconds.toFixed(2)+' 秒' }, ...(Number(fee.points)>0 ? [{label:'预计费用',value:fee.points+' 积分'}] : [])],
      note: '使用超级 IP API 时按实际结算消耗资源站积分。仅在第三方直连时，长文打轴需要 RunningHub 临时上传。',
      confirmLabel: `确认并${label}`, cancelLabel: '暂不开始', signal })) return false;
    await api(`/speech/task-fees/${encodeURIComponent(fee.id)}/accept`, { method: 'POST', body: JSON.stringify({ quote_id: fee.id, accepted_points: fee.points }), signal });
    return !signal.aborted && available.current;
  };
}
