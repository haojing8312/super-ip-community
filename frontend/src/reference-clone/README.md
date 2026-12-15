# 独立参考工作流外壳

`ReferenceWorkflowShell` 按 `docs/contracts/reference-workflow-shell-v1.md` 实现受控展示组件，尚未接入现有 App。仅依赖项目已有 React；不含 API、存储、持久任务 ID、登录逻辑或业务确认。

```tsx
import { ReferenceWorkflowShell } from './reference-clone';
import type { ReferenceWorkflowShellProps } from './reference-clone';

// state 与 callbacks 由既有应用提供；children 可放学习页或当前业务页。
export function WorkflowView(props: ReferenceWorkflowShellProps) {
  return <ReferenceWorkflowShell {...props} />;
}
```

父容器须有明确高度。组件最小桌面尺寸为 900 × 590 CSS px；不提供移动端导航。CSS 仅作用于 `.reference-clone`，变量统一 `--rc-`，无需导入既有全局 CSS。图标通过 Vite `new URL(..., import.meta.url)` 解析为本地资源。

- `activeEntry`、`step`、`setting`、`artifact` 均来自父组件；点击仅调用回调，不能改变完成状态。
- `ready` 显示“已就绪”。是否确认、版本有效、可否前后跳步，由调用方根据真实业务对象决定。
- `onStartNewTask` 只通知调用方。未保存保护、确认弹窗及上下文重置由调用方处理。
- `onSettingChange` 未提供时五分类全部禁用。`setting` 未传时不擅自选中分类。
- 底部彩条仅表示当前步骤位置，`aria-hidden`，没有业务进度语义。
- 四个学习来源页签和所有业务表单都由 `children` 提供，外壳不再保存一份页签状态。
- 用户名仅作文本展示，不伪造账户菜单或原生窗口控制；现有退出、故障重试仍需接入层保留。

可访问性：语义导航、当前页/当前步骤标记、原生禁用按钮、可见键盘焦点、产物状态播报。菜单支持方向键循环、Home/End、Enter、Escape、Tab、外部点击；Escape/选择后回到触发器，外部点击保留新目标焦点。装饰图标为空替代文本。

性能：无新增运行时依赖、远程字体、轮询或动画；菜单关闭时不注册文档级监听。正式接入应按现有页面加载策略加载业务内容。

独立验证命令（仓库根）：

```powershell
node frontend/node_modules/typescript/bin/tsc --noEmit --strict --target ES2022 --lib ES2022,DOM,DOM.Iterable --module ESNext --moduleResolution Bundler --jsx react-jsx --skipLibCheck frontend/src/reference-clone/index.ts
```

交互验证夹具及脚本位于忽略目录 `.local/project-management/ui-00/`；报告见 `docs/project-management/reports/UI-00.md`。夹具只验证展示和回调，不是业务成功证据。
