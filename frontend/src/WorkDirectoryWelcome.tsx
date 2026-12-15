import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import "./work-directory-welcome.css";

export type WorkDirectoryWelcomeProps = {
  dataDir: string;
  busy: boolean;
  error: string;
  onChoose: () => void;
  onLater: () => void;
  onPrepare?: () => void;
};

/** The caller owns the one-time decision and removes this dialog after it is saved. */
export function WorkDirectoryWelcome({ dataDir, busy, error, onChoose, onLater, onPrepare }: WorkDirectoryWelcomeProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const laterButtonRef = useRef<HTMLButtonElement>(null);
  const actionPending = useRef(false);
  const wasBusy = useRef(busy);
  const [locked, setLocked] = useState(false);
  const titleId = useId();
  const descriptionId = useId();
  const pathId = useId();
  const errorId = useId();

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (!dialog.open) dialog.showModal();
    laterButtonRef.current?.focus({ preventScroll: true });
    return () => {
      if (dialog.open) dialog.close();
      if (previousFocus && previousFocus !== document.body && previousFocus.isConnected && previousFocus.getClientRects().length && !previousFocus.closest("[hidden], [inert]")) {
        previousFocus.focus({ preventScroll: true });
      } else {
        const fallback = document.getElementById("workbench-content");
        if (fallback?.isConnected && fallback.getClientRects().length && !fallback.closest("[hidden], [inert]")) {
          fallback.focus({ preventScroll: true });
        }
      }
    };
  }, []);

  // A failed asynchronous decision leaves the dialog open and permits a retry.
  useEffect(() => {
    if ((wasBusy.current && !busy) || (error && actionPending.current)) {
      actionPending.current = false;
      setLocked(false);
    }
    wasBusy.current = busy;
  }, [busy, error]);

  const act = (callback: () => void) => {
    if (busy || actionPending.current) return;
    actionPending.current = true;
    setLocked(true);
    callback();
  };

  return <dialog
    ref={dialogRef}
    className="work-directory-welcome"
    aria-modal="true"
    aria-labelledby={titleId}
    aria-describedby={[descriptionId, pathId, error ? errorId : ""].filter(Boolean).join(" ")}
    aria-busy={busy}
    onCancel={event => { event.preventDefault(); if (!busy) act(onLater); }}
  >
    <div className="work-directory-welcome-content">
      <p className="work-directory-welcome-eyebrow">目录设置建议</p>
      <h2 id={titleId}>建议先确认工作目录</h2>
      <p id={descriptionId} className="work-directory-welcome-description">
        文字、声音、形象、素材和生成的视频会保存在本机工作目录。确认目录后，工作台可以自动下载并配置语音组件，无需填写 Python 或模型路径。
      </p>
      <div id={pathId} className="work-directory-welcome-path">
        <span>当前资料位置</span>
        <code dir="ltr" title={dataDir}>{dataDir}</code>
      </div>
      <p className="work-directory-welcome-note">更改将在下次启动时迁移现有资料，原目录会保留以便回退。</p>
      {onPrepare && <p className="work-directory-welcome-note">首次语音准备约下载 1.1 GB，至少需要 6 GB 可用空间。配音和数字人模型按需准备。</p>}
      {error && <p id={errorId} className="work-directory-welcome-error" role="alert">{error}</p>}
      {busy && <p className="work-directory-welcome-status" role="status">正在处理，请稍候…</p>}
    </div>
    <footer className="work-directory-welcome-actions">
      <button type="button" ref={laterButtonRef} className="work-directory-welcome-button" disabled={busy || locked} onClick={() => act(onLater)}>暂时使用当前目录</button>
      <button type="button" className="work-directory-welcome-button work-directory-welcome-primary" disabled={busy || locked} onClick={() => act(onChoose)}>选择工作目录</button>
      {onPrepare && <button type="button" className="work-directory-welcome-button work-directory-welcome-primary" disabled={busy || locked} onClick={() => act(onPrepare)}>使用当前目录并准备语音组件</button>}
    </footer>
  </dialog>;
}

export default WorkDirectoryWelcome;
