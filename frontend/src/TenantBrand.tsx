import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { api } from "./api";

export type TenantBrand = { tenantId: string; name: string; logoUrl: string; accentColor: string; available: boolean; revision: number; loginBackgroundUrl?: string; helpUrl?: string; helpMarkdown?: string; supportText?: string; configurationStale?: boolean };
declare global { interface Window { __SUPERIP_BRAND__?: TenantBrand } }
const defaultBrand: TenantBrand = window.__SUPERIP_BRAND__ || { tenantId: "0", name: "超级 IP 工作台", logoUrl: "", accentColor: "#dec28d", available: true, revision: 0 };
const BrandContext = createContext(defaultBrand);
export const useTenantBrand = () => useContext(BrandContext);
const BrandRefreshContext = createContext({ refresh: () => {}, refreshing: false, message: "" });
export const useTenantBrandRefresh = () => useContext(BrandRefreshContext);
const cachedConfigurationNoticeMs = 5000;
type ConfigurationNotice = { message: string; temporary: boolean };
const cachedConfigurationMessage = "暂时无法更新工作台配置，正在使用上次保存的设置。";

export function TenantBrandProvider({ children }: { children: ReactNode }) {
  const [brand, setBrand] = useState(defaultBrand);
  const [notice, setNotice] = useState<ConfigurationNotice | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [refreshing, setRefreshing] = useState(true);
  const hasConfiguration = useRef(Boolean(window.__SUPERIP_BRAND__));
  const request = useRef<{ attempt: number; promise: Promise<TenantBrand> } | null>(null);
  useEffect(() => {
    if (!notice?.temporary) return;
    const timer = window.setTimeout(() => setNotice(null), cachedConfigurationNoticeMs);
    return () => window.clearTimeout(timer);
  }, [notice]);
  useEffect(() => {
    let active = true;
    setRefreshing(true);
    let readyListener: (() => void) | undefined;
    // Share the startup read across StrictMode effect replay; only a manual retry starts another.
    if (request.current?.attempt !== attempt) request.current = { attempt, promise: api<TenantBrand>("/tenant/bootstrap") };
    request.current.promise.then(value => {
      if (!active) return;
      if (!value.logoUrl && window.__SUPERIP_BRAND__?.tenantId === value.tenantId) value.logoUrl = window.__SUPERIP_BRAND__.logoUrl;
      hasConfiguration.current = true;
      setBrand(value);
      setNotice(value.configurationStale ? { message: cachedConfigurationMessage, temporary: true } : null);
      document.title = value.name;
      const favicon = document.querySelector<HTMLLinkElement>('link[rel="icon"]');
      if (favicon && value.logoUrl) favicon.href = value.logoUrl;
      if (/^#[0-9a-f]{6}$/i.test(value.accentColor)) {
        const rgb = [1, 3, 5].map(start => parseInt(value.accentColor.slice(start, start + 2), 16));
        const luminance = (channels: number[]) => channels.map(n => n / 255).map(n => n <= 0.04045 ? n / 12.92 : ((n + 0.055) / 1.055) ** 2.4).reduce((sum, n, i) => sum + n * [0.2126, 0.7152, 0.0722][i], 0);
        const visible = luminance(rgb) < 0.18 ? rgb.map(n => Math.round(n + (255 - n) * 0.5)) : rgb;
        const accent = "#" + visible.map(n => n.toString(16).padStart(2, "0")).join("");
        document.documentElement.style.setProperty("--app-accent", accent);
        document.documentElement.style.setProperty("--app-on-accent", luminance(visible) > 0.18 ? "#171919" : "#f4f4ee");
        document.documentElement.style.setProperty("--app-accent-soft", `color-mix(in srgb, ${value.accentColor} 18%, #191b1b)`);
      }
      const setTitle = () => void window.pywebview?.api.set_brand_name?.(value.name).catch(() => {});
      setTitle();
      readyListener = setTitle;
      window.addEventListener("pywebviewready", setTitle, { once: true });
    }).catch(e => {
      if (active) setNotice({
        message: hasConfiguration.current ? cachedConfigurationMessage : e.message || "暂时无法读取工作台配置",
        temporary: hasConfiguration.current,
      });
    }).finally(() => { if (active) setRefreshing(false); });
    return () => { active = false; if (readyListener) window.removeEventListener("pywebviewready", readyListener); };
  }, [attempt]);
  return <BrandContext.Provider value={brand}>
    <BrandRefreshContext.Provider value={{ refresh: () => setAttempt(n => n + 1), refreshing, message: notice?.message || "" }}>
    {notice && <div className="tenant-brand-notice" role={notice.temporary ? "status" : "alert"}><span>{notice.message}</span><button onClick={() => { setNotice(null); setAttempt(n => n + 1); }}>重试</button></div>}
    {!notice && !brand.available && <div className="tenant-brand-notice" role="status">当前工作台服务未启用，请联系管理员。</div>}
    {children}
    </BrandRefreshContext.Provider>
  </BrandContext.Provider>;
}
