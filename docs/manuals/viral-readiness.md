# 复刻视频的离线预检与验片

[操作手册目录](README.md) · [仓库首页](../../README.md)

在 Windows 版社区工作台的源码根目录运行。使用已装好的 Python 环境、FFmpeg 和 FFprobe。可在配置媒体服务之前检查参考素材，不需要启动工作台。

## 用同一组素材比较三条路线

把有权使用的参考视频和图片放在本机。以下示例使用[测试样例准备](test-fixtures.md)中生成的本机素材，起点是原片第 1.25 秒，检查随后 5 秒。文件名可替换。输出为 JSON，重定向到自己选择的目录。

```powershell
$demo = 'E:\SuperIP-TestCache\fixtures'
.\.venv\Scripts\python.exe -B tools\verify_viral_readiness.py `
  --video "$demo\reference.mp4" --person "$demo\person.png" `
  --product "$demo\product.png" --background "$demo\scene.png" `
  --start 1.25 --seconds 5 --check-config | Set-Content -Encoding utf8 "$demo\preflight.json"
```

| 制作方式 | 参数 | 输入要求 |
| --- | --- | --- |
| 深度复刻 | `--recipe viral_edit` | 一段视频、1–6 张图片，最长 30 秒 |
| 短剧带货 | `--recipe viral_story` | 一段视频、1–9 张图片，至少一张 `--product`，最长 60 秒 |
| 多图成片 | `--recipe viral_max` | 1–9 张图片，最长 30 秒，省略视频和起点 |

省略 `--recipe` 时同时检查三条路线，只有前两条读取视频。图片角色依次为人物 `--person`、服装 `--outfit`、商品 `--product`、场景 `--background`，可重复指定。人物最多两张。一张图同时代表服装和商品时需要指定两次，分占两个位置。

### 读懂报告

- `local_ok` 为真说明本机目录中的模型、工作流输入槽位、基础时长和本次图片或片段的解码检查通过。任一路线失败时报告提供 `issue`，程序以 1 退出。仅选一条路线可以单独检查。
- 仅在显式添加 `--check-config` 时检查社区版连接记录，读取 `SIP_COMMUNITY_HOME` 指定的 E 盘目录，默认 `E:\super-ip-community-data`。只读查询服务名称和匹配直连偏好的布尔状态，不读取密钥字段。发现尚未提交的日志文件时报告 `pending_writes`，稍后再查。
- `configuration.route` 为 `workbuddy` 代表超级 IP API 配置，`runninghub` 代表 RH 直连配置，`null` 表示没有对应连接。无配置时可继续做本机拆镜和分镜编辑。预检不会改变连接设置或读取其他版本资料。
- `online` 恒为 `not_tested`。工具不启动网络请求、不创建制作任务、不核价、不上传素材，也不写入配置或验收结论。配置存在不能证明账号有效、模型在线或具备额度。正式制作时需在工作台核对完整分镜、授权、音频、压缩后的素材、费用及确认范围。

## 已有成片的复核

同一命令仅选一条路线，保留实际输入并添加 `--result` 和下载到本机的成片文件名。例如给上面的预检命令加 `--recipe viral_edit --result "E:\SuperIP-TestCache\fixtures\result.mp4"`。工具检查整条成片能否由 FFmpeg 解码、时长差异是否在 0.12 秒内，并记录宽高和有无音轨。存在音轨也可能是静音。

每次测试单独保存一份报告。对照原片，在报告副本的 `review` 中填写报价、实际消耗与单位、耗时秒数，分别备注人物与服装、商品、对白的验收结果，以及能否发布。未完成的项保留 `null`。同一素材出现多次尝试时，计算单条可用成片成本应包括各次实际扣费。没有可用成片时要保留失败原因。

[返回视频复刻指南](viral-replica.md)
