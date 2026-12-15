import CloudSpeechModelSelect, { selectedCloudSpeechModel } from './CloudSpeechModelSelect';
import { SpeechSpeedControl } from './SpeechControls';
import { speechProfile } from './speech-controls';
import type { CloudContext } from './cloud-media-api';
import type { PresetOptions } from './quick-production-api';

export function narrationSpeechProfile(context: CloudContext | null, execution: 'cloud' | 'local', code?: string) {
  return execution === 'cloud' ? selectedCloudSpeechModel(context, code || 'provider-default').speech : speechProfile('local');
}

/** Same model metadata, speed range and serialization in workflow and connector settings. */
export default function NarrationControls({ context, execution, values, onChange, disabled }: {
  context: CloudContext | null; execution: 'cloud' | 'local'; values: PresetOptions['narration'];
  onChange: (values: PresetOptions['narration']) => void; disabled?: boolean;
}) {
  const profile = narrationSpeechProfile(context, execution, values.model_code);
  return <>
    {execution === 'cloud' && <CloudSpeechModelSelect context={context} value={values.model_code || 'provider-default'} disabled={disabled} onChange={model_code => onChange({ ...values, model_code })} />}
    <SpeechSpeedControl profile={profile} values={values} disabled={disabled} showDetail={false} onChange={patch => onChange({ ...values, ...patch })} />
    {!profile.controls.speed.supported && values.speed !== profile.controls.speed.default && <p className="speech-help" role="status">当前模型不支持 {values.speed}× 语速。<button type="button" className="pd-text-button" disabled={disabled} onClick={()=>onChange({...values,speed:profile.controls.speed.default})}>恢复默认语速</button></p>}
  </>;
}
