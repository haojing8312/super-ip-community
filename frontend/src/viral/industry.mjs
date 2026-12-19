import { parseBrief } from "./blueprint.mjs";

function shape(value, names) {
  if (
    !value ||
    typeof value !== "object" ||
    Array.isArray(value) ||
    Object.keys(value).length !== names.length ||
    names.some((k) => !Object.hasOwn(value, k))
  )
    throw Error("行业包字段不符，只接受约定字段");
}
function plain(value, limit = 300) {
  if (typeof value !== "string" || !value.trim() || value.length > limit || /[\u0000-\u001f]/u.test(value))
    throw Error("请检查行业包的文字和长度");
}
function entries(value, limit = 12, len = 160) {
  if (!Array.isArray(value) || !value.length || value.length > limit)
    throw Error("行业包清单为空或超过条数限制");
  for (const s of value) plain(s, len);
}
export function validateIndustry(value) {
  shape(value, [
    "format",
    "name",
    "position",
    "materials",
    "intent",
    "negative",
    "criteria",
    "avoid",
    "failures",
    "brief",
  ]);
  if (value.format !== "superip.industry/1") throw Error("不支持的行业包版本");
  plain(value.name, 60);
  plain(value.position, 500);
  shape(value.criteria, ["consult", "appointment", "sale"]);
  for (const rule of Object.values(value.criteria)) plain(rule);
  for (const key of ["materials", "failures", "avoid"]) entries(value[key]);
  for (const key of ["intent", "negative"]) {
    entries(value[key], 32, 30);
    if (value[key].some((term) => /[\s,，;；、]/u.test(term))) throw Error("筛选词中不能包含空白或分隔符");
  }
  parseBrief(value.brief);
  // Portable packages contain only editorial text. No external resource loading.
  const strings = [
    value.name,
    value.position,
    ...value.materials,
    ...value.intent,
    ...value.negative,
    ...value.avoid,
    ...value.failures,
    ...Object.values(value.criteria),
    value.brief.instructions,
    value.brief.cta,
    value.brief.preserve,
    value.brief.goal,
    ...value.brief.beats.flatMap((b) => [b.visual, b.line]),
  ];
  if (
    strings.some((s) =>
      /(?:https?|file):\/\/|[a-z]:[\\/]|\\\\|(?:^|[^0-9])1[3-9]\d{9}(?!\d)|(?:sk|wb)[-_][a-z0-9_-]{15,}|bearer\s+\S+|[\w.+-]+@[\w.-]+\.\w+/iu.test(
        s,
      ),
    )
  )
    throw Error("发现疑似联系方式、网址、本机路径或凭据，请先脱敏");
  return value;
}
export function warningsFor(kit) {
  const b = kit.brief;
  const content = [b.goal, b.cta, b.instructions, b.preserve, ...b.beats.flatMap((x) => [x.visual, x.line])]
    .join("\n")
    .toLowerCase();
  const issues = [];
  if (!b.beats.length) issues.push("配方缺少分镜");
  if (!b.goal.trim() || !b.cta.trim()) issues.push("请填写目标受众和行动引导");
  for (const keyword of kit.avoid)
    if (content.includes(keyword.toLowerCase())) issues.push("分镜中含有需核对的表述：" + keyword);
  for (const positive of kit.intent)
    if (kit.negative.some((neg) => positive.toLowerCase().includes(neg.toLowerCase())))
      issues.push("高意向词会被排除：" + positive);
  return issues;
}
export function filtersFor(kit) {
  validateIndustry(kit);
  if (warningsFor(kit).length) throw Error("请先处理自检提醒");
  return { name: kit.name, intent: kit.intent.join(" "), negative: kit.negative.join(" ") };
}
