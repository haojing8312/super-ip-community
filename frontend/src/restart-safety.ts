const checks = new Map<symbol, () => string | null>();

export function registerRestartCheck(check: () => string | null) {
  const id = Symbol();
  checks.set(id, check);
  publishRestartChecks();
  return () => { checks.delete(id); publishRestartChecks(); };
}

export function restartSaveIssues() {
  return [...new Set([...checks.values()].map(check => check()).filter((value): value is string => !!value))];
}
let publishing = false;
let pending = false;
export function publishRestartChecks() {
  pending = true;
  if (publishing || !window.pywebview?.api.set_save_issues) return;
  publishing = true;
  void (async () => {
    try {
      while (pending) {
        pending = false;
        await window.pywebview!.api.set_save_issues!(restartSaveIssues().slice(0, 20).map(issue => issue.slice(0, 600)));
      }
    } catch { /* The restart button still checks the current browser state. */ }
    finally { publishing = false; }
  })();
}
window.addEventListener("pywebviewready", publishRestartChecks);

export function draftPageName(kind: string) {
  if (kind.startsWith("production:")) return "视频制作与网感剪辑";
  if (kind.startsWith("title-cover:")) return "标题封面";
  if (kind.startsWith("video-copy:")) return "文案改写";
  if (kind.startsWith("creation-editor:") || kind.startsWith("creation-")) return "选题与稿件";
  const names: Record<string, string> = { "workflow-automation-setup-v2": "一键成片", "manual-script-start": "手工稿件",
    "media-studio": "数字人视频", "reference-video": "参考视频改编", "learning-studio": "对标学习",
    "video-copy-selected-project": "文案改写" };
  return names[kind] || "创作页面";
}
