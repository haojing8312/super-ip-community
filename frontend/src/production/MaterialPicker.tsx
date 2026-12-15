import { isAuthenticationError } from "../feedback-policy";
import { useScopedError } from "../Notifications";
import MediaPreview from "../MediaPreview";
import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import "./material-picker.css";

export type CatalogItem = {
  id: string;
  name: string;
  description: string;
  duration: number;
  version: number;
  file_url: string;
};
type Category = { id: string; name: string; count: number };

export default function MaterialPicker({ onChoose, onClose, onAuthError }: {
  onChoose: (item: CatalogItem) => Promise<void>;
  onClose: () => void;
  onAuthError: (error: unknown) => void;
}) {
  const [categories, setCategories] = useState<Category[]>([]);
  const [items, setItems] = useState<CatalogItem[]>([]);
  const [category, setCategory] = useState("");
  const [query, setQuery] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [error, setError] = useScopedError();

  useEffect(() => {
    let alive = true;
    void api<{ categories: Category[] }>("/material-catalog/categories")
      .then(result => { if (alive) setCategories(result.categories); })
      .catch(reason => {
        if (!alive) return;
        if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
        else setError(reason instanceof Error ? reason : "无法读取素材分类。");
      });
    return () => { alive = false; };
  }, [onAuthError]);

  useEffect(() => {
    let alive = true;
    const search = new URLSearchParams();
    if (category) search.set("category_id", category);
    if (query.trim()) search.set("q", query.trim());
    setLoading(true);
    setError("");
    void api<{ items: CatalogItem[] }>(`/material-catalog/items?${search}`)
      .then(result => { if (alive) setItems(result.items); })
      .catch(reason => {
        if (!alive) return;
        if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
        else setError(reason instanceof Error ? reason : "无法读取素材库。");
      })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [category, query, onAuthError]);

  const choose = async (item: CatalogItem) => {
    setBusy(item.id);
    setError("");
    try {
      await onChoose(item);
      onClose();
    } catch (reason) {
      if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
      else setError(reason instanceof Error ? reason : "无法使用该素材，请重试。");
    } finally {
      setBusy("");
    }
  };

  return <section className="pd-material-picker" aria-label="从本地素材库选择画中画视频">
    <header><div><h3>本地素材库</h3><p>选择的视频会复制到当前项目，并在选中的字幕对应位置播放。</p></div><button type="button" className="pd-text-button" disabled={Boolean(busy)} onClick={onClose}>收起</button></header>
    <div className="pd-material-filter"><label>分类<select value={category} onChange={event => setCategory(event.target.value)}><option value="">全部分类</option>{categories.map(item => <option key={item.id} value={item.id}>{item.name} · {item.count}</option>)}</select></label><label>搜索<input value={query} onChange={event => setQuery(event.target.value)} placeholder="搜索名称或描述" /></label></div>
    {error && <p className="pd-error-text" role="alert">{error}</p>}
    {loading ? <p className="pd-muted" role="status">正在读取素材…</p> : !items.length ? <p className="pd-muted">暂无匹配素材。可先在素材管理中上传视频。</p>
      : <div className="pd-material-list">{items.map(item => <article key={item.id}>
        <MediaPreview controls preload="metadata" src={item.file_url} aria-label={`预览 ${item.name}`} />
        <div><strong title={item.name}>{item.name}</strong><small>{Number.isFinite(item.duration) ? `${item.duration.toFixed(1)} 秒` : "时长待核"}</small><p>{item.description || "暂无描述"}</p></div>
        <button type="button" className="pd-secondary" disabled={Boolean(busy)} onClick={() => void choose(item)}>{busy === item.id ? "正在加入…" : "添加到已选字幕"}</button>
      </article>)}</div>}
  </section>;
}
