import { useEffect, useRef, useSyncExternalStore } from "react";
import { editEffectsApi } from "./edit-effects-api";
import { isAuthenticationError } from "./feedback-policy";
import { requestEpoch } from "./request-state";
import { TemplateLibraryState } from "./template-library-state";

const stores = new Map<string, TemplateLibraryState>();
let session = -1;
export function useTemplateLibrary(owner: string, active: boolean, onAuthError: (error: unknown) => void) {
  const epoch = requestEpoch();
  if (session !== epoch) { stores.clear(); session = epoch; }
  let store = stores.get(owner);
  if (!store) {
    store = new TemplateLibraryState({ catalog: editEffectsApi.catalog, sync: editEffectsApi.sync }, () => requestEpoch() === epoch);
    stores.set(owner, store);
  }
  useEffect(()=>{
    const refresh=()=>{ void store.check(true); };
    window.addEventListener("community-motion-changed", refresh);
    return ()=>window.removeEventListener("community-motion-changed", refresh);
  }, [store]);
  const state = useSyncExternalStore(store.subscribe, store.snapshot);
  const latest = useRef(onAuthError); latest.current = onAuthError;
  useEffect(() => { if (active) void store.open(); }, [active, store]);
  useEffect(() => {
    const error = state.updateError || state.readError;
    if (active && isAuthenticationError(error)) latest.current(error);
  }, [active, state.updateError, state.readError]);
  return { ...state, read: store.read, check: () => store.check(true) };
}
