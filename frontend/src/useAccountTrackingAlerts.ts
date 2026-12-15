import { useEffect } from "react";
import { api } from "./api";
import { platformNames } from "./manual-publishing-api";
import { notify } from "./Notifications";

type TrackingAlert = {
  profile: string; platform: string; label: string; notice: string; changed: string;
  missed: number; last_missed: string | null;
};

export function useAccountTrackingAlerts(owner?: string) {
  useEffect(() => {
    if (!owner) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const seen = new Map<string,string>();
    const poll = async () => {
      try {
        const {items} = await api<{items:TrackingAlert[]}>("/content-center/account-tracking/alerts",{signal:controller.signal});
        if (controller.signal.aborted) return;
        for (const item of items) {
          const key = "account-tracking:"+owner+":"+item.profile;
          const stamp = item.notice ? item.changed : item.last_missed || "";
          if (seen.get(key) === stamp || sessionStorage.getItem(key) === stamp) continue;
          const reason = item.notice || "有作品在观测时间内未取得可用数据，请保持工作台运行。";
          notify((platformNames[item.platform] || item.platform)+"账号「"+item.label+"」："+reason+" 可在「内容中心 → 账号分析」查看。","info",key);
          seen.set(key,stamp);
          sessionStorage.setItem(key,stamp);
        }
      } catch { /* The next heartbeat retries; transient API failures are not account failures. */ }
      finally { if (!controller.signal.aborted) timer = setTimeout(poll,60000); }
    };
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [owner]);
}
