import type { EditEffect, EditEffectCatalog } from "./edit-effects-api";

export type TemplateLibrarySnapshot = {
  items: EditEffect[] | null;
  reading: boolean;
  checking: boolean;
  checkedAt: number | null;
  readError: unknown;
  updateError: unknown;
  feedback: string;
};
type Transport = { catalog: (cachedOnly?: boolean, metadataOnly?: boolean) => Promise<EditEffectCatalog>; sync: () => Promise<unknown> };
const interval = 300_000;
const signature = (items: EditEffect[] | null) => JSON.stringify(items?.map(item => [item.id, item.revision, item.name]).sort());

/** One account/session shares metadata reads, without downloading template packages. */
export class TemplateLibraryState {
  private state: TemplateLibrarySnapshot = { items: null, reading: false, checking: false, checkedAt: null, readError: null, updateError: null, feedback: "" };
  private listeners = new Set<() => void>();
  private reading?: Promise<EditEffectCatalog>;
  private checking?: Promise<void>;
  private attemptedAt: number | null = null;
  private catalogSequence = 0;
  constructor(private transport: Transport, private current = () => true, private now = Date.now) {}
  snapshot = () => this.state;
  subscribe = (listener: () => void) => { this.listeners.add(listener); return () => { this.listeners.delete(listener); }; };
  private publish(patch: Partial<TemplateLibrarySnapshot>) {
    if (!this.current()) return;
    this.state = { ...this.state, ...patch };
    this.listeners.forEach(listener => listener());
  }
  read = (metadataOnly = false): Promise<EditEffectCatalog> => {
    if (this.reading) return this.reading;
    const sequence = ++this.catalogSequence;
    this.publish({ reading: true });
    this.reading = Promise.resolve().then(() => this.transport.catalog(true, metadataOnly)).then(value => {
      if (!this.current()) throw new DOMException("读取已更新", "AbortError");
      if (sequence === this.catalogSequence) this.publish({ items: value.items, readError: null });
      return value;
    }).catch(error => { this.publish({ readError: error }); throw error; }).finally(() => {
      this.reading = undefined;
      this.publish({ reading: false });
    });
    return this.reading;
  };
  open = async () => {
    if (!this.state.items) { try { await this.read(true); } catch { /* A metadata refresh can recover an empty cache. */ } }
    await this.check();
  };
  check = (force = false): Promise<void> => {
    if (!this.current()) return Promise.resolve();
    if (this.checking) return this.checking;
    if (!force && this.attemptedAt !== null && this.now() - this.attemptedAt < interval) return Promise.resolve();
    this.attemptedAt = this.now();
    this.publish({ checking: true, updateError: null, feedback: "正在检查模板更新…" });
    this.checking = Promise.resolve().then(async () => {
      // Let an older local read settle before reading the refreshed directory.
      if (this.reading) { try { await this.reading; } catch { /* Refresh still runs. */ } }
      if (!this.current()) return;
      const before = signature(this.state.items);
      if (force) await this.transport.sync();
      if (!this.current()) return;
      if (force && this.reading) { try { await this.reading; } catch { /* Always read again after the sync. */ } }
      if (!this.current()) return;
      const sequence = ++this.catalogSequence;
      const value = force ? await this.read() : await this.transport.catalog();
      if (!this.current()) return;
      if (!force && sequence === this.catalogSequence) this.publish({ items: value.items, readError: null });
      if (!force && value.template_library && value.template_library.status !== "ready")
        throw new Error("模板更新暂时无法检查。");
      this.publish({ checkedAt: this.now(), updateError: null, feedback: before === signature(this.state.items) ? "已是最新" : "模板目录已更新" });
    }).catch(error => {
      const usable = this.state.items?.some(item => !item.verification_pending);
      this.publish({ updateError: error, feedback: usable ? "暂时无法检查更新，仍可使用已有模板。" : this.state.items?.length ? "模板检查尚未完成，请重新检查。" : "模板暂时无法获取，请重试。" });
    }).finally(() => { this.checking = undefined; this.publish({ checking: false }); });
    return this.checking;
  };
}
