import { isAuthenticationError } from "./feedback-policy";
import checkIcon from "./avatar-style-icons/check2.svg";
import fullscreenIcon from "./avatar-style-icons/arrows-fullscreen.svg";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { formatPoints } from "./points";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api, ApiError, type Session } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";
import { cloudMediaApi, cloudPointsChanged, definitiveCloudRejection } from "./cloud-media-api";
import { cloudTaskConfirmation } from "./cloud-task-confirmation";
import { importManagedAsset, managedAssetUrl, managementApi, type ManagedAsset } from "./management-api";
import { avatarBatchActive, avatarBatchUncertain, avatarSceneApi, avatarSceneImageUrl, avatarSceneStatuses, type AvatarSceneBatch, type AvatarSceneCapabilities, type AvatarSceneItem } from "./avatar-scene-api";
import { avatarSceneQueryFeedback } from "./avatar-scene-feedback";
import { avatarSceneIntentStorageKey, clearAvatarSceneIntent, readAvatarSceneIntents, saveAvatarSceneIntent } from "./avatar-scene-intents";
import { avatarStyleApi, avatarStyleChoices, avatarStyleImageUrl, avatarStyleIssue, avatarStyleName, avatarStylePromptLimit, avatarStyleQuoteItems, type AvatarStyleCombination, type AvatarStyleItem, type AvatarStyleState } from "./avatar-style-api";
import AvatarBackgroundLibrary from "./AvatarBackgroundLibrary";
import AvatarOutfitLibrary from "./AvatarOutfitLibrary";
import AvatarPhotoResult, { type PhotoResult } from "./AvatarPhotoResult";
import { parsePhotoDraft, photoDraftKey, type PhotoGender } from "./avatar-photo-draft";
import { photoSceneRatio, photoScenePose } from "./avatar-photo-composition";
import "./avatar-photo-studio.css";
import "./avatar-library-layout.css";
import "./avatar-photo-workspace.css";
import { groupScenes, outfitInventory } from './avatar-library-metadata';

export interface AvatarSceneGenerationProps {
  initialBatchId?: string; initialRequestKey?: string;
  active?: boolean;
  onAuthError?: (error: unknown) => void;
  onAssetsChanged?: () => void | Promise<void>;
  onAssetsSaved?: (assets: ManagedAsset[]) => void | Promise<void>;
  referenceAssetId?: string;
}

function sceneCharge(scene: AvatarSceneItem) {
  return "";
}
const resultKey = (batch: string, scene: string, index: number) => `${batch}:${scene}:${index}`;
const meaningfulHistory = (batch: AvatarSceneBatch) => Boolean(batch.confirmed_at) || batch.scenes.some(scene => scene.results.length > 0) || !["preparing", "quoted", "cancelled"].includes(batch.status);

