import { useEffect, useRef, useState } from "react";
import { api, ApiError, type VideoCopyRun } from "../api";
import { useLocalDraft } from "../localDraft";

type Action = "adopt" | "undo" | "discard";
export type CandidateRequest = { id: string; runId: string; action: Action; projectVersion: number; creationVersion: number };
type Request = CandidateRequest;
type Saved = { pending?: Request };
function valid(value: unknown): value is Saved {
  if (!value || typeof value !== "object") return false;
  const pending = (value as Saved).pending;
  return !pending || typeof pending.id === "string" && typeof pending.runId === "string" && ["adopt", "undo", "discard"].includes(pending.action)
    && Number.isInteger(pending.projectVersion) && pending.projectVersion > 0 && Number.isInteger(pending.creationVersion) && pending.creationVersion > 0;
}

/** Persist the exact mutation so a lost response cannot produce a second revision. */
export default function useRewriteCandidate({ userId, projectId, onApplied, onError, send: transport }: {
  userId: string; projectId: string; onApplied: (action: Action) => Promise<void>; onError: (error: unknown) => void;
  send?: (request: CandidateRequest) => Promise<unknown>;
}) {
  const draft = useLocalDraft<Saved>({ userId, kind: `rewrite-candidate:${projectId}`, initialValue: () => ({}), validate: valid });
  const [busy, setBusy] = useState(false);
  const alive = useRef(true), locked = useRef(false);
  const callbacks = useRef({ onApplied, onError, transport }); callbacks.current = { onApplied, onError, transport };
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  async function submit(request: Request) {
    if (locked.current || ["conflict", "error"].includes(draft.status.state)) return;
    if (!draft.update({ pending: request })) return;
    locked.current = true; setBusy(true);
    try {
      const send = () => callbacks.current.transport ? callbacks.current.transport(request) : api<{ run: VideoCopyRun }>(`/video-copy/runs/${encodeURIComponent(request.runId)}/candidate`, {
        method: "POST", body: JSON.stringify({ request_id: request.id, action: request.action,
          expected_project_version: request.projectVersion, expected_creation_version: request.creationVersion }),
      });
      await send().catch(error => error instanceof ApiError && error.status === 0 ? send() : Promise.reject(error));
      if (!alive.current) return;
      if (!draft.update({})) return;
      await callbacks.current.onApplied(request.action);
    } catch (error) {
      if (!alive.current) return;
      if (error instanceof ApiError && [400, 404, 409].includes(error.status)) draft.update({});
      callbacks.current.onError(error);
    } finally { locked.current = false; if (alive.current) setBusy(false); }
  }
  return { busy, pending: draft.value.pending, blocked: ["conflict", "error"].includes(draft.status.state),
    error: ["conflict", "error"].includes(draft.status.state) ? draft.status.message : "", reload: draft.reload,
    apply: (runId: string, action: Action, projectVersion: number, creationVersion: number) => {
      if (draft.value.pending) return;
      return submit({ id: crypto.randomUUID(), runId, action, projectVersion, creationVersion });
    }, recover: () => draft.value.pending && submit(draft.value.pending) };
}
