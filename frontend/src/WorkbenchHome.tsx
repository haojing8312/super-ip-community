import { isAuthenticationError } from "./feedback-policy";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  ApiError,
  type BenchmarkSource,
  type BenchmarkReport,
  type CreationListItem,
  type IpWorking,
  type IpProfileResponse,
  type OperatingPlanResponse,
  type Workspace,
} from "./api";
import { StudioIcon } from "./StudioDecor";
import MetricStat from "./MetricStat";
import WorkbenchSearch, { type WorkbenchSearchEntry } from "./WorkbenchSearch";
import CreationPipeline, { type CreationPipelineStage } from "./CreationPipeline";
import WorkbenchDetailDrawer, { type WorkbenchDetailTarget } from "./WorkbenchDetailDrawer";
import HomeCreationMotion from "./HomeCreationMotion";
import "./unified-home.css";
import "./home-creation-space.css";

const HomeStudio = lazy(() => import("./lead-radar/studio/HomeStudio"));

export type WorkbenchDestination =
  | "ip"
  | "plan"
  | "benchmarks"
  | "creation"
  | "content"
  | "connection";

type Remote<T> =
  | { status: "loading" }
  | { status: "success"; data: T }
  | { status: "error"; message: string };
type Snapshot = {
  profile: Remote<IpProfileResponse>;
  working: Remote<{ working: IpWorking | null }>;
  reports: Remote<{ items: BenchmarkReport[] }>;
  plan: Remote<OperatingPlanResponse>;
  creations: Remote<{ items: CreationListItem[] }>;
  workspaces: Remote<{ items: Workspace[] }>;
  benchmarks: Remote<{ items: BenchmarkSource[] }>;
};
type Card = {
  destination: WorkbenchDestination;
  icon: "identity" | "plan" | "benchmark" | "create" | "content" | "connection";
  title: string;
  tone: "attention" | "ready" | "idle" | "error";
  status: string;
  description: string;
  action: string;
  loading?: boolean;
  target?: WorkbenchDestination;
};
type HomeActivity = {
  id: string;
  title: string;
  kind: string;
  status: string;
  timestamp: string;
  destination: WorkbenchDestination;
  detail?: WorkbenchDetailTarget;
};
type ReadinessItem = {
  label: string;
  value: string;
  state: "ready" | "attention" | "idle" | "error" | "loading";
};

const creationStatus: Record<CreationListItem["status"], string> = {
  awaiting_topics: "等待生成选题",
  awaiting_selection: "待选择选题",
  awaiting_draft: "等待生成稿件",
  draft: "稿件待确认",
  approved: "稿件已确认",
};

const pendingSnapshot = (): Snapshot => ({
  profile: { status: "loading" },
  working: { status: "loading" },
  reports: { status: "loading" },
  plan: { status: "loading" },
  creations: { status: "loading" },
  workspaces: { status: "loading" },
  benchmarks: { status: "loading" },
});

type RemoteData<T> = T extends { status: "success"; data: infer Data } ? Data : never;

function unavailable(
  base: Pick<Card, "destination" | "icon" | "title">,
  resources: Remote<unknown>[],
): Card | null {
  const failed = resources.find((item) => item.status === "error");
  if (failed?.status === "error")
    return {
      ...base,
      tone: "error",
      status: "读取失败",
      description: failed.message,
      action: "重新读取",
    };
  if (resources.some((item) => item.status === "loading"))
    return {
      ...base,
      tone: "idle",
      status: "正在读取",
      description: "正在获取你的最新进度。",
      action: "请稍候",
      loading: true,
    };
  return null;
}

