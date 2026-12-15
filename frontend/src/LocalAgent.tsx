import { isAuthenticationError } from "./feedback-policy";
import { useFeedbackNotice, useScopedError } from "./Notifications";
import { useEffect, useId, useRef, useState } from "react";
import { api, ApiError } from "./api";
import SupportDiagnostics from "./SupportDiagnostics";
import "./local-agent.css";

type Config = { provider: "codex" | "codebuddy"; executable: string; model: string };
type ChannelDraft = Omit<Config, "provider"> & { customModel: boolean };
type Detection = { state: "missing" | "detected" | "unverified"; installed: boolean | null; version: string | null; executable: string | null; message: string };
type ModelCatalog = { provider: "codebuddy"; models: { id: string; name: string }[]; default_model: string | null; message: string; detection?: Detection };
type Message = { role: string; text: string };
type Props = { onAuthError: (error: unknown) => void; active?: boolean; onDraftDirtyChange?: (dirty: boolean) => void };
const codeBuddyDocs = "https://www.codebuddy.cn/docs/cli/installation";
const customModelOption = "__superip_custom_model__";
const programKey = (config: Config) => JSON.stringify([config.provider, config.executable.trim()]);
const testKey = (config: Config) => JSON.stringify([programKey(config), config.model]);
const preparationPrompt = `请帮我准备“超级 IP 工作台”需要的 CodeBuddy Code CLI 运行环境。
1. 检查这台 Windows 电脑是否已有可用的 codebuddy 命令，确认实际路径和版本。已有可用安装就沿用。
2. 如果缺失，请阅读腾讯官方安装指南 https://www.codebuddy.cn/docs/cli/installation ，按当前官方方式帮助我安装。
3. 启动 CLI 并检查登录状态。需要浏览器授权、扫码或验证码时，告诉我在哪里操作，由我本人完成。WorkBuddy 桌面端已登录不代表 CLI 一定已登录。
4. 登录后做一次简短模型回复测试，测试前说明会使用我的模型账号额度。
5. 告诉我实际程序路径、CLI 版本、模型调用是否成功，以及回到工作台后如何重新检测。
保留现有模型、连接器和技能配置，不展示登录凭据。遇到失败说明失败环节，不反复卸载重装；读取模型列表不代表实际调用成功。`;

