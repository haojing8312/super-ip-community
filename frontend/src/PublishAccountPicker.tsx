import { useId, useMemo, useState } from "react";
import "./publish-account-picker.css";

export type PublishPickerAccount = {
  id: string;
  platform: string;
  nickname: string;
  avatar?: string;
  group?: string;
  selectable: boolean;
  status: string;
  reason?: string;
};

export type PublishPickerPlatform = {
  id: string;
  name: string;
  video_supported: boolean;
  reason?: string;
};

export type PublishAccountPickerProps = {
  accounts: PublishPickerAccount[];
  platforms: PublishPickerPlatform[];
  selected: string[];
  onSelectionChange: (keys: string[]) => void;
  loading: boolean;
};

const keyFor = (account: PublishPickerAccount) => `${account.platform}\u0000${account.id}`;
const MAX_SELECTED = 20;
const names: Record<string, string> = {
  douyin: "抖音", xhs: "小红书", wxSph: "视频号", bilibili: "B站", kuaishou: "快手",
  xiaohongshu: "小红书", wechat_channels: "视频号",
};

function avatarUrl(value?: string): string {
  if (!value) return "";
  try {
    const url = new URL(value);
    return ["https:", "http:"].includes(url.protocol) && !url.username && !url.password ? url.href : "";
  } catch { return ""; }
}

function AccountAvatar({ account }: { account: PublishPickerAccount }) {
  const [failedUrl, setFailedUrl] = useState("");
  const url = avatarUrl(account.avatar);
  const initial = Array.from(account.nickname || account.id)[0] || "账";
  return <span className="publish-picker-avatar" aria-hidden="true">
    {url && url !== failedUrl
      ? <img src={url} alt="" loading="lazy" referrerPolicy="no-referrer" onError={() => setFailedUrl(url)} />
      : <span>{initial}</span>}
  </span>;
}

