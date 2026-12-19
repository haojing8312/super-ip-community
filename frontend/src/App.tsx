import AiPolicySync from "./AiPolicySync";
import {useAccountTrackingAlerts} from "./useAccountTrackingAlerts";
import { isAuthenticationError, isCancelled } from "./feedback-policy";
import { setReadIdentity } from "./request-state";
import { notificationCenter } from "./Notifications";
import { useScopedError } from "./Notifications";
import { notify, notifyFailure } from "./Notifications";
import AccountReconnect from "./AccountReconnect";
import { accountReconnect } from "./account-reconnect";
import LocalFileMenu from "./LocalFileActions";
import { FormEvent, useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import IpProfile from "./IpProfile";
import BrandMark from "./BrandMark";
import { useTenantBrand } from "./TenantBrand";
import TenantHelp from "./TenantHelp";

import AppChrome, { APP_MENU_ENTRIES, ChromeIcon, ResourceNavigation, type AppMenuEntry } from "./AppChrome";
import type { TaskTarget, WorkflowLocation } from "./task-records";
import { AgentConnectionStartup } from "./AgentConnections";
import Benchmarks from "./Benchmarks";
import OperatingPlan from "./OperatingPlan";
import Creation from "./Creation";
import TopicRadar, { RadarLibrary } from "./TopicRadar";
import TopicLibrary, {TopicBackgroundNotice} from "./TopicLibrary";
import LearningStudio from "./LearningStudio";
import MediaStudio from "./MediaStudio";
import AiEditStudio from "./AiEditStudio";
import AiEditPublishStage from "./AiEditPublishStage";
import PublishingCenter, { type PublishingIntent, type PublishingSection } from "./PublishingCenter";
import type { PublishInitialMetadata } from "./PublishStudio";
import PublishPreparationWorkspace from "./PublishPreparationWorkspace";
import { preparationApi, type PreparationSource } from "./publish-preparation-api";
import PublishCompanion from "./PublishCompanion";
import ContentCenter from "./ContentCenter";
import MediaDeviceSettings from "./MediaDeviceSettings";
import ReferenceVideo from "./ReferenceVideo";
import ReplicaWorkspace from "./ReplicaWorkspace";
import { replicaApi, type ReplicaScenario } from "./replica-api";
import { replicaScenes, sceneEntries } from "./video-scene-ui";
import SettingsCenter, { type SettingsSection } from "./SettingsCenter";
import VoiceManagement from "./VoiceManagement";
import AvatarManagement from "./AvatarManagement";
import MaterialManagement from "./MaterialManagement";
import LeadWorkspace from "./LeadWorkspace";
import CustomerServiceWorkspace from "./CustomerServiceWorkspace";
import { UpdateNotice } from "./SoftwareUpdate";
import { useConfirmDialog } from "./ConfirmDialog";
import type { MediaIntent, MediaJob, VideoCopyProject } from "./api";
import SetupGuide from "./SetupGuide";
import { ReferenceWorkflowShell, type ReferenceEntry } from "./reference-clone";
import "./reference-app.css";
import {
  api,
  ApiError,
  ContentPage,
  Job,
  Session,
  User,
  Workspace,
} from "./api";

import SupportDiagnostics from "./SupportDiagnostics";
import { useGrayDisplay } from "./gray-display";

declare global {
  interface Window {
    pywebview?: {
      api: {
        open_motiongit?: (page: string) => Promise<boolean>;
        open_edit_studio?: (url: string) => Promise<boolean>;
        choose_directory: () => Promise<string | null>;
        set_brand_name?: (name: string) => Promise<void>;
        choose_media_file: (kind: string) => Promise<string | null>;
        stop_service: () => Promise<void>;
        restart_workbench: () => Promise<{ status: string }>;
        set_save_issues?: (issues: string[]) => Promise<{ status: string }>;
        install_update: (version: string, directory?: string) => Promise<unknown>;
        open_output_location?: (fileUrl: string, action: "reveal" | "directory") => Promise<{ status: string }>;
        save_output_file?: (fileUrl: string) => Promise<{ status: "saved" | "cancelled"; path?: string }>;
        export_diagnostics?: (events?: unknown[]) => Promise<{ status: "saved" | "cancelled" }>;
        export_support_bundle?: (events?: unknown[], executionId?: string | null, scope?: string | null, identifier?: string | null) => Promise<{ status: "saved" | "cancelled"; partial?: boolean; evidence_status?: string }>;
        reveal_support_bundle?: () => Promise<{ status: string }>;
        export_sensitive_dump?: (execution_id: string) => Promise<{ status: string }>;
      };
    };
  }
}
const jobNames: Record<string, string> = {
  queued: "等待扫描",
  running: "正在扫描",
  succeeded: "扫描完成",
  failed: "扫描失败",
  interrupted: "扫描已中断",
};
const pathNames: Record<string, string> = {
  missing: "项目路径不存在",
  out_of_scope: "路径超出工作区或为目录联接",
};
const emptyPage: ContentPage = { items: [], total: 0, limit: 50, offset: 0 };


export default function App() {
  const reconnectState = useSyncExternalStore(accountReconnect.subscribe, accountReconnect.snapshot);
  const brand = useTenantBrand();
  const [settingsSection, setSettingsSection] = useState<SettingsSection>("connections");
  const [workflowOverviewRequest, setWorkflowOverviewRequest] = useState(0);
  const [workflowContentIntent, setWorkflowContentIntent] = useState<{ userId: string; token: string; number: string } | null>(null);
  const [settingsReturn, setSettingsReturn] = useState<"home" | "video_copy" | "media" | "ai_edit" | "publishing" | "creation">("home");
  const [mediaSettingsReturn, setMediaSettingsReturn] = useState<"media" | "video_copy" | "settings" | "voice-management" | "avatar-management">("media");
  const [user, setUser] = useState<User | null>(null);
  const gray = useGrayDisplay(user?.id);
  const [fileRoutes, setFileRoutes] = useState<string[]>([]);
  const [sessionRecoveryAvailable, setSessionRecoveryAvailable] = useState(false);
  const confirm = useConfirmDialog(Boolean(user) || sessionRecoveryAvailable);
  const [checking, setChecking] = useState(true);
  const [retrySession, setRetrySession] = useState(false);
  const [desktopReady, setDesktopReady] = useState(Boolean(window.pywebview?.api?.choose_directory));
  const [runtimeConfigDirty, setRuntimeConfigDirty] = useState(false);
  const [agentConfigDirty, setAgentConfigDirty] = useState(false);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [selected, setSelected] = useState("");
  const [page, setPage] = useState<ContentPage>(emptyPage);
  const [contentsLoading, setContentsLoading] = useState(false);
  const [contentsError, setContentsError] = useScopedError();
  const [job, setJob] = useState<Job | null>(null);
  const [tab, setTab] = useState<
    "content" | "content_workspace" | "publishing" | "connection" | "ip" | "benchmarks" | "radar" | "plan" | "creation" | "video_copy" | "ai_edit" | "media" | "reference" | "viral" | "store_replica" | "commerce_replica" | "walking" | "dance" | "omni_reference" | "media-settings" | "settings" | "voice-management" | "avatar-management" | "material-management" | "knowledge" | "customer-service" | "acquisition"
  >("video_copy");
  useEffect(() => {
    if (gray.ready && !gray.visible(tab)) setTab(gray.visible("video_copy") ? "video_copy" : "settings");
  }, [gray.ready, gray.visible, tab]);
  const [materials, setMaterials] = useState<(PreparationSource & { workspaceId?: string; userId: string; returnTab: typeof tab }) | null>(null);
  const [managementTask, setManagementTask] = useState<{ source: "voices" | "scenes"; id: string; userId: string; token: string } | null>(null);
  const [aiEditStage, setAiEditStage] = useState<"edit" | "materials">("edit");
  const [aiEditProjectId, setAiEditProjectId] = useState("");
  const [aiEditOpenIntent, setAiEditOpenIntent] = useState<{ token: string; projectId: string; userId: string } | null>(null);
  const [publishingSection, setPublishingSection] = useState<PublishingSection>("videos");
  const [publishingIntent, setPublishingIntent] = useState<PublishingIntent | null>(null);
  const [accountAnalyticsIntent,setAccountAnalyticsIntent] = useState<{userId:string; accountId:string; token:string} | null>(null);
  const contentPublishPreparing = useRef(false);
  const [historyRequest, setHistoryRequest] = useState<{ token: string; kind: "tasks" | "generations"; userId: string; runId?: string } | null>(null);
  const [taskRequest, setTaskRequest] = useState(0);
  const [replicaIntent, setReplicaIntent] = useState<{ id: string; scenario: ReplicaScenario; userId: string; token: string } | null>(null);
  const [mediaNavigation, setMediaNavigation] = useState<{ token: string; userId: string; avatarId?: string; jobId?: string; cloudJobId?: string; handoffId?: string; batchId?: string; library?: "voice" | "avatar" | "reference_video"; view?: "create" | "cloud-history" | "works" | "handoffs" | "history" } | null>(null);
  const [mediaIntent, setMediaIntent] = useState<(MediaIntent & {userId:string}) | null>(null);
  const [reportIntent, setReportIntent] = useState<{ reportId: string; token: string; userId: string } | null>(null);
  const [creationStartIntent, setCreationStartIntent] = useState<{ token: string; userId: string; planVersion?: number; brief?: string } | null>(null);
  const [creationOpenIntent, setCreationOpenIntent] = useState<{ creationId: string; token: string; userId: string } | null>(null);
  const firstLaunch = useRef(true);
  const [studioEntry, setStudioEntry] = useState<string | null>(null);
  // Keep the originating editor mounted while the studio is open.
  const studioAllowed = gray.ready && gray.visible("acquisition");
  const openStudio = useCallback(() => {
    if (!user) return;
    if (studioAllowed) setStudioEntry(user.id);
    else setTab(gray.visible("video_copy") ? "video_copy" : "settings");
  }, [user, studioAllowed, gray.visible]);
  useEffect(() => {
    if (!user || !gray.ready) return;
    const launch = firstLaunch.current;
    firstLaunch.current = false;
    if (!studioAllowed) {
      setStudioEntry(null);
      return;
    }
    if (launch && tab === "video_copy" && !window.location.hash) openStudio();
    function routeStudio() {
      if (window.location.hash !== "#studio") return;
      window.history.replaceState(window.history.state, "", location.pathname + location.search);
      openStudio();
    }
    routeStudio();
    window.addEventListener("hashchange", routeStudio);
    return () => window.removeEventListener("hashchange", routeStudio);
  }, [user, gray.ready, studioAllowed, openStudio, tab]);
  const [filterKit, setFilterKit] = useState<{ userId: string; name: string; intent: string; negative: string } | null>(null);
  const [viralTopic, setViralTopic] = useState<{userId:string; topic:string} | null>(null);
  const [leadOrigin,setLeadOrigin]=useState<{owner:string;platform:string;url:string;account:string;token:string}|null>(null);
  const [radarIntent,setRadarIntent]=useState<string|null>(null);
  const [creationView,setCreationView]=useState<'topics'|'writing'|'radar'>('topics');
  useEffect(()=>{if(creationOpenIntent||creationStartIntent||reportIntent)setCreationView('writing');},[creationOpenIntent?.token,creationStartIntent?.token,reportIntent?.token]);
  const [projectIntent, setProjectIntent] = useState<({ projectId: string; token: string; userId: string } & WorkflowLocation) | null>(null);
  const [materialIntent, setMaterialIntent] = useState<{ token: string; userId: string; items: import("./material-library-api").MaterialRef[] } | null>(null);
  const [aiEditImportIntent, setAiEditImportIntent] = useState<{ mediaJobId: string; token: string; userId: string } | null>(null);
  const scriptHandoff = useRef<{ key: string; requestId: string; pending: boolean } | null>(null);
  const [adding, setAdding] = useState(false);
  const [rootPath, setRootPath] = useState("");
  const [filter, setFilter] = useState("");
  const [offset, setOffset] = useState(0);
  const [pollRetry, setPollRetry] = useState(0);
  const selectionEpoch = useRef(0);
  const activeUserId = useRef(user?.id || "");
  activeUserId.current = user?.id || "";
  setReadIdentity(user?.id || "");
  useEffect(() => { notificationCenter.clear(); setRadarIntent(null); }, [user?.id]);
  useAccountTrackingAlerts(user?.id);
  const contentsRequest = useRef(0);
  const workspace = workspaces.find((w) => w.id === selected);
  const managementEntry: ReferenceEntry | null = tab === "voice-management" ? "voices"
    : tab === "avatar-management" ? "avatars" : tab === "material-management" ? "materials" : null;
  const activeMenuEntry = managementEntry || (tab === "settings" || tab === "connection" || tab === "media-settings" ? "settings"
    : tab === "walking" ? "media" : tab === "content_workspace" ? "content" : tab);
  useEffect(() => { if (tab === "connection") { setSettingsSection("tools"); setTab("settings"); } }, [tab]);
  useEffect(() => {
    const open = () => { setSettingsSection("diagnostics"); setTab("settings"); };
    window.addEventListener("superip-open-diagnostics", open);
    const tools = () => { setSettingsSection("tools"); setTab("settings"); };
    window.addEventListener("superip-open-agent-settings", tools);
    return () => { window.removeEventListener("superip-open-diagnostics", open); window.removeEventListener("superip-open-agent-settings", tools); };
  }, []);
  const sidebar = useRef<HTMLElement>(null);
  useEffect(() => {
    sidebar.current?.querySelector('[aria-current="page"]')?.scrollIntoView({ block: "nearest" });
  }, [activeMenuEntry, user?.id]);

  useEffect(() => {
    const open = (event: Event) => {
      const detail = (event as CustomEvent<{projectId?: string; userId?: string}>).detail;
      if (!user || detail?.userId !== user.id || !detail.projectId || !/^[a-zA-Z0-9-]{1,128}$/.test(detail.projectId)) return;
      setAiEditOpenIntent({token: crypto.randomUUID(), projectId: detail.projectId, userId: user.id});
      setAiEditStage('edit'); setTab('ai_edit');
    };
    window.addEventListener('superip-open-existing-edit-project', open);
    return () => window.removeEventListener('superip-open-existing-edit-project', open);
  }, [user?.id]);
  const resetAiEdit = useCallback(() => {
    setAiEditStage("edit");
    setAiEditProjectId("");
  }, []);
  useEffect(() => { resetAiEdit(); }, [user?.id, resetAiEdit]);
  useEffect(() => {
    setCreationOpenIntent(null); setCreationStartIntent(null); setProjectIntent(null); setAiEditImportIntent(null); setMaterialIntent(null); setMaterials(null); setManagementTask(null);
    setPublishingIntent(null); setPublishingSection("videos"); contentPublishPreparing.current = false;
    setFilterKit(null);
    setAccountAnalyticsIntent(null);
    setSettingsReturn("home"); scriptHandoff.current = null;
  }, [user?.id]);

  const lastAppFailure = useRef<unknown>(null);
  const fail = useCallback((e: unknown) => {
    if (isCancelled(e)) return;
    lastAppFailure.current = e;
    setError(e instanceof Error ? e : "操作未完成，请重试。");
    if (e instanceof ApiError && isAuthenticationError(e)
        && ["login_required", "invalid_session", "account_disabled", "membership_expired", "unauthenticated"].includes(e.code)) {
      accountReconnect.reset();
      selectionEpoch.current++;
      resetAiEdit();
      setUser(null);
      setHistoryRequest(null);
      setWorkspaces([]);
      setSelected("");
      setPage(emptyPage);
      setContentsLoading(false);
      setContentsError("");
      setJob(null);
    }
  }, [resetAiEdit]);
  const checkSession = useCallback(async () => {
    const epoch = ++selectionEpoch.current;
    let handled = false;
    setChecking(true);
    setRetrySession(false);
    setSessionRecoveryAvailable(false);
    setError("");
    try {
      const session = await api<Session>("/session");
      if (session.status !== "login_required" && (session.status !== "authenticated" || !session.user))
        throw new Error("无法确认登录状态，请重试。");
      if (epoch === selectionEpoch.current) {
        handled = true;
        setUser(session.status === "login_required" ? null : session.user!);
        setFileRoutes(session.local_file_routes || []);
      }
    } catch (e) {
      if (epoch === selectionEpoch.current) {
        handled = true;
        if (e instanceof ApiError && ["login_required", "invalid_session", "account_disabled", "membership_expired"].includes(e.code)) {
          fail(e);
        } else {
          setRetrySession(true);
          setSessionRecoveryAvailable(e instanceof ApiError && e.code === "session_secret_unavailable");
          setError(e instanceof Error ? e : "暂时无法打开工作台，请重试。");
        }
      }
    } finally {
      if (handled) setChecking(false);
    }
  }, [fail]);
  useEffect(() => {
    void checkSession();
  }, [checkSession]);
  useEffect(() => accountReconnect.onRecovered(value => {
    const session = value as Session;
    if (session.status === "login_required" || user && session.user?.id !== user.id) {
      fail(new ApiError(401, "invalid_session", "登录状态已失效，请重新登录。"));
    } else if (!user && session.user) {
      selectionEpoch.current++;
      setUser(session.user);
      setFileRoutes(session.local_file_routes || []);
    }
    setRetrySession(false);
    setSessionRecoveryAvailable(false);
    setChecking(false);
    if (session.status === "authenticated") setError("");
  }), [user, fail]);

  useEffect(() => {
    if (desktopReady) return;
    const ready = () => setDesktopReady(Boolean(window.pywebview?.api?.choose_directory));
    window.addEventListener("pywebviewready", ready);
    ready(); // The bridge event may have fired between render and this effect.
    return () => window.removeEventListener("pywebviewready", ready);
  }, [desktopReady]);

  function openWorkDirectory() {
    setSettingsReturn("home"); setSettingsSection("storage"); setTab("settings");
  }

  function openComponents() {
    if (tab === "video_copy" || tab === "ai_edit" || tab === "media") setSettingsReturn(tab);
    else if (tab === "media-settings" && mediaSettingsReturn !== "settings")
      setSettingsReturn(mediaSettingsReturn === "video_copy" ? "video_copy" : "media");
    else if (tab !== "settings" && tab !== "media-settings") setSettingsReturn("home");
    setSettingsSection("components"); setTab("settings");
  }

  const loadWorkspaces = useCallback(async () => {
    const epoch = selectionEpoch.current;
    try {
      const result = await api<{ items: Workspace[] }>("/workspaces");
      if (epoch !== selectionEpoch.current) return;
      setWorkspaces(result.items);
      setSelected((current) =>
        result.items.some((w) => w.id === current)
          ? current
          : result.items[0]?.id || "",
      );
    } catch (e) {
      if (epoch === selectionEpoch.current) throw e;
    }
  }, []);
  useEffect(() => {
    if (user) void loadWorkspaces().catch(fail);
  }, [user, loadWorkspaces, fail]);
  const loadContents = useCallback(async () => {
    if (!selected) return;
    const epoch = selectionEpoch.current;
    const request = ++contentsRequest.current;
    setContentsLoading(true);
    setContentsError("");
    try {
      const result = await api<ContentPage>(
        `/workspaces/${encodeURIComponent(selected)}/contents?limit=50&offset=${offset}${filter ? `&status=${encodeURIComponent(filter)}` : ""}`,
      );
      if (selectionEpoch.current === epoch && contentsRequest.current === request) setPage(result);
    } catch (e) {
      if (epoch === selectionEpoch.current && contentsRequest.current === request) {
        if (e instanceof ApiError && isAuthenticationError(e)) throw e;
        setContentsError(e instanceof Error ? e : "暂时无法读取内容，请重试。");
      }
    } finally {
      if (epoch === selectionEpoch.current && contentsRequest.current === request) setContentsLoading(false);
    }
  }, [selected, offset, filter]);
  useEffect(() => {
    setPage(emptyPage);
    setContentsError("");
    setJob(null);
    if (!selected || !user) { setContentsLoading(false); return; }
    void loadContents().catch(fail);
    const lastId = workspaces.find((w) => w.id === selected)?.last_scan_job_id;
    const epoch = selectionEpoch.current;
    if (lastId)
      void api<Job>(`/jobs/${lastId}`)
        .then((j) => {
          if (selectionEpoch.current === epoch) setJob(j);
        })
        .catch((e) => {
          if (selectionEpoch.current === epoch) fail(e);
        });
  }, [selected, user, loadContents, fail]);
  useEffect(() => {
    if (!job || !["queued", "running"].includes(job.status)) return;
    let cancelled = false;
    const timer = setTimeout(() => {
      void api<Job>(`/jobs/${job.job_id}`)
        .then(async (next) => {
          if (cancelled) return;
          setJob(next);
          if (next.status === "succeeded") await loadContents();
        })
        .catch((e) => {
          if (!cancelled) {
            fail(e);
            setPollRetry((n) => n + 1);
          }
        });
    }, 1000);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [job, loadContents, fail, pollRetry]);

  async function logout() {
    ++selectionEpoch.current;
    setBusy(true);
    setError("");
    try {
      const result = await api<{ cloud_revoked?: boolean; message?: string }>(
        "/session/logout",
        { method: "POST" },
      );
      selectionEpoch.current++;
      resetAiEdit();
      setUser(null);
      setRetrySession(false);
      accountReconnect.reset();
      setSessionRecoveryAvailable(false);
      setHistoryRequest(null);
      setWorkspaces([]);
      setSelected("");
      setPage(emptyPage);
      setJob(null);
      setNotice(
        result.cloud_revoked === false
          ? "本机已退出，云端会话撤销尚未确认。"
          : "已退出登录。",
      );
    } catch (e) {
      fail(e);
      // A failed logout keeps this session, but invalidated its previous reads.
      if (!(e instanceof ApiError && isAuthenticationError(e))) {
        setContentsLoading(false);
        if (selected) void loadContents().catch(fail);
      }
    } finally {
      setBusy(false);
    }
  }
  async function continueScriptProduction(value: Omit<MediaIntent, "token"> & { creation_version: number }) {
    if (!user || !value.creation_id) return;
    const owner = user.id;
    const key = `${owner}:${value.creation_id}:${value.creation_version}`;
    if (scriptHandoff.current?.pending) return;
    const requestId = `creation-to-video:${value.creation_id}:${value.creation_version}`;
    scriptHandoff.current = { key, requestId, pending: true };
    const epoch = selectionEpoch.current;
    try {
      const result = await api<{ project: VideoCopyProject }>("/video-copy/manual-projects", {
        method: "POST", body: JSON.stringify({ request_id: requestId, existing_creation_id: value.creation_id, expected_version: value.creation_version }),
      });
      if (activeUserId.current !== owner || selectionEpoch.current !== epoch) return;
      setProjectIntent({ projectId: result.project.id, token: crypto.randomUUID(), userId: owner });
      setNotice(""); setTab("video_copy");
    } catch (reason) {
      if (activeUserId.current === owner && selectionEpoch.current === epoch) { setNotice(""); fail(reason); }
    } finally {
      if (scriptHandoff.current?.requestId === requestId) scriptHandoff.current.pending = false;
    }
  }
  function startCreation(source?: { planVersion?: number; brief?: string }) {
    if (!user) return;
    setCreationOpenIntent(null); setReportIntent(null);
    setCreationStartIntent({ token: crypto.randomUUID(), userId: user.id, ...source }); setTab("creation");
  }
  function openMaterials(source: PreparationSource, returnTab = tab, workspaceId?: string) {
    if (!user) return;
    setMaterials({ ...source, workspaceId, userId: user.id, returnTab }); setTab("publishing");
  }
  function openPublishing(section: PublishingSection = "videos") {
    setMaterials(null);
    setPublishingSection(section); setTab("publishing");
  }
  function openAccountAnalytics(accountId:string) {
    if(!user)return;
    setWorkflowContentIntent(null);
    setAccountAnalyticsIntent({userId:user.id,accountId,token:crypto.randomUUID()});
    setTab("content");
  }
  function preparePublishing(job: MediaJob, metadata?: PublishInitialMetadata, allowedPlatform?: string) {
    if (!user || job.status !== "succeeded") return;
    setPublishingIntent({ token: crypto.randomUUID(), userId: user.id, kind: "prepare", job, metadata, allowedPlatform });
    openPublishing("videos");
  }
  useEffect(() => {
    const returned = (event: Event) => {
      const detail = (event as CustomEvent<{plan_id?:string;user_id?:string}>).detail;
      if (detail?.user_id === user?.id && detail.plan_id?.startsWith('manual-')) openPublishingHistory(detail.plan_id);
    };
    window.addEventListener('superip-manual-return', returned);
    return () => window.removeEventListener('superip-manual-return', returned);
  }, [user?.id]);
  function openPublishingHistory(batchId = "", target?: WorkflowLocation) {
    if (!user) return;
    setPublishingIntent({ ...target, token: crypto.randomUUID(), userId: user.id, kind: "history", batchId });
    openPublishing("history");
  }
  function openReferenceEntry(entry: ReferenceEntry) {
    if (!user) return;
    if (entry === "workflow") { setProjectIntent(null); setWorkflowOverviewRequest(value => value + 1); setTab("video_copy"); return; }
    if (entry === "legacy") { openStudio(); return; }
    if (entry === "voices") { setTab("voice-management"); return; }
    if (entry === "avatars") { setTab("avatar-management"); return; }
    if (entry === "materials") { setTab("material-management"); return; }
    if (entry === "tasks") {
      setTaskRequest(value => value + 1); return;
    }
    if (entry === "accounts") { openPublishing("accounts"); return; }
    if (entry === "settings") {
      setSettingsReturn("home");
      setSettingsSection("connections"); setTab("settings"); return;
    }
    void confirm({ title: "使用帮助", message: "", content: <TenantHelp />, confirmLabel: "知道了", cancelLabel: "关闭" });
  }
  function openUnifiedEntry(entry: AppMenuEntry) {
    if (entry === "home") { openStudio(); return; }
    if (!gray.visible(entry)) return;
    setSettingsReturn("home");
    if(entry==="acquisition") setLeadOrigin(null);
    if (entry === "video_copy") { openReferenceEntry("workflow"); return; }
    if (entry === "publishing") { openPublishing(); return; }
    if (entry === "connection") { setSettingsSection("tools"); setTab("settings"); return; }
    if (entry === "voices" || entry === "avatars" || entry === "materials" || entry === "tasks" || entry === "accounts" || entry === "help") {
      openReferenceEntry(entry); return;
    }
    if (entry === "updates") { setSettingsSection("updates"); setTab("settings"); return; }
    if (entry === "ai_edit") { setAiEditStage("edit"); setTab("ai_edit"); return; }
    if (entry === "settings") setSettingsSection("local");
    setTab(entry);
  }
  async function openContentPublish(mediaJobId: string, title: string, body: string, coverUrl?: string | null, tags?: string[]) {
    if (!user || contentPublishPreparing.current) return;
    contentPublishPreparing.current = true;
    const owner = user.id;
    const epoch = selectionEpoch.current;
    try {
      const result = await api<{ job: MediaJob }>(`/media/jobs/${encodeURIComponent(mediaJobId)}`);
      if (result.job.status !== "succeeded") throw new Error("这条成片尚未通过校验，请先检查作品。");
      let coverDataUrl: string | undefined;
      if (coverUrl) {
        const url = new URL(coverUrl, window.location.origin);
        if (url.origin !== window.location.origin || !url.pathname.startsWith("/api/content-center/"))
          throw new Error("封面来源已变化，请重新打开内容详情。");
        const response = await fetch(url.href, { signal: AbortSignal.timeout(20000) });
        if (!response.ok) throw new ApiError(response.status, "cover_unavailable", "无法读取当前封面，请返回内容中心重新选择。");
        const blob = await response.blob();
        if (!["image/jpeg", "image/png"].includes(blob.type) || blob.size > 10 * 1024 * 1024)
          throw new Error("当前封面格式或大小不符合发布要求。");
        coverDataUrl = await new Promise<string>((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(String(reader.result));
          reader.onerror = () => reject(new Error("无法读取封面，请重新选择。"));
          reader.readAsDataURL(blob);
        });
      }
      const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(JSON.stringify({ title, body, tags, coverDataUrl })));
      const metadata: PublishInitialMetadata = { title, body, tags, coverDataUrl,
        sourceKey: "content-center:" + Array.from(new Uint8Array(digest)).map(value => value.toString(16).padStart(2, "0")).join("") };
      if (selectionEpoch.current !== epoch || activeUserId.current !== owner) return;
      preparePublishing(result.job, metadata);
    } catch (reason) {
      if (selectionEpoch.current === epoch && activeUserId.current === owner) fail(reason);
    } finally {
      if (activeUserId.current === owner) contentPublishPreparing.current = false;
    }
  }
  async function openTask(target: TaskTarget) {
    if (!user) return;
    if(target.source==="acquisition"){setLeadOrigin(null);setTab("acquisition");return;}
    if (target.source === "replica") {
      const owner = user.id, epoch = selectionEpoch.current;
      try { const result = await replicaApi.job(target.id); if (selectionEpoch.current === epoch && activeUserId.current === owner) {
        setReplicaIntent({ id: result.job.id, scenario: result.job.replica.scenario, userId: owner, token: crypto.randomUUID() });
        setTab(sceneEntries[result.job.replica.scenario] as typeof tab);
      } } catch (error) { if (selectionEpoch.current === epoch && activeUserId.current === owner) fail(error); }
      return;
    }
    if (target.source === "creations") {
      setCreationOpenIntent({ token: crypto.randomUUID(), creationId: target.id, userId: user.id }); setTab("creation");
    } else if (target.source === "preparation_speech") {
      const epoch = selectionEpoch.current, owner = user.id;
      try { const job = await preparationApi.speechJob(target.id); const value = await preparationApi.workspace(job.job.project_id); if (selectionEpoch.current === epoch && activeUserId.current === owner) openMaterials({ source_kind: value.workspace.source_kind, source_id: value.workspace.source_id }, tab, value.workspace.id); }
      catch (error) { if (selectionEpoch.current === epoch && activeUserId.current === owner) fail(error); }
    } else if (target.source === "preparation") {
      const epoch = selectionEpoch.current, owner = user.id;
      try { const value = await preparationApi.workspace(target.id); if (selectionEpoch.current === epoch && activeUserId.current === owner) openMaterials({ source_kind: value.workspace.source_kind, source_id: value.workspace.source_id }, tab, target.id); }
      catch (error) { if (selectionEpoch.current === epoch && activeUserId.current === owner) fail(error); }
    } else if (target.source === "voices" || target.source === "scenes") {
      setManagementTask({ source: target.source, id: target.id, userId: user.id, token: crypto.randomUUID() }); setTab(target.source === "voices" ? "voice-management" : "avatar-management");
    } else if (target.source === "learning") {
      setHistoryRequest({ token: crypto.randomUUID(), kind: "generations", runId: target.id, userId: user.id }); setTab("video_copy");
    } else if (target.source === "projects" || target.source === "production") {
      setProjectIntent({ ...target, token: crypto.randomUUID(), projectId: target.project_id || target.id, userId: user.id }); setTab("video_copy");
    } else if (target.source === "editing") {
      setAiEditOpenIntent({ token: crypto.randomUUID(), projectId: target.id, userId: user.id }); setAiEditStage("edit"); setTab("ai_edit");
    } else if (target.source === "publishing" || target.source === "manual_publishing") {
      openPublishingHistory(target.publishing_batch_id || target.id, target);
    } else {
      setMediaNavigation({ token: crypto.randomUUID(), userId: user.id, cloudJobId: target.source === "cloud" ? target.id : undefined, handoffId: target.source === "handoffs" ? target.id : undefined, view: target.source === "cloud" ? "cloud-history" : target.source === "handoffs" ? "handoffs" : "works", jobId: target.source === "media" ? target.id : undefined }); setTab("media");
    }
  }
  async function quitWorkbench() {
    if (!window.pywebview) return;
    if (await confirm({ title: "退出工作台？", message: "若这是最后一个工作台窗口，后台服务会停止，未完成的扫描、制作和 WorkBuddy 任务将中断。请先保存各页面中的编辑。", cancelLabel: "继续使用", confirmLabel: "退出工作台", tone: "danger" }))
      void window.pywebview.api.stop_service().catch(fail);
  }
  async function register(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const result = await api<{ workspace: Workspace }>("/workspaces", {
        method: "POST",
        body: JSON.stringify({ root_path: rootPath.trim() }),
      });
      await loadWorkspaces();
      selectionEpoch.current++;
      setSelected(result.workspace.id);
      setOffset(0);
      setFilter("");
      setAdding(false);
      setRootPath("");
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  }
  async function scan() {
    setBusy(true);
    setError("");
    try {
      const result = await api<{ job_id: string }>(
        `/workspaces/${selected}/scan`,
        { method: "POST" },
      );
      setJob(await api<Job>(`/jobs/${result.job_id}`));
      await loadWorkspaces();
      await loadContents();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  }
  async function chooseDirectory() {
    if (!window.pywebview) {
      setNotice("当前在浏览器中，请粘贴目录路径；桌面客户端支持选择文件夹。");
      return;
    }
    try {
      const chosen = await window.pywebview.api.choose_directory();
      if (chosen) setRootPath(chosen);
    } catch (e) {
      fail(e);
    }
  }
  useEffect(() => {
    if (!user) return;
    if (error) { notifyFailure(lastAppFailure.current || new Error(error)); lastAppFailure.current = null; setError(""); }
    if (notice) { notify(notice, "success"); setNotice(""); }
  }, [user, error, notice]);
  const alerts = (
    <>
      {error && !user && (
        <div role="alert" className="alert error">
          {error}
          <button onClick={() => setError("")} aria-label="关闭错误提示">
            ×
          </button>
        </div>
      )}
      {notice && !user && (
        <div role="status" className="alert notice">
          {notice}
          <button onClick={() => setNotice("")} aria-label="关闭提示">
            ×
          </button>
        </div>
      )}
    </>
  );
  if (checking)
    return (
      <main className="loading">
        <BrandMark />
        <p>正在连接工作台…</p>
      </main>
    );
  if (retrySession)
    return (
      <main className="loading session-error">
        <BrandMark />
        <AccountReconnect inline />
        {reconnectState.phase === "connected" && <>
        <div role="alert">
          <h1>暂时无法打开工作台</h1>
          <p>{error}</p>
        </div>
        <button type="button" className="primary" onClick={() => void checkSession()}>
          重试
        </button>
        </>}
        <SupportDiagnostics standalone />
        {sessionRecoveryAvailable && <button type="button" className="secondary" disabled={busy} onClick={async () => {
          if (await confirm({ title: "清除本机登录？", message: "这只会移除本机保存的登录凭据，稿件、声音、形象和成片均保留。云端旧会话无法确认撤销，重新登录后可继续使用原账号资料。", confirmLabel: "清除并重新登录", cancelLabel: "保留并返回", tone: "danger" })) await logout();
        }}>清除本机登录并重新登录</button>}
      </main>
    );
  if (!user) return <main className="login-layout"><section className="login-form">
    <h2>无法读取本机工作区</h2>{alerts}<p>请退出社区版后重新打开，确认当前 Windows 用户可以访问数据目录。</p>
    <button type="button" onClick={() => window.location.reload()}>重新读取</button>
  </section></main>;
  return (
    <div className={`app-layout unified-app${tab === "video_copy" || managementEntry ? " reference-layout" : ""}`} data-page={tab}>
      <a className="skip-content" href="#workbench-content">跳到页面内容</a>
      <LocalFileMenu fileRoutes={fileRoutes} />
      <PublishCompanion userId={user.id} />
      <AppChrome activePage={activeMenuEntry} userLabel={user.display_name || user.username} userId={user.id} membershipType={user.membership_type} membershipExpiresAt={user.membership_expires_at} busy={busy}
        preparation={desktopReady && <TopicBackgroundNotice key={user.id} onView={isRadar=>{if(isRadar){setTab("radar");return;}setCreationView("topics");setTab("creation");}}/>}
        onAuthError={fail} onNavigate={openUnifiedEntry} taskRequest={taskRequest} onTaskNavigate={openTask}
        onLogout={() => void logout()} onQuit={window.pywebview ? () => void quitWorkbench() : undefined} />
      <aside className="sidebar" ref={sidebar}>
        <div className="workspace-sidebar-heading"><h1>工作台</h1><p>从定位到内容制作</p></div>
        <nav className="workspace-nav" aria-label="工作台功能">
          {gray.visible("acquisition") && <div><button type="button" className="nav-item" onClick={openStudio}>
            <ChromeIcon name="camera-video" />AI 传媒总部
          </button></div>}
          {APP_MENU_ENTRIES.filter(item => item.id === "materials" ? ["materials", "voices", "avatars"].some(gray.visible) : gray.visible(item.id)).filter(item => !["settings", "updates", "help", "voices", "avatars"].includes(item.id)).map(item => item.id === "materials" ? <ResourceNavigation key={item.id} activePage={activeMenuEntry} onNavigate={openUnifiedEntry} isVisible={gray.visible} /> :
            <div key={item.id}>{item.section && <p className="nav-section-label">{item.section}</p>}<button type="button" className={`nav-item${item.group ? " nav-group-start" : ""}${activeMenuEntry === item.id ? " active" : ""}`}
              aria-current={activeMenuEntry === item.id ? "page" : undefined} onClick={() => openUnifiedEntry(item.id)}>
              <ChromeIcon name={item.icon} />{item.label}
            </button></div>)}
        </nav>
        <nav className="sidebar-bottom" aria-label="工作台设置与帮助">
          {APP_MENU_ENTRIES.filter(item => gray.visible(item.id)).filter(item => ["settings", "help"].includes(item.id)).map(item =>
            <button type="button" key={item.id} className={`nav-item${activeMenuEntry === item.id ? " active" : ""}`}
              aria-current={activeMenuEntry === item.id ? "page" : undefined} onClick={() => openUnifiedEntry(item.id)}>
              <ChromeIcon name={item.icon} />{item.label}
            </button>)}
        </nav>
      </aside>
      <main className="main">
        <div className="main-inner" id="workbench-content" tabIndex={-1}>
          <AccountReconnect inline />
          <div hidden={tab === "video_copy" || Boolean(managementEntry) || (tab === "settings" && settingsSection === "updates")}>

          </div>
          {alerts}
          {gray.failed && <p role="status">暂时无法读取功能列表，请刷新页面重试。</p>}
          {(tab === "acquisition" || (studioAllowed && studioEntry === user.id)) && <LeadWorkspace
            incomingFilters={filterKit?.userId===user.id ? filterKit : undefined}
            onDismissFilters={()=>setFilterKit(null)}
            fromHome={studioEntry === user.id}
            onLeaveStudio={() => setStudioEntry(null)}
            canNavigate={gray.visible}
            onStudioNavigate={(entry) => {
            if (entry === "creation") setCreationView("writing");
            openUnifiedEntry(entry);
          }} onViral={gray.visible("viral") ? (topic)=>{setViralTopic({userId:user.id,topic});setTab("viral")} : undefined} onWrite={brief=>startCreation({brief})} key={user.id} originWork={tab==="acquisition" && leadOrigin?.owner===user.id?leadOrigin:null} onNavigate={openUnifiedEntry} onAuthError={fail} />}
          <CustomerServiceWorkspace key={`customer-${user.id}`} active={tab === "knowledge" || tab === "customer-service"}
            mode={tab === "knowledge" ? "knowledge" : "customer-service"} onAuthError={fail}
            onNativeNavigate={openUnifiedEntry}
            onSettings={() => { setSettingsSection("local"); setTab("settings"); }} />
          <div hidden={tab !== "content"}>
            <ContentCenter onAcquire={item=>{setLeadOrigin({owner:user.id,platform:item.platform,url:item.platform==="xhs"?(item.work_id?"https://www.xiaohongshu.com/explore/"+item.work_id:item.work_url||""):item.work_id&&/^\d+$/.test(item.work_id)?"https://www.douyin.com/video/"+item.work_id:item.work_url||"",account:item.account_id||"",token:crypto.randomUUID()});setTab("acquisition")}} workflowReference={workflowContentIntent?.userId===user.id?workflowContentIntent:null} accountAnalyticsIntent={accountAnalyticsIntent?.userId===user.id?accountAnalyticsIntent:null} onManagePlatformAccounts={()=>openPublishing("accounts")} onNavigateTask={target => void openTask(target)} key={user.id} userId={user.id} active={tab === "content"} onAuthError={fail}
              onPrepareContent={id => openMaterials({ source_kind: "content", source_id: id }, "content")} onOpenPublish={(...args) => { void openContentPublish(...args); }}
              onOpenCreation={creationId => { setReportIntent(null); setCreationOpenIntent({ creationId, token: crypto.randomUUID(), userId: user.id }); setTab("creation"); }}
              onOpenLegacyWorkspace={() => setTab("content_workspace")} />
          </div>
          {materials?.userId === user.id && <div hidden={tab !== "publishing"}><PublishPreparationWorkspace {...materials} key={`${user.id}:${materials.source_kind}:${materials.source_id}:${materials.workspaceId || ""}`} active={tab === "publishing"} userId={user.id} onBack={() => { setMaterials(null); setTab(materials.returnTab); }} onAuthError={fail} onOpenSettings={() => { setSettingsReturn("publishing"); setSettingsSection("tools"); setTab("settings"); }} /></div>}
          <div hidden={tab !== "publishing" || materials?.userId === user.id}>
            <PublishingCenter key={user.id} userId={user.id} active={tab === "publishing" && materials?.userId !== user.id} section={publishingSection} onSectionChange={setPublishingSection} onViewAccountData={openAccountAnalytics}
              intent={publishingIntent?.userId === user.id ? publishingIntent : null} onIntentHandled={token => setPublishingIntent(current => current?.token === token ? null : current)}
              onAuthError={fail} onCreateVideo={() => setTab("media")}
              onSettings={() => { setSettingsReturn("publishing"); setSettingsSection("connections"); setTab("settings"); }} />
          </div>
          <div hidden={tab !== "ip"}>
            <IpProfile key={user.id} active={tab === "ip"} onAuthError={fail} onNavigate={target => target === "creation" ? startCreation() : setTab(target)} />
          </div>
          {tab==="radar" && <TopicRadar key={user.id} onAuthError={fail} intent={radarIntent} onHandled={()=>setRadarIntent(null)}
            onLibrary={()=>{setCreationView("radar");setTab("creation");}} onBench={()=>setTab("benchmarks")} onProfile={()=>setTab("ip")}
            onWrite={creationId=>{setReportIntent(null);setCreationOpenIntent({creationId,token:crypto.randomUUID(),userId:user.id});setTab("creation");}}/>}
          <div hidden={tab !== "benchmarks"}>
            <Benchmarks onRadar={sourceId=>{setRadarIntent(sourceId);setTab("radar");}} key={user.id} active={tab === "benchmarks"} onAuthError={fail} onOpenCreation={(creationId)=>{setReportIntent(null);setCreationOpenIntent({creationId,token:crypto.randomUUID(),userId:user.id});setTab('creation');}} onCreateFromReport={(reportId) => { setCreationOpenIntent(null); setReportIntent({ reportId, token: crypto.randomUUID(), userId: user.id }); setTab("creation"); }} />
          </div>
          <div hidden={tab !== "plan"}>
            <OperatingPlan onWrite={brief=>startCreation({brief})}
              onStartCreation={source => startCreation({ planVersion: source.version, brief: source.brief })}
              key={user.id}
              onAuthError={fail}
              active={tab === "plan"}
            />
          </div>
          <div hidden={tab !== "creation"}>
            <div className="topic-view-tabs"><button className={creationView==='topics'?'active':''} onClick={()=>setCreationView('topics')}>爆款选题</button><button className={creationView==='radar'?'active':''} onClick={()=>setCreationView('radar')}>来自雷达</button><button className={creationView==='writing'?'active':''} onClick={()=>setCreationView('writing')}>我的稿件</button></div>
            {tab==="creation"&&creationView==="radar"&&<RadarLibrary key={user.id} onAuthError={fail} onRadar={()=>setTab("radar")} onWrite={creationId=>{setReportIntent(null);setCreationOpenIntent({creationId,token:crypto.randomUUID(),userId:user.id});setTab("creation");}}/>}
            <div hidden={creationView!=='topics'}><TopicLibrary key={user.id} active={tab==='creation'&&creationView==='topics'} onAuthError={fail} onManageAccounts={()=>setTab('benchmarks')} onOpenProfile={()=>setTab('ip')} onOpenWorkflow={(projectId,step)=>{setProjectIntent({projectId,step,token:crypto.randomUUID(),userId:user.id});setTab('video_copy');}}/></div>
            <div hidden={creationView!=='writing'}>
            <Creation
              onOpenSettings={() => { setSettingsReturn("creation"); setSettingsSection("tools"); setTab("settings"); }}
              startIntent={creationStartIntent?.userId === user.id ? creationStartIntent : null}
              onStartIntentHandled={token => setCreationStartIntent(current => current?.token === token ? null : current)}
              key={user.id}
              userId={user.id}
              active={tab === "creation"&&creationView==='writing'}
              openIntent={creationOpenIntent?.userId === user.id ? creationOpenIntent : null}
              onIntentHandled={token => setCreationOpenIntent(current => current?.token === token ? null : current)}
              reportIntent={reportIntent?.userId === user.id ? reportIntent : null}
              onReportIntentHandled={() => setReportIntent(null)}
              onNavigateBenchmarks={() => setTab("benchmarks")}
              onPrepareRecording={id=>openMaterials({source_kind:"content",source_id:id},"creation")} onCreateVideo={value => { void continueScriptProduction(value); }}
              onAuthError={fail}
            />
            </div>
          </div>
          <div className="reference-learning-host" hidden={tab !== "video_copy"}>
            <LearningStudio overviewRequest={workflowOverviewRequest} onOpenWorkflowContent={number=>{setWorkflowContentIntent({userId:user.id,token:crypto.randomUUID(),number});setTab("content");}} onOpenProfile={() => setTab("ip")} onNavigateTask={target => void openTask(target)} onPublishVideo={(job, metadata) => preparePublishing(job, metadata)} onWorkDirectory={openWorkDirectory} referenceLayout sharedChrome projectIntent={projectIntent?.userId === user.id ? projectIntent : null} onProjectIntentHandled={token => setProjectIntent(current => current?.token === token ? null : current)} historyRequest={historyRequest?.userId === user.id ? historyRequest : null} onBack={openStudio} userLabel={user.display_name || user.username} onLogout={() => void logout()} onEntryChange={openReferenceEntry} key={user.id} userId={user.id} active={tab === "video_copy"} onAuthError={fail} onOpenConnection={() => setTab("connection")} onOpenMediaSettings={() => { setMediaSettingsReturn("video_copy"); setTab("media-settings"); }} onCreateVideo={(value) => { setMediaIntent({...value, token: crypto.randomUUID(), userId: user.id}); setTab("media"); }} />
          </div>
          <div hidden={tab !== "ai_edit" || aiEditStage !== "edit"}><AiEditStudio materialIntent={materialIntent?.userId === user.id ? materialIntent : null} onMaterialsHandled={token => setMaterialIntent(current => current?.token === token ? null : current)} userId={user.id} openProjectIntent={aiEditOpenIntent?.userId === user.id ? aiEditOpenIntent : null} onComponents={openComponents} onWorkDirectory={openWorkDirectory} key={user.id} active={tab === "ai_edit" && aiEditStage === "edit"} initialProjectId={aiEditProjectId || null} importIntent={aiEditImportIntent?.userId === user.id ? aiEditImportIntent : null} onImportHandled={(token, projectId) => { if (aiEditImportIntent?.token !== token || aiEditImportIntent.userId !== user.id) return; setAiEditImportIntent(current => current?.token === token ? null : current); if (projectId) { setAiEditProjectId(projectId); } }} onAuthError={fail} onOpenPublish={project => { setAiEditProjectId(project.id); setAiEditStage("materials"); }} /></div>
          {tab === "ai_edit" && aiEditStage === "materials" && aiEditProjectId && <AiEditPublishStage key={`${user.id}:${aiEditProjectId}`} userId={user.id} projectId={aiEditProjectId} onAuthError={fail} onBack={() => setAiEditStage("edit")} onOpenSettings={() => { setSettingsReturn("ai_edit"); setSettingsSection("tools"); setTab("settings"); }} />}


          <div className="reference-learning-host" hidden={!managementEntry}>
            <ReferenceWorkflowShell activeEntry={managementEntry || "voices"} step={1} sharedChrome onBack={openStudio}
              onEntryChange={openReferenceEntry} onStepChange={() => setTab("video_copy")}
              onStartNewTask={() => setTab("video_copy")} onPrevious={() => {}} onNext={() => {}}
              previousDisabled nextDisabled artifact={{ state: "empty", label: "管理页" }}
              userLabel={user.display_name || user.username}>
              <div hidden={managementEntry !== "voices"}><VoiceManagement key={user.id} initialRequestKey={managementTask?.token} initialJobId={managementTask?.userId === user.id && managementTask.source === "voices" ? managementTask.id : undefined} active={managementEntry === "voices"} onAuthError={fail} onOpenSettings={() => { setMediaSettingsReturn("voice-management"); setTab("media-settings"); }} /></div>
              <div hidden={managementEntry !== "avatars"}><AvatarManagement key={user.id} initialRequestKey={managementTask?.token} initialSceneBatchId={managementTask?.userId === user.id && managementTask.source === "scenes" ? managementTask.id : undefined} active={managementEntry === "avatars"} onAuthError={fail} onOpenSettings={() => { setMediaSettingsReturn("avatar-management"); setTab("media-settings"); }} onUseAvatar={avatarId => { setMediaNavigation({ token: crypto.randomUUID(), userId: user.id, view: "create", avatarId }); setTab("media"); }} /></div>
              <div hidden={managementEntry !== "materials"}><MaterialManagement onOpenScript={projectId => {
                setProjectIntent({ projectId, step: 2, token: crypto.randomUUID(), userId: user.id });
                setTab("video_copy");
              }} onUse={items => { setMaterialIntent({ token: crypto.randomUUID(), userId: user.id, items }); setAiEditStage("edit"); setTab("ai_edit"); }} key={user.id} active={managementEntry === "materials"} onAuthError={fail} /></div>
            </ReferenceWorkflowShell>
          </div>
          <div hidden={tab !== "media"}><MediaStudio onWalking={gray.visible("walking") ? () => setTab("walking") : undefined} onPublishingSettings={() => openPublishing("accounts")} onPublishVideo={job => openMaterials({ source_kind: "media", source_id: job.id }, "media")} onPublishHistory={() => openPublishingHistory()} onEditVideo={job => { setAiEditImportIntent({ mediaJobId: job.id, token: crypto.randomUUID(), userId: user.id }); setAiEditStage("edit"); setTab("ai_edit"); }} navigationIntent={mediaNavigation?.userId === user.id ? mediaNavigation : null} onNavigationHandled={() => setMediaNavigation(null)} userId={user.id} onWriteScript={() => setTab("creation")} onSettings={() => { setMediaSettingsReturn("media"); setTab("media-settings"); }} key={user.id} active={tab === "media"} onAuthError={fail} intent={mediaIntent?.userId === user.id ? mediaIntent : null} onIntentHandled={() => setMediaIntent(null)} /></div>
          <div hidden={tab !== "reference"}><ReferenceVideo onPrepareVideo={id => openMaterials({ source_kind: "media", source_id: id }, "reference")} onEditVideo={id => { setAiEditImportIntent({ mediaJobId: id, token: crypto.randomUUID(), userId: user.id }); setAiEditStage("edit"); setTab("ai_edit"); }} userId={user.id} key={user.id} active={tab === "reference"} onAuthError={fail} onCreateVideo={(value) => { setMediaIntent({...value,token:crypto.randomUUID(),userId:user.id}); setTab("media"); }} /></div>
          {replicaScenes.map(scene => { const entry = sceneEntries[scene] as typeof tab; return <div key={scene} hidden={tab !== entry}><ReplicaWorkspace scenario={scene}
            onUseFilters={scene==="viral" && gray.visible("acquisition") ? ({name,intent,negative})=>{
              setFilterKit({userId:user.id,name,intent,negative});
              openUnifiedEntry("acquisition");
            }:undefined} incomingTopic={scene==="viral" && viralTopic?.userId===user.id ? viralTopic.topic : undefined} onDismissTopic={()=>setViralTopic(null)} onBack={scene === "walking" ? () => setTab("media") : undefined} initialJobId={replicaIntent?.userId === user.id && replicaIntent.scenario === scene ? replicaIntent.id : undefined} initialRequestKey={replicaIntent?.token} userId={user.id} active={tab === entry} onAuthError={fail} onVoiceManagement={() => setTab("voice-management")} onPrepareVideo={id => openMaterials({ source_kind: "media", source_id: id }, entry)} onEditVideo={id => { setAiEditImportIntent({ mediaJobId: id, token: crypto.randomUUID(), userId: user.id }); setAiEditStage("edit"); setTab("ai_edit"); }} /></div>; })}
          <div hidden={tab !== "media-settings"}><MediaDeviceSettings onComponents={openComponents} onWorkDirectory={openWorkDirectory} onRuntimeConfigDirty={setRuntimeConfigDirty} key={user.id} active={tab === "media-settings"} focus={mediaSettingsReturn === "video_copy" ? "asr" : "production"} onAuthError={fail} onBack={() => setTab(mediaSettingsReturn)} /></div>
          <div className="settings-host" hidden={tab !== "settings"}><SettingsCenter key={user.id} userId={user.id} active={tab === "settings"} section={settingsSection} onSectionChange={setSettingsSection} onBack={() => settingsReturn === "home" ? openStudio() : setTab(settingsReturn)} backLabel={settingsReturn === "home" ? "返回 AI 传媒总部" : settingsReturn === "publishing" ? "返回多渠道发布" : "返回创作"} onOpenPublishing={() => openPublishing("accounts")} onAuthError={fail} preparationBlocked={runtimeConfigDirty || agentConfigDirty} onAgentDraftDirtyChange={setAgentConfigDirty} onOpenMediaSettings={() => { setMediaSettingsReturn("settings"); setTab("media-settings"); }} onOpenConnection={() => setTab("connection")} /></div>
          {tab === "settings" || tab === "media-settings" || tab === "reference" || tab === "viral" || tab === "store_replica" || tab === "commerce_replica" || tab === "walking" || tab === "dance" || tab === "omni_reference" || tab === "media" || Boolean(managementEntry) ||
          tab === "acquisition" || tab === "knowledge" || tab === "customer-service" ||
          tab === "ip" ||
          tab === "creation" ||
          tab === "video_copy" ||
          tab === "ai_edit" ||
          tab === "content" ||
          tab === "publishing" ||
          tab === "benchmarks" || tab === "radar" ||
          tab === "plan" ? null : tab === "connection" ? (
            <p role="status">正在打开 AI 工具连接…</p>
          ) : (
            <>
              <div className="page-heading">
                <div>
                  <h1>内容工作区</h1>
                  <p className="muted">
                    从内容目录读取已有图文和视频，集中查看标题、状态与发布平台。
                  </p>
                </div>
                {!!workspaces.length && <button
                  className="secondary"
                  onClick={() => setAdding((a) => !a)}
                >
                  {adding ? "收起添加" : "添加工作区"}
                </button>}
              </div>
              {(adding || !workspaces.length) && (
                <section className="panel register-panel">
                  <h2>添加已有内容</h2>
                  <p className="muted">
                    选择保存内容台账的文件夹，扫描后就能在这里查看作品。原始文件会保留在你的目录中。
                  </p>
                  <form onSubmit={register}>
                    <label htmlFor="root-path">内容工作区目录</label>
                    <div className="directory-row">
                      <input
                        id="root-path"
                        value={rootPath}
                        onChange={(e) => setRootPath(e.target.value)}
                        placeholder="粘贴完整目录路径，或选择文件夹"
                        required
                      />
                      <button
                        type="button"
                        className="secondary"
                        onClick={() => void chooseDirectory()}
                      >
                        选择文件夹
                      </button>
                      <button
                        className="primary"
                        disabled={busy || !rootPath.trim()}
                      >
                        连接目录
                      </button>
                    </div>
                  </form>
                  <p className="register-hint">目录中需包含 <code>00_运营台账 / 内容总表.csv</code>；扫描只读取台账。</p>
                </section>
              )}
              {workspace && (
                <>
                  <section className="workspace-bar">
                    <div>
                      <label
                        htmlFor="workspace-select"
                        className="visually-hidden"
                      >
                        当前工作区
                      </label>
                      <select
                        id="workspace-select"
                        value={selected}
                        onChange={(e) => {
                          selectionEpoch.current++;
                          setSelected(e.target.value);
                          setOffset(0);
                          setFilter("");
                        }}
                        disabled={busy}
                      >
                        {workspaces.map((w) => (
                          <option key={w.id} value={w.id}>
                            {w.name}
                          </option>
                        ))}
                      </select>
                      <p className="directory-path" title={workspace.root_path}>
                        {workspace.root_path}
                      </p>
                    </div>
                    <button
                      className="primary"
                      onClick={() => void scan()}
                      disabled={
                        busy ||
                        (!!job && ["queued", "running"].includes(job.status))
                      }
                    >
                      {busy
                        ? "处理中…"
                        : job && ["queued", "running"].includes(job.status)
                          ? "扫描进行中…"
                          : "扫描内容目录"}
                    </button>
                  </section>
                  {job && (
                    <section
                      className={`job-strip ${job.status}`}
                      aria-live="polite"
                    >
                      <div>
                        <strong>{jobNames[job.status] || job.status}</strong>
                        <span>
                          {job.summary?.source_rows !== undefined
                            ? `读取 ${job.summary.source_rows} 行 · ${job.summary.content_count} 个内容 · ${job.summary.variant_count} 个版本`
                            : `${job.processed} / ${job.total ?? "—"}`}
                        </span>
                      </div>
                      {job.error != null && (
                        <p className="job-error">
                          {typeof job.error === "string"
                            ? job.error
                            : typeof job.error === "object" && "message" in job.error ? String(job.error.message) : "扫描未完成，请检查目录与台账后重试。"}
                        </p>
                      )}
                      {!!job.summary?.warnings?.length && (
                        <details>
                          <summary>
                            {job.summary.warnings.length} 项需要留意
                          </summary>
                          <ul>
                            {job.summary.warnings.map((w, i) => (
                              <li key={i}>
                                {typeof w === "string" ? w : JSON.stringify(w)}
                              </li>
                            ))}
                          </ul>
                        </details>
                      )}
                      {["failed", "interrupted"].includes(job.status) && (
                        <button
                          className="text-button"
                          onClick={() => void scan()}
                          disabled={busy}
                        >
                          重新扫描
                        </button>
                      )}
                    </section>
                  )}
                  <section className="panel content-panel">
                    <div className="list-heading">
                      <h2>
                        内容清单 <span className="count">{contentsLoading && !page.items.length ? "读取中" : contentsError && !page.items.length ? "—" : page.total}</span>
                      </h2>
                      <div className="filters">
                        <label htmlFor="status-filter">状态</label>
                        <input
                          id="status-filter"
                          value={filter}
                          placeholder="全部状态"
                          onChange={(e) => {
                            selectionEpoch.current++;
                            setFilter(e.target.value);
                            setOffset(0);
                          }}
                        />
                        <button
                          className="text-button"
                          disabled={contentsLoading}
                          onClick={() => void loadContents().catch(fail)}
                        >
                          {contentsLoading ? "读取中…" : "刷新"}
                        </button>
                      </div>
                    </div>
                    {contentsError && <div className="content-feedback" role="alert"><span>{contentsError}</span><button type="button" className="text-button" onClick={() => void loadContents().catch(fail)}>重新加载</button></div>}
                    {contentsLoading && !page.items.length ? <div className="content-loading" role="status">正在读取内容清单…</div> : page.items.length ? (
                      <div className="table-wrap">
                        <table aria-label="内容清单">
                          <thead>
                            <tr>
                              <th>内容 / 标题</th>
                              <th>形式</th>
                              <th>状态</th>
                              <th>目标平台</th>
                            </tr>
                          </thead>
                          <tbody>
                            {page.items.flatMap((content) =>
                              content.variants.map((v) => (
                                <tr
                                  key={`${content.content_id}-${v.variant_id}`}
                                >
                                  <td data-label="内容">
                                    <strong>{v.title || "未填写标题"}</strong>
                                    <details className="project-detail">
                                      <summary>
                                        来源与路径
                                        {v.path_status !== "ok"
                                          ? " · 需检查"
                                          : ""}
                                      </summary>
                                      <small className="content-id">{content.content_id}</small>
                                      <span>{v.project_path || "未填写"}</span>
                                      {pathNames[v.path_status] && (
                                        <p>{pathNames[v.path_status]}</p>
                                      )}
                                    </details>
                                  </td>
                                  <td data-label="形式">
                                    <span className="format-tag">
                                      {v.content_type}
                                    </span>
                                  </td>
                                  <td data-label="状态">
                                    <span
                                      className={`status-tag ${v.source_missing || v.source_status === "source_missing" ? "warning" : ""}`}
                                    >
                                      {v.source_missing ||
                                      v.source_status === "source_missing"
                                        ? "来源已移除"
                                        : v.source_status || "未填写"}
                                    </span>
                                  </td>
                                  <td className="platforms" data-label="目标平台">
                                    {v.platforms.join(" · ") || "未填写"}
                                  </td>
                                </tr>
                              )),
                            )}
                          </tbody>
                        </table>
                      </div>
                    ) : !contentsError ? (
                      <div className="empty-state">
                        <h3>{filter ? "没有匹配的内容" : "还没有读取到内容"}</h3>
                        <p>
                          {filter
                            ? "试着清除状态筛选，或重新扫描内容目录。"
                            : "点击「扫描内容目录」，让已有作品出现在这里。"}
                        </p>
                        {filter && <button type="button" className="secondary" onClick={() => { selectionEpoch.current++; setFilter(""); setOffset(0); }}>清除筛选</button>}
                      </div>
                    ) : null}
                    <footer className="list-footer">
                      <span>图文与视频按版本保留 · 原文件保存在你的目录中</span>
                      <div>
                        {page.total > 0 && <span className="content-page-number">第 {Math.floor(offset / 50) + 1} / {Math.ceil(page.total / 50)} 页</span>}
                        <button
                          className="secondary"
                          disabled={offset === 0}
                          onClick={() => {
                            selectionEpoch.current++;
                            setOffset((n) => Math.max(0, n - 50));
                          }}
                        >
                          上一页
                        </button>
                        <button
                          className="secondary"
                          disabled={offset + 50 >= page.total}
                          onClick={() => {
                            selectionEpoch.current++;
                            setOffset((n) => n + 50);
                          }}
                        >
                          下一页
                        </button>
                      </div>
                    </footer>
                  </section>
                </>
              )}
            </>
          )}
        </div>
      </main>
    </div>
  );
}