function cardsFrom(snapshot: Snapshot): Card[] {
  const ipBase = { destination: "ip", icon: "identity", title: "IP 访谈" } as const;
  let ip = unavailable(ipBase, [snapshot.profile, snapshot.working]);
  const profile = snapshot.profile.status === "success" ? snapshot.profile.data.profile : null;
  const freshReports = snapshot.reports.status === "success" ? snapshot.reports.data.items.filter((report) => !report.is_stale && !!profile && report.profile_version === profile.version) : [];
  if (!ip && snapshot.profile.status === "success" && snapshot.working.status === "success") {
    const working = snapshot.working.data.working;
    ip = working && !working.confirmed
      ? { ...ipBase, tone: "attention", status: working.is_stale ? "草稿需复核" : "定位待完善", description: "已保存你介绍的业务与客户，可以继续补充或直接修改，确认后用于寻找对标。", action: "继续完善定位" }
      : profile && profile.version > 0
        ? { ...ipBase, tone: "ready", status: "定位已确认", description: profile.fields.positioning || "你的 IP 档案已保存，可以随时查看和调整。", action: "查看我的 IP" }
        : { ...ipBase, tone: "idle", status: "从认识你开始", description: "介绍你的业务与客户，让 WorkBuddy 帮你梳理定位。", action: "开始 IP 访谈" };
  }

  const planBase = { destination: "plan", icon: "plan", title: "当前计划" } as const;
  let plan = unavailable(planBase, [snapshot.plan]);
  if (!plan && snapshot.plan.status === "success") {
    const { plan: saved, drafts } = snapshot.plan.data;
    const pending = drafts.filter((draft) => draft.status === "pending");
    plan = pending.length
      ? { ...planBase, tone: "attention", status: "待确认计划", description: `已有 ${pending.length} 份计划草稿，看看目标、平台和发布节奏是否适合你。`, action: "确认当前计划" }
      : saved?.is_stale
        ? { ...planBase, tone: "attention", status: "计划待复核", description: "IP 定位已有调整。查看当前计划，确认目标和创作节奏是否仍然合适。", action: "复核当前计划" }
        : saved
          ? { ...planBase, tone: "ready", status: "计划已确认", description: saved.fields.objective || "目标和创作安排已保存，随时查看或调整。", action: "查看当前计划" }
          : { ...planBase, tone: "idle", status: "规划下一步", description: "结合业务与客户资料，让 WorkBuddy 建议内容方向和执行安排，再由你确认。", action: "查看当前计划" };
  }

  const creationBase = { destination: "creation", icon: "create", title: "选题与稿件" } as const;
  let creation = unavailable(creationBase, [snapshot.creations, snapshot.profile, snapshot.reports]);
  if (!creation && snapshot.creations.status === "success") {
    const items = snapshot.creations.data.items;
    const choices = items.filter((item) => item.status === "awaiting_selection").length;
    const drafts = items.filter((item) => item.status === "draft").length;
    const waiting = items.filter((item) => ["awaiting_topics", "awaiting_draft"].includes(item.status)).length;
    const approved = items.filter((item) => item.status === "approved").length;
    creation = choices || drafts
      ? { ...creationBase, tone: "attention", status: "等你来确认", description: "近期创作中，" + [choices ? `${choices} 项待选择选题` : "", drafts ? `${drafts} 份稿件待审阅` : ""].filter(Boolean).join("，") + "。确认后继续下一步。", action: "查看选题与稿件" }
      : waiting
        ? { ...creationBase, tone: "idle", status: "等待 WorkBuddy", description: `近期 ${waiting} 项创作等待选题或稿件。进入创作页，复制任务指令交给 WorkBuddy。`, action: "继续创作任务" }
        : approved
          ? { ...creationBase, tone: "ready", status: "已有确认稿件", description: `近期 ${approved} 份稿件已确认。可以查看成稿，也可以开始下一篇创作。`, action: "查看创作成果" }
          : !profile
            ? { ...creationBase, target: "ip", tone: "idle", status: "先确认 IP 定位", description: "从熟悉的业务与客户开始，确认定位后寻找对标账号。", action: "建立我的 IP" }
            : freshReports.length
              ? { ...creationBase, target: "benchmarks", tone: "ready", status: "已有选题依据", description: "打开对标报告，选择“基于这份分析策划选题”，自动带入定位和所选报告。", action: "选择报告策划选题" }
              : { ...creationBase, target: "benchmarks", tone: "idle", status: "先寻找并分析对标", description: "定位已经确认，先选择参考账号并形成有效分析报告，再结合自己的业务策划选题。", action: "寻找并分析对标" };
  }

  const contentBase = { destination: "content", icon: "content", title: "内容中心" } as const;
  let content = unavailable(contentBase, [snapshot.workspaces]);
  if (!content && snapshot.workspaces.status === "success") {
    const items = snapshot.workspaces.data.items;
    content = items.length
      ? { ...contentBase, tone: "ready", status: `${items.length} 个台账来源`, description: "统一管理稿件、成片、发布记录和复盘。已有台账来源：" + items.map((item) => item.name).join("、") + "。", action: "打开内容中心" }
      : { ...contentBase, tone: "idle", status: "收录你的作品", description: "工作台稿件和成片自动收录，也可导入自己录制的视频，关联发布数据并复盘。", action: "打开内容中心" };
  }

  const benchmarkBase = { destination: "benchmarks", icon: "benchmark", title: "对标资料" } as const;
  let benchmark = unavailable(benchmarkBase, [snapshot.benchmarks]);
  if (!benchmark && snapshot.benchmarks.status === "success") {
    const items = snapshot.benchmarks.data.items;
    const pending = items.filter((item) => ["pending", "unavailable"].includes(item.access_status)).length;
    benchmark = pending
      ? { ...benchmarkBase, tone: "attention", status: "待补充资料", description: `${items.length} 条对标资料中，${pending} 条尚未取得可分析内容。补充作品摘录或账号资料再分析。`, action: "完善对标资料" }
      : items.length
        ? { ...benchmarkBase, tone: "ready", status: `${items.length} 条对标资料`, description: "已保存参考账号或作品，进入查看资料，并继续分析值得借鉴的表达方式。", action: "查看对标资料" }
        : { ...benchmarkBase, tone: "idle", status: "找到你的参考", description: "加入你欣赏的账号或作品，了解它们的选题、表达和受众。", action: "添加对标资料" };
  }

  const connection: Card = {
    destination: "connection", icon: "connection", title: "AI 工具连接", tone: "idle",
    status: "接入说明", description: "查看连接配置和使用指令，让 WorkBuddy 读取资料、推进访谈与创作。", action: "查看连接方式",
  };
  return [ip!, plan!, creation!, content!, benchmark!, connection];
}