/** Controlled selection; changing a filter never changes the selected accounts. */
export default function PublishAccountPicker({ accounts, platforms, selected, onSelectionChange, loading }: PublishAccountPickerProps) {
  const [platformFilter, setPlatformFilter] = useState("");
  const [groupFilter, setGroupFilter] = useState("");
  const [search, setSearch] = useState("");
  const id = useId();
  const selectedSet = useMemo(() => new Set(selected), [selected]);
  const platformMap = useMemo(() => new Map(platforms.map(platform => [platform.id, platform])), [platforms]);
  const platformName = (platform: string) => platformMap.get(platform)?.name || names[platform] || platform;
  const eligible = (account: PublishPickerAccount) => account.selectable && platformMap.get(account.platform)?.video_supported === true;
  const counts = useMemo(() => {
    const result = new Map<string, number>();
    accounts.forEach(account => result.set(account.platform, (result.get(account.platform) || 0) + 1));
    return result;
  }, [accounts]);
  const platformIds = useMemo(() => Array.from(new Set([
    ...platforms.filter(platform => platform.video_supported || counts.has(platform.id)).map(platform => platform.id),
    ...counts.keys(),
  ])), [platforms, counts]);
  const groups = useMemo(() => Array.from(new Set(accounts.map(account => account.group).filter((group): group is string => !!group))).sort((a, b) => a.localeCompare(b, "zh-CN")), [accounts]);
  const hasUngrouped = accounts.some(account => !account.group);
  const effectivePlatform = platformIds.includes(platformFilter) ? platformFilter : "";
  const effectiveGroup = groups.some(group => JSON.stringify(group) === groupFilter) || (groupFilter === "null" && hasUngrouped) ? groupFilter : "";
  const query = search.trim().toLocaleLowerCase();
  const visible = accounts.filter(account =>
    (!effectivePlatform || account.platform === effectivePlatform)
    && (!effectiveGroup || (effectiveGroup === "null" ? !account.group : JSON.stringify(account.group) === effectiveGroup))
    && (!query || `${account.nickname} ${account.id} ${platformName(account.platform)} ${account.group || ""}`.toLocaleLowerCase().includes(query)));
  const visibleEligible = visible.filter(eligible);
  const allVisibleSelected = visibleEligible.length > 0 && visibleEligible.every(account => selectedSet.has(keyFor(account)));
  const selectionFull = selectedSet.size >= MAX_SELECTED;
  const selectAllExceedsLimit = !allVisibleSelected && selectedSet.size + visibleEligible.filter(account => !selectedSet.has(keyFor(account))).length > MAX_SELECTED;
  const hiddenSelectedCount = selectedSet.size - visible.filter(account => selectedSet.has(keyFor(account))).length;
  const unavailableSelectedCount = accounts.filter(account => selectedSet.has(keyFor(account)) && !eligible(account)).length;
  const filtered = !!(effectivePlatform || effectiveGroup || query);

  const toggleAccount = (account: PublishPickerAccount) => {
    if (loading) return;
    const key = keyFor(account);
    if (selectedSet.has(key)) onSelectionChange(selected.filter(item => item !== key));
    else if (eligible(account) && !selectionFull) onSelectionChange([...selected, key]);
  };
  const toggleVisible = () => {
    if (loading || !visibleEligible.length || selectAllExceedsLimit) return;
    const keys = new Set(visibleEligible.map(keyFor));
    onSelectionChange(allVisibleSelected
      ? selected.filter(key => !keys.has(key))
      : Array.from(new Set([...selected, ...keys])));
  };
  const resetFilters = () => { setPlatformFilter(""); setGroupFilter(""); setSearch(""); };

  return <div className="publish-account-picker" aria-busy={loading}>
    <div className="publish-picker-platforms" role="group" aria-label="按平台筛选账号">
      <button type="button" className={!effectivePlatform ? "is-active" : ""} aria-pressed={!effectivePlatform} onClick={() => setPlatformFilter("")}>
        全部 <span>{accounts.length}</span>
      </button>
      {platformIds.map(platform => <button key={platform} type="button" className={effectivePlatform === platform ? "is-active" : ""} aria-pressed={effectivePlatform === platform} onClick={() => setPlatformFilter(platform)}>
        {platformName(platform)} <span>{counts.get(platform) || 0}</span>
      </button>)}
    </div>

    <div className="publish-picker-filters">
      <label className="publish-picker-search">
        <svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><circle cx="8.6" cy="8.6" r="5.6" /><path d="m13 13 4 4" /></svg>
        <input type="search" aria-label="搜索账号" placeholder="搜索账号" value={search} onChange={event => setSearch(event.target.value)} />
      </label>
      {groups.length > 0 && <select aria-label="账号分组" value={effectiveGroup} onChange={event => setGroupFilter(event.target.value)}>
        <option value="">全部分组</option>
        {groups.map(group => <option key={group} value={JSON.stringify(group)}>{group}</option>)}
        {hasUngrouped && <option value="null">未分组</option>}
      </select>}
    </div>

    <div className="publish-picker-selection">
      <button type="button" className="publish-picker-select-all" aria-pressed={allVisibleSelected} aria-describedby={selectAllExceedsLimit ? `${id}-limit` : undefined} disabled={loading || !visibleEligible.length || selectAllExceedsLimit} onClick={toggleVisible}>
        <span className={`publish-picker-check ${allVisibleSelected ? "is-checked" : ""}`} aria-hidden="true">{allVisibleSelected ? "✓" : ""}</span>
        {allVisibleSelected ? "取消当前全选" : "全选当前账号"}
      </button>
      <span className="publish-picker-count" role="status" aria-live="polite">已选 <strong>{selectedSet.size}</strong> / {MAX_SELECTED} 个</span>
      <button type="button" className="publish-picker-clear" disabled={loading || !selectedSet.size} onClick={() => onSelectionChange([])}>清空已选</button>
    </div>

    {loading && !accounts.length ? <div className="publish-picker-empty" role="status"><span className="publish-picker-loading" aria-hidden="true" />正在读取账号…</div>
      : !visible.length ? <div className="publish-picker-empty">
        <strong>{accounts.length ? "没有找到匹配的账号" : "还没有可选账号"}</strong>
        <p>{accounts.length ? "试试其他账号名称、平台或分组。" : "添加平台账号后，即可在这里选择。"}</p>
        {filtered && <button type="button" onClick={resetFilters}>清除筛选</button>}
      </div>
      : <div className="publish-picker-list" role="group" aria-label="发布账号">
        {visible.map((account, index) => {
          const key = keyFor(account);
          const checked = selectedSet.has(key);
          const available = eligible(account);
          const limited = !checked && available && selectionFull;
          const reason = account.reason || platformMap.get(account.platform)?.reason || "账号暂不可用，请到账号管理检查。";
          const reasonId = `${id}-reason-${index}`;
          return <label key={key} className={`publish-picker-account${checked ? " is-selected" : ""}${!available || limited ? " is-unavailable" : ""}`}>
            <input type="checkbox" checked={checked} disabled={loading || limited || (!available && !checked)} onChange={() => toggleAccount(account)} aria-label={`${platformName(account.platform)} · ${account.nickname || account.id}`} aria-describedby={!available ? reasonId : limited ? `${id}-limit` : undefined} />
            <AccountAvatar account={account} />
            <span className="publish-picker-account-copy">
              <strong title={account.nickname || account.id}>{account.nickname || account.id}</strong>
              <span className="publish-picker-account-meta">{platformName(account.platform)}{account.group && <><span aria-hidden="true"> · </span>{account.group}</>}</span>
              {!available && <span className="publish-picker-account-reason" id={reasonId}>{reason}</span>}
            </span>
            {checked && <span className="publish-picker-selected-mark" aria-hidden="true">✓</span>}
          </label>;
        })}
      </div>}

    {!loading && accounts.length > 0 && <div className="publish-picker-footer">
      <span>显示 {visible.length} / {accounts.length} 个账号{hiddenSelectedCount > 0 && `，另有 ${hiddenSelectedCount} 个已选账号不在当前筛选中`}</span>
      {(selectionFull || selectAllExceedsLimit) && <span id={`${id}-limit`} className="publish-picker-warning">{selectionFull ? `单次最多选择 ${MAX_SELECTED} 个账号，取消已选后可更换。` : "当前结果超过剩余可选数量，请逐个选择或缩小筛选范围。"}</span>}
      {unavailableSelectedCount > 0 && <span className="publish-picker-warning" role="status">{unavailableSelectedCount} 个已选账号暂不可用，请处理或取消选择。</span>}
    </div>}
    {loading && accounts.length > 0 && <span className="publish-picker-footer" role="status">正在更新账号…</span>}
  </div>;
}
