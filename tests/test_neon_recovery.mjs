import assert from "node:assert/strict";
import { test } from "node:test";
import handler from "../neon/functions/gtrrecovery/index.mjs";

const slot = "2026-12-28T01:00:00Z";
const tick = "2026-12-28T01:50:00Z";
const invocation = "local-test-id";
const trigger = { type: "schedule", id: "trigger-0cf132f5-158e-408e-9ba2-e9cf4e0c0afc", name: "global-trend-radar-recovery" };
const completed = { id: 123, event: "schedule", head_branch: "main", status: "completed", conclusion: "success", created_at: "2026-12-28T01:38:00Z" };
const recovery = (workflow) => ({ id: 456, event: "workflow_dispatch", head_branch: "main", status: "completed", conclusion: "success", created_at: tick, display_title: (workflow === "market-news.yml" ? "market-recovery/" : "neon-recovery/") + slot });

async function execute({ trend=[completed], market=[], timestamp=tick, bodyInvocation=invocation, triggerId=trigger.id, header=true, errorMarket=false }={}) {
  const original = { fetch: globalThis.fetch, dateNow: Date.now, setTimeout: globalThis.setTimeout, token: process.env.GITHUB_TOKEN, log: console.log };
  let now=Date.parse(timestamp);
  const calls=[];
  globalThis.fetch=async (url, options={})=>{
    const workflow = new URL(url).pathname.split("/").at(-2);
    assert.ok(["radar.yml","market-news.yml"].includes(workflow));
    calls.push({ workflow, method: options.method || "GET", body: options.body ? JSON.parse(options.body) : null });
    if (workflow === "market-news.yml" && errorMarket) return new Response("test error", {status:503});
    if (options.method === "POST") return new Response(null, {status:204});
    return Response.json({workflow_runs: workflow === "radar.yml" ? trend : market});
  };
  Date.now=()=>now;
  globalThis.setTimeout=(callback,ms)=>{now+=ms;queueMicrotask(callback);return 0;};
  process.env.GITHUB_TOKEN="mock-not-a-real-secret";
  console.log=()=>{};
  try {
    const req=new Request("https://example.invalid/recovery", {method:"POST", headers:header?{"x-neon-trigger-invocation-id":invocation}: {},body:JSON.stringify({version:1,invocation_id:bodyInvocation,trigger:{...trigger,id:triggerId},data:{scheduled_at:tick}})});
    const response=await handler.fetch(req);
    return {status:response.status, body:await response.json(), calls, dispatches:calls.filter(c=>c.method==="POST")};
  } finally {
    globalThis.fetch=original.fetch;Date.now=original.dateNow;globalThis.setTimeout=original.setTimeout;console.log=original.log;
    if (original.token===undefined) delete process.env.GITHUB_TOKEN;else process.env.GITHUB_TOKEN=original.token;
  }
}

test("missing Market slot recovered exactly once while successful Trend remains untouched",async()=>{
  const r=await execute();
  assert.equal(r.status,200);
  assert.deepEqual(r.dispatches, [{workflow:"market-news.yml",method:"POST",body:{ref:"main",inputs:{recovery_slot:slot,recovery_invocation:invocation}}}]);
  assert.equal(r.body.action,"skipped_primary_success");
});
test("both successful scheduled runs produce no dispatch",async()=>{
  const r=await execute({market:[completed]});
  assert.deepEqual(r.dispatches,[]);
  assert.ok(r.calls.some(c=>c.workflow==="market-news.yml"));
});
test("already accepted Market recovery not duplicated",async()=>{
  const r=await execute({market:[recovery("market-news.yml")]});
  assert.deepEqual(r.dispatches,[]);
});
test("Trend missing and Market existing: only Trend recovery dispatched",async()=>{
  const r=await execute({trend:[],market:[completed]});
  assert.equal(r.status,200);
  assert.deepEqual(r.dispatches.map(c=>c.workflow),["radar.yml"]);
  assert.equal(r.body.action,"dispatched");
});
test("both missing: each workflow gets its own exact slot",async()=>{
  const r=await execute({trend:[],market:[]});
  assert.deepEqual(r.dispatches.map(c=>c.workflow).sort(),["market-news.yml","radar.yml"]);
  assert.ok(r.dispatches.every(c=>c.body.inputs.recovery_slot===slot));
});
test("Market read failure cannot block Trend fallback",async()=>{
  const r=await execute({trend:[],errorMarket:true});
  assert.equal(r.status,200);
  assert.deepEqual(r.dispatches.map(c=>c.workflow),["radar.yml"]);
});
test("no trusted scheduler header means no calls",async()=>{
  const r=await execute({header:false});
  assert.equal(r.status,401); assert.equal(r.calls.length,0);
});
test("invalid Market trigger identity or mismatched invocation stops Market requests",async()=>{
  for (const options of [{triggerId:"wrong"},{bodyInvocation:"wrong"}]){
    const r=await execute(options);
    assert.ok(!r.calls.some(c=>c.workflow==="market-news.yml"));
  }
});
test("late delivery may not replay a closed Market hour",async()=>{
 const r=await execute({timestamp:"2026-12-28T02:00:00Z"});
 assert.ok(!r.calls.some(c=>c.workflow==="market-news.yml"));
});

test("Market native run still in progress at deadline is not duplicated",async()=>{
  const r=await execute({market:[{...completed,status:"in_progress",conclusion:null}]});
  assert.deepEqual(r.dispatches,[]);
});
test("failed native Market run gets one recovery",async()=>{
  const r=await execute({market:[{...completed,conclusion:"failure"}]});
  assert.deepEqual(r.dispatches.map(c=>c.workflow),["market-news.yml"]);
});
