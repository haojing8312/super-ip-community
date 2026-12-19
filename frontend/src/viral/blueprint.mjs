// A portable creative brief. Never put project IDs, media paths or consent in it.
export const format = "superip.viral/1";
const limits = { viral_edit: 30, viral_story: 60, viral_max: 30 };
function requireShape(o, fields) {
  if (
    !o ||
    typeof o !== "object" ||
    Array.isArray(o) ||
    Object.keys(o).length !== fields.length ||
    !fields.every((k) => Object.hasOwn(o, k))
  )
    throw new Error("配方字段不完整或含有未支持的字段");
}
function text(s, max) {
  if (typeof s !== "string" || s.length > max || s.includes("\u0000"))
    throw new Error("配方内的文字格式或长度不符");
  return s;
}
export function parseBrief(o) {
  requireShape(o, ["format", "recipe", "seconds", "goal", "cta", "preserve", "instructions", "beats"]);
  if (o.format !== format || typeof o.recipe !== "string" || !Object.hasOwn(limits, o.recipe))
    throw new Error("仅支持当前版本的爆款复刻配方");
  if (!Number.isInteger(o.seconds) || o.seconds < 1 || o.seconds > limits[o.recipe])
    throw new Error("配方时长超出范围");
  text(o.goal, 300);
  text(o.cta, 300);
  text(o.preserve, 1000);
  text(o.instructions, 12000);
  if (!Array.isArray(o.beats) || o.beats.length > 12) throw new Error("配方最多包含 12 个分镜");
  let previous = 0;
  for (const beat of o.beats) {
    requireShape(beat, ["start", "end", "visual", "line"]);
    if (
      !Number.isFinite(beat.start) ||
      !Number.isFinite(beat.end) ||
      beat.start < previous ||
      beat.end <= beat.start ||
      beat.end > o.seconds
    )
      throw new Error("请检查分镜的起止时间和重叠区间");
    text(beat.visual, 600);
    text(beat.line, 600);
    if (!beat.visual.trim() && !beat.line.trim()) throw new Error("每个分镜需要画面说明或台词");
    previous = beat.end;
  }
  return o;
}
export function exportBrief(form) {
  const d = form.direction;
  return parseBrief({
    format,
    recipe: form.recipe,
    seconds: form.duration_seconds,
    goal: d.goal,
    cta: d.cta,
    preserve: d.preserve,
    instructions: form.instructions,
    beats: d.beats.map(({ start, end, visual, line }) => ({ start, end, visual, line })),
  });
}
export function applyBrief(form, raw) {
  const brief = parseBrief(raw);
  if (brief.recipe !== form.recipe) throw new Error("请先切换至与配方一致的制作方式");
  return {
    duration_seconds: brief.seconds,
    instructions: brief.instructions,
    direction: {
      ...form.direction,
      goal: brief.goal,
      cta: brief.cta,
      preserve: brief.preserve,
      beats: brief.beats,
      authorized: false,
      marks: [],
    },
  };
}
