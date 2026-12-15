// Draft keys differ between the two workspaces. Keep saved values stable.
export const workflowSources = [
  { automatic: "url", manual: "reference", label: "参考视频", stepLabel: "参考视频" },
  { automatic: "article", manual: "article", label: "公众号 / 网页", stepLabel: "公众号 / 网页" },
  { automatic: "text", manual: "manual", label: "已有稿件", stepLabel: "已有稿 / 手工写稿" },
  { automatic: "creation", manual: "saved", label: "已保存稿件", stepLabel: "已保存稿件" },
] as const;
export type WorkflowSourceKind = typeof workflowSources[number]["automatic"];
export type StepSourceKind = typeof workflowSources[number]["manual"];
