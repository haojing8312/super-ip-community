import type { EditEffect } from './edit-effects-api';
import { presenterRequirement } from './template-presenter';

export const templateIdentity = (id: string) => id.startsWith('tpl.') ? id.slice(0, id.lastIndexOf('.')) : id;
export const templateAspects = (item: Pick<EditEffect, 'aspect' | 'aspects'>): string[] => item.aspects?.length ? item.aspects : item.aspect ? [item.aspect] : [];
export function templateAspectLabel(item: Pick<EditEffect, 'aspect' | 'aspects'>) {
  const aspects=templateAspects(item);
  return aspects.includes('portrait') && aspects.includes('landscape') ? '横竖屏' : aspects.includes('portrait') ? '竖屏' : aspects.includes('landscape') ? '横屏' : '画幅未标注';
}
export const templateNeedsPreparation = (item: EditEffect) => item.family === 'remote' && !item.personal_package && !item.available
  && (!item.reason || item.reason === '请先准备此模板。');
export const templateCategory = (item: EditEffect) => {
  if (/歌词|\bMV\b|音乐/i.test(item.name)) return '音乐短片';
  if (/照片|相册|人像|拼图|曝光|画廊|万花筒/.test(item.name)) return '照片展示';
  if (/片头|开场|收尾|转场|粒子|锁版/.test(item.name)) return '片头转场';
  if (/宣传|品牌|产品|商务|办公|教程/.test(item.name)) return '产品宣传';
  return (item.modes || []).includes('presenter') || /口播/.test(item.name) ? '口播讲解' : '知识图文';
};
export type TemplatePreferences = { favorites: string[]; recent: string[] };
export type TemplateBrowseState = { query: string; category: string; aspect: string; kind: string; section: string; limit: number; scroll: number; compatibleOnly?: boolean };
export const initialTemplateBrowse = (): TemplateBrowseState => ({ query: '', category: '全部', aspect: 'all', kind: 'all', section: 'recommended', limit: 12, scroll: 0, compatibleOnly: true });
export function readTemplatePreferences(key: string): TemplatePreferences {
  try {
    const value = JSON.parse(localStorage.getItem(key) || '{}');
    return { favorites: Array.isArray(value.favorites) ? value.favorites.filter((v: unknown) => typeof v === 'string').slice(0, 200) : [], recent: Array.isArray(value.recent) ? value.recent.filter((v: unknown) => typeof v === 'string').slice(0, 20) : [] };
  } catch { return { favorites: [], recent: [] }; }
}
/** Stable, diverse starting points; this is not a popularity or AI ranking. */
export function recommendTemplates(items: EditEffect[], count = 8): EditEffect[] {
  const selected: EditEffect[] = [], categories = new Set<string>();
  for (const item of items) {
    const category = templateCategory(item);
    if (!categories.has(category)) { categories.add(category); selected.push(item); }
    if (selected.length === count) return selected;
  }
  for (const item of items) if (!selected.includes(item) && selected.length < count) selected.push(item);
  return selected;
}
export function filterTemplates(items: EditEffect[], browse: TemplateBrowseState, prefs: TemplatePreferences, mismatch: (item: EditEffect) => string) {
  const terms = browse.query.trim().toLowerCase().split(/\s+/);
  const filtered = items.filter(item => terms.every(term => `${item.name} ${templateCategory(item)}`.toLowerCase().includes(term))
    && (browse.category === '全部' || templateCategory(item) === browse.category)
    && (browse.aspect === 'all' || templateAspects(item).includes(browse.aspect))
    && (browse.kind === 'all' || presenterRequirement(item) === browse.kind || (item.modes || ['presenter']).includes(browse.kind as 'presenter' | 'narration'))
    && (browse.section !== 'favorites' || prefs.favorites.includes(templateIdentity(item.id)))
    && (browse.section !== 'recent' || prefs.recent.includes(templateIdentity(item.id)))
    && (browse.compatibleOnly === false || !mismatch(item)));
  if (browse.section === 'recent') filtered.sort((a, b) => prefs.recent.indexOf(templateIdentity(a.id)) - prefs.recent.indexOf(templateIdentity(b.id)));
  return browse.section === 'recommended' ? recommendTemplates(filtered) : filtered;
}

export function pictureAspect(width?: number, height?: number): "portrait" | "landscape" | undefined {
  if (!width || !height || width === height) return undefined;
  return width > height ? "landscape" : "portrait";
}
