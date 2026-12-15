import { forwardRef, useEffect, useState, type AudioHTMLAttributes, type VideoHTMLAttributes } from "react";

export function publicPreviewFallback(_source?: string): string | null { return null; }

/** All video previews share file actions through LocalFileMenu. Downloads use
 * the application's Save As operation rather than Chromium's native menu. */
const MediaPreview = forwardRef<HTMLVideoElement, VideoHTMLAttributes<HTMLVideoElement>>(
  function MediaPreview({ controlsList = "", src, onError, ...props }, ref) {
    const [fallback, setFallback] = useState<string | null>(null);
    useEffect(() => setFallback(null), [src]);
    return <video {...props} src={fallback || src} onError={event => {
      const alternative = publicPreviewFallback(src);
      if (!fallback && alternative) { setFallback(alternative); return; }
      onError?.(event);
    }} ref={ref} controlsList={`${controlsList} nodownload`.trim()} />;
  },
);
export default MediaPreview;

export const AudioPreview = forwardRef<HTMLAudioElement, AudioHTMLAttributes<HTMLAudioElement>>(
  function AudioPreview({ controlsList = "", ...props }, ref) {
    return <audio {...props} ref={ref} controlsList={`${controlsList} nodownload`.trim()} />;
  },
);
