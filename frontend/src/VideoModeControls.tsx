import VideoAspectChoice from './VideoAspectChoice';
import './video-mode-controls.css';

export type VideoMode = 'presenter' | 'narration';
import type { VideoAspect } from './video-aspect';
export type { VideoAspect } from './video-aspect';

/** Shared output choices. The final video aspect is explicit, independent of cover previews. */
export default function VideoModeControls({ mode, aspect, disabled, onMode, onAspect, aspectLabel }: {
  aspectLabel?: string; mode: VideoMode; aspect: VideoAspect; disabled?: boolean;
  onMode: (mode: VideoMode) => void; onAspect: (aspect: VideoAspect) => void;
}) {
  return <div className="video-mode-controls">
    <VideoAspectChoice label={aspectLabel} value={aspect} disabled={disabled} onChange={onAspect} />
    <label>画面方式<select aria-label="画面方式" disabled={disabled} value={mode} onChange={event => onMode(event.target.value as VideoMode)}><option value="presenter">使用数字人</option><option value="narration">无数字人</option></select></label>
  </div>;
}
