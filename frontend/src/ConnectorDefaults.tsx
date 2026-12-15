import { useEffect, useRef, useState } from "react";
import { productionApi, type ProductionAsset, type ProductionContext } from "./production-api";
import { initialProductionDraft } from "./production/types";
import { useConfirmDialog } from "./ConfirmDialog";
import { assetFitsAspect } from "./video-aspect";
import { workflowVideoAspect, workflowVideoOptions } from "./workflow-automation-setup-draft";
import VoicePicker from "./generation/VoicePicker";
import VideoModeControls from "./VideoModeControls";
import NarrationControls, { narrationSpeechProfile } from "./NarrationControls";
import SpeechControls from "./SpeechControls";
import { useCloudProduction } from "./production/CloudProduction";
import AvatarSelection, { type AvatarType } from "./generation/AvatarSelection";
import { api } from "./api";
import { quickProductionApi, presetOptionsFromDraft, withPresetAiTemplate, type PresetOptions, type ProductionPreset } from "./quick-production-api";
import { editEffectsApi, type EditEffect } from "./edit-effects-api";
import { isAuthenticationError } from "./feedback-policy";
import TemplateBrowser, { templateMismatch } from "./TemplateBrowser";
import { latestTemplateSelections } from "./template-library-selection";
import { useTemplateLibrary } from "./useTemplateLibrary";
import { ProductionModal } from "./production/common";
import { PersonalTemplateImport } from "./PersonalTemplateImport";
import "./production-studio.css";
import "./production/edit-effects.css";
import "./connector-defaults.css";

type Defaults = { version: number; enabled: boolean; max_points?: string; preset?: { id: string; version: number }; effect_id?: string;
  editing_instruction?: string; direction?: { length_mode: "source" | "custom"; target_words?: number | null; target_seconds?: number | null; rewrite_mode?: "preserve" | "persona" | "business"; instructions?: string; product?: string; selling_points?: string; audience?: string; expected_profile_version?: number | null } };

function defaultOptions(): PresetOptions {
  const options = workflowVideoOptions({ videoAspect: "portrait", options: presetOptionsFromDraft(initialProductionDraft({ project_id: "", creation: null, workspace: { version: 0, selected: {}, metadata: { title: "", description: "", tags: [], cover_lines: [] } }, jobs: [], assets: [], capabilities: {} } as ProductionContext)) });
  return { ...options, avatar: { ...options.avatar, quality: "economy" } };
}

