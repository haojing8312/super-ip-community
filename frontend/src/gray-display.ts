import { useEffect, useState } from "react";
import { api } from "./api";

export type GrayDisplay = { gray_member: boolean; gray_features: string[] };
export const DEFAULT_GRAY_FEATURES = ["store_replica", "commerce_replica", "walking", "dance", "omni_reference"];
const aliases: Record<string, string> = { "voice-management": "voices", "avatar-management": "avatars", "material-management": "materials", content_workspace: "content" };
export function featureVisible(value: GrayDisplay, entry: string) {
  return value.gray_member || !value.gray_features.includes(aliases[entry] || entry);
}

// Display only: no generation or quotation API consumes this preference.
export function useGrayDisplay(userId?: string) {
  const [state, setState] = useState<{ owner: string; value: GrayDisplay } | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let disposed = false;
    let sequence = 0;
    setState(null); setFailed(false);
    if (!userId) return;
    const refresh = async () => {
      const version = ++sequence;
      try {
        const value = await api<GrayDisplay>("/display-preferences");
        if (typeof value.gray_member !== "boolean" || !Array.isArray(value.gray_features) || value.gray_features.some(id => typeof id !== "string")) throw new Error("invalid display preferences");
        if (!disposed && version === sequence) { setState({ owner: userId, value }); setFailed(false); }
      } catch {
        if (!disposed && version === sequence) { setState(null); setFailed(true); }
      }
    };
    void refresh();
    window.addEventListener("focus", refresh);
    const timer = window.setInterval(refresh, 60_000);
    return () => { disposed = true; clearInterval(timer); window.removeEventListener("focus", refresh); };
  }, [userId]);
  const value = state && state.owner === userId ? state.value : null;
  return { failed, ready: Boolean(value), member: value?.gray_member === true, visible: (entry: string) => value ? featureVisible(value, entry) : ["home", "settings", "help"].includes(entry) };
}