export default function AvatarSceneGeneration({ active = true, onAuthError, onAssetsChanged, onAssetsSaved, referenceAssetId, initialBatchId, initialRequestKey }: AvatarSceneGenerationProps) {
  const workspace = useRef<HTMLElement>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  useEffect(() => {
    if (!active) { setHistoryOpen(false); return; }
    const fit = () => {
      const node = workspace.current;
      if (!node) return;
      const container = node.closest<HTMLElement>(".rc-content");
      const bottom = container ? Math.min(window.innerHeight, container.getBoundingClientRect().top + container.clientTop + container.clientHeight) : window.innerHeight;
      node.style.height = `${Math.max(200, bottom - node.getBoundingClientRect().top - 8)}px`;
    };
    fit(); window.addEventListener("resize", fit);
    const observer = new ResizeObserver(fit);
    if (workspace.current?.parentElement) observer.observe(workspace.current.parentElement);
    const container = workspace.current?.closest(".rc-content");
    if (container) observer.observe(container);
    return () => { window.removeEventListener("resize", fit); observer.disconnect(); };
  }, [active]);
  const confirm = useConfirmDialog(active);
  const id = useId();
  const [references, setReferences] = useState<ManagedAsset[]>([]);
  const [ownerKey, setOwnerKey] = useState("");
  const [gender, setGender] = useState<PhotoGender>("preserve");
  const [outfitState, setOutfitState] = useState<AvatarStyleState | null>(null);
  const [focusedResult, setFocusedResult] = useState<string>("");
  const draftOwner = useRef("");
  const [draftReady, setDraftReady] = useState("");
  const restoringSource = useRef("");
  const [sourceId, setSourceId] = useState(referenceAssetId || "");
  const [capability, setCapability] = useState<AvatarSceneCapabilities | null>(null);
  const [catalogState, setCatalogState] = useState<AvatarStyleState | null>(null);
  const [personalState, setPersonalState] = useState<AvatarStyleState | null>(null);
  // Legacy draft fields remain readable; new requests always follow the selected scene.
  const sourcePose = "identity";
  const poseMode = "recompose";
  const [catalogError, setCatalogError] = useState("");
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [industry, setIndustry] = useState("");
  const [showAll, setShowAll] = useState(true);
  const [libraryTab, setLibraryTab] = useState<"outfits" | "scenes">("outfits");
  const [combinations, setCombinations] = useState<AvatarStyleCombination[]>(() => [{ id: `combo-${crypto.randomUUID()}`, outfit: null, scene: null, prompt: "" }]);
  const [editingId, setEditingId] = useState("");
  const [ratio, setRatio] = useState("16:9");
  const [batches, setBatches] = useState<AvatarSceneBatch[]>([]);
  const [selected, setSelected] = useState<Record<string, string>>({});
  const [unresolvedIds, setUnresolvedIds] = useState<string[]>([]);
  const [busy, setBusy] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useScopedError();
  const [loadError, setLoadError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(active);
  const [preview, setPreview] = useState<{ url: string; name: string } | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const uploadController = useRef<AbortController | null>(null);
  const mounted = useRef(true);
  const visible = useRef(active); visible.current = active;
  const locked = useRef(false);
  const reads = useRef(0);
  const catalogReads = useRef(0);
  const capabilityReads = useRef(0);
  const latestBatches = useRef(batches); latestBatches.current = batches;
  const latestUnresolved = useRef(unresolvedIds); latestUnresolved.current = unresolvedIds;
  const owner = useRef("");
  const authHandler = useRef(onAuthError); authHandler.current = onAuthError;
  const assetsHandler = useRef(onAssetsChanged); assetsHandler.current = onAssetsChanged;
  const savedAssetsHandler = useRef(onAssetsSaved); savedAssetsHandler.current = onAssetsSaved;

  const fail = useCallback((reason: unknown, fallback = "操作未完成，请重试。") => {
    if (!mounted.current) return;
    if (reason instanceof ApiError && isAuthenticationError(reason) && authHandler.current) authHandler.current(reason);
    else setError(reason instanceof Error ? reason : fallback);
  }, []);
  const updateBatch = useCallback((batch: AvatarSceneBatch) => {
    if (!mounted.current) return;
    setBatches(items => [batch, ...items.filter(item => item.id !== batch.id)].sort((a, b) => b.created_at.localeCompare(a.created_at)));
  }, []);
  const handledHistory = useRef("");
  const loadCatalog = useCallback(async (refresh = false) => {
    const sequence = ++catalogReads.current;
    setCatalogLoading(true);
    try {
      const response = await (refresh ? avatarStyleApi.refresh() : avatarStyleApi.catalog());
      if (!mounted.current || sequence !== catalogReads.current) return;
      setCatalogState(response); setCatalogError(typeof response.error === "string" ? response.error : response.error?.message || "");
    } catch (reason) {
      if (!mounted.current || sequence !== catalogReads.current) return;
      setCatalogError(reason instanceof Error ? reason.message : "内容暂未更新，请重试。");
      if (reason instanceof ApiError && isAuthenticationError(reason)) authHandler.current?.(reason);
    } finally { if (mounted.current && sequence === catalogReads.current) setCatalogLoading(false); }
  }, []);
  useEffect(() => {
    const key = initialRequestKey || initialBatchId;
    if (!active || !initialBatchId || handledHistory.current === key) return;
    let cancelled = false;
    void avatarSceneApi.batch(initialBatchId).then(result => { if (!cancelled) { handledHistory.current = key || ""; updateBatch(result.batch); requestAnimationFrame(() => document.querySelector(`[data-scene-batch="${CSS.escape(initialBatchId)}"]`)?.scrollIntoView({ block: "nearest" })); } }).catch(error => { if (!cancelled) fail(error); });
    return () => { cancelled = true; };
  }, [active, initialBatchId, initialRequestKey, updateBatch, fail]);
  const load = useCallback(async () => {
    const sequence = ++reads.current;
    const capabilitySequence = ++capabilityReads.current;
    if (mounted.current) { setLoading(true); setLoadError(""); }
    const results = await Promise.allSettled([avatarSceneApi.capabilities(), managementApi.assets(), avatarSceneApi.batches(), api<Session>("/session")]);
    if (!mounted.current || sequence !== reads.current) return;
    const [caps, assets, history, session] = results;
    if (caps.status === "fulfilled" && capabilitySequence === capabilityReads.current) setCapability(caps.value);
    if (assets.status === "fulfilled") {
      const photos = assets.value.items.filter(asset => asset.kind === "avatar_image");
      setReferences(photos);
      setSourceId(current => photos.some(asset => asset.id === current) ? current : "");
    }
    if (session.status === "fulfilled") {
      if (session.value.status !== "authenticated" || !session.value.user?.id) {
        setLoadError("无法确认当前账号，请重新登录。");
        authHandler.current?.(new ApiError(401, "invalid_session", "无法确认当前账号，请重新登录。"));
        setLoading(false); return;
      }
      if (owner.current && owner.current !== session.value.user.id) {
        setCombinations([{ id: `combo-${crypto.randomUUID()}`, outfit: null, scene: null, prompt: "" }]);
        setPersonalState(null); setOutfitState(null); setGender("preserve"); setFocusedResult(""); setPreview(null); draftOwner.current = ""; setDraftReady("");
      }
      owner.current = session.value.user.id; setOwnerKey(session.value.user.id);
      try {
        const pending = readAvatarSceneIntents(owner.current);
        const items = [...(history.status === "fulfilled" ? history.value.items : latestBatches.current)];
        const missing = [...new Set([...pending, ...(initialBatchId ? [initialBatchId] : [])])].filter(batchId => !items.some(batch => batch.id === batchId));
        const extra = await Promise.allSettled(missing.map(batchId => avatarSceneApi.batch(batchId)));
        if (!mounted.current || sequence !== reads.current) return;
        extra.forEach(result => { if (result.status === "fulfilled") items.push(result.value.batch); });
        for (const batch of items) if (pending.includes(batch.id) && (batch.confirmed_at || batch.status === "cancelled")) clearAvatarSceneIntent(owner.current, batch.id);
        latestUnresolved.current = readAvatarSceneIntents(owner.current);
        setUnresolvedIds(latestUnresolved.current);
        setBatches(items.filter(batch => batch.id === initialBatchId || meaningfulHistory(batch) || latestUnresolved.current.includes(batch.id)));
      } catch (reason) { setLoadError(reason instanceof Error ? reason : "无法读取原提交，请重新加载。"); }
    } else if (history.status === "fulfilled") {
      setBatches(history.value.items.filter(batch => batch.id === initialBatchId || meaningfulHistory(batch) || latestUnresolved.current.includes(batch.id)));
    }
    const failures = results.filter(result => result.status === "rejected");
    if (failures.length) {
      setLoadError("暂时无法完整读取形象或生成记录，请重新加载。");
      for (const failure of failures) if (failure.status === "rejected" && failure.reason instanceof ApiError && [401, 403].includes(failure.reason.status)) authHandler.current?.(failure.reason);
    }
    setLoading(false);
  }, [initialBatchId]);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; reads.current++; catalogReads.current++; uploadController.current?.abort(); };
  }, []);
  useEffect(() => { if (active) void load(); else setPreview(null); }, [active, load]);
  useEffect(() => {
    if (!active) return;
    void loadCatalog(true);
    const refresh = () => { if (document.visibilityState === "visible" && !locked.current) void loadCatalog(true); };
    const timer = setInterval(refresh, 300000);
    document.addEventListener("visibilitychange", refresh);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", refresh); };
  }, [active, loadCatalog]);
  useEffect(() => {
    if (!active || !catalogState?.catalog?.revision) return;
    const sequence = ++capabilityReads.current;
    let cancelled = false;
    // A newly downloaded catalog may bind a different model. Re-read its live capability.
    setCapability(null);
    void avatarSceneApi.capabilities().then(value => {
      if (!cancelled && mounted.current && sequence === capabilityReads.current) setCapability(value);
    }).catch(reason => {
      if (!cancelled && mounted.current && sequence === capabilityReads.current) {
        setLoadError("暂时无法读取图片生成能力，请重新加载。已保存的内容仍可查看。");
        if (reason instanceof ApiError && isAuthenticationError(reason)) authHandler.current?.(reason);
      }
    });
    return () => { cancelled = true; };
  }, [active, catalogState?.catalog?.revision]);
  useEffect(() => {
    if (!active || catalogState?.state !== "refreshing") return;
    const timer = setTimeout(() => void loadCatalog(), 1500);
    return () => clearTimeout(timer);
  }, [active, catalogState, loadCatalog]);
  useEffect(() => {
    const changed = (event: StorageEvent) => { if (visible.current && owner.current && avatarSceneIntentStorageKey(event.key, owner.current)) void load(); };
    window.addEventListener("storage", changed);
    return () => window.removeEventListener("storage", changed);
  }, [load]);
  useEffect(() => {
    if (referenceAssetId) setSourceId(referenceAssetId);
  }, [referenceAssetId]);
  useEffect(() => {
    if (restoringSource.current === sourceId) { restoringSource.current = ""; return; }
    setGender("preserve"); setFocusedResult("");
  }, [sourceId]);
  useEffect(() => {
    if (!ownerKey || loading || !catalogState?.catalog || draftOwner.current === ownerKey) return;
    draftOwner.current = ownerKey; setDraftReady(ownerKey);
    try {
      const draft = parsePhotoDraft(localStorage.getItem(photoDraftKey(ownerKey)));
      if (!draft || referenceAssetId && referenceAssetId !== draft.sourceId || !references.some(item => item.id === draft.sourceId)) return;
      restoringSource.current = draft.sourceId; setSourceId(draft.sourceId); setRatio(photoSceneRatio(draft.combinations[0]?.scene, draft.ratio)); setGender(draft.gender);
      setCombinations(draft.combinations); setEditingId("");
    } catch { /* Storage unavailable: editing and generation remain usable. */ }
  }, [ownerKey, loading, catalogState?.catalog, references, referenceAssetId]);
  useEffect(() => {
    if (!ownerKey || draftReady !== ownerKey || loading) return;
    try { localStorage.setItem(photoDraftKey(ownerKey), JSON.stringify({ version: 1, sourceId, ratio, gender, sourcePose, poseMode, combinations })); } catch { /* Private/full storage must not submit or discard a running task. */ }
  }, [ownerKey, draftReady, loading, sourceId, ratio, gender, sourcePose, poseMode, combinations]);
  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      const ongoing = latestBatches.current.filter(batch => avatarBatchActive(batch) || avatarBatchUncertain(batch));
      const results = await Promise.allSettled(ongoing.map(batch => avatarSceneApi.batch(batch.id)));
      if (cancelled || !mounted.current) return;
      results.forEach(result => {
        if (result.status === "fulfilled") updateBatch(result.value.batch);
        else if (result.reason instanceof ApiError && [401, 403].includes(result.reason.status)) authHandler.current?.(result.reason);
      });
      if (results.some(result => result.status === "rejected")) setLoadError("暂时无法更新生成进度，请重新加载。已提交的任务会继续处理。");
      timer = setTimeout(poll, 5000);
    }
    timer = setTimeout(poll, 5000);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [active, updateBatch]);

  const currentSource = references.find(asset => asset.id === sourceId);
  const catalog = catalogState?.catalog || null;
  const photoStudio = (capability?.photo_studio_version || 0) >= 1;
  const portraitPolicy = (catalog?.portraitPolicyVersion || 1) >= 2;
  const targetPose = ratio === "16:9" ? "seated" as const : "standing" as const;
  const editing = combinations.find(item => item.id === editingId) || combinations[0];
  const industries = (catalog?.industries || []).filter(item => item.enabled).sort((a, b) => a.sortOrder - b.sortOrder);
  const outfits = avatarStyleChoices(catalog?.outfits || [], industry, false);
  const scenes = avatarStyleChoices(catalog?.scenes || [], industry, false);
  const outfitCount = Object.values(outfitInventory(catalog?.outfits || [])).reduce((total, count) => total + count, 0);
  const sceneThemeCount = groupScenes((catalog?.scenes || []).filter(item => item.enabled)).length;
  const recommendations = (catalog?.recommendations || []).filter(item => item.enabled && (!industry || item.industryId === industry)
    && (!item.outfitId || catalog?.outfits.some(outfit => outfit.id === item.outfitId && outfit.enabled))
    && (!item.sceneId || scenes.some(scene => scene.id === item.sceneId && scene.enabled))).sort((a, b) => a.sortOrder - b.sortOrder);
  const selectionIssues = combinations.map(item => avatarStyleIssue(item, catalog, ratio, { personalItems: personalState?.catalog?.scenes, personalOutfits: outfitState?.catalog?.outfits, targetPose: portraitPolicy ? targetPose : undefined }));
  const invalidSelection = selectionIssues.some(Boolean) || (!photoStudio && (gender !== "preserve" || combinations.some(item => item.outfit?.personal)));
  const uncertain = unresolvedIds.length > 0 || batches.some(avatarBatchUncertain);
  const unavailable = capability && !capability.enabled;
  const supportedRatio = !capability?.aspect_ratios?.length || capability.aspect_ratios.includes(ratio);
  function changeCombination(value: Partial<AvatarStyleCombination>) {
    if (value.scene) setRatio(photoSceneRatio(value.scene, ratio));
    setCombinations(items => items.map(item => item.id === editing.id ? { ...item, ...value } : item));
    setError("");
  }
  function addCombination() {
    if (combinations.length >= 6) return;
    const combination = { id: `combo-${crypto.randomUUID()}`, outfit: null, scene: null, prompt: "" };
    setCombinations(items => [...items, combination]); setEditingId(combination.id);
  }

  async function upload(file?: File) {
    if (!file || locked.current || !active) return;
    if (!/\.(png|jpe?g|webp)$/i.test(file.name)) { setError("请选择 JPG、PNG 或 WebP 人物照片。"); return; }
    if (file.size > 20 * 1024 * 1024) { setError("人物照片不能超过 20 MB。"); return; }
    locked.current = true; setBusy("upload"); setError(""); setNotice("");
    const controller = new AbortController(); uploadController.current = controller;
    try {
      const { asset } = await importManagedAsset(file, "avatar_image", file.name.replace(/\.[^.]+$/, "").slice(0, 50) || "人物照片", "", controller.signal);
      if (mounted.current) { setReferences(items => [asset, ...items.filter(item => item.id !== asset.id)]); setSourceId(asset.id); }
      await assetsHandler.current?.();
    } catch (reason) { fail(reason); }
    finally { locked.current = false; uploadController.current = null; if (mounted.current) setBusy(""); if (fileInput.current) fileInput.current.value = ""; }
  }

  async function generate() {
    if (locked.current || !active || !currentSource || !catalog || invalidSelection || !capability?.enabled || uncertain || !supportedRatio) return;
    locked.current = true; setBusy("quote"); setError(""); setNotice("");
    let quoted: AvatarSceneBatch | null = null;
    let confirmed = false;
    let submitted = false;
    try {
      if (readAvatarSceneIntents(owner.current).length) { await load(); throw new Error("请先查看上次提交，避免重复生成。"); }
      const requestId = crypto.randomUUID();
      const [response, balance] = await Promise.allSettled([
        avatarSceneApi.quote({ request_id: requestId, source_asset_id: currentSource.id, aspect_ratio: ratio, catalog_revision: catalog.revision, scenes: avatarStyleQuoteItems(combinations),
          ...(photoStudio && gender !== "preserve" ? { gender } : {}),
          ...(portraitPolicy ? photoScenePose(ratio) : {}) }),
        cloudMediaApi.balance(),
      ]);
      if (response.status === "fulfilled") quoted = response.value.batch;
      else throw response.reason;
      if (balance.status === "rejected") throw balance.reason;
      const points = balance.value;
      if (!quoted?.id || quoted.request_id !== requestId || !quoted.quote?.id || !Number.isFinite(Number(quoted.quote.points)) || Number(quoted.quote.points) < 0) throw new Error("暂时无法读取生成信息，请稍后重试。");
      if (!mounted.current || !visible.current) return;
      confirmed = await confirm(cloudTaskConfirmation({ operation: "image_edit", quote: quoted.quote, availablePoints: points.available, imageCount: combinations.length }));
      if (!confirmed || !mounted.current || !visible.current) return;
      saveAvatarSceneIntent(owner.current, quoted.id);
      setBusy("submit"); setUnresolvedIds(readAvatarSceneIntents(owner.current));
      // Retain the original batch as soon as consent is given. Recovery never quotes a new task.
      updateBatch(quoted);
      submitted = true;
      const responseSubmitted = await avatarSceneApi.submit(quoted.id, quoted.quote.points);
      updateBatch(responseSubmitted.batch);
      if (mounted.current) { clearPending(quoted.id); setNotice("生成任务已提交。"); }
      cloudPointsChanged();
    } catch (reason) {
      if (quoted && confirmed && (!submitted || definitiveCloudRejection(reason))) {
        // A definitive refusal may still follow an earlier accepted retry. Verify the durable record first.
        try { if (await retireUnconfirmed(quoted.id)) confirmed = false; }
        catch { /* Keep the original batch until its confirmation state can be read. */ }
      }
      fail(reason);
    }
    finally {
      if (quoted && !confirmed) void avatarSceneApi.cancel(quoted.id).catch(() => {});
      locked.current = false; if (mounted.current) setBusy("");
    }
  }

  function clearPending(batchId: string) {
    clearAvatarSceneIntent(owner.current, batchId);
    latestUnresolved.current = readAvatarSceneIntents(owner.current);
    if (mounted.current) setUnresolvedIds(latestUnresolved.current);
  }

  async function retireUnconfirmed(batchId: string) {
    let { batch } = await avatarSceneApi.batch(batchId);
    if (!batch.confirmed_at && ["quoted", "cancelled"].includes(batch.status)) {
      // The server checks confirmation under the submission lock, including a delayed original submit.
      batch = (await avatarSceneApi.cancel(batchId)).batch;
      if (!batch.confirmed_at && batch.status === "cancelled") {
        if (mounted.current) { clearPending(batchId); setBatches(items => items.filter(item => item.id !== batchId)); }
        return true;
      }
    }
    updateBatch(batch);
    if (mounted.current && batch.confirmed_at && !avatarBatchUncertain(batch)) clearPending(batchId);
    return false;
  }

  async function recover(batchId: string) {
    if (locked.current) return;
    locked.current = true; setBusy(`recover:${batchId}`); setError(""); setNotice("");
    try {
      const { batch } = await avatarSceneApi.recover(batchId);
      updateBatch(batch); if (mounted.current) clearPending(batchId);
      if (mounted.current) setNotice(avatarSceneQueryFeedback(batch));
      cloudPointsChanged();
    } catch (reason) {
      if (definitiveCloudRejection(reason)) {
        try {
          if (await retireUnconfirmed(batchId)) {
            if (mounted.current) setNotice("上次没有提交成功，请重新点击生成图片并确认。");
            return;
          }
        } catch { /* A failed read leaves recovery available and prevents a new paid task. */ }
      }
      fail(reason);
    }
    finally { locked.current = false; if (mounted.current) setBusy(""); }
  }

  async function save(batch: AvatarSceneBatch) {
    if (locked.current) return;
    const items = batch.scenes.flatMap(scene => scene.results.filter(result => !result.saved_asset_id && resultKey(batch.id, scene.id, result.index) in selected).map(result => ({ scene_id: scene.id, index: result.index, name: selected[resultKey(batch.id, scene.id, result.index)].trim() })));
    if (!items.length) return;
    if (items.some(item => !item.name)) { setError("请填写所选形象的名称。"); return; }
    locked.current = true; setBusy(`save:${batch.id}`); setError(""); setNotice("");
    try {
      const result = await avatarSceneApi.save(batch.id, items);
      updateBatch(result.batch);
      if (mounted.current) {
        setReferences(current => [...result.assets, ...current.filter(asset => !result.assets.some(saved => saved.id === asset.id))]);
        setSelected(current => Object.fromEntries(Object.entries(current).filter(([key]) => !key.startsWith(`${batch.id}:`))));
        setNotice(`已保存 ${result.assets.length} 个形象。`);
      }
      if (mounted.current && visible.current) await savedAssetsHandler.current?.(result.assets);
      await assetsHandler.current?.();
    } catch (reason) { fail(reason); }
    finally { locked.current = false; if (mounted.current) setBusy(""); }
  }

  const availableResults: PhotoResult[] = batches.filter(batch => batch.source_asset_id === sourceId).flatMap(batch => batch.scenes.flatMap(scene => scene.results.map(result => ({ batch, scene, index: result.index }))));
  const shownResult = availableResults.find(item => resultKey(item.batch.id, item.scene.id, item.index) === focusedResult) || availableResults[0];
  const pendingBatch = batches.find(batch => batch.source_asset_id === sourceId && avatarBatchActive(batch));
  const unchanged = currentSource && combinations.length === 1 && !editing.outfit && !editing.scene && !editing.prompt.trim();
  async function savePhoto(result: PhotoResult) {
    if (locked.current || busy) return;
    locked.current = true; setBusy("save-photo");
    try { const saved = await avatarSceneApi.save(result.batch.id, [{ scene_id: result.scene.id, index: result.index, name: result.scene.name }]); updateBatch(saved.batch); await assetsHandler.current?.(); await savedAssetsHandler.current?.(saved.assets); setNotice("照片已保存到形象库，可用于制作视频。"); }
    catch (reason) { fail(reason); }
    finally { locked.current = false; if (mounted.current) setBusy(""); }
  }
  function adjustPhoto(result: PhotoResult) {
    const snapshot = result.scene.style_snapshot;
    setCombinations([{ id: `combo-${crypto.randomUUID()}`, outfit: snapshot?.outfit || null, scene: snapshot?.scene || null, prompt: result.scene.prompt || "" }]);
    setEditingId(""); setGender(result.batch.gender || "preserve");
    if (["16:9", "9:16"].includes(result.batch.aspect_ratio || "")) setRatio(result.batch.aspect_ratio!);
    if (snapshot?.scene) setRatio(photoSceneRatio(snapshot.scene, result.batch.aspect_ratio || "16:9"));
    setNotice("已带回这套设置；旧素材版本会在生成前重新核对。调整后需重新确认提交。");
  }

  return <section ref={workspace} className="avatar-image-prompts avatar-scene-generation avatar-photo-studio avatar-photo-workspace" aria-labelledby={`${id}-title`}>
    <div className="avatar-scene-heading"><div><h3 id={`${id}-title`}>生成数字人照片</h3><p>选好人物、服装和场景，生成适合口播的照片。</p></div><div className="avatar-style-update"><button type="button" onClick={() => setHistoryOpen(true)}>生成记录</button><span role="status">{catalogLoading || catalogState?.state === "refreshing" ? "正在更新内容…" : catalogError || catalogState?.state === "stale" ? catalog ? "使用上次内容" : "内容暂未加载" : catalog ? "内容已更新" : "内容暂未加载"}</span><button type="button" disabled={catalogLoading || catalogState?.state === "refreshing" || Boolean(busy)} onClick={() => void loadCatalog(true)}>更新</button></div></div>
    {catalogError && <p className="avatar-scene-feedback" role="status">{catalogError}</p>}
    {catalogState?.last_checked_at && <small className="avatar-library-sync">上次同步：{new Date(catalogState.last_checked_at).toLocaleString()} · 目录版本 {catalog?.revision ?? "—"}</small>}
    {loading && !references.length && !batches.length && <p className="avatar-scene-feedback" role="status">正在读取照片和生成记录…</p>}
    {loadError && <div className="avatar-scene-feedback" role="alert">{loadError}<button type="button" disabled={loading || Boolean(busy)} onClick={() => void load()}>重新加载</button></div>}
    {error && <p className="avatar-scene-feedback is-error" role="alert">{error}</p>}
    {notice && <p className="avatar-scene-feedback" role="status">{notice}</p>}
    {unresolvedIds.filter(batchId => !batches.some(batch => batch.id === batchId)).map(batchId => <div className="avatar-scene-feedback" key={batchId}><span>上次提交尚未确认，请先查看原任务。</span><button type="button" disabled={Boolean(busy)} onClick={() => void recover(batchId)}>查看上次任务</button></div>)}
    <div className="avatar-scene-editor">
      <div className="avatar-photo-selection-strip" aria-label="本次人物与搭配">
      <div className="avatar-scene-reference">
        <label htmlFor={`${id}-source`}>人物照片</label>
        <div className="avatar-scene-reference-image">{currentSource ? <button type="button" aria-label="放大查看人物照片" onClick={() => setPreview({ url: managedAssetUrl(currentSource), name: currentSource.name })}><img src={managedAssetUrl(currentSource)} alt={currentSource.name} /></button> : <p>选择或上传一张清晰的单人照片</p>}</div>
        <select id={`${id}-source`} value={sourceId} disabled={Boolean(busy) || loading} onChange={event => { setSourceId(event.target.value); setError(""); }}>
          <option value="">选择已有形象</option>{references.map(asset => <option key={asset.id} value={asset.id}>{asset.name}</option>)}
        </select>
        <button type="button" disabled={Boolean(busy)} onClick={() => fileInput.current?.click()}>{busy === "upload" ? "正在上传…" : "上传人物照片"}</button>
        <input ref={fileInput} type="file" hidden accept="image/jpeg,image/png,image/webp" onChange={event => void upload(event.target.files?.[0])} />
        <small>只用这张照片保留本人形象。</small>

      </div>
      {([['服装', editing.outfit, 'outfits'], ['场景', editing.scene, 'scenes']] as const).map(([label, item, tab]) => <section className="avatar-photo-selection" aria-label={`已选${label}`} key={tab}>
        {item && avatarStyleImageUrl(item) ? <button type="button" className="avatar-photo-selection-image" aria-label={`放大查看已选${label}`} onClick={() => setPreview({url: avatarStyleImageUrl(item), name: item.name})}><img src={avatarStyleImageUrl(item)} alt={item.name} /></button> : <span className="avatar-photo-selection-empty">{label === '服装' ? '保留原衣服' : '保留原背景'}</span>}
        <div><h4>已选{label}</h4><strong title={item?.name}>{item?.name || (label === '服装' ? '保留原衣服' : '保留原背景')}</strong><button type="button" disabled={Boolean(busy)} onClick={() => setLibraryTab(tab)}>更换{label}</button></div>
      </section>)}
      </div>
      <div className="avatar-scene-options">
        <details className="avatar-photo-filters" aria-label="图库筛选"><summary>行业与推荐</summary><div className="avatar-photo-filter-body"><div className="avatar-style-filter"><label htmlFor={`${id}-industry`}>行业</label><select id={`${id}-industry`} value={industry} disabled={Boolean(busy) || !catalog} onChange={event => setIndustry(event.target.value)}><option value="">全部行业</option>{industries.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select><div className="avatar-style-view" aria-label="图库范围"><button type="button" aria-pressed={!showAll} disabled={Boolean(busy)} onClick={() => setShowAll(false)}>推荐搭配</button><button type="button" aria-pressed={showAll && !industry} disabled={Boolean(busy)} onClick={() => { setShowAll(true); setIndustry(""); }}>全部</button></div></div>
        {!catalog && <p className="avatar-scene-limitation" role="status">{catalogLoading || catalogState?.state === "refreshing" ? "正在加载衣服和场景…" : "还没有可用的共享素材。请点击更新；若仍为空，请管理员检查图库是否已发布。已有形象和私人上传仍可使用。"}</p>}
        {catalog && !showAll && recommendations.length > 0 && <div className="avatar-style-recommendations" aria-label="推荐搭配"><span>推荐搭配</span>{recommendations.slice(0, 6).map(item => <button type="button" key={item.id} disabled={Boolean(busy)} onClick={() => changeCombination({ outfit: catalog.outfits.find(outfit => outfit.id === item.outfitId) || null, scene: catalog.scenes.find(scene => scene.id === item.sceneId) || null })}>{item.name}</button>)}</div>}
        </div></details>
        <div role="tablist" aria-label="选择素材类型" className="avatar-library-tabs"><button type="button" role="tab" aria-selected={libraryTab === "outfits"} onClick={() => setLibraryTab("outfits")}>服装（{outfitCount}套）</button><button type="button" role="tab" aria-selected={libraryTab === "scenes"} onClick={() => setLibraryTab("scenes")}>场景（{sceneThemeCount}主题）</button></div>
        {combinations.length > 1 && <div className="avatar-style-combinations" aria-label="待生成搭配">{combinations.map((item, index) => <div key={item.id} className={editing.id === item.id ? "is-selected" : ""}><button type="button" aria-pressed={editing.id === item.id} disabled={Boolean(busy)} onClick={() => setEditingId(item.id)}><strong>搭配 {index + 1}</strong><span>{avatarStyleName(item)}</span>{selectionIssues[index] && <small>待完善</small>}</button><button type="button" className="avatar-style-remove" aria-label={`移除搭配${index + 1}`} disabled={Boolean(busy)} onClick={() => { setCombinations(items => items.filter(current => current.id !== item.id)); if (editingId === item.id) setEditingId(""); }}>×</button></div>)}</div>}
        <div hidden={libraryTab !== "outfits"} data-library="outfits"><AvatarOutfitLibrary compact active={active && photoStudio} ownerKey={ownerKey} disabled={Boolean(busy) || !catalog} ratio={ratio} allowUpload={photoStudio} publicItems={outfits} state={outfitState} selected={editing.outfit} onState={setOutfitState} onSelect={outfit => changeCombination({ outfit })} onError={fail} renderChoices={(items, disabled) => <StyleChoices id={`${id}-outfit`} title="服装照片" description="只参考服装，保留人物身份。" keepLabel="保留原衣服" items={items} selected={editing.outfit} source={currentSource} ratio={ratio} disabled={disabled} onSelect={outfit => changeCombination({ outfit })} onPreview={setPreview} />} /></div>
        <div hidden={libraryTab !== "scenes"} data-library="scenes">{portraitPolicy ? <AvatarBackgroundLibrary compact active={active} ownerKey={owner.current} disabled={Boolean(busy) || !catalog} ratio={ratio} allowUpload={catalog?.allowPersonalBackgrounds !== false} publicItems={scenes} state={personalState} selected={editing.scene} onState={setPersonalState} onSelect={scene => changeCombination({ scene })} onError={fail} renderChoices={(items, disabled) => <StyleChoices id={`${id}-scene`} targetPose={targetPose} followScene title="场景照片" description="正面机位，给人物、座椅或双脚留位。" keepLabel="保留原背景" items={items} selected={editing.scene} source={currentSource} ratio={ratio} disabled={disabled} onSelect={scene => changeCombination({ scene })} onPreview={setPreview} />} /> : <StyleChoices id={`${id}-scene`} targetPose={targetPose} followScene title="场景照片" description="选择环境，保留人物身份。" keepLabel="保留原场景" items={scenes} selected={editing.scene} source={currentSource} ratio={ratio} disabled={Boolean(busy) || !catalog} onSelect={scene => changeCombination({ scene })} onPreview={setPreview} />}</div>

      </div>
      <div className="avatar-photo-output"><h4>本次结果</h4>{pendingBatch && <div className="avatar-photo-task-status" role="status"><span>{avatarBatchUncertain(pendingBatch) ? "正在核对原任务，尚未确认生成结果。" : "原任务正在处理，已完成的照片会保留。"}</span>{pendingBatch.scenes.map(scene => <small key={scene.id}>{sceneCharge(scene)}</small>)}<button type="button" disabled={Boolean(busy)} onClick={() => void recover(pendingBatch.id)}>{busy === `recover:${pendingBatch.id}` ? "正在查询…" : "查看原任务"}</button></div>}

        <AvatarPhotoResult source={currentSource} ratio={ratio} result={shownResult} active={active} busy={Boolean(busy)} onPreview={setPreview} onSave={result => void savePhoto(result)} onAdjust={adjustPhoto} />

        {unchanged && <button type="button" disabled={Boolean(busy)} onClick={() => { void savedAssetsHandler.current?.([currentSource]); setNotice("已保留原照片，可从形象库直接用于视频制作。"); }}>直接使用原照片</button>}
      </div>
    </div>
    <div className="avatar-style-generation-status">
      {catalog && selectionIssues.map((issue, index) => issue && <p key={combinations[index].id} className="avatar-scene-limitation" role="status">{combinations.length > 1 ? `搭配 ${index + 1}：` : ""}{issue}</p>)}
      {unavailable && <p className="avatar-scene-limitation" role="status">{capability.unavailable_reason || "当前账号尚未开通图片生成，请联系管理员。"}</p>}
      {!supportedRatio && <p className="avatar-scene-limitation" role="status">当前暂不支持所选画幅，请选择其他画幅。</p>}
      {uncertain && <p className="avatar-scene-limitation" role="status">上次提交的状态尚未确认，请先查看原任务，避免重复生成。</p>}
    </div>
    <footer className="avatar-style-footer">
      <details className="avatar-photo-settings"><summary>更多设置</summary><div className="avatar-photo-settings-body">        <fieldset className="avatar-photo-gender" disabled={Boolean(busy)}><legend>性别 <span>选填</span></legend><div>{([["preserve", "保持原照片"], ["male", "男性"], ["female", "女性"]] as const).map(([value, label]) => <label key={value} className={gender === value ? "is-selected" : ""}><input type="radio" name={`${id}-gender`} checked={gender === value} disabled={!photoStudio && value !== "preserve"} aria-label={label} onChange={() => setGender(value)} />{value === "preserve" ? "保持原照" : label}</label>)}</div></fieldset>
        <small>{photoStudio ? "由你选择，保留原人物身份。" : "性别设置和自己的服装上传需服务端更新后可用。"}</small>
        {editing.scene ? <p>人物姿态和画幅跟随所选场景。</p> : <fieldset className="avatar-portrait-modes" disabled={Boolean(busy)}><legend>照片画幅</legend><div className="avatar-scene-ratios">{[["16:9", "横版 16:9"], ["9:16", "竖版 9:16"]].map(([value, label]) => <label key={value} className={ratio === value ? "is-selected" : ""}><input type="radio" name={`${id}-ratio`} value={value} checked={ratio === value} disabled={Boolean(capability?.aspect_ratios?.length && !capability.aspect_ratios.includes(value))} onChange={() => setRatio(value)} /><span>{label}</span></label>)}</div></fieldset>}
        <div className="avatar-scene-prompt-editors"><label htmlFor={`${id}-prompt`}>本套搭配的补充要求（选填）</label><textarea id={`${id}-prompt`} rows={3} maxLength={avatarStylePromptLimit} disabled={Boolean(busy)} value={editing.prompt} placeholder="例如：光线柔和，人物正对镜头。最多 2000 个字符。" onChange={event => changeCombination({ prompt: event.target.value })} /></div></div></details><div className="avatar-style-summary"><span>当前选择</span><strong>{avatarStyleName(editing)} · {ratio === "9:16" ? "竖版" : "横版"} {ratio}</strong></div>
      <div className="avatar-style-add"><button type="button" disabled={Boolean(busy) || combinations.length >= 6 || !catalog} onClick={addCombination}>＋ 添加另一套搭配</button><small>当前 {combinations.length} 张{combinations.length >= 6 ? "，最多 6 张" : ""}</small></div>
      <div className="avatar-scene-generate"><button type="button" className="avatar-scene-primary" disabled={Boolean(busy) || loading || Boolean(loadError) || !currentSource || invalidSelection || !capability?.enabled || uncertain || !supportedRatio} onClick={() => void generate()}>{busy === "quote" ? "正在读取生成信息…" : busy === "submit" ? "正在提交…" : "生成照片"}</button><span>确认提交后开始生成</span></div>
    </footer>

    {historyOpen && active && <PhotoHistory onClose={() => setHistoryOpen(false)}><section className="avatar-scene-history" aria-label="图片生成记录">{!batches.length && <p>还没有生成记录。</p>}{batches.map((batch, index) => {
      const count = batch.scenes.reduce((sum, scene) => sum + scene.results.filter(result => !result.saved_asset_id && resultKey(batch.id, scene.id, result.index) in selected).length, 0);
      const canRecover = unresolvedIds.includes(batch.id) || avatarBatchUncertain(batch);
      const completed = batch.scenes.filter(scene => scene.status === "succeeded").length;
      return <details className="avatar-scene-batch" data-scene-batch={batch.id} key={batch.id} open={batch.id === initialBatchId || index === 0 || canRecover ? true : undefined}><summary><strong>{batch.scenes.length} 套搭配</strong><span>{completed}/{batch.scenes.length} 已完成</span><time dateTime={batch.created_at}>{new Date(batch.created_at).toLocaleString("zh-CN")}</time></summary>
        {canRecover && <div className="avatar-scene-feedback"><span>正在核对原任务；查看不会创建新的生成任务。</span><button type="button" disabled={Boolean(busy)} onClick={() => void recover(batch.id)}>{busy === `recover:${batch.id}` ? "正在查询…" : "查看上次任务"}</button></div>}
        <div className="avatar-scene-results">{batch.scenes.map(scene => <article className="avatar-scene-result" key={scene.id}>
          <header><strong>{scene.name}</strong><span data-status={scene.status}>{avatarSceneStatuses[scene.status]}</span></header>
          {!scene.results.length && <div className="avatar-scene-result-empty" role="status"><span>{scene.status === "failed" ? "图片未生成" : scene.status === "cancelled" ? "未提交生成" : scene.status === "quoted" && unresolvedIds.includes(batch.id) ? "正在核对提交状态" : avatarSceneStatuses[scene.status]}</span></div>}
          {scene.results.map(result => { const key = resultKey(batch.id, scene.id, result.index); const url = avatarSceneImageUrl(batch.id, scene.id, result.index); return <div className="avatar-scene-output" key={result.index}>
            <button type="button" className="avatar-scene-preview" onFocus={() => setFocusedResult(key)} aria-label={`放大查看${scene.name}图片${result.index + 1}`} onClick={() => { setFocusedResult(key); setPreview({ url, name: scene.name }); }}><img src={url} alt={`${scene.name}生成图片${result.index + 1}`} loading="lazy" /></button>
            {result.saved_asset_id ? <p className="avatar-scene-saved">已保存到形象库</p> : <><label className="avatar-scene-select-result"><input type="checkbox" checked={key in selected} disabled={Boolean(busy) || result.aspect_ratio_matches === false} onChange={event => setSelected(current => event.target.checked ? { ...current, [key]: Array.from(scene.name).slice(0, 50).join("") } : Object.fromEntries(Object.entries(current).filter(([name]) => name !== key)))} /><span>{result.aspect_ratio_matches === false ? "结果画幅不符，保留查看" : "选择这张图片"}</span></label>{key in selected && <input className="avatar-scene-result-name" aria-label={`${scene.name}图片${result.index + 1}形象名称`} maxLength={50} value={selected[key]} disabled={Boolean(busy)} onChange={event => setSelected(current => ({ ...current, [key]: event.target.value }))} />}</>}
          </div>; })}
          {sceneCharge(scene) && <p className="avatar-scene-charge">{sceneCharge(scene)}</p>}
          {scene.error?.message && <p className="avatar-scene-result-error">{scene.error.message}</p>}
        </article>)}</div>
        {batch.scenes.some(scene => scene.results.some(result => !result.saved_asset_id)) && <footer><button type="button" className="avatar-scene-primary" disabled={!count || Boolean(busy)} onClick={() => void save(batch)}>{busy === `save:${batch.id}` ? "正在保存…" : `保存到形象库${count ? `（${count}）` : ""}`}</button></footer>}
      </details>;
    })}</section></PhotoHistory>}
    {preview && active && <ImagePreview image={preview} onClose={() => setPreview(null)} />}
  </section>;
}

