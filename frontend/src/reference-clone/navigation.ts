import type { ReferenceEntry, ReferenceSetting, ReferenceStep } from './types';

export const REFERENCE_ENTRIES: ReadonlyArray<{ id: ReferenceEntry; label: string; icon: string; separator?: boolean }> = [
  { id: 'workflow', label: '爆款流水线', icon: 'house' },
  { id: 'legacy', label: '旧工作流', icon: 'beaker' },
  { id: 'voices', label: '声音管理', icon: 'volume-up', separator: true },
  { id: 'avatars', label: '形象管理', icon: 'camera-video' },
  { id: 'materials', label: '素材管理', icon: 'folder' },
  { id: 'tasks', label: '任务中心', icon: 'list-ul' },
  { id: 'accounts', label: '发布平台', icon: 'person', separator: true },
  { id: 'settings', label: '设置', icon: 'gear' },
  { id: 'help', label: '帮助', icon: 'question-circle' },
];

export const REFERENCE_STEPS: ReadonlyArray<{ id: ReferenceStep; label: string; detail: string; icon: string }> = [
  { id: 1, label: '内容来源', detail: '导入内容或创作文案', icon: 'lightbulb' },
  { id: 2, label: '改写文案', detail: '智能改写文案', icon: 'pencil' },
  { id: 3, label: '声音生成', detail: '生成自然音频', icon: 'volume-up' },
  { id: 4, label: '视频生成', detail: '生成视频素材', icon: 'camera-video' },
  { id: 5, label: '网感剪辑', detail: '打造爆款节奏', icon: 'scissors' },
  { id: 6, label: '最终视频', detail: '成片、封面与导出', icon: 'image' },
  { id: 7, label: '多平台发布', detail: '官方发布与登记', icon: 'rocket' },
];

export const REFERENCE_SETTINGS: ReadonlyArray<{ id: ReferenceSetting; label: string; icon: string }> = [
  { id: 'general', label: '常规设置', icon: 'gear' },
  { id: 'models', label: '模型设置', icon: 'pc-display' },
  { id: 'prompts', label: '提示词管理', icon: 'pencil' },
  { id: 'data', label: '数据设置', icon: 'database' },
  { id: 'updates', label: '软件更新', icon: 'cloud-arrow-down' },
];
