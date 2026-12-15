import { useEffect, useState } from 'react';
import MediaPreview from './MediaPreview';
import type { WorkflowPreview } from './workflow-workspace-api';

const channelNames: Record<string, string> = { douyin: '抖音', xiaohongshu: '小红书', wechat_channels: '视频号', bilibili: 'B站', kuaishou: '快手' };
export default function WorkflowCardPreview({ preview, title, fallbackUrl, retryToken = 0 }: { preview?: WorkflowPreview | null; title: string; fallbackUrl?: string | null; retryToken?: number }) {
  const candidates = [preview?.url, preview?.fallback_url, fallbackUrl].filter((url, i, values): url is string => Boolean(url) && values.indexOf(url) === i);
  const key = `${retryToken}\n${candidates.join('\n')}`;
  const [failure, setFailure] = useState({ key, index: 0 });
  const index = failure.key === key ? failure.index : 0;
  useEffect(() => setFailure({ key, index: 0 }), [key]);
  const url = candidates[index];
  const original = index === 0 && Boolean(preview?.url);
  const video = original ? preview?.kind === 'avatar_video' : url === preview?.fallback_url && preview?.fallback_kind === 'avatar_video';
  const label = original ? preview?.channel ? `${channelNames[preview.channel] || preview.channel}封面` : preview?.label || '封面' : url === preview?.fallback_url ? '数字人预览' : '封面';
  const failed = () => setFailure(previous => ({ key, index: previous.key === key ? previous.index + 1 : 1 }));
  return <div className={`workflow-card-preview${url ? '' : ' workflow-card-preview-empty'}`}>
    {url ? <>{video ? <MediaPreview src={url} muted playsInline preload="metadata" onError={failed} onLoadedMetadata={event => {
      const media = event.currentTarget; if (Number.isFinite(media.duration) && media.duration > 0) media.currentTime = Math.min(.1, media.duration / 2);
    }} /> : <img src={url} alt={`${title}的${label}`} loading="lazy" onError={failed} />}<span>{label}</span></>
      : <><span aria-hidden="true">▧</span><small>{candidates.length ? '预览暂不可用' : '封面待生成'}</small></>}
  </div>;
}
