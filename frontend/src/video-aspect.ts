import type { ProductionAsset } from './production-api';
export type VideoAspect = 'portrait' | 'landscape';
export const aspectName = (aspect: VideoAspect) => aspect === 'landscape' ? '16:9 横屏' : '9:16 竖屏';

export function assetFitsAspect(asset: Pick<ProductionAsset, 'kind' | 'width' | 'height'>, aspect?: VideoAspect) {
  if (!aspect || !['avatar', 'avatar_image'].includes(asset.kind) || !asset.width || !asset.height) return true;
  return aspect === 'landscape' ? asset.width > asset.height : asset.height > asset.width;
}
