import { useEffect, useState } from "react";
import { api } from "./api";

export default function PublishAccountGroup({ account, onSaved, onError }: {
  account: { id: string; group?: string }; onSaved: (group: string) => void; onError: (error: unknown) => void;
}) {
  const [group, setGroup] = useState(account.group || "");
  const [busy, setBusy] = useState(false);
  useEffect(() => setGroup(account.group || ""), [account.id, account.group]);
  const save = async () => {
    if (busy || group.trim() === (account.group || "")) return;
    setBusy(true);
    try {
      const result = await api<{ group: string }>(`/publishing/browser/accounts/${encodeURIComponent(account.id)}/group`, { method: "PATCH", body: JSON.stringify({ group }) });
      onSaved(result.group);
    } catch (reason) { onError(reason); }
    finally { setBusy(false); }
  };
  return <div className="publish-account-group publish-fields"><label>账号分组<input value={group} maxLength={40} placeholder="例如：品牌主号" onChange={event => setGroup(event.target.value)} disabled={busy} /></label><button type="button" className="text-button" disabled={busy || group.trim() === (account.group || "")} onClick={() => void save()}>{busy ? "正在保存…" : "保存分组"}</button></div>;
}
