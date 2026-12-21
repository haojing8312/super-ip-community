# 超级 IP 工作台社区版 · 首次安装与配置

[操作手册目录](README.md) · [仓库首页](../../README.md)

**工作台无需注册或登录。** 先选一个目标，按顺序完成对应步骤。已能打开工作台？直接从[选择 AI 助手](#3-选择-ai-助手)开始。

| 我想先做什么 | 需要准备 | 做到哪一步 |
| --- | --- | --- |
| 打开工作台看看 | Windows 电脑和安装工具 | [第 1–2 步](#1-检查电脑) |
| 写第一篇稿子 | 已登录的 CodeBuddy Code 或 Codex 命令行工具，任选一个 | [第 3 步](#3-选择-ai-助手) |
| 用照片做一条口播视频 | 再加 FFmpeg、FFprobe、一把超级 IP API Key、一张照片和一段人声 | [第 4–5 步](#4-连接媒体服务) |

**一把 Key 管媒体生成。** 写稿和 AI 剪辑使用所选 AI 助手的账号。首次试做不用申请 RunningHub、火爆熊、火山语音或 MixToken 的密钥，也不用下载 MotionGit 模板、绑定社交账号或修改 `.env`。

[安装与启动](#2-下载并启动) · [常见问题](#常见问题) · [升级和备份](#升级和备份)

## 1 检查电脑

当前提供 Windows 10/11 x64 源码版。准备可写的 **E 盘**，首次安装保持联网。安装脚本和启动脚本都使用 E 盘，只有 C 盘或 D 盘的电脑不能直接照此启动。

| 安装什么 | 用途 |
| --- | --- |
| [PowerShell 7](https://github.com/PowerShell/PowerShell/releases)、[uv](https://docs.astral.sh/uv/getting-started/installation/) | 运行安装脚本、自动准备项目所用的 Python 3.12 |
| [Node.js 22 或更新版本](https://nodejs.org/)（含 npm）、[WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) | 构建界面、显示桌面窗口 |
| [Git](https://git-scm.com/downloads/win) | 选择下文的 Git 下载方式时需要 |
| [FFmpeg 和 FFprobe](https://ffmpeg.org/download.html) | 制作视频时需要。将包含两个程序的 `bin` 目录加入系统或用户的 PATH |

安装完工具后，重新打开 **PowerShell 7**，逐行执行。

```powershell
Test-Path E:\
Get-Command pwsh,uv,node,npm.cmd
node --version
```

第一行应显示 `True`，第二行应列出四个程序，最后一行应为 `v22` 或更高的主版本。WebView2 可在 Windows「设置 → 应用 → 已安装的应用」中核对。

## 2 下载并启动

**两种下载方式选一种。** 安装目录请用新的空目录，已有项目请先看[升级和备份](#升级和备份)。

**方式 A · 下载 ZIP**　[下载 GitHub 主线源码](https://github.com/haojing8312/super-ip-community/archive/refs/heads/main.zip)，完整解压到 E 盘。打开能同时看到 `setup.ps1` 和 `start.cmd` 的那一层文件夹，在此处打开 PowerShell 7。若只看见 `super-ip-community-main` 文件夹，再进入一层。

**方式 B · 使用 Git**　在 PowerShell 7 执行以下两行。

```powershell
git clone https://github.com/haojing8312/super-ip-community.git E:\super-ip-community
Set-Location E:\super-ip-community
```

**两种方式接下来都执行这一步。** 先确认两个文件都存在，再运行安装脚本。

```powershell
Get-Item .\setup.ps1, .\start.cmd
pwsh -NoProfile -File .\setup.ps1
```

等命令结束。如果出现安装错误，先看[常见问题](#常见问题)。安装成功后运行以下检查。

```powershell
Test-Path .\.venv\Scripts\python.exe
Test-Path .\frontend\dist\index.html
```

两行都应为 `True`。双击当前目录的 **`start.cmd`**，或在 PowerShell 7 运行 `.\start.cmd`。看到工作台和左侧导航即为启动成功。以后直接双击即可。

## 3 选择 AI 助手

选择日常使用的一个工具即可。若只装了桌面应用或编辑器插件，请再检查对应的命令行工具（CLI）能否从 PowerShell 运行。

| 工具与官方安装说明 | 在 PowerShell 中检查 | 在工作台中选择 |
| --- | --- | --- |
| [CodeBuddy Code](https://www.codebuddy.cn/docs/cli/installation) | `codebuddy --version` | CodeBuddy |
| [Codex CLI](https://developers.openai.com/codex/cli/) | `codex --version` | Codex |

1. 使用日常打开工作台的 Windows 账号，按官方说明安装所选 CLI。先用上表命令检查版本，再在终端输入 `codebuddy` 或 `codex`，按提示完成该工具的登录。
2. 打开工作台 **设置中心 → AI 与视频工具 → Agent 渠道**，在「默认渠道」选择该工具。先将程序路径留空，模型沿用本机配置。
3. 点击「重新检测」。看见「已找到程序」后，点「保存配置」。如需验证账号和模型可用性，可点「测试模型调用」，这会使用该 AI 工具的账号额度。
4. 在「我的 IP」填写受众和内容方向，去「选题与稿件」试写并保存一篇。可直接使用[咖啡工作室的示例资料和提示词](first-campaign.md)。

**只写稿的用户到这里就完成了。** 能生成正文、保存并重新打开稿件即可，不用填写媒体 Key。

## 4 连接媒体服务

先在 PowerShell 7 检查本机的视频工具。

```powershell
ffmpeg -version
ffprobe -version
```

两条命令都应输出版本信息。若程序已安装但工作台找不到，可在「设置中心 → AI 与视频工具」的「数字人视频工具」卡片点击「打开制作设置」。展开「高级设备配置 → 字幕与视频输出」，分别指定 `ffmpeg.exe` 和 `ffprobe.exe` 的完整路径，点击「保存设备配置」。

### 申请、保存并验证 Key

1. 打开 **设置中心 → API Key 管理**，点「WorkBuddy 资源站申请 Key」，也可直接去[个人 API Key 与积分管理](https://workbuddy.taoofagi.com/api-keys/)。
2. 只在网站完成账号验证，点击「创建 API Key」并复制完整密钥。已有有效 Key 可以直接使用。
3. 回到工作台，把以 `wb_` 开头的完整密钥粘贴到 **超级 IP API** 输入框，点击「保存」。首次使用保持「高级设置 · 第三方 API Key」折叠即可。
4. 点击「测试连接」。看到「连接成功」后，核对列出的服务。下例需要**音频生成、照片数字人、录音转写**，并且声音模型列表里能选到 **IndexTTS2**。

![设置中心的统一 Key 入口。图中使用模拟权限，实际能力以测试结果为准。](../images/unified-key.png)

「已保存」只说明格式通过。**保存和测试连接不会创建付费媒体任务。** 若提示当前没有开通服务，先到资源站核对账号权限。密钥只在创建时完整显示，不要放进截图、聊天、代码或反馈工单。泄露后应在网站撤销并重新创建。

## 5 试做第一条数字人口播

先准备一段自己有权使用的清晰单人录音和一张竖屏正面照。建议录制 10–20 秒的 WAV 或 MP3，照片用 JPG 或 PNG，控制在 20 MB 以内。以下示例使用参考音色配音，无需先做声音克隆。

> **费用提醒**　选择素材和填写文稿后，工作台在准备报价时就可能上传所需文件和文案。只想检查配置，可以在第 4 步结束。开始制作后会连续提交付费任务，先在资源站核对可用积分。

1. 在「声音管理」选择「上传音频」或「直接录音」，保存并试听。在「形象管理 → 添加形象」选择人物照片并保存。
2. 打开 **爆款流水线 → 新建制作 → 一键成片**。选择竖屏，在「内容来源」选择「已有稿件」，输入下面的标题与完整稿件。
3. 按表设置。只做一条，先用内置模板。

**只用 Codex 时请先看封面设置。** 新建方案可能默认使用 CodeBuddy 生成 AI 封面，超级 IP API Key 不提供这项授权。如果已有本地封面方案，可在「更多制作设置 → 制作方案」选择。若没有该方案且当前页面没有封面选项，选择「逐步制作」，在封面步骤展开「高级：手动排版与图层编辑」，从成片选帧、添加文字并点「生成封面」。

**标题**　手冲咖啡太苦怎么办

**完整稿件**

> 手冲咖啡太苦？试试把咖啡粉磨粗一点。其他条件先别动，尝一口，看看苦味有没有变淡。

| 项目 | 本次选择 |
| --- | --- |
| 声音 | 刚保存的声音样本，模型选 IndexTTS2 |
| 形象 | 图片，选择刚保存的照片和「高级版」 |
| 字幕 | 新方案默认开启。使用已有方案时核对是否包含字幕转写 |
| 剪辑效果 | 清晰讲解 · 竖屏 |
| 开始时间 | 现在 |

展开右侧「本次制作 → 预计报价」，核对声音生成、数字人视频和字幕转写。**预计报价用于判断提交成本，实际扣费以已结算金额为准。** 预留和实扣不要相加。若提示暂时无法估算，先核对服务权限和报价，再决定是否继续。

确认后点「开始制作」，保持工作台运行。完成后播放视频，核对开头、结尾、口型、字幕和封面。一键成片不会自动发布到社交平台。如有中断，先回到原任务核对进度和结算，避免重复生成。

## 常见问题

| 看到什么 | 先检查什么 |
| --- | --- |
| 找不到 `setup.ps1` | 用 `Get-Location` 确认当前目录在 E 盘，且能同时看到安装和启动脚本。不要直接从压缩包运行 |
| 安装中断，或提示缺少 uv、npm | 补齐第 1 步的工具，重新打开终端，在原源码目录再跑安装。首次安装不要加 `-Offline` |
| 启动没有窗口 | 检查第 2 步的两个生成文件和 WebView2。运行 `Get-NetTCPConnection -LocalPort 34720 -State Listen -ErrorAction SilentlyContinue` 检查端口，先确认是否已启动，勿终止未知进程 |
| 找到了 CLI，模型调用却失败 | 在终端用对应工具确认登录和模型权限。换回默认模型，再点「重新检测」和「测试模型调用」 |
| 已保存 Key，但没有想用的服务 | 点「测试连接」，核对服务和模型。使用过直连的用户还要检查「高级设置」中是否有「当前优先直连」 |
| 一直提示要克隆声音 | 检查是否选择了普通版配音。本例选择 IndexTTS2 和参考录音。普通版需要先克隆音色 |
| 照片或模板不可选 | 检查照片和成片的横竖比例、人物模式及模板画幅，先用内置「清晰讲解」排查 |

如果此前已经配置过厂商 Key，想全部改走统一 Key，请展开「高级设置」，将标有「当前优先直连」的服务逐个改为「改用超级 IP API」。详情见[服务对照表](quickstart.md#高级设置--第三方-api-key)。

## 升级和备份

退出社区版后，备份当前项目、以下资料目录及自己另选的工作目录。新版本放到独立源码目录，重新运行安装脚本。默认资料目录会复用，避免同时启动两份客户端。更换 Windows 用户后需重新填写密钥。

| 位置 | 用途 |
| --- | --- |
| 当前源码目录 | 程序、依赖和启动入口 `start.cmd` |
| `E:\super-ip-community-data` | 默认项目资料、加密密钥和浏览器数据，勿公开分享 |
| `E:\super-ip-community-cache` | 默认安装缓存 |
| `127.0.0.1:34720` | 社区版本机服务，请勿暴露到公网 |

[回到首页](../../README.md) · [厂商直连、计费和模板说明](quickstart.md#超级-ip-api) · [获客示例](acquisition.md) · [反馈问题](../../CONTRIBUTING.md)
