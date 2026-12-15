import { useCallback, useEffect, useRef, useState } from "react";
import { draftPageName, publishRestartChecks, registerRestartCheck } from "./restart-safety";

export type DraftSaveState = "empty" | "restored" | "saved" | "error" | "conflict";

export type DraftSaveStatus = {
  state: DraftSaveState;
  message: string;
};

type DraftEnvelope<T> = {
  version: 1;
  updatedAt: number;
  value: T;
};

const PREFIX = "superip.draft.v1";

export function draftStorageKey(userId: string, kind: string) {
  return `${PREFIX}:${encodeURIComponent(userId)}:${kind}`;
}

function readDraft<T>(key: string, fallback: T, validate: (value: unknown) => value is T) {
  let raw: string | null = null;
  try {
    raw = window.localStorage.getItem(key);
    if (raw === null) {
      return { value: fallback, raw, status: { state: "empty", message: "尚无本地草稿。" } satisfies DraftSaveStatus };
    }
    const parsed: unknown = JSON.parse(raw);
    if (
      typeof parsed !== "object" || parsed === null ||
      (parsed as Partial<DraftEnvelope<T>>).version !== 1 ||
      typeof (parsed as Partial<DraftEnvelope<T>>).updatedAt !== "number" ||
      !validate((parsed as Partial<DraftEnvelope<T>>).value)
    ) {
      throw new Error("invalid draft");
    }
    return {
      value: (parsed as DraftEnvelope<T>).value,
      raw,
      status: { state: "restored", message: "已恢复本地草稿。" } satisfies DraftSaveStatus,
    };
  } catch {
    return {
      value: fallback,
      raw,
      status: { state: "error", message: "本地草稿读取失败，当前内容尚未保存。" } satisfies DraftSaveStatus,
    };
  }
}

export function useLocalDraft<T>(options: {
  userId: string;
  kind: string;
  initialValue: () => T;
  validate: (value: unknown) => value is T;
}) {
  const key = draftStorageKey(options.userId, options.kind);
  const initial = useRef<ReturnType<typeof readDraft<T>> | null>(null);
  if (!initial.current) initial.current = readDraft(key, options.initialValue(), options.validate);
  const valueRef = useRef(initial.current.value);
  const storageRef = useRef<string | null>(initial.current.raw);
  const [value, setValue] = useState(initial.current.value);
  const [status, setStatusValue] = useState<DraftSaveStatus>(initial.current.status);
  const statusRef = useRef(status);
  const setStatus = useCallback((next: DraftSaveStatus) => { statusRef.current = next; setStatusValue(next); publishRestartChecks(); }, []);
  useEffect(() => registerRestartCheck(() => {
    const page = draftPageName(options.kind);
    if (["error", "conflict"].includes(statusRef.current.state)) return `${page}：${statusRef.current.message}`;
    try {
      if (window.localStorage.getItem(key) !== storageRef.current) return `${page}：草稿已被另一窗口更改，请回到对应页面核对并保留当前输入。`;
    } catch { return `${page}：暂时无法读取本机草稿，请回到对应页面保留当前输入后重试。`; }
    return null;
  }), [key, options.kind]);

  const markConflict = useCallback(() => {
    setStatus({
      state: "conflict",
      message: "保存失败：另一窗口已更新这份草稿。当前输入仍保留，请先重新读取或复制后再处理。",
    });
  }, []);

  useEffect(() => {
    const changed = (event: StorageEvent) => {
      if (event.storageArea === window.localStorage && event.key === key && event.newValue !== storageRef.current)
        markConflict();
    };
    window.addEventListener("storage", changed);
    return () => window.removeEventListener("storage", changed);
  }, [key, markConflict]);

  const update = useCallback((next: T | ((previous: T) => T)): boolean => {
    const resolved = typeof next === "function"
      ? (next as (previous: T) => T)(valueRef.current)
      : next;
    if (Object.is(resolved, valueRef.current)) {
      try {
        if (window.localStorage.getItem(key) !== storageRef.current) { markConflict(); return false; }
        return storageRef.current !== null;
      } catch {
        setStatus({ state: "error", message: "本地草稿保存失败，离开页面可能丢失当前内容。" });
        return false;
      }
    }
    valueRef.current = resolved;
    setValue(resolved);
    try {
      if (window.localStorage.getItem(key) !== storageRef.current) {
        markConflict();
        return false;
      }
      const envelope: DraftEnvelope<T> = { version: 1, updatedAt: Date.now(), value: resolved };
      const raw = JSON.stringify(envelope);
      window.localStorage.setItem(key, raw);
      if (window.localStorage.getItem(key) !== raw) throw new Error("draft write not persisted");
      storageRef.current = raw;
      setStatus({ state: "saved", message: "草稿已保存在本机。" });
      return true;
    } catch {
      setStatus({ state: "error", message: "本地草稿保存失败，离开页面可能丢失当前内容。" });
      return false;
    }
  }, [key, markConflict]);

  const hydrate = useCallback((next: T | ((previous: T) => T)) => {
    const resolved = typeof next === "function"
      ? (next as (previous: T) => T)(valueRef.current)
      : next;
    if (Object.is(resolved, valueRef.current)) return;
    valueRef.current = resolved;
    setValue(resolved);
  }, []);

  const discard = useCallback((message = "本地草稿已丢弃。", expectedValue?: T) => {
    try {
      const storedRaw = window.localStorage.getItem(key);
      if (storedRaw !== storageRef.current) {
        markConflict();
        return false;
      }
      if (expectedValue !== undefined) {
        let unchanged = false;
        try {
          unchanged = JSON.stringify(valueRef.current) === JSON.stringify(expectedValue);
        } catch { /* an unserializable current value must never be cleared */ }
        if (!unchanged) {
          let persisted = false;
          try {
            const envelope = storedRaw === null ? null : JSON.parse(storedRaw) as Partial<DraftEnvelope<T>>;
            persisted = envelope?.version === 1 && JSON.stringify(envelope.value) === JSON.stringify(valueRef.current);
          } catch { /* malformed or unserializable storage is not a saved draft */ }
          setStatus(persisted
            ? { state: "saved", message: "任务已提交；提交期间的新修改已保留为本地草稿。" }
            : { state: "error", message: "任务已提交，但提交期间的新修改未能保存到本机。当前窗口仍保留输入，请先复制或再次编辑以重试保存。" },
          );
          return false;
        }
      }
      window.localStorage.removeItem(key);
      storageRef.current = null;
      const empty = options.initialValue();
      valueRef.current = empty;
      setValue(empty);
      setStatus({ state: "empty", message });
      return true;
    } catch {
      setStatus({ state: "error", message: "本地草稿删除失败，重新打开页面时可能再次出现。" });
      return false;
    }
  }, [key, markConflict, options.initialValue]);

  const reload = useCallback(() => {
    const next = readDraft(key, options.initialValue(), options.validate);
    storageRef.current = next.raw;
    valueRef.current = next.value;
    setValue(next.value);
    setStatus(next.status);
  }, [key, options.initialValue, options.validate]);

  return { value, update, hydrate, discard, reload, status };
}