function nextFrom(snapshot: Snapshot): Card | null {
  const available = cardsFrom(snapshot).filter(
    (card) =>
      !card.loading &&
      card.tone !== "error" &&
      card.destination !== "connection",
  );
  const ip = available.find((card) => card.destination === "ip");
  const hasNoIpStartingPoint =
    snapshot.profile.status === "success" &&
    snapshot.profile.data.profile === null &&
    snapshot.working.status === "success" &&
    snapshot.working.data.working === null;
  if (hasNoIpStartingPoint && ip) return ip;
  return (
    available.find((card) => card.tone === "attention") ||
    available.find(
      (card) => card.destination === "ip" && card.tone === "idle",
    ) ||
    available.find((card) => card.destination === "creation") ||
    available[0] ||
    null
  );
}

function recentFrom(snapshot: Snapshot): HomeActivity[] {
  const items: HomeActivity[] = [];
  if (snapshot.creations.status === "success") {
    items.push(...snapshot.creations.data.items.map((creation) => ({
      id: `creation-${creation.id}`,
      title: creation.title || "未命名创作",
      kind: creation.format === "article" ? "图文" : "口播稿",
      status: creationStatus[creation.status],
      timestamp: creation.updated_at,
      destination: "creation" as const,
      detail: { kind: "creation" as const, id: creation.id, title: creation.title || "未命名创作", destination: "creation" as const },
    })));
  }
  if (snapshot.reports.status === "success") {
    items.push(...snapshot.reports.data.items.map((report) => ({
      id: `report-${report.id}`,
      title: report.summary.trim().split(/\r?\n/, 1)[0]?.slice(0, 54) || "对标分析报告",
      kind: "对标报告",
      status: report.is_stale ? "依据已过时" : "可用于选题",
      timestamp: report.created_at,
      destination: "benchmarks" as const,
      detail: { kind: "report" as const, report, destination: "benchmarks" as const },
    })));
  }
  if (snapshot.benchmarks.status === "success") {
    items.push(...snapshot.benchmarks.data.items.map((source) => ({
      id: `source-${source.id}`,
      title: source.title || "未命名对标资料",
      kind: source.kind === "account" ? "参考账号" : "参考作品",
      status: source.access_status === "retrieved" || source.access_status === "provided" ? "资料可用" : "待补充内容",
      timestamp: source.updated_at,
      destination: "benchmarks" as const,
      detail: { kind: "source" as const, source, destination: "benchmarks" as const },
    })));
  }
  return items
    .filter((item) => Number.isFinite(Date.parse(item.timestamp)))
    .sort((left, right) => Date.parse(right.timestamp) - Date.parse(left.timestamp))
    .slice(0, 6);
}

function formatActivityTime(value: string) {
  const date = new Date(value);
  const elapsed = Date.now() - date.getTime();
  if (elapsed >= 0 && elapsed < 60_000) return "刚刚";
  if (elapsed >= 0 && elapsed < 3_600_000) return `${Math.floor(elapsed / 60_000)} 分钟前`;
  if (elapsed >= 0 && elapsed < 86_400_000) return `${Math.floor(elapsed / 3_600_000)} 小时前`;
  return new Intl.DateTimeFormat("zh-CN", { month: "numeric", day: "numeric" }).format(date);
}

