type Event = { first_at?: string; last_at?: string; repeat_count?: number; at: string; id?: string; event: string; status?: number; duration_ms?: number; request_id?: string; operation?: string; code?: string; version?: string; resource?: string; line?: number; column?: number };
const key = "superip.support.events.v1";
const events = new Set(["http_failure", "connection_failure", "javascript_error", "unhandled_rejection", "read_recovered"]);
const operations = new Set(["workflow_assets", "workflow_effects", "workflow_presets", "workflow_publishing", "workflow_scripts", "workflow_script",
  "workflow_source", "workflow_estimate", "workflow_estimate_read", "workflow_estimate_cancel", "workflow_create", "workflow_preflight", "workflow_resume", "workflow_approve"]);
const moduleOperations: Record<string, string> = { media: 'media_request', production: 'production_request', 'ai-edit': 'editing_request',
  'cloud-media': 'cloud_request', publishing: 'publishing_request', 'video-copy': 'writing_request', learning: 'learning_request',
  'voice-management': 'voice_request', 'voice-synthesis': 'voice_request', settings: 'settings_request', setup: 'setup_request',
  'customer-service': 'customer_request', 'customer-native': 'customer_request', remix: 'remix_request', 'video-downloads': 'download_request' };
Object.values(moduleOperations).forEach(operation => operations.add(operation));
const codes = new Set(["template_catalog_timeout", "request_timeout", "invalid_response", "invalid_session", "submission_uncertain", "submission_in_progress", "request_cancelled", "request_failed", "service_unavailable", "control_unavailable", "invalid_request", "invalid_field", "required_field", "unauthorized", "forbidden", "not_found", "account_disabled",
  "publishing_options_timeout", "publishing_account_check_timeout", "platform_login_required", "browser_account_in_use", "browser_account_busy", "account_mismatch", "account_profile_exists", "browser_start_failed", "browser_start_timeout", "session_changed", "publishing_accounts_required", "publishing_accounts_duplicate", "publication_time_required", "publication_time_invalid", "publication_time_offset_required", "publication_time_not_allowed",
  "publication_timezone_required", "publication_timezone_invalid", "source_incomplete", "length_required", "duplicate_edit_effects", "primary_edit_required", "edit_effect_required",
  "authorization_budget_invalid", "authorization_expiry_invalid", "fee_points_invalid", "estimate_expired", "estimate_scope_changed", "estimate_used", "estimate_not_found", "insufficient_points"]);
const versionPattern = /^\d{1,4}\.\d{1,4}\.\d{1,4}(?:-[a-zA-Z0-9.-]{1,40})?$/;

/** Fixed operation names only: never retain URLs, query strings or business IDs. */
export function apiFailureDiagnostic(path: string, code?: unknown, version?: unknown): Pick<Event, "operation" | "code" | "version"> {
  const route = path.split("?", 1)[0];
  const exact: Record<string, string> = { "/production/assets": "workflow_assets", "/production/edit-effects": "workflow_effects", "/production/presets": "workflow_presets",
    "/publishing/catalog": "workflow_publishing", "/creations": "workflow_scripts", "/production/runs/automation/source": "workflow_source",
    "/production/runs/automation/estimate": "workflow_estimate", "/production/runs/automation": "workflow_create", "/production/runs/automation/preflight": "workflow_preflight" };
  let operation = exact[route];
  if (!operation && /^\/creations\/[^/]+$/.test(route)) operation = "workflow_script";
  if (!operation && /^\/production\/runs\/automation\/estimates\/[^/]+$/.test(route)) operation = "workflow_estimate_read";
  if (!operation && /^\/production\/runs\/automation\/estimates\/[^/]+\/cancel$/.test(route)) operation = "workflow_estimate_cancel";
  if (!operation && /^\/production\/runs\/automation\/[^/]+\/resume$/.test(route)) operation = "workflow_resume";
  if (!operation && /^\/production\/runs\/automation\/[^/]+\/approve$/.test(route)) operation = "workflow_approve";
  if (!operation) operation = moduleOperations[route.split('/')[1]];
  return { ...(operation ? { operation } : {}), code: typeof code === "string" && codes.has(code) ? code : "request_failed",
    ...(typeof version === "string" && versionPattern.test(version) ? { version } : {}) };
}

