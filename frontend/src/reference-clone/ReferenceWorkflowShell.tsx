import { useTenantBrand } from "../TenantBrand";
import { useEffect, useId, useRef, useState } from 'react';
import type { KeyboardEvent } from 'react';
import { REFERENCE_ENTRIES, REFERENCE_SETTINGS, REFERENCE_STEPS } from './navigation';
import type { ReferenceArtifactState, ReferenceWorkflowShellProps } from './types';
import './reference-clone.css';
import './workflow-workspace.css';
import '../workflow-navigation.css';

const artifactLabels: Record<ReferenceArtifactState, string> = {
  empty: '暂无结果', editing: '编辑中', running: '处理中', ready: '已就绪', failed: '处理失败', stale: '需要更新',
};

function Icon({ name }: { name: string }) {
  return <img className="rc-icon" src={new URL(`./icons/${name}.svg`, import.meta.url).href} alt="" aria-hidden="true" draggable={false} />;
}

/**
 * Controlled presentation shell; business validation and persistence stay with the caller.
 * Usage: <ReferenceWorkflowShell {...workflowState} {...callbacks}>
 *   <LearningStudio />
 * </ReferenceWorkflowShell>
 */
export function ReferenceWorkflowShell({
  activeEntry, step, setting, onEntryChange, onStepChange, onSettingChange,
  onStartNewTask, onOverview, taskHeading, onPrevious, onNext, previousDisabled, nextDisabled,
  nextLabel = '下一步', artifact, statusText, disabledSteps, headerActions, userLabel, sharedChrome, onBack, children, setupMode = false, preserveContentScroll = false,
}: ReferenceWorkflowShellProps) {
  const brand = useTenantBrand();
  const [menuOpen, setMenuOpen] = useState(false);
  const [menuIndex, setMenuIndex] = useState(0);
  const menuId = useId();
  const sectionId = useId();
  const menuRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const focusOnOpen = useRef(false);
  const isWorkflow = activeEntry === 'workflow';
  const isSettings = activeEntry === 'settings';
  const selectedStep = REFERENCE_STEPS.find(item => item.id === step)!;
  const title = isWorkflow ? setupMode ? '一键成片 · 开始新任务' : selectedStep.label : isSettings
    ? REFERENCE_SETTINGS.find(item => item.id === setting)?.label ?? '设置'
    : REFERENCE_ENTRIES.find(item => item.id === activeEntry)!.label;

  function closeMenu(restoreFocus = true) {
    setMenuOpen(false);
    if (restoreFocus) triggerRef.current?.focus();
  }

  function openMenu(index = REFERENCE_ENTRIES.findIndex(item => item.id === activeEntry)) {
    setMenuIndex(index);
    focusOnOpen.current = true;
    setMenuOpen(true);
  }

  useEffect(() => {
    if (menuOpen && focusOnOpen.current) {
      itemRefs.current[menuIndex]?.focus();
      focusOnOpen.current = false;
    }
  }, [menuOpen, menuIndex]);

  useEffect(() => {
    if (!menuOpen) return;
    function handlePointer(event: PointerEvent) {
      if (event.target instanceof Node && !menuRef.current?.contains(event.target)) closeMenu(false);
    }
    function handleEscape(event: globalThis.KeyboardEvent) {
      if (event.key === 'Escape') { event.preventDefault(); closeMenu(); }
    }
    document.addEventListener('pointerdown', handlePointer);
    document.addEventListener('keydown', handleEscape);
    return () => {
      document.removeEventListener('pointerdown', handlePointer);
      document.removeEventListener('keydown', handleEscape);
    };
  }, [menuOpen]);

  // Parent-controlled navigation can also happen outside this shell.
  useEffect(() => { setMenuOpen(false); }, [activeEntry]);

  useEffect(() => { if (!preserveContentScroll) contentRef.current?.scrollTo({ top: 0, left: 0 }); }, [activeEntry, step, setupMode, preserveContentScroll]);

  function handleMenuKeys(event: KeyboardEvent<HTMLDivElement>) {
    let nextIndex = menuIndex;
    if (event.key === 'ArrowDown') nextIndex = (menuIndex + 1) % REFERENCE_ENTRIES.length;
    else if (event.key === 'ArrowUp') nextIndex = (menuIndex + REFERENCE_ENTRIES.length - 1) % REFERENCE_ENTRIES.length;
    else if (event.key === 'Home') nextIndex = 0;
    else if (event.key === 'End') nextIndex = REFERENCE_ENTRIES.length - 1;
    else if (event.key === 'Tab') { closeMenu(false); return; }
    else return;
    event.preventDefault();
    setMenuIndex(nextIndex);
    itemRefs.current[nextIndex]?.focus();
  }

  return (
    <div className="reference-clone" data-entry={activeEntry} data-setup-mode={setupMode || undefined}>
      {!sharedChrome && <header className="rc-header">
        <span className="rc-brand"><img className="rc-brand-logo" src={brand.logoUrl || "/brand/superip-32.png"} alt="" />{brand.name}</span>
        <div className="rc-header-actions">
          {headerActions}
          <div className="rc-menu-anchor" ref={menuRef} onBlur={event => {
            if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setMenuOpen(false);
          }}>
            <button className="rc-menu-trigger" type="button" ref={triggerRef} aria-haspopup="menu"
              aria-expanded={menuOpen} aria-controls={menuOpen ? menuId : undefined}
              onClick={() => menuOpen ? closeMenu() : openMenu()}
              onKeyDown={event => {
                if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                  event.preventDefault();
                  openMenu(event.key === 'ArrowDown' ? 0 : REFERENCE_ENTRIES.length - 1);
                }
              }}>
              <Icon name="grid" /><span>菜单</span><span className="rc-menu-chevron" data-open={menuOpen}><Icon name="chevron-down" /></span>
            </button>
            {menuOpen && <div className="rc-menu" id={menuId} role="menu" aria-label="全局菜单" onKeyDown={handleMenuKeys}>
              {REFERENCE_ENTRIES.map((item, index) => <div key={item.id} role="none" className={item.separator ? 'rc-menu-group-start' : undefined}>
                <button type="button" role="menuitem" className="rc-menu-item" tabIndex={index === menuIndex ? 0 : -1}
                  aria-current={item.id === activeEntry ? 'page' : undefined} ref={element => { itemRefs.current[index] = element; }}
                  onFocus={() => setMenuIndex(index)} onClick={() => { closeMenu(); onEntryChange(item.id); }}>
                  <Icon name={item.icon} /><span>{item.label}</span>
                </button>
              </div>)}
            </div>}
          </div>
          {userLabel && <span className="rc-user" title={userLabel}><Icon name="person" /><span>{userLabel}</span></span>}
        </div>
      </header>}

      <div className={`rc-layout${isSettings ? ' rc-layout-settings' : ''}${!isWorkflow && !isSettings ? ' rc-layout-single' : ''}`}>
        {isWorkflow && !setupMode && <aside className="rc-sidebar">
          <div className="rc-sidebar-heading"><h1>爆款流水线</h1><button type="button" className="rc-start-task" onClick={onStartNewTask}>开始新任务</button></div>
          <p className="rc-sidebar-intro">从文案到视频，逐步完成制作</p>
          <nav className="rc-step-nav" aria-label="爆款流水线步骤">
            <ol className="rc-step-list">{REFERENCE_STEPS.map(item => <li key={item.id}>
              <button type="button" className="rc-step" aria-current={!setupMode && item.id === step ? 'step' : undefined}
                disabled={setupMode || Boolean(disabledSteps?.[item.id])} title={disabledSteps?.[item.id]}
                onClick={() => onStepChange(item.id)}>
                <span className="rc-step-number" aria-hidden="true">{item.id}</span><span className="rc-step-icon"><Icon name={item.icon} /></span>
                <span className="rc-step-text"><span className="rc-step-label">{item.label}</span><span className="rc-step-detail">{item.detail}</span></span>
              </button>
            </li>)}</ol>
          </nav>
          {onBack && <button type="button" className="rc-back-home" onClick={onBack}><Icon name="house" />返回工作台</button>}
        </aside>}

        {isSettings && <aside className="rc-settings-sidebar">
          <h1 className="rc-settings-heading"><Icon name="gear" />设置</h1>
          <nav aria-label="设置分类"><ul className="rc-setting-list">{REFERENCE_SETTINGS.map(item => <li key={item.id}>
            <button type="button" className="rc-setting" aria-current={item.id === setting ? 'page' : undefined}
              disabled={!onSettingChange} onClick={() => onSettingChange?.(item.id)}><Icon name={item.icon} />{item.label}</button>
          </li>)}</ul></nav>
        </aside>}

        <section className="rc-workspace" aria-labelledby={sectionId}>
          <div className="rc-page-heading" hidden={isWorkflow && setupMode}>{isWorkflow && !setupMode && onOverview && <div className="rc-workflow-context"><button type="button" className="rc-overview-action" onClick={onOverview}>← 返回任务总览</button>{taskHeading}</div>}<h2 id={sectionId} hidden={isWorkflow && Boolean(taskHeading)}>{title}</h2></div>
          <div className="rc-content" ref={contentRef}>{children}</div>
          {isWorkflow && !setupMode && <footer className="rc-footer">
            <div className="rc-step-marker" aria-hidden="true"><span style={{ width: `${step / REFERENCE_STEPS.length * 100}%` }} /></div>
            <div className="rc-footer-row">
              <button type="button" className="rc-previous" disabled={previousDisabled} onClick={onPrevious}>上一步</button>
              <div className="rc-artifact" data-state={artifact.state} role="status" aria-live="polite" aria-atomic="true">
                <span className="rc-artifact-dot" aria-hidden="true" /><span className="rc-artifact-label">{artifact.label}</span>
                <strong>{statusText || artifactLabels[artifact.state]}</strong>{artifact.summary && <span className="rc-artifact-summary" title={artifact.summary}>{artifact.summary}</span>}
              </div>
              <button type="button" className="rc-next" disabled={nextDisabled} onClick={onNext}>{nextLabel}</button>
            </div>
          </footer>}
        </section>
      </div>
    </div>
  );
}
