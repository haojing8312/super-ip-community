import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { parseBrief, exportBrief, applyBrief } from "../src/viral/blueprint.mjs";

const sample = name => JSON.parse(readFileSync(new URL("../../examples/viral/" + name + ".json",import.meta.url),"utf8"));
const current = {
  recipe:"viral_edit", duration_seconds:8, facts:"业务资料", script:"正文",instructions:"拍清楚",
  parameters:{key:"fake-local-config"}, roles:{people:["opaque-id"]},
  direction:{goal:"面向谁",cta:"留言",preserve:"杯子",marks:[{description:"原片标记"}],authorized:true,
    beats:[{start:0,end:4,visual:"开场",line:""},{start:4,end:8,visual:"",line:"收尾"}]},
};

test("three published recipes resolve to distinct routes and fit their selected duration",()=>{
  const routes=new Set();
  for(const name of ["cafe","retail","factory"]){
    const b=parseBrief(sample(name));
    routes.add(b.recipe);
    assert.equal(b.beats.at(-1).end,b.seconds);
  }
  assert.equal(routes.size,3);
});
test("portable brief excludes billing inputs, IDs, raw business text, marks and consent",()=>{
  const brief=exportBrief(current);
  const encoded=JSON.stringify(brief);
  for(const term of ["opaque-id","fake-local-config","原片标记","业务资料","正文","authorized","parameters","marks"])assert.equal(encoded.includes(term),false,term);
  const result={...current,...applyBrief(current,JSON.parse(encoded))};
  assert.deepEqual(result.direction.beats,current.direction.beats);
  assert.equal(result.direction.authorized,false);
  assert.deepEqual(result.direction.marks,[]);
  assert.equal(result.roles,current.roles);
  assert.equal(current.direction.authorized,true);
});
test("import refuses foreign capabilities, malformed fields and invalid intervals",()=>{
  const b=sample("cafe"),one=b.beats[0];
  for(const patch of [{format:"v2"},{recipe:"constructor"},{seconds:NaN},{seconds:31},{authorized:true},{url:"https://invalid.example"},{parameters:{}},{goal:1},{beats:Array(13).fill(one)},{beats:[one,one]},{beats:[{...one,start:-2}]},{beats:[{...one,end:b.seconds+1}]},{beats:[{...one,visual:" ",line:""}]},{beats:[{...one,asset:"private"}]}]){
    assert.throws(()=>parseBrief({...b,...patch}));
  }
  assert.throws(()=>applyBrief(current,sample("retail")));
});
