import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import ts from "typescript";
const source = await readFile(new URL("../src/template-library-selection.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, {compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ESNext}}).outputText;
const {latestTemplateSelections: latest, templateDurationLabel: duration, templateTimeLabel: time, templateSampleNote: note} = await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`);
assert.deepEqual(latest(["tpl.paper.r1"],[{id:"tpl.paper.r2"}]),["tpl.paper.r2"]);
assert.deepEqual(latest(["tpl.paper.r1"],[{id:"tpl.paper.r1"},{id:"tpl.paper.r2"}]),["tpl.paper.r1"]);
assert.deepEqual(latest(["tpl.paper.r1"],[{id:"tpl.other.r2"}]),["tpl.paper.r1"]);
assert.deepEqual(latest(["01","video-talkcraft"],[{id:"adu-paper-balance"}]),["01","video-talkcraft"]);
assert.deepEqual(latest(["tpl.paper.r1"],[{id:"tpl.paper.r2"},{id:"tpl.paper.r3"}]),["tpl.paper.r1"]);
const original=["tpl.paper.r1"];latest(original,[{id:"tpl.paper.r2"}]);assert.deepEqual(original,["tpl.paper.r1"]);
console.log("6 template selection compatibility assertions passed");
assert.equal(duration({min_seconds:6,max_seconds:null}),"6 秒起");
assert.equal(duration({min_seconds:4.233333333333333,max_seconds:null}),"4.23 秒起");
assert.equal(duration({min_seconds:2.6166666666666667}),"2.62 秒起");
assert.equal(duration({max_seconds:60}),"最长 1 分钟");
assert.equal(duration({min_seconds:6,max_seconds:60}),"至少 6 秒，最长 1 分钟");
assert.equal(duration({min_seconds:6,max_seconds:6}),"6 秒");
assert.equal(duration({min_seconds:null,max_seconds:null}),"");
assert.equal(duration({min_seconds:NaN,max_seconds:Infinity}),"");
assert.equal(duration({min_seconds:0,max_seconds:-1}),"");
console.log("9 template duration boundary assertions passed");
const exact = Object.freeze({min_seconds:4.233333333333333,max_seconds:600});
assert.equal(duration(exact),"至少 4.23 秒，最长 10 分钟");
assert.equal(exact.min_seconds,4.233333333333333);
assert.equal(exact.max_seconds,600);
assert.equal(duration({min_seconds:0.8,max_seconds:168.5}),"至少 0.8 秒，最长 2 分 48.5 秒");
assert.equal(duration({min_seconds:0.8,max_seconds:194.002721}),"至少 0.8 秒，最长 3 分 14 秒");
for (const [seconds, expected] of [
  [4.233333333333333,"4.23 秒"], [2.6166666666666667,"2.62 秒"],
  [0.8,"0.8 秒"], [0,"0 秒"], [59.99,"59.99 秒"], [59.999,"1 分钟"],
  [60,"1 分钟"], [60.05,"1 分 0.05 秒"], [168.5,"2 分 48.5 秒"],
  [194.002721,"3 分 14 秒"], [600,"10 分钟"],
  [NaN,"时长未知"], [Infinity,"时长未知"], [-1,"时长未知"],
]) assert.equal(time(seconds),expected);
assert.equal(note("作者样例；固定画面 168.5 秒，配音不可超过此时长"),"作者样例；固定画面 2 分 48.5 秒，配音不可超过此时长");
assert.equal(note("作者样例；固定画面 194.003 秒，配音不可超过此时长；需提供对应视频素材"),"作者样例；固定画面 3 分 14 秒，配音不可超过此时长；需提供对应视频素材");
assert.equal(note("作者旧版本样例 2.7.3；当前模板 2.7.4"),"作者旧版本样例 2.7.3；当前模板 2.7.4");
console.log("22 template duration precision, minute rollover and sample-note assertions passed");
