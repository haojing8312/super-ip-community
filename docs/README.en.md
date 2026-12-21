# Super IP Workbench · Community

Plan topics, write scripts, edit video and turn audience questions into your next post. This Windows desktop workspace keeps projects on your machine. The interface is primarily in Chinese.

![Workbench](images/workbench.png)

[Manuals in Chinese](manuals/README.md) · [First-time setup guide](manuals/initial-setup.md) · [First video walkthrough](manuals/initial-setup.md#5-试做第一条数字人口播)

## Start with one script

Use Windows 10/11 x64 with a writable E: drive. Install PowerShell 7, Git (or use the [source ZIP](https://github.com/haojing8312/super-ip-community/archive/refs/heads/main.zip)), uv, Node.js 22+ with npm, and WebView2. Add FFmpeg and FFprobe for video. Setup prepares a Python 3.12 environment.

```powershell
git clone https://github.com/haojing8312/super-ip-community.git E:\super-ip-community
Set-Location E:\super-ip-community
pwsh -NoProfile -File .\setup.ps1
.\start.cmd
```

Choose a signed-in CodeBuddy Code or Codex CLI in 设置中心 → AI 与视频工具. Set your account profile in 我的 IP, then draft a script in 选题与稿件. You can write without media API keys. For media, save one [WorkBuddy resource site key](https://workbuddy.taoofagi.com/api-keys/) under 设置中心 → API Key 管理 and click 测试连接. Direct provider keys are optional. AI-generated covers require CodeBuddy. AI and media services may receive inputs and charge fees.

Two built-in editing styles support portrait and landscape. Import supported personal MotionGit packages locally without sharing the original file. Review the finished work before publishing.

This source preview excludes the hosted service and the separately distributed native customer support runtime. [Setup and limitations in Chinese](manuals/quickstart.md).

## One optional media key

Create a key on the [WorkBuddy resource site](https://workbuddy.taoofagi.com/api-keys/). In Settings → API Key 管理, paste the key into 超级 IP API, save and test. No desktop sign-in is required. This covers enabled voice, transcription, alignment, avatar, image, audio and video models. Available models depend on account permissions. CodeBuddy or Codex is still required for writing and AI editing decisions.

Media is uploaded when preparing a quote. Check site credit prices before authorizing continuous generation. Existing users with both site and vendor keys should review their routing before starting new jobs. The site key takes priority unless you explicitly choose direct billing for a provider under Advanced settings.

## Lead workspace

Open 智能获客 to review public Douyin comments, classify interest, manage follow-ups and prepare replies. Reuse the desktop browser and the selected CLI. Preview and confirm a batch of messages, follows or video interactions. Recurring outreach requires separate opt-in. Publishing requires a separate confirmation. [Try the sample comments](manuals/acquisition.md). Live Douyin sessions still need verification.

## Support the project

If the workbench helped you finish a video, click **Star** on the [repository page](https://github.com/haojing8312/super-ip-community) to bookmark it.

<details>
<summary>Star with GitHub CLI (optional)</summary>

If you're signed in to GitHub.com with `gh`, running this command stars the project with your current account.

```powershell
gh api --hostname github.com --method PUT user/starred/haojing8312/super-ip-community
```

</details>

## Reference video studio · development branch

Choose **爆款视频复刻** in the studio header. Detect cuts locally, mark subjects to replace or preserve, and adapt the shots for a product story. You can also start from images alone. [Reusable briefs](../examples/viral) contain no asset references or consent flags. Review all text before sharing. [Workflow and CLI guide in Chinese](manuals/viral-replica.md).

## License

Source available under the [Super IP Community Source License 1.0](../LICENSE). Personal use, monetizing your creative output and internal use are permitted. Selling or white-labeling the software, or operating a commercial service that exposes its functionality to others, requires separate written authorization. The Chinese license controls. [Third-party notices](../THIRD_PARTY.md).

[Report a bug](https://github.com/haojing8312/super-ip-community/issues/new?template=bug.yml) · [Security](../SECURITY.md) · [Chinese overview](../README.md)
