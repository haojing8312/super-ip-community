import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
// Only literals/JSX text, never comments or API property names. This is a guard
// against known internal wording, not a replacement for customer-copy review.
const rules = [
  ["内部计价", /实际成本|成本倍率|计费倍率|供应商实际费用|加价倍数|成本\s*[×*]|积分\/元结算/],
  ["研发和测试说明", /验收|联调|冒烟|占桩|夹具/],
  ["实现术语", /执行器|适配器|向量化|产物|快照|回执(?!行)|接续|续接|受控|幂等|管线契约/],
  ["重复说明", /声音已准备好|已登记，可用于云端视频|记录自动同步|进度与积分状态会自动更新|生成完成后可在这里预览|视频与封面已就绪|成片、封面和文案已就绪|已授权，可选择|已通过检查，可直接使用|外观已统一为暖灰与暖金主题/],
  ["重复操作指引", /生成后可查看最终封面|查看剪辑建议和制作进度|已与当前设置一致|选择模型后，可测试实际调用|重新打开工作台仍可查看历史记录|声音克隆成功后可重复用于配音|完成后可以重复用于配音|沟通记录会显示在这里/],
];
const failures = [];
let files = 0;
function inspect(file) {
  files++;
  const source = ts.createSourceFile(file, fs.readFileSync(file, "utf8"), ts.ScriptTarget.Latest, true);
  function visit(node) {
    if (ts.isStringLiteralLike(node) || ts.isJsxText(node) || ts.isTemplateHead(node) || ts.isTemplateMiddle(node) || ts.isTemplateTail(node)) {
      for (const [label, pattern] of rules) {
        if (pattern.test(node.text)) {
          const { line } = source.getLineAndCharacterOfPosition(node.getStart(source));
          failures.push(`${path.relative(root, file)}:${line + 1} [${label}] ${node.text.trim().slice(0, 110)}`);
        }
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
}
function walk(dir, extensions = /\.tsx?$/) {
  for (const item of fs.readdirSync(dir, { withFileTypes: true })) {
    const file = path.join(dir, item.name);
    if (item.isDirectory()) walk(file, extensions);
    else if (extensions.test(file)) inspect(file);
  }
}
walk(path.join(root, "src"));
if (failures.length) {
  console.error("用户界面文案包含内部说明，请改成用户需要的状态、费用和操作：\n" + failures.join("\n"));
  process.exitCode = 1;
} else {
  console.log(`Customer copy check passed (${files} frontend files).`);
}