function StyleChoices({ id, title, description, keepLabel, items, selected, ratio, targetPose, followScene = false, disabled, onSelect, onPreview }: {
  id: string; title: string; description: string; keepLabel: string; items: AvatarStyleItem[]; selected: AvatarStyleItem | null;
  source?: ManagedAsset; ratio: string; targetPose?: "seated" | "standing"; followScene?: boolean; disabled: boolean; onSelect: (item: AvatarStyleItem | null) => void;
  onPreview: (image: { url: string; name: string }) => void;
}) {
  const preserved = selected && !items.some(item => item.id === selected.id && item.revision === selected.revision && Boolean(item.personal) === Boolean(selected.personal)) ? selected : null;
  const choices = preserved ? [preserved, ...items] : items;
  const groups = targetPose ? groupScenes(choices) : [{ id: 'outfits', name: '', items: choices }];
  const available = followScene ? items : items.filter(item => (!item.aspectRatios?.length || item.aspectRatios.includes(ratio)) && (!targetPose || !item.targetPose || item.targetPose === targetPose));
  return <fieldset className="avatar-style-choices" data-kind={targetPose ? "scene" : "outfit"} disabled={disabled}><legend>{title}<span>{description}</span></legend>
    <label className={`avatar-photo-keep ${!selected ? "is-selected" : ""}`}><input type="radio" name={id} checked={!selected} onChange={() => onSelect(null)} />{keepLabel}</label>
    <p className="avatar-library-count" role="status">{followScene ? `共 ${items.length} 个构图 · 姿态和画幅跟随场景` : `筛选匹配 ${items.length} 项 · 当前构图可用 ${available.length} 项`}{preserved && " · 另保留当前选择"}</p>
    <div className="avatar-library-results">{groups.map(group => <section className="avatar-library-theme" key={group.id}>{targetPose && <h4>{group.name}<small> · {group.items.length}个构图</small></h4>}<div className="avatar-style-card-grid">
    {group.items.map(item => {
      const checked = selected?.id === item.id && selected.revision === item.revision && Boolean(item.personal) === Boolean(selected.personal);
      const unsupported = !followScene && Boolean(item.aspectRatios?.length && !item.aspectRatios.includes(ratio) || item.targetPose && targetPose && item.targetPose !== targetPose);
      const url = avatarStyleImageUrl(item);
      const name = item === preserved ? `${item.name}（当前选择）` : item.name;
      return <div className={`avatar-style-card ${checked ? "is-selected" : ""} ${unsupported ? "is-unavailable" : ""}`} key={`${item.personal ? "personal" : "catalog"}:${item.id}:${item.revision}`}><label><input type="radio" name={id} checked={checked} disabled={unsupported} onChange={() => onSelect(item)} /><span className="avatar-style-card-image">{url ? <LibraryImage url={url} name={item.name} /> : <span>图片暂不可用</span>}</span><span className="avatar-style-card-name">{name}</span>{item.targetPose && <small>{item.targetPose === "seated" ? "坐姿口播" : "站姿口播"}{item.personal ? " · 仅自己可见" : ""}</small>}{checked && <span className="avatar-style-card-check" aria-hidden="true"><img src={checkIcon} alt="" /></span>}{unsupported && <small className="avatar-style-card-unavailable">{item.targetPose && targetPose && item.targetPose !== targetPose ? "不适合当前姿态" : "不支持当前画幅"}</small>}</label><button type="button" className="avatar-style-card-zoom" aria-label={`放大查看${name}`} disabled={!url} onClick={() => onPreview({ url, name: `${item.name} · ${title}参考图` })}><img src={fullscreenIcon} alt="" /></button></div>;
    })}
  </div></section>)}{!items.length && <p className="avatar-style-no-choices">当前没有匹配的{title}，请清除搜索或切换素材来源、行业。</p>}</div></fieldset>;
}

