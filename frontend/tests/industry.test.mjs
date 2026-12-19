import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { validateIndustry, warningsFor, filtersFor } from "../src/viral/industry.mjs";
import { applyBrief } from "../src/viral/blueprint.mjs";

const load = (name, group = "industry") =>
  JSON.parse(
    readFileSync(new URL("../../examples/" + group + "/" + name + ".json", import.meta.url), "utf8"),
  );
for (const name of ["cafe", "retail", "factory"]) {
  test(name + " can be reused without carrying permissions or executing a task", () => {
    const kit = validateIndustry(load(name));
    assert.deepEqual(warningsFor(kit), []);
    assert.deepEqual(kit.brief, load(name, "viral"));
    assert.deepEqual(filtersFor(kit), {
      name: kit.name,
      intent: kit.intent.join(" "),
      negative: kit.negative.join(" "),
    });
    const patch = applyBrief(
      { recipe: kit.brief.recipe, direction: { marks: [{ time: 5 }], authorized: true } },
      kit.brief,
    );
    assert.equal(patch.direction.authorized, false);
    assert.deepEqual(patch.direction.marks, []);
    assert.equal(patch.direction.goal, kit.brief.goal);
    assert.equal("roles" in patch, false);
    assert.equal("profile" in patch, false);
  });
}
test("explicit redaction and strict fields", () => {
  const kit = load("cafe");
  for (const fields of [
    { format: "other" },
    { profile: "my-profile" },
    { authorized: true },
    { apiKey: "secret" },
    { intent: [] },
    { negative: ["a b"] },
    { avoid: [null] },
    { materials: ["C:/customer/file"] },
    { name: "abc@example.com" },
    { criteria: { ...kit.criteria, owner: "a" } },
    { brief: { ...kit.brief, marks: [] } },
    { brief: { ...kit.brief, goal: "https://example.com/" } },
    { brief: { ...kit.brief, cta: "13800000000" } },
    { brief: { ...kit.brief, seconds: 61 } },
  ]) {
    assert.throws(() => validateIndustry({ ...kit, ...fields }));
  }
});
test("local check blocks conflicting words, prohibited claims, missing audience and missing shots", () => {
  const kit = load("factory");
  kit.intent = ["打样报价"];
  kit.negative = ["报价"];
  kit.brief.beats[1].line = kit.avoid[0];
  kit.brief.cta = "";
  assert.equal(warningsFor(kit).length, 3);
  assert.throws(() => filtersFor(kit));
  kit.brief.beats = [];
  assert.match(warningsFor(kit).join(" "), /缺少分镜/);
});