function safeEvent(item: unknown): Event | null {
  if (!item || typeof item !== "object") return null;
  const value = item as Event;
  if (typeof value.at !== "string" || !/^\d{4}-\d\d-\d\dT[\d:.]+Z$/.test(value.at) || !events.has(value.event)) return null;
  return { at: value.at, event: value.event,
    ...(/^\d{4}-\d\d-\d\dT[\d:.]+Z$/.test(value.first_at || "") ? { first_at: value.first_at } : {}),
    ...(/^\d{4}-\d\d-\d\dT[\d:.]+Z$/.test(value.last_at || "") ? { last_at: value.last_at } : {}),
    ...(Number.isSafeInteger(value.repeat_count) && value.repeat_count! > 0 ? { repeat_count: value.repeat_count } : {}),
    ...(/^[A-Za-z0-9_-]{1,100}\.js$/.test(value.resource || '') ? { resource: value.resource,
      ...(Number.isInteger(value.line) && value.line! > 0 && value.line! <= 10000000 ? { line: value.line } : {}),
      ...(Number.isInteger(value.column) && value.column! > 0 && value.column! <= 10000000 ? { column: value.column } : {}) } : {}),
    ...(/^[a-f0-9]{32}$/.test(value.id || '') ? { id: value.id } : {}),
    ...(Number.isFinite(value.status) ? { status: value.status } : {}),
    ...(Number.isFinite(value.duration_ms) ? { duration_ms: value.duration_ms } : {}),
    ...(/^[a-f0-9]{32}$/.test(value.request_id || "") ? { request_id: value.request_id } : {}),
    ...(operations.has(value.operation || "") ? { operation: value.operation } : {}),
    ...(codes.has(value.code || "") ? { code: value.code } : {}),
    ...(typeof value.version === "string" && versionPattern.test(value.version) ? { version: value.version } : {}) };
}
export function browserDiagnostics(): Event[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(key) || "[]");
    if (!Array.isArray(value)) return [];
    return value.slice(-100).map(safeEvent).filter((item): item is Event => item !== null);
  } catch { return []; }
}
export function recordBrowserFailure(event: Event["event"], fields: Omit<Event, "at" | "event"> = {}) {
  try { const id = typeof crypto !== 'undefined' && crypto.randomUUID ? crypto.randomUUID().replaceAll('-', '') : undefined;
    const value = safeEvent({ ...fields, at: new Date().toISOString(), id, event });
    if (value) { localStorage.setItem(key, JSON.stringify([...browserDiagnostics(), value].slice(-100))); scheduleFlush(); } }
  catch { /* Storage failure must not affect business actions or report export. */ }
}
let timer: number | undefined;
const sent = new Set<string>();
function scheduleFlush() {
  if (timer !== undefined || typeof window.setTimeout !== 'function') return;
  timer = window.setTimeout(() => { timer = undefined; void flushBrowserDiagnostics(); }, 1000);
}
export async function flushBrowserDiagnostics() {
  const pending = browserDiagnostics().filter(event => event.id && !sent.has(event.id));
  if (!pending.length) return;
  try {
    // Direct local request: reporting its own connection failure would recurse.
    const response = await fetch('/api/support/events', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ browser_events: pending }), keepalive: true, signal: AbortSignal.timeout(3000) });
    if (response.ok) { pending.forEach(event => sent.add(event.id!)); while (sent.size > 200) sent.delete(sent.values().next().value!); }
  } catch { /* Retry only on a new failure or a later online event. Never retry a business request. */ }
}
if (typeof window !== 'undefined') {
window.addEventListener('online', scheduleFlush);
window.addEventListener("error", event => {
  let location: Pick<Event, 'resource' | 'line' | 'column'> = {};
  try {
    const source = new URL(event.filename);
    const match = source.pathname.match(/\/assets\/([A-Za-z0-9_-]{1,100}\.js)$/);
    if (source.origin === window.location.origin && match) location = { resource: match[1], line: event.lineno, column: event.colno };
  } catch { /* Never keep an arbitrary URL or exception message. */ }
  recordBrowserFailure("javascript_error", { ...location, version: import.meta.env?.VITE_SUPERIP_VERSION });
});
window.addEventListener("unhandledrejection", () => recordBrowserFailure("unhandled_rejection"));

}
