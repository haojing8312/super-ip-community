"""Freeze new manual plans' covers by purpose without modifying source files."""
from io import BytesIO
from pathlib import Path
from math import gcd
import re
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

from .cover_platforms import platform_slots
from .publishing import _cover_bytes, file_hash, PublishingError
from .manual_publishing_models import NAMES


def adapt_cover(raw, size, *, legacy=False, pixel_alignment=2):
    """Resize matching ratios; only explicitly frozen legacy jobs may add a backdrop."""
    with Image.open(BytesIO(raw)) as original:
        if original.width * original.height > 24_000_000:
            raise PublishingError("cover_too_large", "封面尺寸过大，请缩小图片后重试", 400)
        source = ImageOps.exif_transpose(original).convert("RGB")
        if source.size == size:
            canvas = source
        elif all(target - actual <= pixel_alignment for target, actual in
                 zip(size, ImageOps.contain(source, size).size)):
            # Image providers can quantize a requested side to a 16px block.
            # Preserve the foreground's aspect and every pixel; extend only the
            # few missing edge pixels, without blur, cropping or stretching it.
            foreground = ImageOps.contain(source, size, method=Image.Resampling.LANCZOS)
            left, top = (size[0]-foreground.width)//2, (size[1]-foreground.height)//2
            canvas = Image.new('RGB', size)
            canvas.paste(foreground, (left, top))
            right = size[0]-left-foreground.width
            bottom = size[1]-top-foreground.height
            if left: canvas.paste(foreground.crop((0,0,1,foreground.height)).resize((left,foreground.height)), (0,top))
            if right: canvas.paste(foreground.crop((foreground.width-1,0,foreground.width,foreground.height)).resize((right,foreground.height)), (size[0]-right,top))
            if top: canvas.paste(canvas.crop((0,top,size[0],top+1)).resize((size[0],top)), (0,0))
            if bottom: canvas.paste(canvas.crop((0,size[1]-bottom-1,size[0],size[1]-bottom)).resize((size[0],bottom)), (0,size[1]-bottom))
        elif legacy:
            canvas = ImageOps.fit(source, size, method=Image.Resampling.LANCZOS)
            canvas = ImageEnhance.Brightness(canvas.filter(ImageFilter.GaussianBlur(max(size) * .025))).enhance(.55)
            foreground = ImageOps.contain(source, size, method=Image.Resampling.LANCZOS)
            canvas.paste(foreground, ((size[0]-foreground.width)//2, (size[1]-foreground.height)//2))
        else:
            raise PublishingError('cover_ratio_missing',
                f'缺少 {size[0]}×{size[1]} 对应比例的封面，请在标题封面中生成或上传该比例；已有图片保留，不使用模糊背景补齐', 409)
        stream = BytesIO(); canvas.save(stream, "PNG")
        if stream.tell() > 10 * 1024 * 1024:
            raise PublishingError("cover_too_large", "封面文件过大，请压缩图片后重试", 400)
        return stream.getvalue()


def account_directory(index, name):
    # Prefix prevents Windows device names; limit length and discard separators,
    # control characters and trailing dots/spaces from user-supplied labels.
    label = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', '_', name)[:32].strip(' .')
    return f"账号{index:02d}_{label or '未命名'}"


def freeze_covers(folder, target_id, platform, metadata, variants, fallback, *, account_folder=None):
    slots = platform_slots(platform, metadata)
    supplied = {v.usage: v.data_url for v in variants}
    if len(supplied) != len(variants) or any(key not in {s['key'] for s in slots} for key in supplied):
        raise PublishingError("invalid_cover_usage", "封面用途与本次平台或视频画幅不匹配，请重新准备", 400)
    result = []
    destination = folder / NAMES[platform]
    if account_folder:
        destination /= account_folder
    for slot in slots:
        data = supplied.get(slot['key'])
        if not data and not fallback and not supplied: continue
        raw = _cover_bytes(data)[0] if data else Path(fallback).read_bytes() if fallback else _cover_bytes(next(iter(supplied.values())))[0]
        try:
            try:
                content = adapt_cover(raw, (slot['width'], slot['height']))
            except PublishingError as exc:
                if exc.code != 'cover_ratio_missing':
                    raise
                # Covers are optional in a manual handoff. A shared portrait
                # cannot supply a horizontal purpose; keep the original and
                # the available purposes without blocking the entire plan.
                if not data:
                    continue
                # Explicit purpose images must not disappear either. Preserve
                # their real dimensions and label them as originals, never as
                # a successfully fitted platform cover.
                with Image.open(BytesIO(raw)) as original:
                    original_size = ImageOps.exif_transpose(original).size
                content = adapt_cover(raw, original_size)
                divisor = gcd(*original_size)
                slot = {**slot, 'width': original_size[0], 'height': original_size[1],
                        'ratio': f'{original_size[0] // divisor}:{original_size[1] // divisor}',
                        'name': slot['name'] + '（原图）',
                        'upload_hint': '已保留原图，可在官网选择或调整封面；不影响继续发布。'}
            with Image.open(BytesIO(content)) as exported:
                width, height = exported.size
            if (width, height) != (slot['width'], slot['height']):
                raise ValueError('Export dimensions do not match the purpose')
            with Image.open(BytesIO(raw)) as original:
                adapted = original.size != (slot['width'], slot['height'])
        except (OSError, ValueError, Image.DecompressionBombError):
            raise PublishingError("invalid_cover", "封面图片无法读取，请重新选择 PNG 或 JPG 图片", 400) from None
        divisor = gcd(width, height)
        ratio = f"{width // divisor}比{height // divisor}"
        purpose = slot['name'].removeprefix(NAMES[platform])
        destination.mkdir(parents=True, exist_ok=True)
        path = destination / f"{NAMES[platform]}_{purpose}_{ratio}_{width}x{height}.png"
        path.write_bytes(content)
        result.append({**slot, "path": str(path), "sha256": file_hash(path),
                       "adapted": adapted, "directory_label": destination.relative_to(folder).as_posix()})
    return result
