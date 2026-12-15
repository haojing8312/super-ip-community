import { Component, type ErrorInfo, type ReactNode } from "react";
import "./app-recovery.css";

/** Keep recovery independent of app state, API calls, and context providers. */
export default class AppErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("[workbench] Page rendering failed", error, info.componentStack);
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return <main className="app-recovery" aria-labelledby="app-recovery-title">
      <section className="app-recovery-card" role="alert">
        <span className="app-recovery-mark" aria-hidden="true">!</span>
        <h1 id="app-recovery-title">页面遇到了问题</h1>
        <p>请刷新页面，重新打开工作台。已保存的稿件和任务记录会保留，未保存的修改可能丢失。</p>
        <p>如果刚刚开始生成，请先查看任务记录，确认进度后再决定是否重新提交。</p>
        <button type="button" autoFocus onClick={() => window.location.reload()}>刷新页面</button>
        <p className="app-recovery-help">若刷新后仍有问题，请关闭并重新打开软件。</p>
      </section>
    </main>;
  }
}
