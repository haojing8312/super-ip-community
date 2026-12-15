import { useEffect, useState } from "react";

function waveformPeaks(samples: Float32Array, count = 120) {
  const values = Array.from({ length: count }, (_, index) => {
    const from = Math.floor(index * samples.length / count), to = Math.floor((index + 1) * samples.length / count);
    let peak = 0;
    for (let i = from; i < to; i += Math.max(1, Math.floor((to - from) / 100))) peak = Math.max(peak, Math.abs(samples[i]));
    return peak;
  });
  const maximum = Math.max(.001, ...values);
  return values.map(value => value / maximum);
}

function videoTimeline(file: File): Promise<number | null> {
  return new Promise(resolve => {
    const video = document.createElement("video"), url = URL.createObjectURL(file);
    let done = false;
    const finish = (duration: number | null) => {
      if (done) return;
      done = true; clearTimeout(timer); video.removeAttribute("src"); video.load(); URL.revokeObjectURL(url); resolve(duration);
    };
    const timer = window.setTimeout(() => finish(null), 1500);
    video.preload = "metadata";
    video.onloadedmetadata = () => finish(video.videoWidth > 0 && Number.isFinite(video.duration) && video.duration > 0 ? video.duration : null);
    video.onerror = () => finish(null);
    video.src = url;
  });
}

// Timers and container metadata are only fallbacks; decoded samples determine a recording's real length.
export function useAudioSamplePreview(file: File | null) {
  const [preview, setPreview] = useState<{ file: File; duration: number; peaks: number[] } | null>(null);
  useEffect(() => {
    setPreview(null);
    if (!file || file.size > 50 * 1024 * 1024) return;
    let disposed = false;
    let decoder: AudioContext;
    try { decoder = new AudioContext(); } catch { return; }
    void (async () => {
      try {
        const [decoded, timeline] = await Promise.all([decoder.decodeAudioData(await file.arrayBuffer()), videoTimeline(file)]);
        if (!disposed) setPreview({ file, duration: timeline ?? decoded.length / decoded.sampleRate, peaks: waveformPeaks(decoded.getChannelData(0)) });
      } catch { /* Unsupported browser codecs are inspected by the shared import service. */ }
      finally { if (decoder.state !== "closed") void decoder.close().catch(() => {}); }
    })();
    return () => { disposed = true; if (decoder.state !== "closed") void decoder.close().catch(() => {}); };
  }, [file]);
  return preview?.file === file ? preview : null;
}

export function audioSelectionEnd(total: number, previous: number, previousDuration: number) {
  return previous <= 0 || Math.abs(previous - Math.min(30, previousDuration)) < .001
    ? Math.min(30, total) : Math.min(previous, total);
}
