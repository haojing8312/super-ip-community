import { isAuthenticationError } from "../feedback-policy";
import { useScopedError } from "../Notifications";
import { useEffect, useRef, useState } from "react";
import { ApiError } from "../api";
import { managementApi, type ManagedAsset } from "../management-api";
import type { ProductionAsset } from "../production-api";
import { ProductionField, ProductionModal } from "./common";

export default function AvatarRenameDialog({ asset, onClose, onSaved, onAuthError }: {
  asset: ProductionAsset; onClose: () => void; onSaved: () => Promise<void>; onAuthError: (error: unknown) => void;
}) {
  const [name, setName] = useState(asset.name);
  const [original, setOriginal] = useState<ManagedAsset | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useScopedError();
  const alive = useRef(true);
  const locked = useRef(false);
  useEffect(() => {
    alive.current = true;
    void managementApi.assets().then(result => {
      if (!alive.current) return;
      const value = result.items.find(item => item.id === asset.id);
      if (!value) throw new Error("形象已不在素材库中，请关闭后重新选择。");
      setOriginal(value);
    }).catch(fail);
    return () => { alive.current = false; };
  }, [asset.id]);
  function fail(reason: unknown) {
    if (!alive.current) return;
    if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
    else setError(reason instanceof Error ? reason : "名称尚未保存，请重试。");
  }
  async function save() {
    if (!original || !name.trim() || locked.current) return;
    locked.current = true; setBusy(true); setError("");
    try {
      await managementApi.updateAsset(original, name.trim(), original.notes || "");
      await onSaved(); if (alive.current) onClose();
    } catch (reason) { fail(reason); }
    finally { locked.current = false; if (alive.current) setBusy(false); }
  }
  return <ProductionModal title="修改形象名称" onClose={() => { if (!busy) onClose(); }}>
    <form onSubmit={event => { event.preventDefault(); void save(); }}>
      <ProductionField label="形象名称" hint="支持中文，例如：张老师 · 日常讲解"><input autoFocus maxLength={100} value={name} disabled={busy} onFocus={event => event.currentTarget.select()} onChange={event => setName(event.target.value)} /></ProductionField>
      {error && <p className="pd-error-text" role="alert">{error}</p>}
      <footer className="pd-dialog-actions"><button type="submit" className="pd-primary" disabled={!original || !name.trim() || busy}>{busy ? "正在保存…" : "保存名称"}</button></footer>
    </form>
  </ProductionModal>;
}
