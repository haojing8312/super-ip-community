import Markdown from "react-markdown";
import { useTenantBrand, useTenantBrandRefresh } from "./TenantBrand";
import { safeHelpUrl } from "./tenant-help";
import "./tenant-help.css";

const builtInHelp = "已有稿时，可在爆款流水线选择‘已有稿 / 手工写稿’，保存确认后继续配音。也可在学习对标中提取原文、学习账号或生成候选文案。核对并选用文案后进入改写，编辑保存并确认口播稿，再送入数字人视频制作。菜单中的声音、形象和素材入口可管理已有素材；生成记录可查看已保存的学习结果。";

export default function TenantHelp() {
  const brand = useTenantBrand();
  const { refresh, refreshing, message } = useTenantBrandRefresh();
  const helpUrl = safeHelpUrl(brand.helpUrl || "");
  const markdown = brand.helpMarkdown?.trim() || (helpUrl ? "" : builtInHelp);
  return <div className="tenant-help">
    {markdown && <div className="tenant-help-markdown"><Markdown skipHtml urlTransform={safeHelpUrl} components={{
      a: ({ href, children }) => href ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <span>{children}</span>,
      img: ({ alt }) => <span>{alt}</span>,
    }}>{markdown}</Markdown></div>}
    {helpUrl && <a className="tenant-help-center" href={helpUrl} target="_blank" rel="noopener noreferrer">打开帮助中心 ↗</a>}
    {brand.supportText && <p className="tenant-help-support">{brand.supportText}</p>}
    <div className="tenant-help-update"><button type="button" disabled={refreshing} onClick={refresh}>{refreshing ? "正在更新…" : "更新帮助"}</button>
      <span role="status">{message}</span>
    </div>
  </div>;
}
