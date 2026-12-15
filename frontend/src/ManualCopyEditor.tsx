import { useEffect, useMemo, useRef, useState } from 'react';
import { ProductionModal } from './production/common';
import { formatManualTags, manualApi, parseManualTags, type ManualCopy, type ManualCopyDraft, type ManualPlan, type ManualTarget } from './manual-publishing-api';

export function ManualCopyEditor({plan, target, onChanged, onClose, onError}: {
  plan: ManualPlan;
  target: ManualTarget;
  onChanged: (plan: ManualPlan) => void;
  onClose: () => void;
  onError: (error: unknown) => void;
}) {
  const [draft, setDraft] = useState({title: target.title, body: target.body, short_title: target.short_title});
  const [tagText, setTagText] = useState(() => formatManualTags(target.tags || []));
  const [guidance, setGuidance] = useState(target.copy_guidance);
  const [busy, setBusy] = useState<'preview' | 'save' | null>(null);
  const [suggested, setSuggested] = useState<ManualCopy | null>(null);
  const [editedTitles, setEditedTitles] = useState<('title' | 'short_title')[]>([]);
  const [previewError, setPreviewError] = useState('');
  const [operationError, setOperationError] = useState('');
  const request = useRef(crypto.randomUUID());
  const supported = Boolean(target.copy_guidance);
  const initialTags = formatManualTags(target.tags || []);
  const changes = useMemo<ManualCopyDraft>(() => {
    const empty = editedTitles.filter(key => !draft[key]);
    const suggestionTags = suggested?.tags || [];
    return {
      ...(draft.title !== target.title ? {title: draft.title} : {}),
      ...(draft.body !== target.body ? {body: draft.body} : {}),
      ...(draft.short_title !== target.short_title ? {short_title: draft.short_title} : {}),
      ...(tagText !== initialTags || suggested ? {tags: suggested && tagText === formatManualTags(suggestionTags)
        ? suggestionTags : parseManualTags(tagText)} : {}),
      ...(empty.length ? {empty_title_fields: empty} : {}),
    };
  }, [draft, tagText, target, initialTags, suggested, editedTitles]);
  useEffect(() => {
    if (!supported || busy) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void manualApi.previewCopy(plan, target, changes, false, controller.signal).then(({copy}) => {
        if (!controller.signal.aborted) {
          setGuidance(copy.copy_guidance);
          setPreviewError('');
        }
      }).catch(error => {
        if (!controller.signal.aborted) setPreviewError(error instanceof Error ? error.message : '暂时无法读取字数与话题提示');
      });
    }, 250);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [plan.id, target, changes, busy, supported]);

  const changeField = (key: keyof typeof draft, value: string) => {
    setDraft(current => ({...current, [key]: value}));
    if (key !== 'body') setEditedTitles(current => current.includes(key) ? current : [...current, key]);
    request.current = crypto.randomUUID();
  };
  const organize = async () => {
    setOperationError('');
    setBusy('preview');
    try {
      const {copy} = await manualApi.previewCopy(plan, target, changes, true);
      const {title, body, short_title, tags} = copy;
      setDraft({title, body, short_title});
      setTagText(formatManualTags(tags || []));
      setGuidance(copy.copy_guidance);
      setPreviewError('');
      setSuggested({title, body, short_title, tags});
      request.current = crypto.randomUUID();
    } catch (error) {
      setOperationError(error instanceof Error ? error.message : '暂时无法预览平台建议');
      onError(error);
    } finally {
      setBusy(null);
    }
  };
  const save = async () => {
    setOperationError('');
    setBusy('save');
    try {
      const {plan: updated} = await manualApi.action(plan, target, 'edit', {
        ...changes, ...(suggested ? {organized_copy: true} : {}),
      }, request.current);
      onChanged(updated);
      window.dispatchEvent(new Event('superip-manual-record-changed'));
      onClose();
    } catch (error) {
      setOperationError(error instanceof Error ? error.message : '文案保存失败，当前输入已保留');
      onError(error);
    } finally {
      setBusy(null);
    }
  };
  const count = guidance?.title_max ? <small className="manual-muted">
    {guidance.title_count} / {guidance.title_min === 1 ? guidance.title_max : `${guidance.title_min}–${guidance.title_max}`} 字符
  </small> : null;

  return <ProductionModal title="编辑渠道文案" onClose={() => { if (!busy) onClose(); }}>
    <section className="manual-edit-form">
      <p className="manual-muted">{target.platform_name} · {target.account_name}</p>
      <fieldset disabled={Boolean(busy)}>
        {target.platform === 'wxSph' && <div><label>视频号短标题
          <input value={draft.short_title} onChange={event => changeField('short_title', event.target.value)} />
        </label>{count}</div>}
        {target.platform !== 'kuaishou' && target.platform !== 'wxSph' && <div><label>标题
          <input value={draft.title} onChange={event => changeField('title', event.target.value)} />
        </label>{count}</div>}
        <label>正文<textarea aria-label="正文" rows={5} value={draft.body} onChange={event => changeField('body', event.target.value)} /></label>
        <div><label>标签<input value={tagText} onChange={event => {
          setTagText(event.target.value);
          request.current = crypto.randomUUID();
        }} /></label>
          {guidance && <small className="manual-muted">{guidance.tag_count}{guidance.tag_max ? ` / ${guidance.tag_max}` : ''} 个话题</small>}
        </div>
        {target.platform === 'kuaishou' && <label>参考标题
          <input value={draft.title} onChange={event => changeField('title', event.target.value)} />
        </label>}
      </fieldset>
      {(plan.title || plan.body || (target.platform === 'wxSph' && target.title)) && <details className="manual-original-copy">
        <summary>查看原稿</summary>
        <p>{target.platform === 'wxSph' ? target.title || plan.title : plan.title}</p>
        <p>{plan.body}</p>
      </details>}
      <div className="manual-copy-feedback" aria-live="polite">
        {(operationError || previewError) && <p className="manual-error">{operationError || previewError}</p>}
        {suggested && <p>已预览平台建议，保存文案后应用。</p>}
        {guidance?.issues.map(issue => <p key={issue}>{issue}</p>)}
      </div>
      <footer>
        {supported && <button type="button" className="text-button" disabled={Boolean(busy)} onClick={() => void organize()}>按平台整理</button>}
        <button type="button" className="secondary" disabled={Boolean(busy)} onClick={onClose}>取消</button>
        <button type="button" className="primary" disabled={Boolean(busy)} onClick={() => void save()}>{busy === 'save' ? '正在保存…' : '保存文案'}</button>
      </footer>
    </section>
  </ProductionModal>;
}
