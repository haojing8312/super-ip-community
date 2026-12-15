import { useState } from "react";

const STORAGE_KEY = "superip.visual-theme";
type Theme = "dark" | "light";

export default function ThemeDock() {
  const [theme, setTheme] = useState<Theme>(() =>
    document.documentElement.dataset.theme === "light" ? "light" : "dark",
  );
  function choose(next: Theme) {
    setTheme(next);
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem(STORAGE_KEY, next); } catch { /* Theme still works for this session. */ }
  }
  return (
    <div className="theme-dock" role="group" aria-label="界面主题">
      <button type="button" aria-label="深色主题" aria-pressed={theme === "dark"} title="深色主题" onClick={() => choose("dark")}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true"><path d="M20.4 14.1A8.6 8.6 0 0 1 9.9 3.6 8.6 8.6 0 1 0 20.4 14.1Z"/></svg>
      </button>
      <button type="button" aria-label="浅色主题" aria-pressed={theme === "light"} title="浅色主题" onClick={() => choose("light")}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path strokeLinecap="round" d="M12 2v2m0 16v2M2 12h2m16 0h2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>
      </button>
    </div>
  );
}
