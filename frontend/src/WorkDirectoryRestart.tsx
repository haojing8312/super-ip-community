import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { publishRestartChecks, registerRestartCheck, restartSaveIssues } from "./restart-safety";
import "./work-directory-restart.css";

export type MigrationFailure = { id: string; at: string; code: string; stage: string; stage_label: string;
  reason: string; action: string; file_name?: string };
type RestartTask = { label: string; title?: string; id?: string; business_number?: string; status: string; progress?: number };

export function useWorkDirectoryRestart(settingsDirty = false) {
  const [tasks, setTasks] = useState<RestartTask[]>([]);
  const [saveIssues, setSaveIssues] = useState<string[]>([]);
  const dirty = useRef(settingsDirty);
  dirty.current = settingsDirty;
  const settingsIssue = "AI 或制作设置有尚未保存的修改，请到对应设置页保存或恢复后重试。";
  useEffect(() => registerRestartCheck(() => dirty.current ? settingsIssue : null), []);
  useEffect(() => { publishRestartChecks(); }, [settingsDirty]);
  function currentSaveIssues() {
    const issues = restartSaveIssues();
    if (dirty.current) issues.push(settingsIssue);
    return [...new Set(issues)];
  }
  async function check() {
    setSaveIssues(currentSaveIssues());
    const result = await api<{ can_restart: boolean; tasks: RestartTask[] }>("/settings/work-directory/restart-status");
    const issues = currentSaveIssues();
    setSaveIssues(issues);
    setTasks(result.tasks);
    return !issues.length && result.can_restart;
  }
  async function restart() {
    if (!await check()) return false;
    if (window.pywebview?.api.restart_workbench) {
      try { await window.pywebview.api.restart_workbench(); }
      catch (reason) { if (!await check()) return false; throw reason; }
    }
    else throw new Error("请完全退出并重新打开桌面工作台，然后继续迁移。");
    return true;
  }
  return { tasks, saveIssues, check, restart };
}

export function RestartIssues({ tasks, saveIssues }: { tasks: RestartTask[]; saveIssues: string[] }) {
  return <>{!!saveIssues.length && <div className="workdir-switch-notice error" role="alert"><strong>以下内容未能保存，暂未重启：</strong><ul>{saveIssues.map(issue => <li key={issue}>{issue}</li>)}</ul></div>}
    {!!tasks.length && <div className="workdir-switch-notice" role="status"><strong>以下任务正在进行，完成或在任务中取消后可重启：</strong><ul>{tasks.map((task, index) => <li key={`${task.id || task.label}-${index}`}>{task.label}{task.title ? ` · ${task.title}` : ""}{task.business_number || task.id ? `（${task.business_number || task.id}）` : ""}{task.progress !== undefined ? ` · ${task.progress}%` : ""}{task.status === "queued" ? " · 排队中" : ["cancelling", "cancel_requested", "stopping"].includes(task.status) ? " · 正在停止" : ""}</li>)}</ul></div>}</>;
}

export function MigrationFailureNotice({ failure }: { failure?: MigrationFailure | null }) {
  if (!failure) return null;
  return <div className="workdir-switch-notice error" role="alert"><strong>上次未能更换保存位置</strong><p>{failure.stage_label}时：{failure.reason}</p>{failure.file_name && <p>相关文件：{failure.file_name}</p>}<p>{failure.action} 原资料仍在当前目录。</p><p>诊断编号：<code>{failure.id}</code></p></div>;
}
