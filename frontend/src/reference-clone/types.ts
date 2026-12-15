import type { ReactNode } from 'react';

export type ReferenceEntry = 'workflow' | 'legacy' | 'voices' | 'avatars' | 'materials' | 'tasks' | 'accounts' | 'settings' | 'help';
export type ReferenceStep = 1 | 2 | 3 | 4 | 5 | 6 | 7;
export type ReferenceSetting = 'general' | 'models' | 'prompts' | 'data' | 'updates';
export type ReferenceArtifactState = 'empty' | 'editing' | 'running' | 'ready' | 'failed' | 'stale';

export interface ReferenceArtifact {
  label: string;
  state: ReferenceArtifactState;
  summary?: string;
}

export interface ReferenceWorkflowShellProps {
  setupMode?: boolean;
  preserveContentScroll?: boolean;
  activeEntry: ReferenceEntry;
  step: ReferenceStep;
  setting?: ReferenceSetting;
  onEntryChange: (entry: ReferenceEntry) => void;
  onStepChange: (step: ReferenceStep) => void;
  onSettingChange?: (setting: ReferenceSetting) => void;
  onStartNewTask: () => void;
  onOverview?: () => void;
  taskHeading?: ReactNode;
  onPrevious: () => void;
  onNext: () => void;
  previousDisabled: boolean;
  nextDisabled: boolean;
  nextLabel?: string;
  artifact: ReferenceArtifact;
  statusText?: string;
  disabledSteps?: Partial<Record<ReferenceStep, string>>;
  headerActions?: ReactNode;
  userLabel?: string;
  sharedChrome?: boolean;
  onBack?: () => void;
  children: ReactNode;
}