export default function ConnectorDefaults({ userId, active, onAuthError }: { userId: string; active: boolean; onAuthError: (error: unknown) => void }) {
  const [value, setValue] = useState<Defaults | null>(null);
  const [presets, setPresets] = useState<ProductionPreset[]>([]);
  const [assets, setAssets] = useState<ProductionAsset[]>([]);
  const cloud = useCloudProduction(active, onAuthError);
  const confirmAspect = useConfirmDialog(active);
  const aspectExplicit = useRef(false);
  const [options, setOptions] = useState<PresetOptions>(defaultOptions);
  const [avatarType, setAvatarType] = useState<AvatarType>("avatar_image");
  const [changed, setChanged] = useState(false);
  const [presetChosen, setPresetChosen] = useState(false);
  const pendingPreset = useRef<{ signature: string; requestId: string; preset?: ProductionPreset } | null>(null);
  const library = useTemplateLibrary(userId, active, onAuthError);
  const effects = library.items || [];
  const [browsing, setBrowsing] = useState(false);
  const [busy, setBusy] = useState(false), [message, setMessage] = useState("");
  const [limitBadInput, setLimitBadInput] = useState(false);
  const generation = useRef(0);
  async function load() {
    const current = ++generation.current;
    setBusy(true); setMessage("");
    try {
      const [defaults, plans, materials] = await Promise.all([api<Defaults>("/connector/defaults"), quickProductionApi.presets(), productionApi.assets(), library.read()]);
      if (current !== generation.current) return;
      setValue(defaults); setLimitBadInput(false); setPresets(plans.items.filter(item => !item.archived)); setAssets(materials.items);
      const plan = plans.items.find(item => !item.archived && item.id === defaults.preset?.id);
      aspectExplicit.current = Boolean(plan);
      setOptions(plan?.options || defaultOptions()); setChanged(false); setPresetChosen(false);
      setAvatarType(materials.items.find(item => item.id === plan?.options.avatar.avatar_id)?.kind === "avatar" ? "avatar" : "avatar_image");
    } catch (error) {
      if (current !== generation.current) return;
      setMessage("默认制作方案读取失败，请重试。");
      if (isAuthenticationError(error)) onAuthError(error);
    } finally { if (current === generation.current) setBusy(false); }
  }
  useEffect(() => { pendingPreset.current = null; setValue(null); setBrowsing(false); if (active) void load(); return () => { generation.current++; }; }, [active, userId]);
  const selected = presets.find(item => item.id === value?.preset?.id);
  const mode = options.avatar.mode || 'presenter';
  const aspect = workflowVideoAspect({options});
  const speech = narrationSpeechProfile(cloud.context, 'cloud', options.narration.model_code);
  const currentEffect = effects.find(item=>item.id===value?.effect_id);
  const latestId = value?.effect_id ? latestTemplateSelections([value.effect_id], effects)[0] : undefined;
  const mismatch = currentEffect ? templateMismatch(currentEffect, mode, undefined, aspect) || (!currentEffect.available ? '所选模板尚未准备好，请在模板库中选用并完成准备。' : '') : value?.effect_id ? '原模板版本暂不可用，请检查模板库或选择新版本。' : '';
  async function choose(id: string) {
    const effect = effects.find(item=>item.id===id);
    if (!value || !effect || busy) return;
    const reason=templateMismatch(effect,mode,undefined,aspect);
    if(reason){setMessage(reason);return;}
    if(!effect.available&&effect.family!=='remote'){setMessage(effect.reason||'请先在设置中准备剪辑组件，再选择此模板。');return;}
    const current=++generation.current;setBusy(true);setMessage('');
    try {
      if(!effect.available){await editEffectsApi.prepare(id);await library.read();}
      if(current===generation.current)setValue(previous=>previous && {...previous,effect_id:id});
    }catch(error){if(current===generation.current){setMessage(error instanceof Error?error.message:'模板准备未完成，请重试。');if(isAuthenticationError(error))onAuthError(error);}}
    finally{if(current===generation.current)setBusy(false);}
  }
  const browserProps={items:effects,selected:value?.effect_id?[value.effect_id]:[],onChoose:choose,storageKey:userId,browseKey:'connector-defaults',selectionMode:'single' as const,
    hasSource:true,mode,aspectLabel:"默认成片比例",requiredAspect:aspect,disabled:busy,active,updateState:library,onSync:()=>{void library.check();},
    details:(effect:EditEffect)=>!effect.available&&effect.personal_package?<PersonalTemplateImport id={effect.id} disabled={busy} onReady={()=>{void library.read();}} onError={error=>setMessage(error instanceof Error?error.message:'模板导入未完成，请重试。')}/>:null};
  function changeOptions(next: PresetOptions) {
    const target = workflowVideoAspect({options: next});
    if (assets.some(a => a.id === next.avatar.avatar_id && !assetFitsAspect(a, target))) {
      next = {...next, avatar:{...next.avatar, avatar_id:"", shots:undefined}};
    }
    setOptions(next); setChanged(true);
    if (value?.effect_id && currentEffect && templateMismatch(currentEffect, next.avatar.mode || 'presenter', undefined, workflowVideoAspect({options:next})))
      { setValue({...value, effect_id:undefined}); setMessage('已更新制作条件，请重新选择匹配的模板。'); }
  }
  async function chooseDefaultAspect(videoAspect: "landscape" | "portrait") {
    const next = workflowVideoOptions({options,videoAspect});
    const refs = new Set([options.avatar.avatar_id,...(options.avatar.shots || []).map(s=>s.avatar_id)]);
    const bad = new Set(assets.filter(a=>refs.has(a.id) && !assetFitsAspect(a,videoAspect)).map(a=>a.id));
    const changedTemplate = currentEffect && templateMismatch(currentEffect,mode,undefined,videoAspect);
    if ((bad.size || changedTemplate) && !await confirmAspect({title:"修改默认成片比例？",message:"不匹配的形象或模板需要重新选择，保存方案后对新任务生效。",confirmLabel:"确认修改",cancelLabel:"保留原比例"})) return;
    const shots = next.avatar.shots?.filter(s=>!bad.has(s.avatar_id));
    aspectExplicit.current = true;
    changeOptions({...next, avatar:{...next.avatar,avatar_id:bad.has(next.avatar.avatar_id) ? shots?.[0]?.avatar_id || "" : next.avatar.avatar_id, shots:shots?.length ? shots : undefined}});
  }
  function chooseAvatar(id: string) {
    let next: PresetOptions = { ...options, avatar: { ...options.avatar, mode: 'presenter', avatar_id: id, shots: undefined } };
    const asset=assets.find(item=>item.id===id);
    if (!aspectExplicit.current && asset?.width && asset.height && asset.width!==asset.height)
      next=workflowVideoOptions({options:next,videoAspect:asset.width>asset.height?'landscape':'portrait'});
    changeOptions(next);
  }
  function applyPreset(plan: ProductionPreset) {
    if (!value || busy || !plan.available) return;
    const next = structuredClone(plan.options);
    const nextMode = next.avatar.mode || "presenter";
    const nextAspect = workflowVideoAspect({options:next});
    const incompatible = currentEffect && templateMismatch(currentEffect, nextMode, undefined, nextAspect);
    aspectExplicit.current = true;
    setOptions(next);
    setAvatarType((assets.find(item => item.id === next.avatar.avatar_id)?.kind || plan.asset_refs.avatar?.kind) === "avatar" ? "avatar" : "avatar_image");
    setChanged(false);
    setPresetChosen(true);
    pendingPreset.current = null;
    const savedEffect = next.ai_edit?.effect_id;
    setValue({ ...value, preset: { id: plan.id, version: plan.version }, effect_id: savedEffect || (incompatible ? undefined : value.effect_id) });
    setMessage(!savedEffect && incompatible ? "常用设置已套用，请重新选择与人物模式和画幅匹配的剪辑模板。" : "常用设置已套用，可继续调整；保存默认方案后生效。");
  }
  const ready = assets.some(item => item.kind === "voice" && item.id === options.narration.voice_id && item.available !== false)
    && (mode === "narration" || assets.some(item => item.kind === avatarType && item.id === options.avatar.avatar_id && assetFitsAspect(item, aspect) && item.available !== false));
  // Revoking an existing authorization must remain possible when its assets disappear.
  const invalidSelection = (!ready || !!mismatch) && (value?.enabled || changed || presetChosen || !value?.preset);
  const invalidLimit = limitBadInput || !!value?.max_points?.trim() && (!Number.isFinite(Number(value.max_points)) || Number(value.max_points) <= 0);
  async function save() {
    if (!value || !value.effect_id || busy || invalidSelection || invalidLimit) return;
    const current = ++generation.current;
    setBusy(true); setMessage("");
    try {
      let preset = value.preset;
      if (changed || !preset || ready && !mismatch && options.ai_edit?.effect_id !== value.effect_id) {
        const savedOptions = withPresetAiTemplate(workflowVideoOptions({options}), value.effect_id);
        const signature = JSON.stringify(savedOptions);
        if (pendingPreset.current?.signature !== signature) pendingPreset.current = { signature, requestId: crypto.randomUUID() };
        const pending = pendingPreset.current!;
        const plan = pending.preset || (await quickProductionApi.createPreset({ request_id: pending.requestId, name: "连接器默认口播方案", options: savedOptions, scope: "saved" })).preset;
        pending.preset = plan;
        if (current !== generation.current) return;
        preset = { id: plan.id, version: plan.version };
        setPresets(previous => [...previous.filter(item => item.id !== plan.id), plan]);
        setOptions(plan.options);
        setValue(previous => previous && { ...previous, preset }); setChanged(false);
      }
      const result = await api<Defaults>("/connector/defaults", { method: "PUT", body: JSON.stringify({
        expected_version: value.version, preset, effect_id: value.effect_id, enabled: value.enabled,
        max_points: value.max_points || "", editing_instruction: value.editing_instruction || "",
        direction: value.direction || { length_mode: "source", rewrite_mode: "preserve", target_seconds: null },
      }) });
      if (current === generation.current) { setValue(result); setPresetChosen(false); setMessage("默认制作方案已保存。"); }
    } catch (error) {
      if (current !== generation.current) return;
      setMessage(error instanceof Error ? error.message : "保存失败，请重试。");
      if (isAuthenticationError(error)) onAuthError(error);
    } finally { if (current === generation.current) setBusy(false); }
  }
  return <section className="agent-connection-card connector-defaults" aria-label="连接器默认口播方案">
    <h2>连接器默认口播方案</h2>
    <p>在 WorkBuddy 里说“把这段文案做成视频”或“参考这个链接做个视频”，就会用这里保存的方案制作。</p>
    {!value && <button type="button" className="secondary" disabled={busy} onClick={() => void load()}>{busy ? "正在读取…" : "重新读取"}</button>}
    {value && <fieldset disabled={busy} style={{ border: 0, padding: 0, display: "grid", gap: 16 }}>
      <p>可套用爆款流水线中保存的常用设置，也可直接选择数字人、声音和剪辑模板。</p>
      <label>套用常用设置（可选）<select aria-label="套用常用设置（可选）" value={!changed && selected ? selected.id : ""} onChange={event => {
        const plan = presets.find(item => item.id === event.target.value);
        if (plan) applyPreset(plan);
        else { setChanged(true); pendingPreset.current = null; }
      }}>
        <option value="">本次自定义设置</option>
        {presets.map(plan => <option key={plan.id} value={plan.id} disabled={!plan.available}>{plan.name}{plan.available ? "" : " · 需要检查"}</option>)}
      </select></label>
      {!presets.length && <p>还没有常用设置，可直接在下方选择；以后也能套用爆款流水线保存的配置。</p>}
      {selected && !changed && !options.ai_edit?.effect_id && <p>这份旧配置未保存 AI 剪辑模板。选好模板后保存，下次套用会一起带入。</p>}
      <VideoModeControls aspectLabel="默认成片比例" mode={mode} aspect={aspect} disabled={busy}
        onMode={mode=>changeOptions({...options,avatar:{...options.avatar,mode}})}
        onAspect={chooseDefaultAspect} />
      {mode !== 'narration' && <AvatarSelection aspectFiltered assets={assets.filter(item => assetFitsAspect(item, aspectExplicit.current ? aspect : undefined))} value={options.avatar.avatar_id} type={avatarType} active={active} disabled={busy}
        onTypeChange={type => { setAvatarType(type); changeOptions({ ...options, avatar: { avatar_id: "", quality: "economy" } }); }}
        onChange={chooseAvatar}>
        {avatarType === "avatar_image" && <label>图片数字人版本<select aria-label="图片数字人版本" value={options.avatar.quality || "economy"} onChange={event => changeOptions({ ...options, avatar: { ...options.avatar, quality: event.target.value as "economy" | "advanced" } })}><option value="economy">普通版</option><option value="advanced">高级版</option></select></label>}
      </AvatarSelection>}
      {mode !== "narration" && !assets.some(item => item.kind === avatarType) && <p>请先在数字人管理中添加{avatarType === "avatar_image" ? "人物照片" : "形象视频"}，再点击刷新方案。</p>}
      {mode === "narration" && <p>只生成配音并按模板制作画面，不生成数字人。</p>}
      <VoicePicker assets={assets} value={options.narration.voice_id} active={active} disabled={busy} onChange={voice_id => changeOptions({ ...options, narration: { ...options.narration, voice_id } })} />
      <div className="connector-narration-controls"><NarrationControls context={cloud.context} execution="cloud" values={options.narration} disabled={busy} onChange={narration=>changeOptions({...options,narration})} /></div>
      {cloud.unavailable && <p role="status">暂时无法读取声音模型。<button type="button" className="pd-text-button" onClick={()=>void cloud.refresh().catch(()=>undefined)}>重新读取</button></p>}
      {selected && !changed && selected.version !== value.preset?.version && <div><p role="alert">此方案已有新版本，请核对后更新默认方案。</p><button type="button" className="secondary" disabled={!selected.available} onClick={() => applyPreset(selected)}>采用当前版本</button></div>}
      <div aria-label="默认剪辑模板"><h3>AI 剪辑模板</h3><TemplateBrowser {...browserProps} compact active={active&&!browsing} onBrowse={()=>setBrowsing(true)} />
        {mismatch&&<p role="alert">{mismatch}</p>}{latestId&&latestId!==value.effect_id&&<button type="button" className="secondary" onClick={()=>void choose(latestId)}>采用模板当前版本</button>}
      </div>
      <details className="connector-optional"><summary>更多设置（可选）</summary>
      <SpeechControls text="" profile={speech} values={options.narration} showSpeed={false} disabled={busy} onChange={patch=>changeOptions({...options,narration:{...options.narration,...patch}})} />
      <label>默认改写要求<textarea value={value.direction?.instructions || ""} maxLength={5000} onChange={event => setValue({ ...value, direction: { ...value.direction, length_mode: value.direction?.length_mode || "source", rewrite_mode: value.direction?.rewrite_mode || "preserve", instructions: event.target.value } })} /></label>
      <label>参考字数（留空沿用原文长度）<input type="number" min={1} value={value.direction?.length_mode === "custom" ? value.direction.target_words ?? "" : ""} onChange={event => setValue({ ...value, direction: { ...value.direction, rewrite_mode: value.direction?.rewrite_mode || "preserve", length_mode: event.target.value ? "custom" : "source", target_words: event.target.value ? Number(event.target.value) : null, target_seconds: null } })} /></label>
      <label>默认剪辑要求<textarea value={value.editing_instruction || ""} maxLength={6000} onChange={event => setValue({ ...value, editing_instruction: event.target.value })} /></label>
      </details>
      <label><input type="checkbox" checked={value.enabled} onChange={event => setValue({ ...value, enabled: event.target.checked })} />允许连接器按此方案自动制作</label>
      <p>开启后，你发起的制作指令会自动采用改写稿，按所选方式生成声音与视频，并提交参考内容提取和剪辑所需语音处理。使用超级 IP API 的步骤按当时报价消耗资源站积分，其他服务也可能收费。标题封面完成后结束，不自动发布。关闭后停止接收新任务，已开始制作的任务请单独暂停或取消。</p>
      <div className="agent-connection-actions"><button type="button" className="primary" disabled={invalidSelection || !value.effect_id || invalidLimit} onClick={() => void save()}>保存默认方案</button><button type="button" className="secondary" onClick={() => void load()}>刷新方案</button></div>
    </fieldset>}
    {browsing&&active&&<ProductionModal title="选择默认剪辑模板" onClose={()=>setBrowsing(false)} wide><TemplateBrowser {...browserProps}/><button type="button" className="primary" onClick={()=>setBrowsing(false)}>完成选择</button></ProductionModal>}
    {message && <p role="status">{message}</p>}
  </section>;
}
