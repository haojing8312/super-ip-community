import type { ReferenceArtifact } from './types';

/** UI-only bridge. Business objects and version checks stay in VideoCopyStudio. */
export interface CopyWorkflowBridge {
  projectId: string | null;
  articleTitle?: string;
  step: 'extract' | 'rewrite';
  artifact: ReferenceArtifact;
  statusText: string;
  canNext: boolean;
  busy: boolean;
  next: () => void;
  previous: () => void;
  newTask: () => boolean | string | Promise<boolean | string>;
  openHistory: () => void;
}
