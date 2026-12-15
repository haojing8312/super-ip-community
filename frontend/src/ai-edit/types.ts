export type TimeRange = { start: number; end: number };

export type TranscriptSegment = TimeRange & { id: string; text: string };

export type FinalTranscriptSegment = TranscriptSegment & { source_start: number; source_end: number };
export type PackageTemplate = "none" | "clean" | "warm" | "outline";
export type PackageStyle = { font: string; font_size: number; color: string; outline_color: string; outline_width: number; position: "bottom" | "middle" | "top" };

export type CutSuggestion = TimeRange & {
  id: string;
  kind: "long_silence" | "exact_repeat" | "model_suggestion";
  reason: string;
  default_selected: false;
  evidence?: string;
  source_version?: number;
};

export type KeptInterval = {
  source_start: number;
  source_end: number;
  output_start: number;
  output_end: number;
};

export type EditVersion = {
  number: number;
  action: "initial" | "remove" | "undo" | "restore" | "transcript_import" | "transcript_edit" | string;
  created_at: string;
  parent_version?: number | null;
  output_duration: number;
  removed: (TimeRange & { reason?: string })[];
};

export type AiEditProject = {
  id: string;
  source_id: string;
  source_sha256: string;
  source_file_url?: string;
  original_filename?: string;
  source_media_job_id?: string | null;
  source_title?: string | null;
  duration: number;
  transcript: TranscriptSegment[];
  final_transcript?: FinalTranscriptSegment[];
  transcript_text_id: string | null;
  unmapped_correction_text?: string | null;
  transcript_status?: "required" | "ready" | "corrected";
  active_transcription_job_id?: string | null;
  transcription_status?: AsrJob["status"] | "not_started";
  suggestions: CutSuggestion[];
  current_version: number;
  versions: EditVersion[];
  kept_intervals: KeptInterval[];
  output_duration: number;
  media_job_id: string | null;
  base_media_job_id?: string | null;
  base_file_url?: string | null;
  package_template?: PackageTemplate | "talkcraft" | "numbered-effect" | null;
  package_style?: PackageStyle | null;
  output_file_url: string | null;
  caption_review_ids?: string[];
  created_at?: string;
  updated_at?: string;
};

export type AsrJob = {
  request_id?: string;
  id: string;
  status: "queued" | "running" | "succeeded" | "failed" | "cancelled" | "interrupted";
  stage: string;
  project_id?: string;
  expected_version?: number;
  text_id?: string | null;
  error?: { code: string; message: string } | null;
};

export type MediaEditJob = {
  id: string;
  request_id: string;
  project_id: string;
  kind: "render" | "package";
  expected_version: number;
  status: "queued" | "running" | "succeeded" | "failed" | "interrupted" | "cancelled";
  stage: string;
  progress: number;
  error: { code: string; message: string } | null;
  result_media_job_id: string | null;
  result_version?: number | null;
  cancel_requested?: boolean;
  created_at: string;
  updated_at: string;
};
