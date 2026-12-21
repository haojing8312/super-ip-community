# 参与社区

最有帮助的贡献是一条别人能复现的使用路径。可以先[分享工作流](https://github.com/haojing8312/super-ip-community/issues/new?template=workflow.yml)，也可以[报告问题](https://github.com/haojing8312/super-ip-community/issues/new?template=bug.yml)。安全问题请按 [SECURITY.md](SECURITY.md) 私下报告。

## 开发

1. 按[快速上手](docs/manuals/quickstart.md)准备环境。用独立分支处理一个问题，保留现有界面和任务恢复能力。
2. 修改前写出最小复现，修复后保留一条回归测试。用虚构数据、模拟 CLI 和服务响应。没有明确授权时不要调用付费服务、发表作品或发送消息。
3. 在项目根目录运行以下命令。前端模板用例需要支持类型转换的 Node.js 版本。

```powershell
pwsh -NoProfile -File .\verify.ps1
Set-Location frontend
npm.cmd run build
node --experimental-transform-types --test scripts/test-template-browser-model.mjs scripts/test-template-library-selection.mjs scripts/test-template-library-state.mjs scripts/template-timeout.test.mjs
```

4. 在 PR 中写清用户影响、验证方法和限制。界面改动可附脱敏截图，禁止提交私人媒体、日志、凭据、.motion 文件、数据库、依赖缓存和构建输出。
5. 提交前确认你有权提供改动，同意按[仓库许可](LICENSE)提供该贡献。引入第三方代码时保留来源、版本及许可说明。商业授权超出原许可部分须单独取得相应权利人的同意。

## 更新操作手册

面向使用者和测试人员的操作说明统一放在 [docs/manuals](docs/manuals/README.md)。每个主题用单独的 Markdown 文件，在目录页登记入口，截图引用 `docs/images/`，示例配置引用 `examples/`。界面名称或操作流程改变时，同时更新步骤、预期结果和相关测试用例。
