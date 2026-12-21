# 测试样例准备

[操作手册目录](README.md) · [测试操作手册](testing.md) · [仓库首页](../../README.md)

基础测试使用独立的本机资料库。下面的色块片只用来核对切点、标记坐标、图片槽位和文件格式。它没有真人、商品或声音，不能用来评价模型效果。请勿导入日常账号，也无需上传到媒体服务。

## 生成一段 12 秒视频和三张图

完成[工具安装](initial-setup.md)，确认 PowerShell 7 中能运行 `ffmpeg` 和 `ffprobe`。复制整段执行。若输出文件已存在，脚本会停止以保护原文件。沿用已经生成的样例时，直接运行下方核对命令即可。

```powershell
$ErrorActionPreference = 'Stop'
$d = 'E:\SuperIP-TestCache\fixtures'
$env:TEMP = $env:TMP = $env:TMPDIR = 'E:\SuperIP-TestCache\temp'
New-Item -ItemType Directory -Force -Path $env:TEMP,$d | Out-Null
$video = Join-Path $d 'reference.mp4'
ffmpeg -hide_banner -loglevel error -nostdin -n `
  -f lavfi -i 'color=c=red:s=1280x720:r=24:d=3' `
  -f lavfi -i 'color=c=blue:s=1280x720:r=24:d=5' `
  -f lavfi -i 'color=c=yellow:s=1280x720:r=24:d=4' `
  -filter_complex '[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]' -map '[v]' `
  -an -c:v libx264 -preset veryfast -pix_fmt yuv420p -movflags +faststart $video
if ($LASTEXITCODE -ne 0) { throw '视频生成失败，请检查 FFmpeg 和已有文件' }
foreach ($cut in @(@{at=1;file='person.png'},@{at=4;file='scene.png'},@{at=9;file='product.png'})) {
  ffmpeg -hide_banner -loglevel error -nostdin -n -ss $cut.at -i $video `
    -frames:v 1 -threads 1 (Join-Path $d $cut.file)
  if ($LASTEXITCODE -ne 0) { throw "生成失败 $($cut.file)" }
}
```

## 核对文件

```powershell
$d = 'E:\SuperIP-TestCache\fixtures'
ffprobe -v error -show_entries format=duration -of default=nw=1 "$d\reference.mp4"
Get-ChildItem -LiteralPath $d -File | Select-Object Name,Length
```

视频应为 12 秒，四个文件大小都应大于 0。打开视频核对以下时间段。

| 时间段 | 颜色 | 对应图片 | 用途 |
| --- | --- | --- | --- |
| 0–3 秒 | 红 | `person.png` | 人物参考槽位 |
| 3–8 秒 | 蓝 | `scene.png` | 场景参考槽位 |
| 8–12 秒 | 黄 | `product.png` | 商品参考槽位 |

## 分组使用

- B 组直接复制[测试手册](testing.md)中的评论。B07 留到最后单独导入，以免影响前面的数量核对。
- C03 从第 0 秒开始拆完整视频。C04 在第 1 秒标记两处。C05 使用上表图片。
- D 组另用仓库内的[行业交付包](../../examples/industry)和[分镜配方](../../examples/viral)。D06 运行手册中的预检命令，检查从第 1.25 秒开始的 5 秒片段。
- E 组按具体用例另备获准使用的账号和素材，单独记录授权范围。