function readinessFrom(snapshot: Snapshot): ReadinessItem[] {
  const failed = (remote: Remote<unknown>) => remote.status === "error";
  const loading = (remote: Remote<unknown>) => remote.status === "loading";
  const profile = snapshot.profile.status === "success" ? snapshot.profile.data.profile : null;
  const working = snapshot.working.status === "success" ? snapshot.working.data.working : null;
  const plan = snapshot.plan.status === "success" ? snapshot.plan.data.plan : null;
  const reports = snapshot.reports.status === "success" ? snapshot.reports.data.items : [];
  const workspaces = snapshot.workspaces.status === "success" ? snapshot.workspaces.data.items : [];
  return [
    loading(snapshot.profile) || loading(snapshot.working)
      ? { label: "IP 定位", value: "正在读取", state: "loading" }
      : failed(snapshot.profile) || failed(snapshot.working)
      ? { label: "IP 定位", value: "读取失败", state: "error" }
      : profile
        ? { label: "IP 定位", value: "已确认", state: "ready" }
        : working
          ? { label: "IP 定位", value: "草稿待确认", state: "attention" }
          : { label: "IP 定位", value: "尚未建立", state: "idle" },
    loading(snapshot.plan)
      ? { label: "当前计划", value: "正在读取", state: "loading" }
      : failed(snapshot.plan)
      ? { label: "当前计划", value: "读取失败", state: "error" }
      : plan
        ? { label: "当前计划", value: plan.is_stale ? "需要复核" : "已确认", state: plan.is_stale ? "attention" : "ready" }
        : { label: "当前计划", value: "尚未确认", state: "idle" },
    loading(snapshot.reports)
      ? { label: "选题依据", value: "正在读取", state: "loading" }
      : failed(snapshot.reports)
      ? { label: "选题依据", value: "读取失败", state: "error" }
      : reports.filter((report) => !report.is_stale).length
        ? { label: "选题依据", value: `${reports.filter((report) => !report.is_stale).length} 份有效报告`, state: "ready" }
        : reports.length
          ? { label: "选题依据", value: "报告需要更新", state: "attention" }
          : { label: "选题依据", value: "尚无有效报告", state: "idle" },
    loading(snapshot.workspaces)
      ? { label: "内容资料", value: "正在读取", state: "loading" }
      : failed(snapshot.workspaces)
      ? { label: "内容资料", value: "读取失败", state: "error" }
      : workspaces.length
        ? { label: "内容资料", value: `${workspaces.length} 个工作区`, state: "ready" }
        : { label: "内容资料", value: "尚未连接", state: "idle" },
  ];
}

function metricHint(remote: Remote<unknown>, ready: string) {
  if (remote.status === "loading") return "正在读取";
  if (remote.status === "error") return "暂不可用";
  return ready;
}

function searchEntriesFrom(snapshot: Snapshot): WorkbenchSearchEntry[] {
  const entries: WorkbenchSearchEntry[] = cardsFrom(snapshot)
    .filter((card) => !card.loading)
    .map((card) => ({
      id: `module-${card.destination}`,
      kind: "功能",
      title: card.title,
      subtitle: `${card.status} · ${card.description}`,
      destination: card.target || card.destination,
    }));
  if (snapshot.profile.status === "success" && snapshot.profile.data.profile) {
    const profile = snapshot.profile.data.profile;
    entries.push({ id: `profile-${profile.version}`, kind: "IP 定位", title: profile.fields.display_name || "我的 IP", subtitle: profile.fields.positioning || "查看正式 IP 档案", destination: "ip", detail: { kind: "profile", profile, destination: "ip" } });
  }
  if (snapshot.plan.status === "success" && snapshot.plan.data.plan) {
    const plan = snapshot.plan.data.plan;
    entries.push({ id: `plan-${plan.version}`, kind: "计划", title: plan.fields.objective || "当前计划", subtitle: plan.is_stale ? "定位变化后需要复核" : "查看目标与发布节奏", destination: "plan", detail: { kind: "plan", plan, destination: "plan" } });
  }
  if (snapshot.creations.status === "success") {
    entries.push(...snapshot.creations.data.items.map((creation) => ({ id: `search-creation-${creation.id}`, kind: creation.format === "article" ? "图文" : "口播稿", title: creation.title || "未命名创作", subtitle: creationStatus[creation.status], destination: "creation" as const, detail: { kind: "creation" as const, id: creation.id, title: creation.title || "未命名创作", destination: "creation" as const } })));
  }
  if (snapshot.reports.status === "success") {
    entries.push(...snapshot.reports.data.items.map((report) => ({ id: `search-report-${report.id}`, kind: "对标报告", title: report.summary.trim().split(/\r?\n/, 1)[0]?.slice(0, 72) || "对标分析报告", subtitle: report.is_stale ? "依据已过时" : "可用于选题", destination: "benchmarks" as const, detail: { kind: "report" as const, report, destination: "benchmarks" as const } })));
  }
  if (snapshot.benchmarks.status === "success") {
    entries.push(...snapshot.benchmarks.data.items.map((source) => ({ id: `search-source-${source.id}`, kind: source.kind === "account" ? "参考账号" : "参考作品", title: source.title || "未命名对标资料", subtitle: source.access_status === "retrieved" || source.access_status === "provided" ? "资料可用" : "待补充内容", destination: "benchmarks" as const, detail: { kind: "source" as const, source, destination: "benchmarks" as const } })));
  }
  if (snapshot.workspaces.status === "success") {
    entries.push(...snapshot.workspaces.data.items.map((workspace) => ({ id: `search-workspace-${workspace.id}`, kind: "内容工作区", title: workspace.name, subtitle: workspace.root_path, destination: "content" as const, detail: { kind: "workspace" as const, workspace, destination: "content" as const } })));
  }
  return entries;
}

