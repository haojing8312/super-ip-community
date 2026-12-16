import { stages } from "../records.js";

// Actor indexes refer to the illustrated sheet. Only one actor owns a task.
export const crew = [
  ["总导演", ["projects", "creations"]],
  ["选题", ["learning", "brain", "topics"]],
  ["素材", ["downloads", "handoffs", "transcription", "preparation_speech"]],
  ["编剧", ["writing", "scripts", "creation_writing", "marketing"]],
  ["审稿", ["reviews"]],
  ["美术", ["scenes", "image_generate", "covers", "cover"]],
  ["录音", ["narration", "voices", "voice_clone", "tts", "audio_generate"]],
  ["摄影", ["video_generate", "replica", "media", "cloud"]],
  ["主播", ["avatar", "photo_avatar", "economy_avatar", "lip_sync"]],
  ["剪辑", ["editing", "edit"]],
  ["字幕", ["captions"]],
  ["发布", ["publish", "publishing", "manual_publishing"]],
  ["分发", ["content_prepare", "metadata", "preparation"]],
  ["获客", ["acquisition"]],
];
// Each target uses an existing workspace route. A click never submits a job.
export const destinations = {
  总导演: ["video_copy", "爆款流水线"],
  选题: ["plan", "内容计划"],
  素材: ["materials", "素材管理"],
  编剧: ["creation", "我的稿件"],
  审稿: ["creation", "我的稿件"],
  美术: ["materials", "素材管理"],
  录音: ["voices", "声音管理"],
  摄影: ["reference", "参考视频改编"],
  主播: ["media", "数字人视频"],
  剪辑: ["ai_edit", "AI 剪辑"],
  字幕: ["ai_edit", "AI 剪辑"],
  发布: ["publishing", "多渠道发布"],
  分发: ["accounts", "发布账号"],
  获客: ["acquisition", "智能获客"],
  内容创作: ["creation", "我的稿件"],
  录音制作: ["voices", "声音管理"],
  拍摄制作: ["media", "数字人视频"],
  后期剪辑: ["ai_edit", "AI 剪辑"],
};
const byCode = new Map(crew.flatMap(([, codes], i) => codes.map((code) => [code, i])));
export function owner(t) {
  return byCode.get(t.operation) ?? byCode.get(t.source);
}
export const rooms = [
  ["内容创作", [0, 1, 2, 3, 4, 5], 19, 48.8],
  ["录音制作", [6], 38.6, 47.7],
  ["拍摄制作", [7, 8], 19.4, 75.5],
  ["后期剪辑", [9, 10], 38.7, 75.5],
];
export const steps = ["选题", "文案", "音画", "剪辑", "发布", "获客"];
export function stageIndex(task) {
  return stages.findIndex((s) => s.id === task?.stage);
}
export function focusFor(actor) {
  if (actor == null) return -1;
  const index = rooms.findIndex(([, ids]) => ids.includes(actor));
  return index >= 0 ? index : actor === 13 ? 5 : 4;
}
export function roster(tasks) {
  const slots = crew.map(() => ({ count: 0, active: 0, waiting: 0, attention: 0 }));
  for (const task of tasks) {
    const slot = slots[owner(task)];
    if (!slot) continue;
    slot.count++;
    if (["active", "waiting", "attention"].includes(task.statusId)) slot[task.statusId]++;
  }
  return slots;
}
// A journal row represents the latest status, not a reconstructed sequence of stages.
export function history(tasks, now) {
  return tasks
    .filter((t) => t.at != null && t.at <= now && owner(t) != null)
    .slice(0, 18)
    .reverse();
}
export const dwell = 3;
export function replayAt(log, seconds) {
  return log[Math.floor(seconds / dwell)] ?? null;
}
