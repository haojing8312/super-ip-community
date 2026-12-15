import { AudioPreview } from "../MediaPreview";
import { useEffect, useRef, useState } from "react";
const playIcon = new URL("./icons/play-circle.svg", import.meta.url).href;
const pauseIcon = new URL("./icons/pause-circle.svg", import.meta.url).href;
const volumeIcon = new URL("../reference-clone/icons/volume-up.svg", import.meta.url).href;

const peakCache = new Map<string, number[]>();
const timeLabel = (seconds: number) => `${Math.floor(seconds / 60).toString().padStart(2, "0")}:${Math.floor(seconds % 60).toString().padStart(2, "0")}`;

/** The waveform is measured from the actual audio. Native controls remain available if decoding fails. */
export default function AudioWaveform({ src, label, duration: initialDuration = 0, compact = false }: {
  src: string; label: string; duration?: number; compact?: boolean;
}) {
  const audio = useRef<HTMLAudioElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const [peaks, setPeaks] = useState<number[] | null>(() => peakCache.get(src) || null);
  const [fallback, setFallback] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [current, setCurrent] = useState(0);
  const [duration, setDuration] = useState(initialDuration);
  const [volume, setVolume] = useState(1);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    setPeaks(peakCache.get(src) || null); setFallback(false); setCurrent(0); setPlaying(false); setDuration(initialDuration);
    if (peakCache.has(src)) return;
    const controller = new AbortController(); let stopped = false; let decoder: AudioContext | null = null;
    async function measure() {
      try {
        const response = await fetch(src, { credentials: "same-origin", signal: controller.signal });
        if (!response.ok) throw new Error("Audio unavailable");
        const bytes = await response.arrayBuffer(); if (stopped) return;
        decoder = new AudioContext();
        const buffer = await decoder.decodeAudioData(bytes); if (stopped) return;
        const samples = buffer.getChannelData(0), count = 180;
        const measured = Array.from({ length: count }, (_, index) => {
          const start = Math.floor(index * samples.length / count), end = Math.floor((index + 1) * samples.length / count);
          let peak = 0;
          for (let sample = start; sample < end; sample++) peak = Math.max(peak, Math.abs(samples[sample]));
          return peak;
        });
        if (peakCache.size >= 12) peakCache.delete(peakCache.keys().next().value!);
        peakCache.set(src, measured); setPeaks(measured);
      } catch { if (!stopped) setFallback(true); }
      finally { if (decoder && decoder.state !== "closed") void decoder.close().catch(() => {}); }
    }
    void measure();
    return () => { stopped = true; controller.abort(); if (decoder && decoder.state !== "closed") void decoder.close().catch(() => {}); };
  }, [src, initialDuration]);
  useEffect(() => {
    const element = canvas.current; if (!element) return;
    const observer = new ResizeObserver(entries => setWidth(entries[0]?.contentRect.width || 0));
    observer.observe(element); return () => observer.disconnect();
  }, [peaks, fallback]);
  useEffect(() => {
    const element = canvas.current; if (!element || !peaks || width <= 0) return;
    const height = compact ? 38 : 68, pixelRatio = window.devicePixelRatio || 1;
    element.width = width * pixelRatio; element.height = height * pixelRatio;
    const context = element.getContext("2d"); if (!context) return;
    context.scale(pixelRatio, pixelRatio); context.clearRect(0, 0, width, height);
    const style = getComputedStyle(element), activeColor = style.getPropertyValue("--wave-active").trim() || "#cd92ed", idleColor = style.getPropertyValue("--wave-idle").trim() || "#825c98";
    const max = Math.max(.001, ...peaks), count = Math.min(peaks.length, Math.floor(width / 4)), spacing = width / count;
    for (let index = 0; index < count; index++) {
      const peak = peaks[Math.floor(index * peaks.length / count)];
      const amplitude = Math.max(2, peak / max * (height - 8));
      context.fillStyle = index / count <= current / (duration || 1) ? activeColor : idleColor;
      context.fillRect(index * spacing, (height - amplitude) / 2, Math.max(1, spacing - 2), amplitude);
    }
  }, [peaks, width, current, duration, compact]);
  async function toggle() {
    const element = audio.current; if (!element) return;
    if (element.paused) { try { await element.play(); } catch { setFallback(true); } }
    else element.pause();
  }
  return <div className={`pd-wave-player${compact ? " pd-wave-compact" : ""}`}>
    <AudioPreview ref={audio} controls={!peaks || fallback} className={!peaks || fallback ? "pd-wave-native" : "pd-wave-element"} preload="metadata" src={src} aria-label={label}
      onLoadedMetadata={event => { const value = event.currentTarget.duration; if (Number.isFinite(value)) setDuration(value); event.currentTarget.volume = volume; }}
      onVolumeChange={event => setVolume(event.currentTarget.muted ? 0 : event.currentTarget.volume)}
      onTimeUpdate={event => setCurrent(event.currentTarget.currentTime)} onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} onEnded={() => setPlaying(false)} onError={() => setFallback(true)} />
    {peaks && !fallback && <>
      <div className="pd-wave-main"><button type="button" className="pd-wave-play" aria-label={`${playing ? "暂停" : "播放"}${label}`} onClick={() => void toggle()}><img src={playing ? pauseIcon : playIcon} alt="" /></button>
        <div className="pd-wave-track"><canvas ref={canvas} aria-hidden="true" /><input type="range" aria-label={`${label}播放进度`} min="0" max={duration || 1} step="0.01" value={Math.min(current, duration || 1)} disabled={!duration} onChange={event => { if (audio.current) { audio.current.currentTime = Number(event.target.value); setCurrent(audio.current.currentTime); } }} /></div>
      </div>
      <div className="pd-wave-controls"><time>{timeLabel(current)}</time><label className="pd-wave-volume"><img src={volumeIcon} alt="" /><input type="range" aria-label={`${label}音量`} min="0" max="1" step="0.01" value={volume} onChange={event => { const next = Number(event.target.value); setVolume(next); if (audio.current) { audio.current.muted = false; audio.current.volume = next; } }} /><span>{Math.round(volume * 100)}</span></label><time>{timeLabel(duration)}</time></div>
    </>}
  </div>;
}
