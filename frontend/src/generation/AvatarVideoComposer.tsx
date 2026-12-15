import { useEffect, useRef, useState, type ReactNode } from "react";
import type { CloudContext } from "../cloud-media-api";
import { cloudOperationReady } from "../cloud-media-api";
import type { ProductionAsset, ProductionCapability } from "../production-api";
import AvatarQualityMode from "../AvatarQualityMode";
import AvatarSelection from "./AvatarSelection";
import AvatarPicker from "../production/AvatarPicker";
import AudioWaveform from "../production/AudioWaveform";
import { ProductionModal } from "../production/common";
import { distributeAvatarShots, planAvatarVideo, type AvatarVideoAudio, type AvatarVideoPlan, type AvatarVideoSettings, type AvatarVideoShot } from "./avatar-video";
import "./avatar-video.css";
import "../production-studio.css";

export type AvatarVideoComposerProps = {
  aspectFiltered?: boolean; assets: ProductionAsset[]; settings: AvatarVideoSettings; onChange: (value: Partial<AvatarVideoSettings>) => boolean | void;
  audio: AvatarVideoAudio; execution: "cloud" | "local"; capability?: ProductionCapability; cloud?: CloudContext | null;
  automaticTiming?: boolean; active: boolean; blocked?: boolean; running?: boolean; stage?: string;
  onGenerate: (plan: AvatarVideoPlan) => void | Promise<void>;
  onAdd: (kind: "avatar" | "avatar_image") => void; onRename?: (asset: ProductionAsset) => void;
  header?: ReactNode; audioControls?: ReactNode; result?: ReactNode; actions?: ReactNode;
};

/** One video workspace; callers adapt their source and submission route. */
export default function AvatarVideoComposer(props: AvatarVideoComposerProps) {
  const { settings, assets, audio, execution, cloud, active, blocked = false } = props;
  const [shotsOpen, setShotsOpen] = useState(false);
  const [validationMessage, setValidationMessage] = useState("");
  const audioRegion = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const region = audioRegion.current;
    const pause = () => region?.querySelectorAll<HTMLMediaElement>("audio, video").forEach(media => media.pause());
    if (!active) pause();
    return pause;
  }, [active, audio.id, audio.url]);
  const plan = planAvatarVideo(props);
  const multi = execution === "local" && settings.mode === "multi";
  useEffect(() => { if (!active) { setShotsOpen(false); setValidationMessage(""); } }, [active]);
  useEffect(() => {
    if (execution === "cloud" && cloud && settings.quality === undefined)
      props.onChange({ quality: cloudOperationReady(cloud, "economy_avatar") ? "economy" : "advanced" });
  }, [execution, !!cloud, settings.quality]);
  function changeType(type: "avatar" | "avatar_image") {
    props.onChange({ type, avatarId: assets.find(asset => asset.kind === type)?.id || "" });
  }
  function generate() {
    if (blocked || props.running) return;
    if (!plan.available) {
      setValidationMessage(plan.reason);
      return;
    }
    void props.onGenerate(plan);
  }
  return <div className="generation-avatar-workspace">
    <section className="pd-panel generation-avatar-config"><div className="pd-panel-heading"><h3>视频配置</h3></div>{props.header}
      {execution === "local" && <div className="pd-segmented generation-avatar-mode" role="group" aria-label="视频镜头方式"><button type="button" disabled={blocked} aria-pressed={!multi} onClick={() => props.onChange({ mode: "single" })}>单形象</button><button type="button" disabled={blocked || props.capability?.multi_shot === false} aria-pressed={multi} onClick={() => props.onChange({ mode: "multi" })}>多镜头</button></div>}
      {multi ? <div className="pd-config-block"><div className="pd-panel-heading"><h4>镜头配置</h4><button type="button" className="pd-text-button" disabled={blocked} onClick={() => props.onAdd("avatar")}>添加形象视频</button><button type="button" className="pd-secondary" disabled={blocked} onClick={() => setShotsOpen(true)}>编辑镜头</button></div><p className="pd-muted">{settings.shots.length} 个镜头{audio.duration ? ` · 合计 ${settings.shots.reduce((sum, shot) => sum + (shot.duration || 0), 0).toFixed(2)} 秒` : " · 配音生成后平均分配时长"}</p></div>
        : <AvatarSelection aspectFiltered={props.aspectFiltered} assets={assets} value={settings.avatarId} onChange={avatarId => props.onChange({ avatarId })} type={settings.type} onTypeChange={changeType} disabled={blocked} active={active} onAdd={props.onAdd} onRename={props.onRename} capabilities={{ image: execution === "cloud" }}>
          {plan.photo && execution === "cloud" && <AvatarQualityMode value={settings.quality || "economy"} onChange={quality => props.onChange({ quality })} disabled={blocked} available={cloudOperationReady(cloud || null, "economy_avatar")} />}
        </AvatarSelection>}
      <div ref={audioRegion} className="pd-config-block generation-avatar-audio"><div className="pd-panel-heading"><h4>视频配音</h4></div>{props.audioControls || (audio.url ? <><AudioWaveform key={audio.id || audio.url} src={audio.url} label="驱动配音" duration={audio.duration} compact />{audio.duration && <small>{audio.duration.toFixed(2)} 秒{audio.revision ? ` · 稿件 v${audio.revision}` : ""}</small>}</> : <p className="pd-muted">{audio.label || "请先选择当前可用的配音。"}</p>)}</div>
      {plan.reason && <p className="pd-muted generation-avatar-reason" role="status">{plan.reason}</p>}
      <button type="button" className="pd-primary pd-full-button" aria-busy={!!props.running || !!props.stage} disabled={blocked || props.running} onClick={generate}>{props.stage || (props.running ? "正在生成视频…" : "生成视频")}</button>
      {props.actions}
    </section>
    {props.result && <div className="generation-avatar-output">{props.result}</div>}
    {validationMessage && active && <ProductionModal title="暂时无法生成视频" onClose={() => setValidationMessage("")}>
      <p>{validationMessage}</p>
      <footer className="pd-dialog-actions"><button type="button" className="pd-primary" onClick={() => setValidationMessage("")}>知道了</button></footer>
    </ProductionModal>}
    {shotsOpen && active && <AvatarShotsEditor key={`${audio.id || "script"}:${audio.duration || 0}`} shots={settings.shots} defaultAvatarId={settings.avatarId} duration={audio.duration} assets={assets.filter(asset => asset.kind === "avatar")} onClose={() => setShotsOpen(false)} onSave={shots => { props.onChange({ shots }); setShotsOpen(false); }} />}
  </div>;
}