function pipelineFrom(snapshot: Snapshot): CreationPipelineStage[] {
  const profileLoading = snapshot.profile.status === "loading" || snapshot.working.status === "loading";
  const profileError = snapshot.profile.status === "error" || snapshot.working.status === "error";
  const profile = snapshot.profile.status === "success" ? snapshot.profile.data.profile : null;
  const working = snapshot.working.status === "success" ? snapshot.working.data.working : null;
  const reports = snapshot.reports.status === "success" ? snapshot.reports.data.items : null;
  const sources = snapshot.benchmarks.status === "success" ? snapshot.benchmarks.data.items : null;
  const creations = snapshot.creations.status === "success" ? snapshot.creations.data.items : null;
  const validReports = reports?.filter((report) => !report.is_stale && !!profile && report.profile_version === profile.version) ?? [];
  const waitingTopics = creations?.filter((item) => item.status === "awaiting_topics").length ?? 0;
  const waitingSelection = creations?.filter((item) => item.status === "awaiting_selection").length ?? 0;
  const waitingDraft = creations?.filter((item) => item.status === "awaiting_draft").length ?? 0;
  const drafts = creations?.filter((item) => item.status === "draft").length ?? 0;
  const approved = creations?.filter((item) => item.status === "approved").length ?? 0;
  const progressedPastTopics = creations?.some((item) => ["awaiting_draft", "draft", "approved"].includes(item.status)) ?? false;

  return [
    {
      id: "profile",
      label: "定位",
      value: profileLoading ? "读取中" : profileError ? "读取失败" : profile ? "已确认" : working ? "待确认" : "未建立",
      detail: profile ? "已保存正式档案" : working ? "继续完善工作草稿" : "先建立 IP 定位",
      state: profileLoading ? "loading" : profileError ? "error" : profile ? "ready" : working ? "attention" : "pending",
      destination: "ip",
    },
    {
      id: "benchmark",
      label: "对标",
      value: snapshot.reports.status === "loading" || snapshot.benchmarks.status === "loading" ? "读取中" : snapshot.reports.status === "error" || snapshot.benchmarks.status === "error" ? "读取失败" : validReports.length ? `${validReports.length} 份报告` : sources?.length ? `${sources.length} 条资料` : "待开始",
      detail: validReports.length ? "已有可用选题依据" : sources?.length ? "继续补充并形成报告" : "添加参考账号或作品",
      state: snapshot.reports.status === "loading" || snapshot.benchmarks.status === "loading" ? "loading" : snapshot.reports.status === "error" || snapshot.benchmarks.status === "error" ? "error" : validReports.length ? "ready" : sources?.length ? "attention" : "pending",
      destination: "benchmarks",
    },
    {
      id: "topics",
      label: "选题",
      value: snapshot.creations.status === "loading" ? "读取中" : snapshot.creations.status === "error" ? "读取失败" : waitingSelection ? `${waitingSelection} 项待选` : waitingTopics ? `${waitingTopics} 项等待中` : progressedPastTopics ? "已推进" : "待开始",
      detail: waitingSelection ? "需要你选择方向" : waitingTopics ? "等待 WorkBuddy 返回" : progressedPastTopics ? "已有选题进入写稿" : "从报告或明确主题开始",
      state: snapshot.creations.status === "loading" ? "loading" : snapshot.creations.status === "error" ? "error" : waitingSelection ? "attention" : waitingTopics ? "active" : progressedPastTopics ? "ready" : "pending",
      destination: "creation",
    },
    {
      id: "draft",
      label: "写稿",
      value: snapshot.creations.status === "loading" ? "读取中" : snapshot.creations.status === "error" ? "读取失败" : drafts ? `${drafts} 份待审` : waitingDraft ? `${waitingDraft} 项等待中` : approved ? "已完成" : "待开始",
      detail: drafts ? "审阅并确认当前稿件" : waitingDraft ? "等待 WorkBuddy 返回" : approved ? "已有稿件通过确认" : "选题确认后进入写稿",
      state: snapshot.creations.status === "loading" ? "loading" : snapshot.creations.status === "error" ? "error" : drafts ? "attention" : waitingDraft ? "active" : approved ? "ready" : "pending",
      destination: "creation",
    },
    {
      id: "approved",
      label: "成稿",
      value: snapshot.creations.status === "loading" ? "读取中" : snapshot.creations.status === "error" ? "读取失败" : approved ? `${approved} 份确认` : "尚无成稿",
      detail: approved ? "可继续数字人或发布制作" : "确认稿件后进入制作",
      state: snapshot.creations.status === "loading" ? "loading" : snapshot.creations.status === "error" ? "error" : approved ? "ready" : "pending",
      destination: "creation",
    },
  ];
}

