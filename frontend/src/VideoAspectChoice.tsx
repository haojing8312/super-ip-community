import { aspectName, type VideoAspect } from './video-aspect';
import './video-mode-controls.css';

export default function VideoAspectChoice({ value, onChange, disabled, label = '成片比例' }: {
  value?: VideoAspect; onChange: (value: VideoAspect) => void; disabled?: boolean; label?: string;
}) {
  return <div className="video-aspect-choice" role="group" aria-label={label}>
    <strong>{label}</strong>
    {(['landscape', 'portrait'] as const).map(aspect => <button type="button" key={aspect} disabled={disabled}
      aria-pressed={value === aspect} onClick={() => onChange(aspect)}>
      <i aria-hidden="true" className={aspect}/>{aspectName(aspect)}
    </button>)}
  </div>;
}