export function LocalAgentSettings({ onAuthError, active = true, onDraftDirtyChange }: Props) {
  const [config, setConfig] = useState<Config>({ provider: "codex", executable: "", model: "" });
  const [savedConfig, setSavedConfig] = useState<Config | null>(null);
  const [detection, setDetection] = useState<{ key: string; value: Detection } | null>(null);
  const [detecting, setDetecting] = useState(false);
  const [notice, setNotice] = useFeedbackNotice(active);
  const [operationError, setOperationError] = useScopedError();
  const [testResult, setTestResult] = useState<{ key: string; message: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [customModel, setCustomModel] = useState(false);
  const [modelCatalog, setModelCatalog] = useState<(ModelCatalog & { key: string }) | null>(null);
  const [modelLoading, setModelLoading] = useState(false);
  const [modelError, setModelError] = useScopedError();
  const [promptExpanded, setPromptExpanded] = useState(false);
  const promptRef = useRef<HTMLTextAreaElement>(null);
  const mounted = useRef(false);
  const activeRef = useRef(active);
  const configRef = useRef(config);
  const customModelRef = useRef(false);
  const channelDrafts = useRef<Partial<Record<Config["provider"], ChannelDraft>>>({});
  const draftRevision = useRef(0);
  const knownProgram = useRef("");
  const presenceRevision = useRef(0);
  const detectEpoch = useRef(0);
  const detectRequest = useRef<AbortController | null>(null);
  const detectTimer = useRef<number | null>(null);
  const modelEpoch = useRef(0);
  const modelRequest = useRef<AbortController | null>(null);
  const modelTimer = useRef<number | null>(null);
  const actionPending = useRef(false);
  const settingsRequest = useRef<Promise<void> | null>(null);
  activeRef.current = active;
  const key = programKey(config);
  const ready = savedConfig !== null;
  const current = detection?.key === key ? detection.value : null;
  const models = modelCatalog?.key === key ? modelCatalog : null;
  const usingCustomModel = customModel || Boolean(config.model && !models?.models.some(model => model.id === config.model));
  const currentTest = testResult?.key === testKey(config) ? testResult.message : "";
  const fail = (error: unknown) => { if (error instanceof ApiError && isAuthenticationError(error)) onAuthError(error); else setOperationError(error); };

  useEffect(() => { onDraftDirtyChange?.(ready && JSON.stringify(config) !== JSON.stringify(savedConfig)); }, [config, savedConfig, ready, onDraftDirtyChange]);
  useEffect(() => () => onDraftDirtyChange?.(false), [onDraftDirtyChange]);
  useEffect(() => { if (!active) setTestResult(null); }, [active]);

  function applyDraft(next: Config, isCustom = customModelRef.current, edited = true) {
    if (testKey(next) !== testKey(configRef.current)) setTestResult(null);
    configRef.current = next;
    customModelRef.current = isCustom;
    channelDrafts.current[next.provider] = { executable: next.executable, model: next.model, customModel: isCustom };
    if (edited) draftRevision.current += 1;
    setConfig(next);
    setCustomModel(isCustom);
  }
  function changeProvider(provider: Config["provider"]) {
    const draft = channelDrafts.current[provider] || { executable: "", model: "", customModel: false };
    applyDraft({ provider, executable: draft.executable, model: draft.model }, draft.customModel);
  }

  async function detectProgram() {
    if (detectTimer.current !== null) { window.clearTimeout(detectTimer.current); detectTimer.current = null; }
    const submitted = { ...configRef.current };
    const requestKey = programKey(submitted);
    const ticket = ++detectEpoch.current;
    const observedPresence = presenceRevision.current;
    detectRequest.current?.abort();
    const abort = new AbortController();
    detectRequest.current = abort;
    setDetecting(true);
    try {
      const value = await api<Detection>("/local-agent/detect", { method: "POST", body: JSON.stringify(submitted), signal: AbortSignal.any([abort.signal, AbortSignal.timeout(20000)]) });
      if (mounted.current && activeRef.current && ticket === detectEpoch.current && requestKey === programKey(configRef.current)) {
        knownProgram.current = requestKey;
        if (value.installed || observedPresence === presenceRevision.current) setDetection({ key: requestKey, value });
      }
    } catch (error) {
      if (!abort.signal.aborted && mounted.current && activeRef.current && ticket === detectEpoch.current && requestKey === programKey(configRef.current)) {
        if (observedPresence === presenceRevision.current) setDetection({ key: requestKey, value: { state: "unverified", installed: null, executable: null, version: null, message: "暂时无法确认程序状态，请重新检测。" } });
        fail(error);
      }
    } finally { if (ticket === detectEpoch.current && mounted.current) setDetecting(false); }
  }

  async function loadModels() {
    if (modelTimer.current !== null) { window.clearTimeout(modelTimer.current); modelTimer.current = null; }
    const submitted = { ...configRef.current };
    if (submitted.provider !== "codebuddy" || !activeRef.current) return;
    const requestKey = programKey(submitted);
    const ticket = ++modelEpoch.current;
    modelRequest.current?.abort();
    const abort = new AbortController();
    modelRequest.current = abort;
    const isCurrent = () => mounted.current && activeRef.current && ticket === modelEpoch.current && requestKey === programKey(configRef.current);
    setModelLoading(true); setModelError("");
    try {
      const result = await api<ModelCatalog>("/local-agent/models", { method: "POST", body: JSON.stringify(submitted), signal: AbortSignal.any([abort.signal, AbortSignal.timeout(20000)]) });
      if (isCurrent()) {
        setModelCatalog({ ...result, key: requestKey });
        if (result.detection?.installed) {
          presenceRevision.current += 1;
          setDetection(previous => ({ key: requestKey, value: { ...result.detection!,
            version: result.detection!.version || (previous?.key === requestKey ? previous.value.version : null) } }));
        }
      }
    } catch (error) {
      if (!abort.signal.aborted && isCurrent()) {
        if (error instanceof ApiError && isAuthenticationError(error)) onAuthError(error);
        else setModelError(error instanceof Error ? error : "暂时无法读取 WorkBuddy 模型，请重新检测。");
      }
    } finally { if (isCurrent()) setModelLoading(false); }
  }

  function loadInitialSettings() {
    if (settingsRequest.current) return settingsRequest.current;
    const revision = draftRevision.current;
    setOperationError("");
    const request = api<{ config: Config; detected: Record<string, Detection> }>("/local-agent/settings").then(data => {
      if (!mounted.current) return;
      setSavedConfig(data.config);
      if (revision === draftRevision.current) {
        applyDraft(data.config, false, false);
        const value = data.detected[data.config.provider];
        if (value) { knownProgram.current = programKey(data.config); setDetection({ key: knownProgram.current, value }); }
      }
    }).catch(error => { if (mounted.current) fail(error); }).finally(() => { if (settingsRequest.current === request) settingsRequest.current = null; });
    settingsRequest.current = request;
    return request;
  }
  useEffect(() => {
    mounted.current = true;
    void loadInitialSettings();
    return () => { mounted.current = false; detectEpoch.current += 1; modelEpoch.current += 1; detectRequest.current?.abort(); modelRequest.current?.abort(); };
  }, []);
  useEffect(() => {
    detectEpoch.current += 1; detectRequest.current?.abort(); setDetecting(false);
    if (!active || !ready || knownProgram.current === key) return;
    const timer = window.setTimeout(() => { detectTimer.current = null; void detectProgram(); }, 250);
    detectTimer.current = timer;
    return () => { window.clearTimeout(timer); if (detectTimer.current === timer) detectTimer.current = null; };
  }, [active, ready, key]);
  useEffect(() => {
    modelEpoch.current += 1; modelRequest.current?.abort(); setModelLoading(false); setModelError("");
    if (!active || !ready || config.provider !== "codebuddy") return;
    const timer = window.setTimeout(() => { modelTimer.current = null; void loadModels(); }, 250);
    modelTimer.current = timer;
    return () => { window.clearTimeout(timer); if (modelTimer.current === timer) modelTimer.current = null; };
  }, [active, ready, key]);

  async function test() {
    if (actionPending.current || !active || !ready) return;
    actionPending.current = true;
    const submitted = { ...configRef.current }, submittedKey = testKey(submitted);
    setBusy(true); setOperationError(""); setTestResult({ key: submittedKey, message: "正在测试模型回复…" });
    try {
      const result = await api<{ message: string; detection?: Detection }>("/local-agent/test", { method: "POST", body: JSON.stringify(submitted), signal: AbortSignal.timeout(submitted.provider === "codebuddy" ? 30000 : 65000) });
      if (!mounted.current || !activeRef.current || testKey(configRef.current) !== submittedKey) return;
      setTestResult({ key: submittedKey, message: result.message });
      presenceRevision.current += 1;
      detectEpoch.current += 1; detectRequest.current?.abort(); setDetecting(false);
      const requestKey = programKey(submitted);
      knownProgram.current = requestKey;
      setDetection(previous => ({ key: requestKey, value: { ...result.detection, state: "detected", installed: true,
        version: result.detection?.version || (previous?.key === requestKey ? previous.value.version : null),
        executable: result.detection?.executable || (previous?.key === requestKey ? previous.value.executable : null), message: "已确认程序可运行；模型调用结果见测试信息。" } }));
    } catch (error) {
      if (mounted.current && activeRef.current && testKey(configRef.current) === submittedKey) { setTestResult(null); fail(error); }
    } finally { actionPending.current = false; if (mounted.current) setBusy(false); }
  }
  async function save() {
    if (actionPending.current || !ready) return;
    actionPending.current = true;
    const submitted = { ...configRef.current };
    setBusy(true); setOperationError("");
    try {
      await api("/local-agent/settings", { method: "PUT", body: JSON.stringify(submitted) });
      if (mounted.current) { setSavedConfig(submitted); setNotice("已保存，返回业务页面即可对话"); }
    } catch (error) { if (mounted.current) fail(error); }
    finally { actionPending.current = false; if (mounted.current) setBusy(false); }
  }
  async function copyPrompt() {
    try { await navigator.clipboard.writeText(preparationPrompt); setNotice("已复制，请粘贴到 WorkBuddy 对话中发送。"); }
    catch { setPromptExpanded(true); window.requestAnimationFrame(() => { promptRef.current?.focus(); promptRef.current?.select(); }); setNotice("请按 Ctrl+C 复制已选中的准备提示词。"); }
  }

  const statusLabel = detecting ? "正在检测" : !ready || !current ? "等待检测" : current.state === "missing" ? "未找到程序" : current.installed ? "已找到程序" : "暂无法确认";
  return <section className="panel local-agent-settings"><h2>Agent 渠道</h2><p>选择电脑上的 Codex 或 CodeBuddy 作为 Agent 渠道，沿用对应工具的登录账号。</p>
    <label>默认渠道<select aria-label="默认渠道" value={config.provider} disabled={busy || !ready} onChange={e => changeProvider(e.target.value as Config["provider"])}><option value="codex">Codex</option><option value="codebuddy">CodeBuddy</option></select></label>
    <div className="codebuddy-install" aria-label="AI 程序检测状态">
      <div className="codebuddy-install-heading"><strong>{config.provider === "codebuddy" ? "CodeBuddy CLI" : "Codex CLI"}</strong><span data-state={current?.installed ? "installed" : "unknown"}>{statusLabel}</span></div>
      <p className="codebuddy-install-message" role="status">{detecting ? "正在检测程序位置和版本…" : current?.message || "请等待程序检测。"}</p>
      {current?.installed && <><p className="codebuddy-install-path">当前版本：{current.version || "暂无法确认"}</p>{current.executable && <p className="codebuddy-install-path">程序位置：{current.executable}</p>}</>}
      {config.provider === "codebuddy" && current?.state === "missing" && <div className="agent-preparation">
        <p>在 CodeBuddy 中发送准备提示词，完成 CLI 安装和登录后，回到这里重新检测。</p>
        <a href={codeBuddyDocs} target="_blank" rel="noreferrer">查看官方安装指南 ↗</a>
        <button type="button" className="secondary" onClick={() => void copyPrompt()}>复制准备提示词</button>
        <details open={promptExpanded} onToggle={event => setPromptExpanded(event.currentTarget.open)}><summary>查看准备提示词</summary><textarea ref={promptRef} aria-label="准备提示词" value={preparationPrompt} readOnly rows={8} /></details>
      </div>}
    </div>
    <label>程序路径（留空自动检测）<input value={config.executable} disabled={busy || !ready} onChange={e => applyDraft({ ...configRef.current, executable: e.target.value })}/></label>
    <p>此处配置文字写作与分析模型。素材图片和视频画面识别使用独立视觉模型 hy3；云端配音、图片和视频模型在各业务页面选择。</p>
    {config.provider === "codebuddy" ? <div className="local-agent-model-picker">
      <label>CodeBuddy 模型<select aria-label="CodeBuddy 模型" value={usingCustomModel ? customModelOption : config.model} disabled={busy || !ready} onChange={e => { if (e.target.value === customModelOption) applyDraft(configRef.current, true); else applyDraft({ ...configRef.current, model: e.target.value }, false); }}>
        <option value="">沿用 CodeBuddy 本机配置{models?.default_model ? `（${models.default_model}）` : ""}</option>
        {models?.models.map(model => <option key={model.id} value={model.id}>{model.name === model.id ? model.name : `${model.name}（${model.id}）`}</option>)}
        <option value={customModelOption}>自定义模型名称…</option>
      </select></label>
      {usingCustomModel && <label>自定义模型名称<input value={config.model} disabled={busy || !ready} onChange={e => applyDraft({ ...configRef.current, model: e.target.value }, true)} placeholder="填写 CodeBuddy 支持的模型名称"/></label>}
      {modelError ? <p className="local-agent-model-error" role="alert">{modelError}</p> : <p className="local-agent-model-hint">{modelLoading ? "正在读取 CodeBuddy 模型列表…" : models?.message || "模型列表读取不代表实际调用已通过。"}</p>}
    </div> : <label>模型（留空沿用本机配置）<input value={config.model} disabled={busy || !ready} onChange={e => applyDraft({ ...configRef.current, model: e.target.value })}/></label>}
    <p className="local-agent-model-hint">重新检测只读取程序和模型列表。测试模型调用会使用所选 AI 工具的账号额度。</p>
    <div className="local-agent-actions"><button className="secondary" disabled={busy || !ready} onClick={() => void test()}>测试模型调用</button><button className="primary" disabled={busy || !ready} onClick={() => void save()}>保存配置</button><button className="secondary" disabled={busy || detecting} onClick={() => { if (!ready) { void loadInitialSettings(); return; } setTestResult(null); void detectProgram(); void loadModels(); }}>重新检测</button></div>
    <p role="status">{currentTest}</p>{operationError && <p role="alert">{operationError}</p>}<p role="status">{notice}</p>
    {(operationError || modelError) && <SupportDiagnostics />}
  </section>;
}

export default function LocalAgentPanel({scene, contextId = "", active = true, onAuthError, launchRequest, onBusyChange, onDone}: Props & {scene:"ip"|"benchmarks"|"creation"; contextId?:string; active?:boolean; launchRequest?:{id:string;message:string}|null; onBusyChange?:(busy:boolean)=>void; onDone?:()=>void}) {
  const panelId = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const composer = useRef<HTMLTextAreaElement>(null);
  const [messages,setMessages]=useState<Message[]>([]);
  const [text,setText]=useState("");
  const [busy,setBusy]=useState(false);
  const [status,setStatus]=useState("");
  const [opened,setOpened]=useState(false);
  const controller=useRef<AbortController|null>(null);
  const epoch=useRef(0);
  const inFlight=useRef(false);
  const handledLaunch=useRef("");
  const queuedLaunch=useRef<{id:string;message:string}|null>(null);
  const [launchEpoch,setLaunchEpoch]=useState(0);
  const [loadingHistory,setLoadingHistory]=useState(false);
  const doneCallback=useRef(onDone);doneCallback.current=onDone;
  useEffect(()=>{onBusyChange?.(busy||loadingHistory);},[busy,loadingHistory,onBusyChange]);
  useEffect(()=>{if(!active){if(launchRequest)handledLaunch.current=launchRequest.id;queuedLaunch.current=null;return;}if(launchRequest&&launchRequest.id!==handledLaunch.current){handledLaunch.current=launchRequest.id;if(inFlight.current||queuedLaunch.current)return;queuedLaunch.current=launchRequest;setOpened(true);setLaunchEpoch(v=>v+1);}},[active,launchRequest]);
  function closePanel(){queuedLaunch.current=null;setOpened(false);}
  useEffect(() => {
    if (!opened || !active) return;
    composer.current?.focus({ preventScroll: true });
    return () => { if (trigger.current?.getClientRects().length) trigger.current.focus({ preventScroll: true }); };
  }, [opened, active]);
  useEffect(()=>{const open=(event:Event)=>{if(active&&(event as CustomEvent).detail===scene)setOpened(true);};window.addEventListener("superip:agent-open",open);return()=>window.removeEventListener("superip:agent-open",open);},[active,scene]);
  useEffect(()=>{
    const ticket=++epoch.current;controller.current?.abort();inFlight.current=false;setBusy(false);setMessages([]);
    setLoadingHistory(active&&opened);
    if(!active||!opened){if(!active)queuedLaunch.current=null;return;}
    if(queuedLaunch.current)setStatus("正在准备分析…");
    void api<{items:Message[]}>(`/local-agent/messages?scene=${scene}&context_id=${encodeURIComponent(contextId)}`).then(r=>{
      if(ticket!==epoch.current)return;
      setMessages(r.items);setLoadingHistory(false);
      const pending=queuedLaunch.current;queuedLaunch.current=null;
      if(pending)void send(pending.message);
    }).catch(e=>{if(ticket===epoch.current){queuedLaunch.current=null;setLoadingHistory(false);setStatus(e.message);if(e instanceof ApiError&&isAuthenticationError(e))onAuthError(e);}});
    return()=>{++epoch.current;controller.current?.abort();};
  },[scene,contextId,active,opened,launchEpoch]);
  useEffect(()=>{if(!busy)return;const leave=(event:BeforeUnloadEvent)=>{event.preventDefault();event.returnValue="";};window.addEventListener("beforeunload",leave);return()=>window.removeEventListener("beforeunload",leave);},[busy]);
  async function send(requestedText?:string) {
    const message=(requestedText??text).trim();
    if(!message||inFlight.current||(requestedText===undefined&&loadingHistory))return;
    inFlight.current=true;
    const ticket=++epoch.current;
    if(requestedText===undefined)setText("");setBusy(true);setStatus("正在联系 AI 助手…");setMessages(m=>[...m,{role:"user",text:message}]);
    const abort=new AbortController();controller.current=abort;
    try {
      const response=await fetch("/api/local-agent/turn",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({scene,context_id:contextId,message}),signal:abort.signal});
      if(!response.ok){const body=await response.json();throw new ApiError(response.status,body.error?.code||"agent_error",body.error?.message||"Agent 无法启动");}
      const reader=response.body!.getReader(),decoder=new TextDecoder();let buffer="";
      while(true){const {done,value}=await reader.read();if(done)break;buffer+=decoder.decode(value,{stream:true});const lines=buffer.split("\n");buffer=lines.pop()!;for(const line of lines){if(!line.trim()||ticket!==epoch.current)continue;const event=JSON.parse(line);if(event.type==="answer")setMessages(m=>[...m,{role:"assistant",text:event.text}]);if(["status","error","done"].includes(event.type))setStatus(event.text);if(event.type==="done")doneCallback.current?.();}}
    } catch(error){if(ticket===epoch.current){setStatus(abort.signal.aborted?"已停止；已保存的业务草稿仍然保留":error instanceof Error?error.message:"执行失败");if(error instanceof ApiError&&isAuthenticationError(error))onAuthError(error);}}
    finally{if(ticket===epoch.current){inFlight.current=false;setBusy(false);}}
  }
  const taskName = scene === "ip" ? "完善 IP 定位" : scene === "benchmarks" ? "寻找与分析对标" : "策划选题与写稿";
  const example = scene === "ip" ? "结合我的业务资料，帮我梳理客户需求和定位。" : scene === "benchmarks" ? "分析我保存的参考账号，说明哪些做法值得借鉴。" : "继续当前选题或稿件，缺少资料时先问我。";
  return <section className="local-agent-entry">
    <button ref={trigger} type="button" className="secondary" aria-expanded={opened && active} aria-controls={panelId} onClick={() => opened?closePanel():setOpened(true)}>AI 助手</button>
    {opened && active && <aside id={panelId} className="local-agent-panel" aria-label={`AI 助手：${taskName}`} onKeyDown={event => { if (event.key === "Escape" && !event.nativeEvent.isComposing) { event.stopPropagation(); closePanel(); } }}>
      <header><div><strong>AI 助手</strong><span>{taskName}</span></div><button type="button" className="text-button" aria-label="关闭 AI 助手" onClick={closePanel}>关闭</button></header>
      <p className="local-agent-intro">告诉助手你的要求，或补充当前任务需要的资料。</p>
      <div className="local-agent-messages" aria-live="polite">{messages.length ? messages.map((message, index) => <article key={index} data-role={message.role}><small>{message.role === "user" ? "你" : message.role === "assistant" ? "AI 助手" : "执行提示"}</small><div>{message.text}</div></article>) : <div className="local-agent-empty"><strong>从一个具体问题开始</strong><p>例如：{example}</p></div>}</div>
      {status && <p className="local-agent-status" role="status">{status}</p>}
      <div className="local-agent-composer">
        <label htmlFor={`${panelId}-message`}>你的要求</label>
        <textarea ref={composer} id={`${panelId}-message`} aria-label="发送给 AI 助手的要求" value={text} onChange={event => setText(event.target.value)} placeholder="输入你的要求或补充信息" onKeyDown={event => { if (event.ctrlKey && event.key === "Enter" && !event.nativeEvent.isComposing) { event.preventDefault(); void send(); } }}/>
        <div className="local-agent-actions"><small>Ctrl+Enter 发送</small>{busy ? <button type="button" className="secondary" onClick={() => controller.current?.abort()}>停止</button> : <button type="button" className="primary" disabled={loadingHistory||!text.trim()} onClick={() => void send()}>发送</button>}</div>
        <p className="local-agent-session-hint">关闭助手或离开页面会停止当前执行，已保存的结果会保留。</p>
      </div>
    </aside>}
  </section>;
}
