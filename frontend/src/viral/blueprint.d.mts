import type { ReplicaDraft, ViralBeat, ReplicaRecipe } from "../replica-api";
export type Brief = {
  format: "superip.viral/1";
  recipe: ReplicaRecipe;
  seconds: number;
  goal: string;
  cta: string;
  preserve: string;
  instructions: string;
  beats: ViralBeat[];
};
export function parseBrief(raw: unknown): Brief;
export function exportBrief(form: ReplicaDraft): Brief;
export function applyBrief(form: ReplicaDraft, raw: unknown): Partial<ReplicaDraft>;