export function AvatarShotsEditor({ shots, defaultAvatarId, duration, assets, onSave, onClose }: {
  shots: AvatarVideoShot[]; defaultAvatarId: string; duration?: number; assets: ProductionAsset[];
  onSave: (shots: AvatarVideoShot[]) => void; onClose: () => void;
}) {
  const [items, setItems] = useState<AvatarVideoShot[]>(() => shots.length ? shots.map(shot => ({ ...shot })) : [{ avatar_id: defaultAvatarId, ...(duration ? { duration } : {}) }]);
  const total = items.reduce((sum, shot) => sum + (shot.duration || 0), 0);
  const valid = items.length > 0 && items.length <= 32 && items.every(shot => assets.some(asset => asset.id === shot.avatar_id) && (!duration || Number.isFinite(shot.duration) && Number(shot.duration) >= .25)) && (!duration || Math.abs(total - duration) < .05);
  function patch(index: number, value: Partial<AvatarVideoShot>) { setItems(previous => previous.map((shot, i) => i === index ? { ...shot, ...value } : shot)); }
  function move(index: number, offset: number) { setItems(previous => { const next = [...previous]; [next[index], next[index + offset]] = [next[index + offset], next[index]]; return next; }); }
  return <div className="reference-clone generation-avatar-dialog"><ProductionModal title="配置多镜头" wide onClose={onClose}>
    <div className="pd-inline-actions"><button type="button" className="pd-secondary" disabled={!duration || !items.length} onClick={() => setItems(value => distributeAvatarShots(value, duration))}>按音频平均分配</button><button type="button" className="pd-secondary" disabled={items.length >= 32} onClick={() => setItems(value => [...value, { avatar_id: "", ...(duration ? { duration: .25 } : {}) }])}>添加镜头</button></div>
    {!duration && <p className="pd-muted">先按顺序选择形象，生成完整配音后会平均分配镜头时长。</p>}
    <div className="generation-avatar-shots">{items.map((shot, index) => <div key={index}><strong>镜头 {index + 1}</strong><AvatarPicker assets={assets} value={shot.avatar_id} onChange={avatar_id => patch(index, { avatar_id })} label={`镜头 ${index + 1} 形象`} />{duration && <label><input type="number" aria-label={`镜头 ${index + 1} 时长`} min={.25} step={.01} value={shot.duration ?? ""} onChange={event => patch(index, { duration: Number(event.target.value) })} /> 秒</label>}<div className="pd-inline-actions"><button className="pd-secondary" type="button" disabled={!index} onClick={() => move(index, -1)}>上移</button><button className="pd-secondary" type="button" disabled={index === items.length - 1} onClick={() => move(index, 1)}>下移</button><button className="pd-danger" type="button" onClick={() => setItems(value => value.filter((_, i) => i !== index))}>删除</button></div></div>)}</div>
    <footer className="pd-dialog-actions"><span className="pd-muted">共 {items.length} 个镜头{duration ? ` · ${total.toFixed(2)} / ${duration.toFixed(2)} 秒` : ""}</span><button type="button" className="pd-primary" disabled={!valid} onClick={() => onSave(items.map(shot => duration ? shot : { avatar_id: shot.avatar_id }))}>确定</button></footer>
  </ProductionModal></div>;
}
