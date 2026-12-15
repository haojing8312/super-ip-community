type Ticket = { path: string; sequence: number; epoch: number };
type Outcome = Ticket & { ok: boolean };
let epoch = 0;
const sequences = new Map<string, number>();
const faults = new Map<string, { first_at: string; last_at: string; repeat_count: number }>();
const listeners = new Set<(outcome: Outcome) => void>();
export function beginRead(path: string): Ticket {
  const sequence = (sequences.get(path) || 0) + 1; sequences.set(path, sequence);
  return { path, sequence, epoch };
}
export const currentRead = (ticket: Ticket) => ticket.epoch === epoch && sequences.get(ticket.path) === ticket.sequence;
export function settleRead(ticket: Ticket, ok: boolean) {
  if (!currentRead(ticket)) return undefined;
  const old = faults.get(ticket.path);
  const now = new Date().toISOString();
  if (!ok) faults.set(ticket.path, { first_at: old?.first_at || now, last_at: now, repeat_count: (old?.repeat_count || 0) + 1 });
  else faults.delete(ticket.path);
  listeners.forEach(fn => fn({ ...ticket, ok }));
  return ok ? old : faults.get(ticket.path);
}
export function subscribeReads(fn: (outcome: Outcome) => void) { listeners.add(fn); return () => { listeners.delete(fn); }; }
export function resetReadSession() { epoch++; sequences.clear(); faults.clear(); }
export type RequestContext = Ticket & { method: string; requestId?: string };

export const sameReadSession = (ticket: Ticket) => ticket.epoch === epoch;

let identity = "";
export function setReadIdentity(value: string) { if (identity !== value) { identity = value; resetReadSession(); } }

export const requestEpoch = () => epoch;

let writes = 0;
export const writeSequence = () => ++writes;
