import { useEffect, useState } from 'react';
import { initialTemplateBrowse, readTemplatePreferences, type TemplateBrowseState, type TemplatePreferences } from './template-browser-model';

const browseMemory = new Map<string, TemplateBrowseState>();
const changed = 'superip-template-preferences-changed';
const browseChanged = 'superip-template-browse-changed';
export function useTemplateBrowsing(owner: string, entry: string) {
  const key = `superip-template-browser:${owner}`;
  const browseKey = `${key}:${entry}`;
  const [preferences, setPreferences] = useState(() => ({ key, value: readTemplatePreferences(key) }));
  const [state, setState] = useState(() => ({ key: browseKey, value: browseMemory.get(browseKey) || initialTemplateBrowse() }));
  const prefs = preferences.key === key ? preferences.value : readTemplatePreferences(key);
  const browse = state.key === browseKey ? state.value : browseMemory.get(browseKey) || initialTemplateBrowse();
  useEffect(() => {
    const update = (event: Event) => { if ((event as CustomEvent).detail === browseKey) setState({ key: browseKey, value: browseMemory.get(browseKey) || initialTemplateBrowse() }); };
    window.addEventListener(browseChanged, update);
    return () => window.removeEventListener(browseChanged, update);
  }, [browseKey]);
  useEffect(() => {
    const update = () => setPreferences({ key, value: readTemplatePreferences(key) });
    const storage = (event: StorageEvent) => { if (!event.key || event.key === key) update(); };
    const sameWindow = (event: Event) => { if ((event as CustomEvent).detail === key) update(); };
    update(); window.addEventListener('storage', storage); window.addEventListener(changed, sameWindow);
    return () => { window.removeEventListener('storage', storage); window.removeEventListener(changed, sameWindow); };
  }, [key]);
  function persist(value: TemplatePreferences) {
    setPreferences({ key, value });
    try { localStorage.setItem(key, JSON.stringify(value)); window.dispatchEvent(new CustomEvent(changed, { detail: key })); } catch { /* Selection and local browsing remain available. */ }
  }
  function updateBrowse(patch: Partial<TemplateBrowseState>) {
    const value = { ...(browseMemory.get(browseKey) || browse), ...patch };
    browseMemory.set(browseKey, value);
    if (browseMemory.size > 100) browseMemory.delete(browseMemory.keys().next().value!);
    setState({ key: browseKey, value });
    window.dispatchEvent(new CustomEvent(browseChanged, { detail: browseKey }));
  }
  return { prefs, persist, browse, updateBrowse };
}
