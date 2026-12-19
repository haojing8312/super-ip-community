import { useEffect, useRef, useState } from "react";
import AvatarSelection, { type AvatarType } from "./generation/AvatarSelection";
import { importProductionAsset, productionAssetFile, type ProductionAsset } from "./production-api";
import type { ReplicaDraft, ReplicaRole } from "./replica-api";
import { AudioPreview } from "./MediaPreview";

const names: Record<ReplicaRole, string> = { store: "门店或背景", people: "人物形象", products: "商品或菜品", target: "目标展示图", images: "补充图片", audio: "参考音频", videos: "补充视频", narration: "配音音频" };
export default function ReplicaAssets({ labels, onlyPhotos=false, roles, value, assets, disabled, limits, onChange, onImported, onError, onBusy, active = true }: {
  labels?:Partial<Record<ReplicaRole,string>>; onlyPhotos?:boolean;
  roles: ReplicaRole[]; value: ReplicaDraft["roles"]; assets: ProductionAsset[]; disabled: boolean;
  limits: Partial<Record<ReplicaRole, number>>;
  active?: boolean;
  onBusy: (busy: boolean) => void;
  onChange: (roles: ReplicaDraft["roles"]) => void; onImported: () => Promise<void>; onError: (e: unknown) => void;
}) {
  const display={...names,...labels};
  const [uploading, setUploading] = useState<ReplicaRole | null>(null), [avatarType, setAvatarType] = useState<AvatarType>("avatar_image");
  const fileRef = useRef<HTMLInputElement>(null), roleRef = useRef<ReplicaRole>("store");
  const alive = useRef(true); useEffect(() => { alive.current = true; return () => { alive.current = false; onBusy(false); }; }, []);
  const locked = disabled || uploading !== null;
  function update(role: ReplicaRole, ids: string[]) { onChange({ ...value, [role]: ids }); }
  function choose(role: ReplicaRole, identifier: string) { const selected = value[role] || []; if (identifier && !selected.includes(identifier)) update(role, limits[role] === 1 ? [identifier] : [...selected, identifier].slice(0, limits[role] || 9)); }
  async function upload(file: File) {
    const role = roleRef.current; setUploading(role); onBusy(true);
    try { const kind = role === "people" && !onlyPhotos ? avatarType : role === "audio" || role === "narration" ? "reference_audio" : role === "videos" ? "reference_video" : "image";
      const result = await importProductionAsset(file, kind, file.name); await onImported(); if (alive.current) choose(role, result.asset.id);
    } catch (e) { if (alive.current) onError(e); } finally { if (alive.current) { setUploading(null); onBusy(false); } }
  }
  function open(role: ReplicaRole, type?: AvatarType) {
    roleRef.current = role; if (type) setAvatarType(type);
    if (fileRef.current) { fileRef.current.accept = role === "audio" || role === "narration" ? "audio/*" : role === "videos" || type === "avatar" ? "video/*" : "image/*"; fileRef.current.click(); }
  }
  const imageKind = (a: ProductionAsset) => ["image", "avatar_image"].includes(a.kind);
  return <div className="replica-role-grid"><input ref={fileRef} type="file" hidden onChange={e => { const file = e.target.files?.[0]; if (file) void upload(file); e.target.value = ""; }} />
    {roles.map(role => <section className={`replica-role replica-role-${role}`} key={role}><h4>{display[role]} {uploading === role && <small>正在保存…</small>}</h4>
      {role === "people" && !onlyPhotos ? <><AvatarSelection assets={assets} value={value.people[0] || ""} onChange={id => update(role, id ? [id, ...value.people.slice(1)] : [])} type={avatarType} onTypeChange={setAvatarType} onAdd={type => open(role, type)} active={active} disabled={locked} />
        {limits.people === 2 && <label>第二个人物<select disabled={locked || !value.people[0]} value={value.people[1] || ""} onChange={e => update(role, [value.people[0], e.target.value].filter(Boolean))}><option value="">不添加</option>{assets.filter(a => ["avatar", "avatar_image"].includes(a.kind) && a.id !== value.people[0]).map(a => <option value={a.id} key={a.id}>{a.name}</option>)}</select></label>}</>
      : <><select aria-label={`选择${display[role]}`} disabled={locked} value="" onChange={e => choose(role, e.target.value)}><option value="">从素材库选择</option>{assets.filter(a => role === "narration" ? a.kind === "reference_audio" : role === "audio" ? ["voice", "reference_audio"].includes(a.kind) : role === "videos" ? ["avatar", "reference_video"].includes(a.kind) : imageKind(a)).map(a => <option value={a.id} key={a.id}>{a.name}{role === "narration" && a.duration ? ` · ${a.duration.toFixed(1)} 秒` : ""}</option>)}</select>
        <button type="button" className="secondary" disabled={locked} onClick={() => open(role)}>上传{display[role]}</button></>}
      <div className="replica-selected-assets">{(value[role] || []).map((identifier, index) => { const asset = assets.find(a => a.id === identifier); return <div key={identifier} className="replica-selected-asset">{asset && imageKind(asset) && <img src={productionAssetFile(asset)} alt={asset.name} />}<span>{index + 1}. {asset?.name || "原素材暂不可读"}{role === "narration" && asset?.duration ? ` · ${asset.duration.toFixed(1)} 秒` : ""}</span><button type="button" aria-label={`移除${asset?.name || display[role]}`} disabled={locked} onClick={() => update(role, (value[role] || []).filter(id => id !== identifier))}>×</button>{role === "narration" && asset && active && <AudioPreview controls preload="none" aria-label="所选配音试听" src={productionAssetFile(asset)} />}</div>; })}</div>
    </section>)}
  </div>;
}
