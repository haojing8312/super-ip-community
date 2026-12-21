<div align="center">

<img src="frontend/public/brand/superip-128.png" width="86" alt="超级 IP 工作台">

# 超级 IP 工作台 · 社区版

**一个人，也能带一支 AI 内容运营团队。**

从找选题、写口播、剪视频，到整理客户问题、准备下一篇内容，所有工作围绕同一个账号展开。

[**操作手册目录**](docs/manuals/README.md) · [首次安装与配置](docs/manuals/initial-setup.md) · [创作上手](docs/manuals/quickstart.md) · [账号授权](docs/manuals/accounts.md) · [测试手册](docs/manuals/testing.md) · [English](docs/README.en.md) · [许可与服务](#许可与服务) · [⭐ 支持项目](#一起把工作台做得更好)

![Windows](https://img.shields.io/badge/Windows-10%2F11-1677cf)
![CodeBuddy and Codex](https://img.shields.io/badge/CodeBuddy%20%7C%20Codex-CLI-157347)
![Source Available](https://img.shields.io/badge/Source%20Available-个人自用免费-b68635)

</div>

> **第一次使用？** [下载安装](docs/manuals/initial-setup.md#1-检查电脑) → [配置 CodeBuddy 或 Codex](docs/manuals/initial-setup.md#3-选择-ai-助手) → [连接媒体服务](docs/manuals/initial-setup.md#4-连接媒体服务) → [试做一条数字人口播](docs/manuals/initial-setup.md#5-试做第一条数字人口播)。只写稿做到第二项即可。社区版无需登录。

![超级 IP 工作台社区版 · 工作台实拍](docs/images/workbench.png)

## 爆款视频复刻 · 开发版

一条「手冲咖啡总是苦」的留言，下一条视频怎么拍？从「获客复盘」选一道客户问题，带着它打开「爆款视频复刻」。用自己的素材重写镜头和台词，做完还能把分镜配方留给团队。

**先在本机试**　点击 AI 传媒总部顶部的「爆款视频复刻」，导入自有短片，选段后点「本机拆镜头」。也可以预览内置行业示例。这两步不需要媒体服务 Key。AI 拆解和视频生成需另外配置，可能产生费用。

![咖啡店示例 · 用生成的示例图制作测试短片，展示人物和包装标记，非模型生成结果](docs/images/viral-director.png)

[操作指南和二次开发接口](docs/manuals/viral-replica.md) · [门店分镜](examples/viral/cafe.json) · [带货短剧](examples/viral/retail.json) · [工厂询盘](examples/viral/factory.json)

## 哪条视频带来了咨询？

进入「智能获客 → 获客复盘 → 本人作品」，按作品核对抖音和小红书的潜在咨询、人工确认、预约与成交。展开评论能回到原文，登记作品成本后可对比每次确认咨询和成交的成本。[查看统计口径](docs/manuals/acquisition.md#作品获客)

为客户部署时，在「爆款视频复刻 → 行业交付包」选择门店、电商或工厂。编辑分镜和筛选词、本机自检、导出文件，下一家客户用自己的账号和素材重新确认。

[行业包使用指南](docs/manuals/industry-kits.md) · [门店](examples/industry/cafe.json) · [电商](examples/industry/retail.json) · [工厂](examples/industry/factory.json) · [RH 素材预检](docs/manuals/viral-readiness.md)

## 获客雷达

在「智能获客 → 获客雷达」查看本机评论。蜘蛛逐条抓取原文片段，沿蛛丝送到对应的意向分类。点评论或分类可核对原文。没有评论时，蜘蛛只在网上巡游。[回放与统计说明](docs/manuals/acquisition.md#获客雷达)

## 运营全景

启动后默认进入 AI 传媒总部。点头像或工位打开相应功能，点右上角「返回工作台」回到原页面，启动后首次退出默认进入「爆款流水线」。点击侧栏「AI 传媒总部」或左上角品牌标志可以重新打开大屏。14 个岗位按本机任务状态亮起，右侧蜘蛛抓取评论片段。点击「工作回放」回看近期记录，打开「导演模式」跟随画面。「数据明细」保留任务分析和跟进进度。[使用说明与统计口径](docs/manuals/studio.md)

![AI 传媒总部 · 隔离验收环境截图](docs/images/ai-studio.png)

[查看数据明细截图](docs/images/lead-radar.png)

## 开发中 · 双平台智能获客

在同一工作台使用抖音和小红书账号，按作品查看咨询、复核意向、安排跟进，再将客户问题保存为内容计划选题或带入写稿。阅读[小红书接入、资料导入与获客复盘说明](docs/manuals/acquisition.md#双平台开发版)。当前为开发分支，真实平台页面和账号权限仍需实机验证。

## 新功能 · 智能获客

一条视频发出去，哪些评论值得继续聊？打开左侧「智能获客」，复用工作台里的抖音账号，读取关键词、主页或指定作品下的公开评论。先按本地规则筛选，再按需使用 CodeBuddy 或 Codex 复核。把意向、原因和跟进结果留在同一条记录里。

![工作台智能获客 · 虚构评论演示](docs/images/acquisition.png)

[使用四条示例评论试跑](docs/manuals/acquisition.md) · [从原获客 Agent 导入资料](docs/manuals/acquisition.md#从原获客-agent-带入资料)

支持[批量私信、关注、养号互动和监控自动触达](docs/manuals/acquisition.md#批量执行与试运行)。先试运行，核对账号、目标和联系授权，确认后按批次连续执行。作品单独确认发布。抖音网页结构和账号权限会影响结果，当前已用模拟页面验证，仍需实机账号验证。

## 同一个账号，六种工作

想象你经营一家咖啡工作室。客户总问「为什么在家冲出来的咖啡发酸？」把这个问题带进工作台，就有了一条从选题到咨询的内容线索。

| 扮演的角色 | 在工作台做什么 | 可以留下什么 |
| --- | --- | --- |
| 运营策划 | 在「我的 IP」记录受众、业务、表达习惯 | 下次仍能用的账号资料 |
| 选题编辑 | 对标分析、爆款雷达、内容计划 | 一周要回答的客户问题 |
| 文案编导 | 用 CodeBuddy 或 Codex 起草、改写、校对 | 可录制的短视频口播稿 |
| 视频制作 | 一键成片或逐步制作，选配声音、形象和剪辑模板 | 视频、标题与封面 |
| 发布运营 | 把作品和素材放在内容中心，人工核对发布 | 可回看的内容记录 |
| 客户顾问 | 采集公开评论、判断意向、维护知识库和跟进线索 | FAQ 和下一轮选题 |

[跟着咖啡案例做一次 →](docs/manuals/first-campaign.md) 文档内附可复制的账号资料、提问和验收清单。无需真实客户数据。

## 从第一篇稿子开始

当前提供 **Windows 源码预览版**。需要 E 盘、PowerShell 7、uv、Node.js 22+ 与 npm、WebView2。下方命令使用 Git，也可[下载 ZIP 安装](docs/manuals/initial-setup.md#2-下载并启动)。视频制作还需要 FFmpeg 和 FFprobe。首次安装需联网准备 Python 3.12 及依赖。

```powershell
git clone https://github.com/haojing8312/super-ip-community.git E:\super-ip-community
Set-Location E:\super-ip-community
pwsh -NoProfile -File .\setup.ps1
.\start.cmd
```

打开「设置中心 → AI 与视频工具」，选择已安装并登录的 **CodeBuddy Code 或 Codex**。先试写稿，暂时不用填媒体服务 Key。要做配音、数字人或转写时，再到「API Key 管理」按需配置。[查看首次配置和排错方法](docs/manuals/initial-setup.md#常见问题)

## 一把 Key，接通配音、数字人和图片视频生成

在 [WorkBuddy 资源站](https://workbuddy.taoofagi.com/api-keys/) 创建个人 Key，到「设置中心 → API Key 管理」粘贴、保存，点击「测试连接」。社区版无需登录。走超级 IP API 的任务由资源站提供媒体服务，无需再分别申请 RunningHub、火爆熊、火山语音或 MixToken 的密钥。

支持参考音色配音（IndexTTS2）、普通配音、声音克隆、照片数字人、视频对口型、转写和字幕打轴，以及图像、音视频生成编辑和媒体分析。可用范围以账号授权和模型目录为准。写稿与剪辑决策继续使用 CodeBuddy 或 Codex。

![超级 IP API 设置示例，使用模拟权限](docs/images/unified-key.png)

已有自己的服务商账号？展开「高级设置 · 第三方 API Key」，可为单个服务选择优先直连。失败不会自动换通道。使用前请阅读[报价与计费说明](docs/manuals/quickstart.md#超级-ip-api)。

## 一键成片怎样用自己的模板？

![一键成片选择剪辑效果](docs/images/templates.png)

内置「清晰讲解」「暖金口播」两套版式，均支持横屏和竖屏。要增加模板，在「AI 剪辑」或「爆款流水线 → 新建制作 → 剪辑效果」点「获取 MotionGit 模板」，用自己的账号从[官网](https://motiongit.com/templates?lang=zh)下载。回到工作台点「导入本地模板」，选择原包并确认。按画幅和素材条件选用，以后不必重复导入。

**兼容性**　支持带随包工具的个人包。不同模板可能需要额外依赖或作者授权。当前验证过真实 HTML 模板渲染，部分原生模板的依赖下载和浏览器兼容性仍需验证。[查看测试边界](docs/manuals/quickstart.md#当前边界)

## 数据与费用

- 项目和配置保存在本机。API Key 使用 Windows 当前用户加密。请妥善保管原始密钥和个人模板包。
- AI 工具及第三方服务会接收完成相应任务所需的文字、音频、图片或视频，可能产生费用。自行核对服务条款、素材授权和隐私要求。
- 社区版本机使用不设充值门槛。选用超级 IP API 的任务会使用资源站积分，充值和明细仅在网站提供。一键成片到标题、封面为止，发布由你决定。

## 一起把工作台做得更好

如果工作台帮你做出了第一条作品，欢迎在[仓库首页](https://github.com/haojing8312/super-ip-community)右上角点 **Star**，方便以后再找到它。

<details>
<summary>用 GitHub CLI 加星（可选）</summary>

如果你已经用 `gh` 登录了 GitHub.com，运行下面的命令即可用当前账号为本项目加星。

```powershell
gh api --hostname github.com --method PUT user/starred/haojing8312/super-ip-community
```

</details>

欢迎 [分享你的工作流](https://github.com/haojing8312/super-ip-community/issues/new?template=workflow.yml)。最有帮助的反馈是你做哪类账号、原来卡在哪一步、这次做出了什么。请勿上传客户资料和密钥。

[报告问题](https://github.com/haojing8312/super-ip-community/issues/new?template=bug.yml) · [贡献指南](CONTRIBUTING.md) · [安全反馈](SECURITY.md) · [关注维护者](https://github.com/haojing8312)

## 许可与服务

本项目采用[社区版源码许可 1.0](LICENSE)（Source Available）。个人自用不限，允许靠作品接单、带货和变现，也允许组织内部自用。经营同类 SaaS、销售客户端或贴牌分发等业务，需要另行取得书面商业授权。第三方材料遵循[各自许可](THIRD_PARTY.md)。

计划提供年度 VIP 答疑、部署协助和定制开发服务，按需选择。购买服务与软件商业授权相互独立。[咨询部署或商业授权](https://github.com/haojing8312/super-ip-community/issues/new?template=service.yml) 时只填写公开可见的信息。
