import type { EditEffect } from './edit-effects-api';

export function presenterRequirement(item: Pick<EditEffect, 'presenter' | 'modes'>) {
  if (item.presenter === 'optional' && item.modes?.length === 1) return item.modes[0] === 'presenter' ? 'required' : 'unsupported';
  return item.presenter || (item.modes?.includes('narration') ? 'unsupported' : 'required');
}
export function presenterLabel(item: Pick<EditEffect, 'presenter' | 'modes'>) {
  return { required: '人物必需', optional: '人物可选', unsupported: '不支持人物' }[presenterRequirement(item)];
}
export function presenterDescription(item: Pick<EditEffect, 'presenter' | 'modes'>) {
  const modes = item.modes || ['presenter'];
  if (modes.includes('presenter') && modes.includes('narration')) return '可使用数字人或真人视频，也可只用配音制作；有视频时保留人物和原声。';
  if (modes.includes('presenter')) return '需要带声音的人物视频，可直接使用已有数字人成片。';
  return '使用配音、文字和图片制作，不接入人物视频；照片类模板仍可使用人物照片。';
}
