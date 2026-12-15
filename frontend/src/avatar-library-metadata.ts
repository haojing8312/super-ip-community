import type { AvatarStyleItem } from './avatar-style-api';

export type OutfitCategory = 'male' | 'female' | 'unisex' | 'unclassified';
export type OutfitFilter = 'all' | OutfitCategory | 'male-inclusive' | 'female-inclusive';
export const outfitCategoryNames: Record<OutfitCategory, string> = { male: '男装', female: '女装', unisex: '中性', unclassified: '未标注' };
export function outfitCategory(item: AvatarStyleItem): OutfitCategory {
  return item.outfitCategory && item.outfitCategory in outfitCategoryNames ? item.outfitCategory : 'unclassified';
}
export function filterOutfits(items: AvatarStyleItem[], category: OutfitFilter, style: string, season: string, search: string) {
  const text = search.trim().toLocaleLowerCase();
  return items.filter(item => {
    const type = outfitCategory(item);
    const matches = category === 'all' || category === type || category === 'male-inclusive' && (type === 'male' || type === 'unisex') || category === 'female-inclusive' && (type === 'female' || type === 'unisex');
    return matches && (!style || item.styleTags?.includes(style)) && (!season || item.seasons?.includes(season))
      && (!text || [item.name, item.description, item.outfitParts, ...(item.styleTags || [])].filter(Boolean).join(' ').toLocaleLowerCase().includes(text));
  });
}
export function outfitInventory(items: AvatarStyleItem[]) {
  const groups = { male: new Set<string>(), female: new Set<string>(), unisex: new Set<string>(), unclassified: new Set<string>() };
  for (const item of items) if (item.enabled) groups[outfitCategory(item)].add(item.outfitGroupId || item.id);
  return Object.fromEntries(Object.entries(groups).map(([key, ids]) => [key, ids.size])) as Record<OutfitCategory, number>;
}
export function groupScenes(items: AvatarStyleItem[]) {
  const groups = new Map<string, { id: string; name: string; items: AvatarStyleItem[] }>();
  for (const item of items) {
    // Personal and legacy IDs never collide with tenant theme identities.
    const id = item.personal ? `personal:${item.id}` : item.themeId ? `theme:${item.themeId}` : `legacy:${item.id}`;
    const group = groups.get(id) || { id, name: item.themeName || item.name, items: [] };
    group.items.push(item); groups.set(id, group);
  }
  return [...groups.values()];
}
