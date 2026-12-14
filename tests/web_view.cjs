// Run with node --test tests/web_view.cjs. No browser or third-party packages required.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const source = fs.readFileSync(path.join(__dirname, "../src/fse/web_static/app.js"), "utf8");
function view(expression, extra = {}) {
  const sandbox = { ...extra };
  return vm.runInNewContext(source.slice(0, source.indexOf('window.addEventListener("hashchange"')) + "\n" +
    'task = "test"; data = { tasks: [{ task }], jobs: [row], policy: report, generated_at:Date.now() };\n' + expression, sandbox);
}
const row = { task: "test", iteration: 7, job_id: "abc", kind: "hyperopt", stage: "search",
  progress: { epochs: 40 }, efficiency: { better: 6 } };
const report = { baseline: "control <demo>", searches: {7: {job: "abc", saved: 40, improved_all_three: 29,
  parent_improved_all_three: 6, baseline_iteration: 1}} };
test("efficiency uses the matching project target and keeps lineage separate", () => {
  const html = view("efficiency([row])", { row, report });
  assert.match(html, /基准三项改善/);
  assert.match(html, /29 \/ 40/);
  assert.match(html, /父版归因/);
  assert.doesNotMatch(view("efficiency([row])", {row: {...row, job_id: "another"}, report}), /29 \/ 40/);
  assert.doesNotMatch(view("data.tasks.push({ task: 'other' }); efficiency([row])", {row, report}), /29 \/ 40/);
  assert.doesNotMatch(view("efficiency([row])", {row, report: {}}), /6 \/ 40/);
});
test("stable hours use elapsed samples, unmeasured AI usage remains unknown", () => {
  const r = {...report, stability: {continuous_seconds: 7200, required_seconds: 86400,
    consecutive_decisions: 0, required_decisions: 4, checks: {archive_complete: false}}};
  const html = view("oversight(report)", {row, report:r});
  assert.match(html, /2 小时 0 分/);
  assert.match(html, /0 \/ 4/);
  assert.match(html, /未知/);
  assert.match(html, /待核验/);
  assert.doesNotMatch(html, /<demo>/);
});
test("paired comparison requires a verified matching fee and window", () => {
  const base = {...row, iteration: 1, window: "a", fee: "low", validated: true, net_usdt: 33};
  const trial = {...base, iteration: 2, net_usdt: 41};
  assert.match(view("deltaTable(base,trial)", {row,report,base,trial}), /\+8</);
  for (const diff of [{window:"b"}, {fee:"high"}, {validated:false}, {task:"other"}])
    assert.equal(view("deltaTable(base,trial)", {row,report,base,trial:{...trial,...diff}}), "");
});
test("scatter keeps zeroes, filters incomplete metrics and escapes parameter keys", () => {
  const epochs = [{epoch:1,net_usdt:0,mdd_pct:0,params:{"<img>":"x"}},{epoch:2,net_usdt:5,mdd_pct:null}];
  const html = view("distribution(epochs)", {row,report,epochs});
  assert.equal((html.match(/<circle /g)||[]).length,1);
  assert.doesNotMatch(html, /<img>|NaN|Infinity/);
  assert.equal(view("distribution([])", {row,report}), "");
});
test("service stability and independent strategy release remain separate", () => {
  const s = { clears_release: false, all_measured_checks_passed: true };
  const html = view("oversight(report)", {row, report: {stability:s}});
  assert.match(html, /已测分项<\/dt><dd>通过/);
  assert.match(html, /连续运行验收证据未发布/);
  assert.doesNotMatch(view("oversight(report)", {row, report:{stability:{clears_release:true}}}), /已测分项<\/dt><dd>通过/);
});
test("comparison only pairs project-referenced controls of the verified window and fee", () => {
  const a = {...row, iteration:1, validated:true, fee:"A", window:"T", net_usdt:12, metrics_basis:"account_review"};
  const b = {...a, iteration:2, net_usdt:15};
  const parent = {...a, iteration:3, net_usdt:19};
  const report = {baseline:"control", reviews:[{comparisons:[{control:1, trial:2, parent:3}]}]};
  const html = view("reviewComparison(report, group)", {row,report,group:[a,b,parent]});
  assert.match(html, /\+3</);
  assert.match(html, /-4</);
  for (const diff of [{fee:"B"},{validated:false},{task:"other"},{metrics_basis:null}])
    assert.equal(view("reviewComparison(report, group)", {row,report,group:[a,{...b,...diff},parent]}), "");
});
test("health, reset reasons and accepted native successors have distinct evidence", () => {
  const s = {health_window: {since: 100, fix_since: 5400, fix_seconds: 3660, clock: "CLOCK_BOOTTIME"},
    heartbeat_age: 11.8, sample_interval: 55, reset_history: [{at: 100, previous_seconds: 63, reason: "<fault>"}],
    acceptance: {through: 9000, missing: ["three_decisions"], passed: false},
    handoff_evidence: [{step: 12, source_iteration: 7, successor_iteration: 9, verdict: "<untrusted>", switched: true}],
    direction_changes: [{step: 12, source_iteration: 7, successor_iteration: 9, switched: true}],
    decisions: [{step: 12, action: "next", delivered: true, accepted: false}], checks: {current_audit: true}};
  const html = view("oversight(report)", {row, report: {stability: s}});
  for (const label of ["修复后观测", "1 小时 1 分", "计时重置记录", "&lt;fault&gt;", "核验至",
    "本轮证据核验", "有效接续凭证", "#7", "#9", "已换方向", "已送达", "未受理", "&lt;untrusted&gt;"]) {
    assert.ok(html.includes(label), label);
  }
  assert.doesNotMatch(html, /<fault>|<untrusted>|运行验收<\/dt><dd>通过/);
});
test("incomplete evidence cannot imply acceptance, a switch, or a clean history", () => {
  const html = view("oversight(report)", {row, report: {stability: {handoff_evidence: {},
    direction_changes: null, reset_history: false, acceptance: {passed: true}}}});
  assert.doesNotMatch(html, /已换方向|无重置|运行验收<\/dt><dd>通过/);
});
test("assurance is optional, requires complete positive-denominator coverage, and escapes untrusted fields", () => {
  const run = (report) => view("oversight(report)", {row, report});
  assert.match(run({}), /连续运行验收证据未发布/);
  const assurance = {schema_version:1, status:"passed", stale:false, release:"<release>", observed_at:1700000000,
    missing:[], coverage:{uptime:{verified:8,required:8}}, interventions:{manual_dispatch:0,direction_change:0},
    offline_handoffs:2, recoveries:[{at:1700000001,kind:"<restart>",outcome:"recovered",request:"<request>"}],
    usage:{research:{input_tokens:12,cached_input_tokens:3,output_tokens:4,calls:2}}};
  const html = run({stability:{assurance}});
  assert.match(html, /状态<\/dt><dd>通过/);
  assert.match(html, /&lt;release&gt;/);
  assert.match(html, /&lt;restart&gt;/);
  assert.match(html, /&lt;request&gt;/);
  assert.match(html, /缓存输入/);
  assert.doesNotMatch(html, /<release>|<restart>|<request>/);
  assert.match(run({stability:{assurance:{...assurance,coverage:{}}}}), /状态<\/dt><dd>待核验/);
  assert.match(run({stability:{assurance:{...assurance,coverage:{uptime:{verified:0,required:0}}}}}), /状态<\/dt><dd>待核验/);
  assert.match(run({stability:{assurance:{...assurance,missing:["usage"]}}}), /状态<\/dt><dd>待核验/);
  assert.match(run({stability:{assurance:{...assurance,missing:""}}}), /状态<\/dt><dd>待核验/);
  assert.match(run({stability:{assurance:{...assurance,stale:true}}}), /陈旧标记<\/dt><dd>是/);
  assert.match(run({stale:true,stability:{assurance}}), /状态<\/dt><dd>待核验/);
  const scoped = {task:"test",stability:{assurance}};
  for (const setup of ["data.generated_at -= 91000", "delete data.generated_at", "disconnected = true",
    "data.snapshot = {consistent:false}", "data.export_complete = false", "data.stale = true"])
    assert.match(view(setup + "; oversight(taskPolicy())", {row, report:scoped}), /状态<\/dt><dd>待核验/);
  const local = "data.tasks[0].policy = {discovery:{}}; oversight(taskPolicy())";
  assert.match(view(local, {row, report:scoped}), /状态<\/dt><dd>通过/);
  assert.doesNotMatch(view(local, {row, report:{...scoped,task:"other"}}), /状态<\/dt><dd>通过/);
  assert.doesNotMatch(view("data.tasks[0].policy={task:'other',stability:report.stability}; oversight(taskPolicy())",
    {row, report:scoped}), /状态<\/dt><dd>通过/);
  const coverage = Object.fromEntries(Array.from({length:64}, (_, i) => [i,{verified:1,required:1}]));
  coverage.last = {verified:0,required:1};
  for (const change of [{coverage}, {usage:{}}, {stale:undefined}, {release:" "}, {interventions:{}},
    {offline_handoffs:0}, {interventions:{manual:1}}, {recoveries:[{}]}, {observed_at:0},
    {usage:{research:{...assurance.usage.research,cached_input_tokens:15}}}])
    assert.match(run({stability:{assurance:{...assurance,...change}}}), /状态<\/dt><dd>待核验/);
  assert.match(view("oversight(null)", {row,report:null}), /证据未发布/);
  const malformed = run({stability:{assurance:{schema_version:"1",status:"<script>",coverage:["bad"],
    missing:"bad",interventions:"bad",usage:{bad:{input_tokens:-1}},recoveries:[null,"bad"]}}});
  assert.match(malformed, /状态未知/);
  assert.doesNotMatch(malformed, /<script>/);
});
test("awaiting response phase is localized", () => {
  assert.match(view("title('awaiting_response')", {row,report}), /等待响应/);
});
test("discovery handles legacy, escaped event text, targets and partial acceptance", () => {
  const run = (report) => view("discoveryView(report)", {row, report});
  assert.match(run({}), /尚未发布/);
  const html = run({discovery: {schema_version: 1, state: "discovering", counts: {ready: 2},
    targets: {ready: 3}, events: [null, {kind: "<tag>", detail: "<script>"}],
    sources: [{title: "<title>", url: "javascript:evil()"}], acceptance: {passed: true}}});
  assert.match(html, /正在联网探索/);
  assert.match(html, /2 \/ 3/);
  assert.match(html, /&lt;script&gt;/);
  assert.doesNotMatch(html, /<script>|javascript:|综合验收<\/dt><dd>通过/);
});
