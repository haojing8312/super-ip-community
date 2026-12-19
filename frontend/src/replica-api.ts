import { api } from "./api";
import type { GenerationModel, GenerationState, ReferenceJob } from "./reference-generation-api";

export type ReplicaScenario = "viral" | "store_visit" | "commerce" | "walking" | "dance" | "omni_reference";
export type ReplicaRecipe =
  | "viral_edit"
  | "viral_story"
  | "viral_max"
  | "reference_remake"
  | "motion_replica"
  | "product_presenter"
  | "person_swap"
  | "person_replace"
  | "background_edit"
  | "visual_edit"
  | "multiref_extended"
  | "walking_presenter"
  | "dance_imitation"
  | "image_reference"
  | "multimodal_creation"
  | "multiref_creation";
export type ReplicaRole =
  | "store"
  | "people"
  | "products"
  | "target"
  | "images"
  | "audio"
  | "videos"
  | "narration";
export type ViralMark = {
  time: number;
  x: number;
  y: number;
  role: "people" | "images" | "products" | "store" | "keep";
  description: string;
};
export type ViralBeat = { start: number; end: number; visual: string; line: string };
export type ViralDirection = {
  marks: ViralMark[];
  beats: ViralBeat[];
  preserve: string;
  goal: string;
  cta: string;
  authorized: boolean;
};
export const emptyDirection = (): ViralDirection => ({
  marks: [],
  beats: [],
  preserve: "",
  goal: "",
  cta: "",
  authorized: false,
});
export type ReplicaDraft = {
  direction?: ViralDirection;
  recipe: ReplicaRecipe;
  roles: Record<ReplicaRole, string[]>;
  start_seconds: number;
  duration_seconds: number;
  script: string;
  instructions: string;
  facts: string;
  sound: "generated" | "original" | "silent";
  parameters: Record<string, string | number | boolean>;
};
export type ReplicaJob = Omit<ReferenceJob, "reference"> & {
  reference: { id: string | null; name: string; duration: number; width?: number; height?: number };
  replica: {
    schema_version: number;
    scenario: ReplicaScenario;
    draft: ReplicaDraft;
    selected_batch_id: string | null;
  };
};
export type ReplicaCapability = {
  id: ReplicaRecipe;
  name: string;
  scenes: ReplicaScenario[];
  enabled: boolean;
  unavailable_reason: string;
  roles: ReplicaRole[];
  script: boolean;
  reference: boolean;
  max_seconds: number;
  sound: ReplicaDraft["sound"][];
  model: GenerationModel | null;
  duration_source?: "audio";
  default_instructions?: string;
};
export function initialReplicaDraft(recipe: ReplicaRecipe): ReplicaDraft {
  return {
    recipe,
    roles: {
      store: [],
      people: [],
      products: [],
      target: [],
      images: [],
      audio: [],
      videos: [],
      narration: [],
    },
    start_seconds: 0,
    duration_seconds: 5,
    script: "",
    instructions: "",
    facts: "",
    ...(recipe.startsWith("viral_") ? { direction: emptyDirection() } : {}),
    sound: [
      "viral_edit",
      "viral_story",
      "viral_max",
      "reference_remake",
      "product_presenter",
      "multiref_extended",
      "walking_presenter",
      "image_reference",
      "multimodal_creation",
      "multiref_creation",
    ].includes(recipe)
      ? "generated"
      : "original",
    parameters: {},
  };
}
const id = encodeURIComponent;
const body = (method: string, value: unknown): RequestInit => ({
  method,
  body: JSON.stringify(value),
  signal: AbortSignal.timeout(180000),
});
export const replicaApi = {
  capabilities: () => api<{ recipes: ReplicaCapability[] }>("/remix/scenarios/capabilities"),
  jobs: (scenario: ReplicaScenario) => api<{ items: ReplicaJob[] }>(`/remix/jobs?scenario=${scenario}`),
  job: (job: string) => api<{ job: ReplicaJob }>(`/remix/jobs/${id(job)}`),
  create: (value: {
    scenario: ReplicaScenario;
    recipe: ReplicaRecipe;
    reference_asset_id: string | null;
    request_id: string;
    brief: string;
  }) => api<{ job: ReplicaJob }>("/remix/jobs", body("POST", value)),
  save: (job: string, version: number, draft: ReplicaDraft) =>
    api<{ job: ReplicaJob }>(
      `/remix/jobs/${id(job)}/scenario`,
      body("PUT", { expected_version: version, draft }),
    ),
  quote: (job: string, version: number, request: string) =>
    api<GenerationState>(
      `/remix/jobs/${id(job)}/scenario/quotes`,
      body("POST", { expected_version: version, request_id: request }),
    ),
  select: (job: string, version: number, batch: string) =>
    api<{ job: ReplicaJob }>(
      `/remix/jobs/${id(job)}/scenario/select`,
      body("POST", { expected_version: version, batch_id: batch }),
    ),
  materials: (job: string, version: number) =>
    api<{ job: { id: string } }>(
      `/remix/jobs/${id(job)}/materials`,
      body("POST", { expected_version: version }),
    ),
};
