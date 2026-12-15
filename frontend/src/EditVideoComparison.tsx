import { useScopedError } from "./Notifications";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import MediaPreview from "./MediaPreview";

type Item = { id: string; title: string; src?: string; footer: ReactNode };

function ComparisonVideo({ item, videos, muted, onReady, onError }: {
  item: Item; videos: Map<string, HTMLVideoElement>; muted: boolean;
  onReady: () => void; onError: () => void;
}) {
  const attach = useCallback((video: HTMLVideoElement | null) => {
    if (!video) return;
    videos.set(item.id, video);
    return () => { video.pause(); videos.delete(item.id); };
  }, [item.id, videos]);
  return <MediaPreview ref={attach} controls preload="auto" src={item.src} muted={muted}
    aria-label={`对比视频 ${item.title}`} onLoadedMetadata={onReady} onError={onError} />;
}

export default function EditVideoComparison({ items }: { items: Item[] }) {
  const videos = useRef(new Map<string, HTMLVideoElement>());
  const [audioId, setAudioId] = useState(items[0]?.id || "");
  const [readyIds, setReadyIds] = useState<string[]>([]);
  const [error, setError] = useScopedError();
  const generation = useRef(0);
  const ready = items.length > 0 && items.every(item => readyIds.includes(item.id));
  function pauseAll() {
    generation.current += 1;
    for (const video of videos.current.values()) video.pause();
  }
  useEffect(() => () => { pauseAll(); }, []);
  async function playAll(restart = false) {
    pauseAll();
    const attempt = generation.current;
    const players = [...videos.current.values()];
    const first = videos.current.get(items[0]?.id);
    const position = restart || first?.ended ? 0 : first?.currentTime || 0;
    setError("");
    const results = await Promise.allSettled(players.map(video => {
      video.currentTime = Math.min(position, video.duration || 0);
      return video.play();
    }));
    if (attempt !== generation.current) return;
    if (results.some(result => result.status === "rejected")) {
      pauseAll();
      setError("部分视频未能播放，请重试或使用视频上的播放按钮。");
    }
  }
  return <>
    <div className="ee-playback-toolbar" aria-label="对比播放控制">
      <button type="button" className="pd-primary" disabled={!ready} onClick={() => void playAll()}>一起播放</button>
      <button type="button" className="pd-secondary" onClick={pauseAll}>全部暂停</button>
      <button type="button" className="pd-secondary" disabled={!ready} onClick={() => void playAll(true)}>从头一起播放</button>
      <label>播放声音<select aria-label="播放声音" value={audioId} onChange={event => setAudioId(event.target.value)}>
        <option value="">全部静音</option>
        {items.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
      </select></label>
    </div>
    <p className="ee-caption">一起播放会对齐到第一个视频的当前时间；也可分别拖动和播放，仅所选版本播放声音。</p>
    {error && <p className="ee-notice" role="alert">{error}</p>}
    <div className="ee-comparison" data-video-comparison-group>{items.map(item => <div key={item.id}>
      <h4>{item.title}</h4>
      <ComparisonVideo item={item} videos={videos.current} muted={audioId !== item.id}
        onReady={() => setReadyIds(previous => previous.includes(item.id) ? previous : [...previous, item.id])}
        onError={() => { setReadyIds(previous => previous.filter(id => id !== item.id)); setError("部分视频加载失败，请关闭对比后重新打开。"); }} />
      {item.footer}
    </div>)}</div>
  </>;
}