function LibraryImage({url,name}:{url:string;name:string}) {
  const [failed,setFailed]=useState(false),[attempt,setAttempt]=useState(0);
  useEffect(()=>{setFailed(false);setAttempt(0);},[url]);
  return failed ? <button type="button" className="avatar-library-retry" onClick={event=>{event.preventDefault();event.stopPropagation();setFailed(false);setAttempt(n=>n+1);}}>图片加载失败，点击重试</button> : <img src={attempt?`${url}?v=${attempt}`:url} alt="" data-name={name} loading="lazy" onError={()=>setFailed(true)}/>;
}

function ImagePreview({ image, onClose }: { image: { url: string; name: string }; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useId();
  useEffect(() => {
    const previous = document.activeElement;
    dialog.current?.showModal();
    return () => { dialog.current?.close(); if (previous instanceof HTMLElement && previous.isConnected) previous.focus(); };
  }, []);
  return createPortal(<dialog ref={dialog} className="avatar-scene-image-dialog" aria-labelledby={heading} onCancel={event => { event.preventDefault(); onClose(); }}><header><h3 id={heading}>{image.name}</h3><button type="button" aria-label="关闭图片预览" onClick={onClose}>×</button></header><img src={image.url} alt={image.name} /></dialog>, document.body);
}

function PhotoHistory({children, onClose}: {children: React.ReactNode; onClose: () => void}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return createPortal(<dialog className="avatar-photo-history-dialog" ref={dialog} onCancel={onClose} onClose={onClose} aria-label="生成记录">
    <header><h3>生成记录</h3><button type="button" onClick={onClose}>关闭生成记录</button></header>
    {children}
  </dialog>, document.body);
}