export default function WorkbenchHome({ active, onAuthError, onNavigate, onOpenCreation, onStudio }: {
  onStudio?: () => void;
  active: boolean;
  onAuthError: (error: unknown) => void;
  onNavigate: (destination: WorkbenchDestination) => void;
  onOpenCreation: (creationId: string) => void;
}) {
  const [snapshot, setSnapshot] = useState<Snapshot>(pendingSnapshot);
  const [loading, setLoading] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const [failedCount, setFailedCount] = useState(0);
  const [nextCard, setNextCard] = useState<Card | null>(null);
  const [searchOpen, setSearchOpen] = useState(false);
  const [detail, setDetail] = useState<WorkbenchDetailTarget | null>(null);
  const request = useRef(0);
  const loadingRef = useRef<number | null>(null);
  const authHandler = useRef(onAuthError);
  authHandler.current = onAuthError;
  const startDirectCreation = useCallback(() => {
    window.dispatchEvent(new CustomEvent("superip:direct-creation"));
    onNavigate("creation");
  }, [onNavigate]);

  const load = useCallback(async () => {
    if (loadingRef.current !== null) return;
    const ticket = ++request.current;
    loadingRef.current = ticket;
    setLoading(true);
    let failures = 0;
    async function read<Key extends keyof Snapshot>(key: Key, response: Promise<RemoteData<Snapshot[Key]>>) {
      try {
        const data = await response;
        if (ticket !== request.current) return;
        setSnapshot((current) => ({ ...current, [key]: { status: "success", data } }));
      } catch (failure) {
        if (ticket !== request.current) return;
        if (failure instanceof ApiError && isAuthenticationError(failure)) {
          request.current++;
          setLoading(false);
          authHandler.current(failure);
          return;
        }
        failures++;
        setSnapshot((current) => ({ ...current, [key]: { status: "error", message: failure instanceof Error ? failure.message : "暂时无法读取，请重试。" } }));
      }
    }
    try {
      await Promise.all([
        read("profile", api<IpProfileResponse>("/ip/profile")),
        read("working", api<{ working: IpWorking | null }>("/ip/working")),
        read("reports", api<{ items: BenchmarkReport[] }>("/benchmarks/reports")),
        read("plan", api<OperatingPlanResponse>("/creator/plan")),
        read("creations", api<{ items: CreationListItem[] }>("/creations")),
        read("workspaces", api<{ items: Workspace[] }>("/workspaces")),
        read("benchmarks", api<{ items: BenchmarkSource[] }>("/benchmarks")),
      ]);
      if (ticket !== request.current) return;
      setFailedCount(failures);
      setUpdatedAt(new Date());
    } finally {
      if (loadingRef.current === ticket) loadingRef.current = null;
      if (ticket === request.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!active) return;
    void load();
    const refreshWhenVisible = () => {
      if (document.visibilityState === "visible") void load();
    };
    const timer = window.setInterval(refreshWhenVisible, 60_000);
    window.addEventListener("focus", refreshWhenVisible);
    document.addEventListener("visibilitychange", refreshWhenVisible);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", refreshWhenVisible);
      document.removeEventListener("visibilitychange", refreshWhenVisible);
      request.current++;
      loadingRef.current = null;
    };
  }, [active, load]);

  useEffect(() => {
    if (loading) return;
    setNextCard(nextFrom(snapshot));
  }, [loading, snapshot]);

  useEffect(() => {
    if (!active) return;
    const openSearch = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLocaleLowerCase("en-US") === "k") {
        event.preventDefault();
        setSearchOpen(true);
      }
    };
    window.addEventListener("keydown", openSearch);
    return () => window.removeEventListener("keydown", openSearch);
  }, [active]);

  const profile = snapshot.profile.status === "success" ? snapshot.profile.data.profile : null;
  const reports = snapshot.reports.status === "success" ? snapshot.reports.data.items : null;
  const creations = snapshot.creations.status === "success" ? snapshot.creations.data.items : null;
  const workspaces = snapshot.workspaces.status === "success" ? snapshot.workspaces.data.items : null;
  const benchmarks = snapshot.benchmarks.status === "success" ? snapshot.benchmarks.data.items : null;
  const recent = recentFrom(snapshot);
  const readiness = readinessFrom(snapshot);
  const searchEntries = useMemo(() => searchEntriesFrom(snapshot), [snapshot]);
  const pipeline = useMemo(() => pipelineFrom(snapshot), [snapshot]);
  const selectSearchEntry = useCallback((entry: WorkbenchSearchEntry) => {
    setSearchOpen(false);
    if (entry.detail) setDetail(entry.detail);
    else onNavigate(entry.destination);
  }, [onNavigate]);
  const openActivity = useCallback((item: HomeActivity) => {
    if (item.detail) setDetail(item.detail);
    else onNavigate(item.destination);
  }, [onNavigate]);
  const guideTitle = nextCard
    ? nextCard.destination === "ip" && nextCard.status === "从认识你开始"
      ? "从认识你的业务开始"
      : nextCard.status
    : loading ? "正在整理你的工作进度" : "查看你的工作进度";
  const recentUnavailable = [snapshot.creations, snapshot.reports, snapshot.benchmarks]
    .some((remote) => remote.status === "error");
  const featuredCreation = nextCard?.destination === "creation" && !nextCard.target
    ? [...(creations || [])].sort((a, b) => {
      const priority = { awaiting_selection: 0, draft: 1, awaiting_topics: 2, awaiting_draft: 2, approved: 3 };
      return priority[a.status] - priority[b.status] || b.updated_at.localeCompare(a.updated_at);
    })[0]
    : undefined;
  const featuredAction = featuredCreation
    ? featuredCreation.status === "draft" ? "继续写稿" : featuredCreation.status === "approved" ? "查看确认稿件" : "继续创作任务"
    : nextCard?.action;
  const spaceLinks = [
    { destination: "ip" as const, icon: "identity" as const, label: "我的 IP", value: profile?.fields.display_name || "你的创作起点" },
    { destination: "benchmarks" as const, icon: "benchmark" as const, label: "对标资料", value: benchmarks ? `${benchmarks.length} 条参考资料` : "整理创作依据" },
    { destination: "content" as const, icon: "content" as const, label: "内容中心", value: "让每次创作有迹可循" },
  ];

  return (
    <section className="workbench-home unified-home home-creation-space" aria-label="工作台总览">
      <header className="unified-home-heading">
        <div>
          <h1>工作台总览</h1>
          <p>{profile?.fields.display_name || "你的创作空间"}{profile?.fields.display_name ? " · 从想法到作品" : " · 从这里继续"}</p>
        </div>
        <button className="secondary unified-home-refresh" type="button" onClick={() => void load()} disabled={loading}>
          <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M16 8a6 6 0 1 0-.4 5M16 3v5h-5" strokeLinecap="round" strokeLinejoin="round"/></svg>
          {loading ? "正在刷新…" : "刷新进度"}
        </button>
      </header>
      <div className={"home-creation-hero"+(onStudio ? " with-studio" : "")}>
        <section className="home-visual" aria-label={onStudio ? "AI 传媒总部" : undefined} aria-labelledby={onStudio ? undefined : "home-visual-title"}>
          {onStudio ? <Suspense fallback={<button type="button" className="primary" onClick={onStudio}>打开 AI 传媒总部</button>}>
            <HomeStudio onOpen={onStudio} />
          </Suspense> : <>
          <div className="home-visual-copy">
            <p className="home-visual-eyebrow">专注表达，持续创作</p>
            <h2 id="home-visual-title">把想法，<br />变成<span>有影响力的内容。</span></h2>
            <p className="home-visual-intro">从你的业务出发，让下一篇内容更进一步。</p>
          </div>
          <img className="home-creation-sculpture" src="./design/home-creation-sculpture-v2.webp" alt="" width="600" height="500" decoding="async" fetchPriority="high" />
          <HomeCreationMotion active={active} />
          </>}
          <nav className="home-space-links" aria-label="创作空间快捷入口">
            {spaceLinks.map((link) => (
              <button key={link.destination} type="button" className={`home-space-link home-space-link-${link.destination}`} onClick={() => onNavigate(link.destination)}>
                <span className="home-space-link-icon"><StudioIcon name={link.icon} /></span>
                <span><strong>{link.label}</strong><small>{link.value}</small></span>
              </button>
            ))}
          </nav>
        </section>
      <section className="unified-home-guide" aria-labelledby="unified-home-guide-title">
        <div className="unified-home-guide-copy">
          <p className="home-guide-eyebrow">{featuredCreation ? "继续创作" : "下一步，从这里开始"}</p>
          <h2 id="unified-home-guide-title">{featuredCreation?.title || guideTitle}</h2>
          {featuredCreation && <p className="home-guide-meta"><span>{featuredCreation.format === "article" ? "图文稿" : "口播稿"}</span><span>{creationStatus[featuredCreation.status]}</span>{featuredCreation.is_context_stale && <span>创作依据有更新</span>}</p>}
          <span className="home-guide-divider" aria-hidden="true" />
          <p>{nextCard?.description || (loading ? "正在获取你的定位、计划和创作状态。" : "查看下方功能与进度，或刷新后继续已有工作。")}</p>
          <div className="unified-home-guide-actions">
            <button className="primary" type="button" onClick={() => featuredCreation ? onOpenCreation(featuredCreation.id) : nextCard && onNavigate(nextCard.target || nextCard.destination)} disabled={!nextCard}>
              {featuredAction || (loading ? "正在同步进度…" : "请选择下方任务")}
              <span aria-hidden="true">→</span>
            </button>
            <button className="secondary" type="button" onClick={startDirectCreation}>
              <StudioIcon name="create" />已有主题，直接写稿
            </button>
          </div>
        </div>
      </section>
      </div>
        <section className="home-detail-panel home-recent-panel" aria-labelledby="home-recent-title">
          <div className="home-detail-head">
            <div><h2 id="home-recent-title">最近工作</h2></div>
            <small>来自创作与对标资料</small>
          </div>
          <div className="home-recent-list">
            {recent.length ? recent.map((item) => (
              <button key={item.id} type="button" className="home-recent-item" onClick={() => openActivity(item)}>
                <span className="unified-home-activity-icon"><StudioIcon name={item.destination === "creation" ? "create" : "benchmark"} /></span>
                <span className="home-recent-copy"><strong>{item.title}</strong><small>{item.kind} · {item.status}</small></span>
                <time dateTime={item.timestamp}>{formatActivityTime(item.timestamp)}</time>
                <span className="unified-home-activity-action">{item.destination === "creation" ? ["稿件待确认", "稿件已确认"].includes(item.status) ? "查看稿件" : "查看任务" : "查看资料"}<span aria-hidden="true">›</span></span>
              </button>
            )) : <div className="home-detail-empty">{loading ? "正在整理最近动态…" : recentUnavailable ? "最近工作暂时无法读取，请刷新进度重试。" : "添加对标或开始创作后，最近进展会出现在这里。"}</div>}
          </div>
        </section>
      <div className="workbench-sectionbar">
        <h2>功能与进度</h2>
        <button type="button" className="home-search-trigger" onClick={() => setSearchOpen(true)}>
          <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="6.5" /><path d="m16 16 4 4" /></svg>
          搜索创作内容 <kbd>Ctrl K</kbd>
        </button>
      </div>
      <div className="workbench-grid" aria-busy={loading}>
        {cardsFrom(snapshot).map((card) => (
          <button
            key={card.destination}
            type="button"
            className={`workbench-card${card.loading ? " is-loading" : ""}`}
            data-tone={card.tone}
            disabled={card.loading}
            aria-label={`${card.title}，${card.status}，${card.action}`}
            title={card.description}
            onClick={() => card.tone === "error" ? void load() : onNavigate(card.target || card.destination)}
          >
            <span className="workbench-card-head">
              <span className="workbench-card-icon"><StudioIcon name={card.icon} /></span>
              <span className="unified-home-card-heading">
                <span className="workbench-card-title">{card.title}</span>
                <span className="workbench-card-status">{card.status}</span>
              </span>
            </span>
            <span className="workbench-card-description">{card.description}</span>
            <span className="workbench-card-action">{card.action}<span aria-hidden="true">→</span></span>
          </button>
        ))}
      </div>
      <details className="home-progress-details">
        <summary>查看全部进度与数据</summary>
      <section className="home-metric-strip" aria-label="创作数据概览">
        <MetricStat label="IP 定位" value={snapshot.profile.status === "success" ? profile ? "已确认" : "未确认" : null} hint={metricHint(snapshot.profile, "用于选题与创作")} loading={snapshot.profile.status === "loading"} onClick={() => onNavigate("ip")} />
        <MetricStat label="对标资料" value={benchmarks?.length ?? null} hint={metricHint(snapshot.benchmarks, "账号与作品")} loading={snapshot.benchmarks.status === "loading"} onClick={() => onNavigate("benchmarks")} />
        <MetricStat label="有效报告" value={reports?.filter((report) => !report.is_stale).length ?? null} hint={metricHint(snapshot.reports, "可用于选题")} accent loading={snapshot.reports.status === "loading"} onClick={() => onNavigate("benchmarks")} />
        <MetricStat label="创作任务" value={creations?.length ?? null} hint={metricHint(snapshot.creations, "近期全部任务")} loading={snapshot.creations.status === "loading"} onClick={() => onNavigate("creation")} />
        <MetricStat label="确认稿件" value={creations?.filter((creation) => creation.status === "approved").length ?? null} hint={metricHint(snapshot.creations, "可继续制作")} accent loading={snapshot.creations.status === "loading"} onClick={() => onNavigate("creation")} />
        <MetricStat label="内容工作区" value={workspaces?.length ?? null} hint={metricHint(snapshot.workspaces, "本地资料来源")} loading={snapshot.workspaces.status === "loading"} onClick={() => onNavigate("content")} />
      </section>
      <CreationPipeline stages={pipeline} onSelect={(stage) => onNavigate(stage.destination)} />
        <aside className="home-detail-panel" aria-labelledby="home-readiness-title">
          <div className="home-detail-head">
            <div><h2 id="home-readiness-title">创作资料状态</h2></div>
          </div>
          <div className="home-readiness-list">
            {readiness.map((item) => (
              <div className="home-readiness-item" key={item.label} data-state={item.state}>
                <span className="home-readiness-dot" />
                <span>{item.label}</span>
                <strong>{item.value}</strong>
              </div>
            ))}
          </div>
        </aside>
      </details>
      <p className="workbench-updated" role="status">
        {loading ? "正在读取最新进度…" : updatedAt
          ? `${failedCount === 7 ? "本次读取未成功" : failedCount ? "部分进度已更新，读取失败的卡片可点击重试" : "进度已更新"} · ${updatedAt.toLocaleTimeString("zh-CN", { hour12: false })}`
          : "进入工作台后自动读取最新进度。"}
      </p>
      <WorkbenchSearch open={searchOpen} entries={searchEntries} onClose={() => setSearchOpen(false)} onSelect={selectSearchEntry} />
      <WorkbenchDetailDrawer target={detail} onClose={() => setDetail(null)} onNavigate={onNavigate} onOpenCreation={onOpenCreation} onError={onAuthError} />
    </section>
  );
}
