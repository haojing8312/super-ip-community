import { useEffect, useRef, useState } from "react";
import { ProductionModal } from "./production/common";
import "./motiongit-guide.css";
import { MotionGitLibrary } from "./MotionGitLibrary";

const pages = {
  all: "https://motiongit.com/templates?lang=zh",
  portrait: "https://motiongit.com/templates?shape=portrait&lang=zh",
  landscape: "https://motiongit.com/templates?shape=landscape&lang=zh",
  guide: "https://motiongit.com/ai?lang=zh",
  clients: "https://motiongit.com/clients?lang=zh",
};
type Page = keyof typeof pages;
type Shape = "all" | "portrait" | "landscape";
const labels = {all: "全部画幅", portrait: "9:16 竖屏", landscape: "16:9 横屏"};
type Props = {
  aspect?: string;
  mode?: "presenter" | "narration";
  active: boolean;
  dropped?: File;
};

export function MotionGitGuide({ aspect, mode, active, dropped }: Props) {
  const [open, setOpen] = useState(false);
  const [shape, setShape] = useState<Shape>("all");
  const [hasPackage, setHasPackage] = useState(false);
  const [notice, setNotice] = useState("");
  const [manual, setManual] = useState("");
  const feedback = useRef<HTMLDivElement>(null);
  const manualRef = useRef<HTMLTextAreaElement>(null);
  const lastDrop = useRef<File | undefined>(undefined);
  const [busy,setBusy]=useState(false);
  const [initialFile,setInitialFile]=useState<File>();
  const initial = aspect === "portrait" || aspect === "landscape" ? aspect : "all";
  function show(downloaded: boolean) {
    setShape(initial);
    setInitialFile(undefined);
    setHasPackage(downloaded);
    setManual("");
    setNotice("");
    setOpen(true);
  }
  useEffect(() => {
    if (!active) setOpen(false);
    if (active && dropped && dropped !== lastDrop.current) {
      lastDrop.current = dropped;
      show(true);
      setInitialFile(dropped);
    }
  }, [active, dropped, initial]);
  useEffect(() => {
    if (manual) { manualRef.current?.focus(); manualRef.current?.select(); }
    else if (notice) feedback.current?.scrollIntoView({block: "nearest"});
  }, [manual, notice]);

  const request = [
    "我在当前工作目录中放了一份从 MotionGit 官网下载的 .motion 模板。请先参考 " + pages.guide + " ，只读检查公开说明，保留原包，不要执行未经验证的脚本。",
    "请列出所需素材、授权、依赖和制作步骤，告诉我是否支持" +
      (shape === "all" ? "当前画幅" : labels[shape]) +
      (mode === "presenter" ? "和人物视频" : mode === "narration" ? "和纯配音制作" : "") + "。",
    "如果只能在指定客户端使用，请说明原因。等我确认后再按官方流程验证、预览并导出 MP4。未经我同意不要上传素材、购买模板或调用收费服务。"
  ].join("\n");

  async function copy(value: string, success: string) {
    setManual("");
    try {
      await navigator.clipboard.writeText(value);
      setNotice(success);
    } catch {
      setManual(value);
      setNotice("未能自动复制，请选中下方内容按 Ctrl+C。");
    }
  }
  function link(page: Page, title: string, primary = false) {
    return <a className={primary ? "mg-go" : "mg-link"} href={pages[page]} target="_blank"
      rel="noopener noreferrer" onClick={async event => {
        const api = window.pywebview?.api;
        if (!api?.open_motiongit) return;
        event.preventDefault();
        setManual(""); setNotice("");
        try {
          if (await api.open_motiongit(page)) {
            setNotice("已请求在系统浏览器打开 MotionGit。");
            return;
          }
        } catch { /* Keep the current draft and offer the exact same address. */ }
        setNotice("无法打开浏览器，请复制下方网址后访问。");
        setManual(pages[page]);
      }}>{title}<span aria-hidden="true"> ↗</span></a>;
  }

  return <>
    <button type="button" className="mg-trigger" aria-haspopup="dialog" onClick={() => show(false)}>
      <svg width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true"><path d="M10 2v10m-4-4 4 4 4-4M3 12v4a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-4" strokeLinecap="round" strokeLinejoin="round"/></svg>
      获取 MotionGit 模板
    </button>
    <button className="mg-trigger mg-direct" type="button" aria-haspopup="dialog" onClick={()=>show(true)}>导入本地模板</button>
    {active && open && <ProductionModal title="MotionGit 模板" onClose={() => { if(!busy)setOpen(false); }}>
      <div className="mg-guide">
        <div className="mg-nav" role="group" aria-label="模板操作">
          <button type="button" disabled={busy} aria-pressed={!hasPackage} onClick={()=>show(false)}>官网下载</button>
          <button type="button" disabled={busy} aria-pressed={hasPackage} onClick={()=>show(true)}>导入与管理</button>
        </div>
        {hasPackage ? <MotionGitLibrary initial={initialFile} busy={busy} onBusy={setBusy} onClose={()=>setOpen(false)} aspect={shape}/> : <>
        <ol className="mg-steps">
          <li><strong>按成片比例挑选模板</strong>
            <div className="mg-shapes" role="group" aria-label="MotionGit 画幅">
              {(["all", "portrait", "landscape"] as const).map(key =>
                <button key={key} type="button" aria-pressed={shape === key} onClick={() => {
                  setShape(key); setNotice(""); setManual("");
                }}>{labels[key]}</button>)}
            </div>
            <p>在官网选择可下载的完整模板，先核对样片、价格和使用许可。</p>
            <div className="mg-actions">{link(shape,"打开 MotionGit 模板中心",true)}
              <button type="button" onClick={() => void copy(pages[shape],"模板中心网址已复制。")}>复制网址</button>
            </div>
          </li>
          <li><strong>导入官网下载的原包</strong>
            <p>选择 .motion 文件或官网下载的 ZIP 兼容包。保留原文件，无需手动解压。个人包可能含密钥，请勿转发。</p>
            <div className="mg-actions"><button type="button" onClick={()=>setHasPackage(true)}>我已下载，去导入</button></div>
          </li>
          <li><strong>回到剪辑效果选用</strong>
            <p>导入一次后，可在一键成片、逐步制作和 AI 剪辑中选用。按当前画幅、人物和时长筛选，制作时由工作台调用所选 AI 工具。</p>
            <p>若官网仅允许在指定客户端使用，请{link("clients","查看兼容客户端")}。</p>
          </li>
        </ol>
        <details><summary>模板不兼容时怎么办？</summary>
          <p>先查看官方要求。需要进一步确认时，可将说明交给本机 AI 助手，或使用兼容客户端制作。</p>
          <div className="mg-actions"><button type="button" onClick={() => void copy(request,"已复制检查说明。")}>复制给 AI 的说明</button>{link("guide","官方使用说明")}</div>
        </details>
        <div ref={feedback} role="status" aria-live="polite" className="mg-feedback">{notice}</div>
        {manual && <textarea ref={manualRef} aria-label="手动复制内容" readOnly rows={manual.includes("\n") ? 5 : 2} value={manual}/>}
        </>}
      </div>
    </ProductionModal>}
  </>;
}
