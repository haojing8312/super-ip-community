# 快速上手

先写一篇稿子，再决定要接入哪些媒体服务。当前发布的是 Windows 源码预览版，尚未提供签名安装包。请从 [GitHub 仓库](https://github.com/haojing8312/super-ip-community) 获取对应版本。

## 一、检查电脑

准备 Windows 10/11 x64、可写的 E 盘、[PowerShell 7](https://github.com/PowerShell/PowerShell/releases)、[Git](https://git-scm.com/downloads/win)、[uv](https://docs.astral.sh/uv/getting-started/installation/)、[Node.js 22 或更新版本](https://nodejs.org/)（含 npm）和 [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)。视频功能需要能从命令行运行 [FFmpeg 和 FFprobe](https://ffmpeg.org/download.html)。

在 PowerShell 7 里逐条检查。

```powershell
Test-Path E:\
Get-Command git,uv,node,npm.cmd,pwsh
node --version
Get-Command ffmpeg,ffprobe
```

第一行应返回 True。命令缺失时先装相应工具，关闭并重新打开终端。首次安装会用 uv 准备 Python 3.12，无需把 Python 包装到全局环境。

## 二、安装并启动

选一个尚未占用的目录，执行下面三行。若用 GitHub 的 Download ZIP，请完整解压到 E 盘，进入包含 setup.ps1 的目录，从第三行开始。

```powershell
git clone https://github.com/haojing8312/super-ip-community.git E:\super-ip-community
Set-Location E:\super-ip-community
pwsh -NoProfile -File .\setup.ps1
```

等安装结束。确认出现 `.venv\Scripts\python.exe` 和 `frontend\dist\index.html` 后，双击项目中的 **start.cmd**。以后直接双击即可。第一次出现工作台总览和左侧导航，说明本机服务已启动。若系统策略禁止执行脚本，请按所在组织的设备管理规则处理。

| 位置 | 保存内容 |
| --- | --- |
| E:\super-ip-community | 程序源码和项目依赖 |
| E:\super-ip-community-data | 默认本机资料、项目、密钥与浏览器数据 |
| E:\super-ip-community-cache | 安装依赖缓存 |
| 127.0.0.1:34720 | 社区版默认本机服务，请勿暴露到公网 |

## 三、完成第一篇稿子

1. 选择一个你已安装并完成登录的 CLI。可参考 [CodeBuddy](https://www.codebuddy.cn/) 或 [Codex](https://github.com/openai/codex)。先在自己的终端确认能正常使用，第三方账号可能有配额或费用。
2. 打开「设置中心 → AI 与视频工具」，选择对应渠道并保存。模型名可留空。正常写稿无需填写下表的音视频服务密钥。
3. 在「我的 IP」填写账号定位。到「选题与稿件」试写一篇。可以直接使用[咖啡工作室示例](first-campaign.md)。
4. 检查生成结果，修改事实和语气并保存。回到稿件列表，确认可以重新打开。

## 四、用到哪项再配哪项

在「设置中心 → API Key 管理」按服务填入你本人持有的凭据。保存成功仅说明本机已保存，真实权限以服务商返回为准。确认提交前请查看第三方计费和素材处理条款。

| 想做什么 | 按需配置 | 还要注意 |
| --- | --- | --- |
| 配音、照片驱动、图像和视频工作流 | RunningHub | 开通目标模型或工作流，准备已获授权的参考录音 |
| 声音克隆、普通配音或视频口型 | 火爆熊 | 视频或配音输入还需 RunningHub 临时上传 |
| 录音转写、字幕打轴 | 火山语音 | 转写和打轴需各自资源，长文打轴还需 RunningHub |
| 生成或编辑口播形象 | MixToken 或 RunningHub | 配置 MixToken 时优先使用该服务 |

有现成视频或配音时，先在「AI 剪辑」用内置版式试剪。需要连续制作，再进入「爆款流水线 → 新建制作」，选好稿件、声音、形象和剪辑效果。生成内容由你审核，工作台不会替你自动发表。

## 五、可选的 MotionGit 模板

从工作台打开[官网模板中心](https://motiongit.com/templates?lang=zh)。用本人账号下载带官方入口的个人原包，在「导入本地模板」选择 .motion 或 ZIP 兼容包，点击「确认并导入」。上限 192 MB，勿解压或重新打包。包内可能含个人密钥，切勿上传到 GitHub。

模板会核验版本与授权，检查时可能联网。根据横竖屏、时长、人物和素材条件选用。可隐藏或恢复版本，老任务仍绑定原版。可为每个画幅设置本机 MP4 样片，未设置也可选用。请自己保留下载原包。

## 六、跟进作品下的评论

在「内容中心」已关联抖音作品的卡片点「查看获客」，或进入「智能获客」选择现有账号和作品。先核对来源和登录账号，再开始采集。也可以直接用虚构评论离线试跑。[查看步骤和导入说明](acquisition.md)

## 当前边界

- 两种 CLI 的写稿和剪辑接入已有受控测试。AI 生图封面仍需要 CodeBuddy，Codex 用户可用本地封面。未完成所有第三方付费服务组合的在线验收。
- 支持附带官方工具的 personal-download-v1，接入 native-python-node/1 和 html-canvas/1。基于原执行器用固定输入与测试音频验证过 9 秒 HTML 视频导出。605 模板验证到导入、选择与能力查询，首次依赖下载超时。934 在预览时遇到脚本跨域限制。并非官网所有模板均可运行。
- 提供知识库和咨询工作区，不附带第三方原生客服组件、商业托管资源或商业版更新。依赖这些组件的自动接待和部分扩展入口暂不可用。
- 使用外部服务时，相关输入可能发给所选服务。先移除客户隐私信息，使用有权使用的文案、肖像和声音。

## 常见问题

| 现象 | 处理方法 |
| --- | --- |
| 安装程序找不到命令 | 用 PowerShell 7 重做第一节检查。确认 Node.js 版本及 npm 可用，安装后重新打开终端 |
| 安装中断 | 检查网络、磁盘和依赖源后在原目录重跑 setup.ps1。仅当所有必要依赖已缓存时才用 -Offline |
| 启动后没有窗口 | 检查 WebView2、上述两个生成文件及 34720 端口占用。请勿终止不认识的进程 |
| 找不到模型 | 在终端核对已选 CLI 的安装、账号和模型权限，保存设置后重新启动 |
| 模板不可选 | 检查比例、时长、人物要求和是否隐藏。浏览器提前关闭时联网重跑安装，也可先选内置版式 |
| 提交后不确定是否扣费 | 先查看原服务商的任务记录，在工作台恢复原任务，避免重复提交 |
| 更换电脑或升级 | 退出工作台，备份项目和数据目录。密钥绑定 Windows 用户，换用户后须重新配置。先查发布说明，再在独立程序目录验证新版本 |

如仍有问题，请看[反馈说明](../CONTRIBUTING.md)。不要上传密钥、日志原件、原始客户素材或数据库。
