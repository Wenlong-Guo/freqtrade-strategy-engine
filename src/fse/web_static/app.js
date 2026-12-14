"use strict";
const $ = (id) => document.getElementById(id);
const views = {
  overview: ["研究总览", "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z"],
  tasks: ["任务中心", "M8 6H4v15h16V6h-4M8 3h8v5H8zM8 13h8M8 17h5"],
  history: ["作业历史", "M3 12a9 9 0 1 0 2-6L3 8m0-5v5h5m4-1v6l4 2"],
  versions: [
    "策略版本",
    "M6 7v10m12-9c0 7-12 3-12 9M3 5a3 3 0 1 0 6 0a3 3 0 1 0-6 0M3 19a3 3 0 1 0 6 0a3 3 0 1 0-6 0M15 5a3 3 0 1 0 6 0a3 3 0 1 0-6 0",
  ],
  hyperopt: ["Hyperopt", "M5 20V9M12 20V3M19 20v-6M2 20h20"],
  compare: ["收益对比", "M3 3v18h18M7 15l5-7 4 3 5-6M7 18l5-3 4 1 5-5"],
  efficiency: ["搜索效率", "M4 18a10 10 0 1 1 16 0H4Zm8-4 5-6M7 10l1 1M11 6v1"],
  research: ["研究记录", "M4 4h13l3 3v13H4zM8 9h7M8 13h8M8 17h5"],
  discovery: ["自主研究", "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14M15 15l6 6M7 10h6M10 7v6"],
  promotion: ["队列与晋级", "M4 5h16M4 12h10M4 19h7M15 17l2 2 5-7"],
  oversight: ["稳定性与用量", "M2 12h5l3-8 4 16 3-8h5"],
  alerts: ["异常中心", "M12 3 2 20h20L12 3zm0 6v4m0 3v.5"],
};
const labels = {
  completed: "已完成",
  succeeded: "已完成",
  running: "运行中",
  claimed: "已领取",
  failed: "失败",
  paused: "已暂停",
  active: "进行中",
  queued: "排队中",
  ready: "就绪",
  pending: "待处理",
  submitted: "已提交",
  prepared: "已准备",
  cancelled: "已取消",
  budget_exhausted: "额度用尽",
  training: "训练",
  ordinary_training: "普通训练",
  backtest: "回测",
  hyperopt: "Hyperopt",
  acceptance: "技术验收",
  search: "正式搜索",
  extension: "追加搜索",
  study: "固定调研",
  native_fse_result: "原生 FSE 结果",
  native_backtest_summary: "原生回测汇总",
  stored_fse_analysis: "FSE 已存分析",
  account_review: "独立账户复核",
  fixed_candidate_study: "固定调研",
  long: "多",
  short: "空",
  collecting: "接收中",
  archiving: "归档中",
  reconciling: "核对中",
  account_review: "账户复算",
  analyzing: "分析中",
  computing: "计算中",
  blocked: "需处理",
  planning: "研究规划",
  deciding: "研究决策中",
  awaiting_decision: "待分析",
  awaiting_response: "等待响应",
  verify_response: "核对原始响应",
  awaiting_native: "等待原生计算",
  waiting_recovery: "等待恢复",
  native_dispatch: "派发中",
  native_execution: "原生计算中",
  receipt_collection: "接收回执",
  retry_wait: "等待重试",
  historical: "历史记录",
  retest: "固定复验",
  searching: "搜索中",
  proposed: "已提出",
  evidence_required: "待补证",
  validating: "复验中",
  promising: "待审查",
  rejected: "已淘汰",
  unknown: "未分类",
  double: "双倍费",
  base: "基础费",
  unavailable: "不可用",
};
const has = (v) => v !== null && v !== undefined && v !== "";
const esc = (v) =>
  String(has(v) ? v : "—").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
const flat = (v) => (typeof v === "object" && v !== null ? JSON.stringify(v) : String(v ?? ""));
const txt = (v) => esc(flat(v));
const title = (v) => esc(labels[v] ?? v);
const num = (v, d = 2) =>
  has(v) && Number.isFinite(Number(v))
    ? Number(v).toLocaleString("zh-CN", { maximumFractionDigits: d })
    : "—";
const pct = (v, d = 2) => (has(v) ? num(v, d) + "%" : "—");
const signed = (v) =>
  '<span class="' + (v > 0 ? "positive" : v < 0 ? "negative" : "") + '">' + num(v) + "</span>";
const moment = (v) => (!has(v) ? NaN : typeof v === "number" && v < 1e11 ? v * 1000 : new Date(v).getTime());
const date = (v) =>
  Number.isFinite(moment(v)) ? new Date(moment(v)).toLocaleString("sv-SE").slice(0, 19) : "—";
const duration = (v) =>
  !has(v) || v < 0 || !Number.isFinite(+v)
    ? "—"
    : v < 60
      ? Math.round(v) + " 秒"
      : v < 3600
        ? Math.floor(v / 60) + " 分"
        : Math.floor(v / 3600) + " 小时 " + Math.floor((v % 3600) / 60) + " 分";
const elapsed = (j) =>
  duration(
    ((moment(j.ended_at) || (live(j) ? moment(data.generated_at) : NaN)) - moment(j.started_at)) / 1000,
  );
const live = (j) => ["running", "claimed", "queued", "submitted"].includes(j?.state);
const bad = (j) => ["failed", "blocked", "error", "cancelled", "interrupted"].includes(j?.state) || j?.error;
const tag = (s) =>
  '<span class="pill ' +
  (bad({ state: s })
    ? "bad"
    : live({ state: s }) || s === "active"
      ? "active"
      : s === "completed" || s === "succeeded"
        ? "good"
        : "") +
  '">' +
  title(s) +
  "</span>";
const link = (j) => '<a href="#job/' + encodeURIComponent(j.job_id) + '">#' + esc(j.iteration) + "</a>";
const option = (v, t, sel) =>
  '<option value="' +
  esc(v) +
  '"' +
  (String(sel) === String(v) ? " selected" : "") +
  ">" +
  esc(t) +
  "</option>";
const empty = (s = "当前快照暂无相关记录") => '<div class="empty">' + esc(s) + "</div>";
const head = (s, note = "", extra = "") =>
  '<div class="heading"><div><h1>' +
  s +
  "</h1>" +
  (note ? '<p class="sub">' + note + "</p>" : "") +
  "</div>" +
  extra +
  "</div>";
const block = (s, body, more = "") =>
  '<section class="block"><div class="row"><h2>' + s + "</h2>" + more + "</div>" + body + "</section>";
const info = (obj, wide = true) =>
  "<dl" +
  (wide ? ' class="info"' : "") +
  ">" +
  Object.entries(obj)
    .map(([k, v]) => "<div><dt>" + esc(k) + "</dt><dd>" + v + "</dd></div>")
    .join("")
    .replace(wide ? /<\/?div>/g : /^$/g, "") +
  "</dl>";
const totals = (arr) =>
  '<div class="lineup">' +
  arr.map(([n, v]) => "<div><span>" + esc(n) + "</span><b>" + v + "</b></div>").join("") +
  "</div>";
const warn = (s) => (s ? '<p class="warning">' + txt(s) + "</p>" : "");
function table(headers, rows, wrap = []) {
  if (!rows.length) return empty();
  return (
    '<div class="scroll" tabindex="0"><table><thead><tr>' +
    headers.map((k) => "<th>" + esc(k) + "</th>").join("") +
    "</tr></thead><tbody>" +
    rows
      .map(
        (cells) =>
          "<tr>" +
          cells
            .map((v, i) => "<td" + (wrap.includes(i) ? ' class="wrap"' : "") + ">" + v + "</td>")
            .join("") +
          "</tr>",
      )
      .join("") +
    "</tbody></table></div>"
  );
}
let data = { tasks: [], jobs: [] },
  task = "",
  cache = new Map(),
  revision = 0,
  disconnected = false,
  loading = false;
const filters = {};
function pageRows(key, list, fn, per = 20) {
  const pages = Math.ceil(list.length / per) || 1;
  const i = (filters[key] = Math.min(pages, Math.max(1, filters[key] || 1)));
  const nav =
    pages > 1
      ? '<div class="pages"><button data-page="' +
        key +
        '" data-delta="-1" ' +
        (i === 1 ? "disabled" : "") +
        ">上一页</button>" +
        i +
        " / " +
        pages +
        " · " +
        list.length +
        ' 条<button data-page="' +
        key +
        '" data-delta="1" ' +
        (i === pages ? "disabled" : "") +
        ">下一页</button></div>"
      : "";
  return fn(list.slice((i - 1) * per, i * per)) + nav;
}
function picker(key, options, any) {
  return (
    '<select aria-label="' +
    esc(any) +
    '" data-filter="' +
    key +
    '">' +
    (any ? option("", any, filters[key]) : "") +
    options.map(([v, t]) => option(v, t, filters[key])).join("") +
    "</select>"
  );
}
function chart(series, key, caption, unit = "") {
  const items = series.map((s) =>
    s.rows.filter((r) => has(r[key]) && isFinite(+r[key]) && isFinite(moment(r.at))),
  );
  const all = items.flat();
  if (all.length < 2) return empty("归档中没有足够的" + caption + "数据");
  let lo = Infinity,
    hi = -Infinity,
    start = Infinity,
    end = -Infinity;
  for (const p of all) {
    lo = Math.min(lo, +p[key]);
    hi = Math.max(hi, +p[key]);
    start = Math.min(start, moment(p.at));
    end = Math.max(end, moment(p.at));
  }
  if (lo === hi) {
    lo -= 1;
    hi += 1;
  }
  const x = (t) => 83 + (680 * (t - start)) / Math.max(end - start, 1),
    y = (n) => 22 + (185 * (hi - n)) / (hi - lo);
  let svg = '<svg class="chart" viewBox="0 0 785 245" role="img" aria-label="' + esc(caption) + '">';
  for (let i = 0; i <= 4; i++) {
    const n = lo + ((hi - lo) * i) / 4;
    svg +=
      '<path class="grid" d="M83 ' +
      y(n) +
      'h680"/><text class="axis" x="76" y="' +
      (y(n) + 4) +
      '" text-anchor="end">' +
      num(n, Math.abs(n) > 1000 ? 0 : 2) +
      unit +
      "</text>";
    const t = start + ((end - start) * i) / 4;
    svg +=
      '<text class="axis" y="232" x="' +
      x(t) +
      '" text-anchor="' +
      (i === 0 ? "start" : i === 4 ? "end" : "middle") +
      '">' +
      date(t).slice(0, 10) +
      "</text>";
  }
  items.forEach((rows, i) => {
    if (!rows.length) return;
    const step = Math.max(1, Math.ceil(rows.length / 900)),
      points = [];
    for (let p = 0; p < rows.length; p += step) {
      const bin = rows.slice(p, p + step);
      let min = bin[0],
        max = min;
      for (const r of bin) {
        if (+r[key] < +min[key]) min = r;
        if (+r[key] > +max[key]) max = r;
      }
      points.push(
        ...[...new Set([bin[0], min, max, bin.at(-1)])].sort((a, b) => moment(a.at) - moment(b.at)),
      );
    }
    const d = points
      .map((r, j) => (j ? "L" : "M") + x(moment(r.at)).toFixed(2) + " " + y(+r[key]).toFixed(2))
      .join("");
    svg +=
      '<path d="' +
      d +
      '" fill="none" stroke="' +
      (i ? "#536ac3" : "#007f75") +
      '" stroke-width="1.8" stroke-linejoin="round"/>';
  });
  return (
    '<div class="legend">' +
    series
      .map((s, i) => '<span><i class="series ' + (i ? "two" : "one") + '"></i>' + esc(s.name) + "</span>")
      .join("") +
    '</div><div class="plot">' +
    svg +
    "</svg></div>"
  );
}
function ledger(rows) {
  return table(
    ["作业", "策略版本", "阶段", "状态", "单边费率", "净利润 / USDT", "日度夏普", "回撤", "耗时", "开始时间"],
    rows.map((j) => [
      link(j),
      esc(j.version),
      title(j.stage || j.kind),
      tag(j.state),
      esc(j.fee),
      signed(j.net_usdt),
      num(j.sharpe, 4),
      pct(j.mdd_pct),
      elapsed(j),
      date(j.started_at || j.prepared_at),
    ]),
  );
}
function stage(j) {
  if (!j) return empty();
  const p = j.progress || {},
    ratio = has(p.epochs) && p.total > 0 ? (100 * p.epochs) / p.total : null;
  return (
    '<section class="stage"><div class="row"><h2>' +
    link(j) +
    "　" +
    title(j.kind) +
    " · " +
    title(j.stage || p.phase || j.state) +
    "</h2>" +
    tag(j.state) +
    '</div><div><div class="row"><strong>' +
    (has(ratio) ? num(p.epochs) + " <small>/ " + num(p.total) + " 轮</small>" : title(p.phase || j.state)) +
    '</strong><b class="key">' +
    (has(ratio) ? pct(ratio, 1) : "") +
    "</b></div>" +
    (has(ratio)
      ? '<progress aria-label="已保存轮次" value="' +
        Math.max(0, Math.min(100, ratio)) +
        '" max="100"></progress>'
      : "") +
    '<div class="row"><small>' +
    esc(j.version) +
    "</small><small>" +
    (live(j) ? "已运行 " : "耗时 ") +
    elapsed(j) +
    "</small></div></div>" +
    info(
      {
        实际进程: num(p.workers),
        "CPU 使用率": pct(p.cpu_pct, 0),
        内存: has(p.memory_mb) ? num(p.memory_mb / 1024, 2) + " GiB" : "—",
        [live(j) ? "预计剩余" : "保存时间"]: live(j) ? duration(p.eta_seconds) : date(j.ended_at).slice(5),
      },
      false,
    ) +
    (p.warning ? "<p>" + txt(p.warning) + "</p>" : "") +
    "</section>"
  );
}
function overview(rows, t) {
  const active = rows.find((j) => ["running", "claimed"].includes(j.state)) || rows.find(live) || rows[0],
    ok = rows.filter((j) => j.validated === true),
    failures = rows.filter(bad),
    recent = rows.find((j) => has(j.net_usdt) && j.validated && j.metrics_basis === "account_review");
  const report = taskPolicy(t);
  const meta = info({
    经济基准: txt(report.baseline),
    最近进展: date(active?.progress?.updated_at || active?.ended_at || active?.started_at),
    当前阶段: title(t.phase || active?.progress?.phase || active?.stage),
    决策步数: num(t.step),
    剩余额度: budget(t.budget_remaining),
    下一步: txt(t.next_action),
    授权截止: date(t.deadline),
  });
  let html =
    head("研究总览", esc(t.task), tag(t.state)) +
    warn(t.pause_reason) +
    '<div class="split">' +
    stage(active) +
    block("接续状态", meta, '<a href="#tasks">查看任务</a>') +
    "</div>";
  if (data.snapshot?.consistent === false || data.export_complete === false) {
    html += warn(
      data.snapshot?.consistent === false
        ? "读取期间事件流发生变化；本页标记为非一致快照，请刷新后核对。"
        : "快照尚未完整：仍有作业或证据待导出.",
    );
  }
  if (report.stability) html += totals(continuity(report.stability));
  html += totals([
    ["作业总数", rows.length],
    ["已验证", ok.length],
    ["Hyperopt", rows.filter((r) => r.kind === "hyperopt").length],
    [
      "已保存轮次",
      num(rows.filter((r) => r.kind === "hyperopt").reduce((n, r) => n + (+r.progress?.epochs || 0), 0)),
    ],
    ["异常作业", failures.length],
  ]);
  html += block("近期作业", ledger(rows.slice(0, 6)), '<a href="#history">全部作业</a>');
  if (report.baseline || report.queue) html += policyReport(report, rows);
  if (recent?.metrics_basis === "account_review")
    html += block("最近已复核的账户权益", '<div id="latest-chart"></div>', link(recent));
  return html;
}
function taskPolicy(t = data.tasks.find((r) => r.task === task)) {
  const report = data.policy;
  const shared = report && (report.task ? report.task === task : data.tasks.length === 1) ? report : {};
  if (!t?.policy) return shared;
  if (t.task !== task || (t.policy.task && t.policy.task !== task)) return {};
  // A task-local discovery report may accompany a separate project stability report.
  if (t.policy.stability === undefined && shared.stability)
    return { ...t.policy, stability: shared.stability, stale: shared.stale || t.policy.stale };
  return t.policy;
}
function searchReview(j) {
  const row = taskPolicy().searches?.[j.iteration];
  return row && row.job === j.job_id && j.task === task ? row : {};
}
const ratioText = (n, total) => has(n) ? num(n) + (has(total) ? " / " + num(total) : "") : "—";
function continuity(s = {}) {
  return [
    ["连续健康", duration(s.continuous_seconds)],
    ["健康目标", duration(s.required_seconds)],
    ["连续有效接续", ratioText(s.consecutive_decisions, s.required_decisions)],
    ["已核验正式搜索", num(s.confirmed_searches)],
    ["已恢复 / 已完成", ratioText(s.historical_archive_count, s.completed_count)],
  ];
}
const checks = {
  current_audit: "本轮证据核验",
  continuous_48h: "连续服务健康", automatic_rejection_handoff: "落选自动换方向",
  healthy_sample: "健康采样", native_duplicate_audit: "原生作业去重审计",
  unexplained_idle: "无解释空转审计", agent_polling: "计算期间 AI 轮询审计",
  fault_injection: "故障恢复演练", session_takeover: "会话接管", three_decisions: "连续有效接续",
  full_search: "正式搜索闭环", verified_large_search: "大空间搜索核验",
  archive_complete: "归档恢复", unique_jobs: "作业唯一", unique_requests: "请求唯一", balanced_debits: "额度对账",
};
function observationDetails(s) {
  const w = s.health_window, acceptance = s.acceptance;
  if (!w || typeof w !== "object") return "";
  const missing = Array.isArray(acceptance?.missing) ? acceptance.missing : [];
  const resets = Array.isArray(s.reset_history) ? s.reset_history : [];
  return block("计时依据", info({
    计时方式: txt(w.clock), 已核验起点: date(w.verified_from ?? w.since), 核验至: date(acceptance?.through),
    修复生效: date(w.fix_since), 修复后观测: duration(w.fix_seconds),
    心跳距采样: duration(s.heartbeat_age), 采样间隔: duration(s.sample_interval),
    待核验项: missing.map((k) => esc(checks[k] || k)).join("、") || "—",
  })) + block("计时重置记录", resets.length
    ? table(["重置时间", "原起点", "此前连续时长", "原因"], resets.slice(-20).reverse().map((r) =>
      [date(r.at), date(r.previous_since), duration(r.previous_seconds), txt(r.reason)]), [3])
    : empty("当前快照未记录重置事件"));
}
function handoffDetails(s) {
  if (!Array.isArray(s.handoff_evidence)) return "";
  const changes = new Set((Array.isArray(s.direction_changes) ? s.direction_changes : []).map((v) => v.step));
  const job = (n) => {
    if (!Number.isInteger(n)) return "—";
    const found = data.jobs.find((j) => j.task === task && j.iteration === n);
    return found ? link(found) : "#" + num(n);
  };
  return block("有效接续凭证", table(["步骤", "原作业", "后续作业", "裁决", "落选后换方向", "请求摘要"],
    s.handoff_evidence.slice(-20).reverse().map((r) =>
      [num(r.step), job(r.source_iteration), job(r.successor_iteration), txt(r.verdict),
        r.switched === true && changes.has(r.step) ? "已换方向" : "—", txt(r.request?.slice?.(0, 12))]), [3]));
}
function oversight(report = {}) {
  report = report && typeof report === "object" && !Array.isArray(report) ? report : {};
  const s = report.stability && typeof report.stability === "object" && !Array.isArray(report.stability)
    ? report.stability : {}, u = report.usage;
  return head("稳定性与 AI 用量", esc(report.baseline) + " · " + esc(report.policy_version)) +
    assuranceView(s.assurance, report) +
    totals(continuity(s)) +
    block("服务与研究接续", info({
      当前阶段: title(s.research_phase), 最近采样: date(s.sampled),
      健康起点: date(s.continuous_since), 最早验收: date(s.earliest_review),
      采样缺口: num(s.sampling_gaps), 已测分项: s.all_measured_checks_passed === true ? "通过" : "待核验",
    }) + (s.issues?.length ? warn(s.issues) : "") +
      table(["检查项", "结果"], Object.entries(s.checks || {}).map(([key, ok]) =>
        [esc(checks[key] || key), ok === true ? tag("completed") : "待核验"]))) +
    observationDetails(s) + handoffDetails(s) +
    block("当前会话", u ? info({
      会话: txt(u.session), 模型: txt(u.model), 调用次数: num(u.calls), 有效决策: num(u.effective_decisions),
      "输入 Token（含缓存）": num(u.input_tokens), 缓存输入: num(u.cached_input_tokens),
      "输出 Token": num(u.output_tokens), 有效上下文: num(u.effective_context),
      压缩阈值: num(u.configured_compaction), 已观测压缩: num(u.compactions),
    }) : empty("会话用量未知")) +
    block("研究接续记录", table(["步骤", "动作", "裁决", "会话送达", "后续受理"],
      (Array.isArray(s.decisions) ? s.decisions : []).slice(-20).reverse().map((v) =>
        [num(v.step), txt(v.action), txt(v.verdict),
          v.delivered === true ? "已送达" : v.delivered === false ? "未核验" : num(v.delivered),
          v.accepted === true ? "已受理" : v.accepted === false ? "未受理" : "—"]), [2]));
}
function snapshotCurrent() {
  const age = Date.now() - moment(data.generated_at);
  return !disconnected && Number.isFinite(age) && Math.abs(age) <= 90000 &&
    data.stale !== true && data.snapshot?.consistent !== false && data.export_complete !== false;
}
function assuranceView(assurance, report = {}) {
  if (!assurance || typeof assurance !== "object" || Array.isArray(assurance))
    return empty("连续运行验收证据未发布；旧版稳定性与用量信息仍可查看");
  const statuses = { pending: "待验收", failed: "未通过", passed: "通过", insufficient: "证据不足" };
  const coverage = assurance.coverage && typeof assurance.coverage === "object" && !Array.isArray(assurance.coverage)
    ? Object.entries(assurance.coverage) : [];
  const missingValid = Array.isArray(assurance.missing) && assurance.missing.every(x => typeof x === "string");
  const missing = missingValid ? assurance.missing.slice(0, 64) : [];
  const count = n => Number.isSafeInteger(n) && n >= 0;
  const nonempty = s => typeof s === "string" && s.trim().length > 0;
  const validCoverage = coverage.length > 0 && coverage.every(([key, v]) => nonempty(key) &&
    count(v?.verified) && count(v?.required) && v.required > 0 && v.verified >= v.required);
  const validMap = (value, valid) => value && typeof value === "object" && !Array.isArray(value) &&
    Object.keys(value).length > 0 && Object.entries(value).every(([key, v]) => nonempty(key) && valid(v));
  const validInterventions = validMap(assurance.interventions, n => n === 0);
  const usageFields = ["input_tokens", "cached_input_tokens", "output_tokens", "calls"];
  const validUsage = validMap(assurance.usage, v => v && typeof v === "object" && !Array.isArray(v) &&
    usageFields.every(k => count(v[k])) && v.cached_input_tokens <= v.input_tokens);
  const validRecoveries = Array.isArray(assurance.recoveries) && assurance.recoveries.every(x => x &&
    typeof x === "object" && !Array.isArray(x) && (nonempty(x.at) || Number.isFinite(x.at)) &&
    Number.isFinite(moment(x.at)) && ["kind", "outcome", "request"].every(k => nonempty(x[k])));
  const fresh = snapshotCurrent() && assurance.stale === false && report?.stability?.stale !== true &&
    (report?.stale === undefined || report.stale === false);
  const verified = assurance.schema_version === 1 && assurance.status === "passed" &&
    nonempty(assurance.release) && Number.isFinite(assurance.observed_at) &&
    assurance.observed_at > 0 && assurance.observed_at < 1e11 &&
    missingValid && missing.length === 0 && validCoverage && validInterventions &&
    count(assurance.offline_handoffs) && assurance.offline_handoffs > 0 &&
    validRecoveries && validUsage && fresh;
  const rawStatus = nonempty(assurance.status) && Object.hasOwn(statuses, assurance.status) ? assurance.status : "unknown";
  const shownStatus = verified ? statuses.passed : rawStatus === "passed" ? "待核验" : (statuses[rawStatus] || "状态未知");
  const objectRows = (value, fields) => value && typeof value === "object" && !Array.isArray(value)
    ? Object.entries(value).slice(0, 64).map(([key, v]) => [txt(key), ...fields.map(field =>
      Number.isInteger(v?.[field]) && v[field] >= 0 ? num(v[field], 0) : "—")]) : [];
  const countRows = (value) => value && typeof value === "object" && !Array.isArray(value)
    ? Object.entries(value).slice(0, 64).map(([key, count]) => [txt(key),
      Number.isInteger(count) && count >= 0 ? num(count, 0) : "—"]) : [];
  const recoveries = Array.isArray(assurance.recoveries) ? assurance.recoveries.filter(x => x && typeof x === "object" && !Array.isArray(x)).slice(-32).reverse() : [];
  return block("连续运行验收", info({
    状态: shownStatus, 版本: txt(assurance.release), 验收时间: date(assurance.observed_at),
    离线接续: Number.isInteger(assurance.offline_handoffs) && assurance.offline_handoffs >= 0 ? num(assurance.offline_handoffs, 0) : "—",
    陈旧标记: fresh ? "否" : "是",
  }) +
    (missing.length ? block("缺少字段", missing.map(txt).join("、")) : "") +
    block("验收覆盖", table(["指标", "已核验", "要求"], coverage.slice(0, 64).map(([key, v]) => [txt(key),
      Number.isInteger(v?.verified) && v.verified >= 0 ? num(v.verified, 0) : "—",
      Number.isInteger(v?.required) && v.required >= 0 ? num(v.required, 0) : "—"]), [0])) +
    block("人工介入", table(["类别", "次数"], countRows(assurance.interventions), [0])) +
    block("模型用量", table(["类别", "输入 Token", "缓存输入", "输出 Token", "调用次数"],
      objectRows(assurance.usage, usageFields), [0])) +
    block("恢复记录", table(["时间", "类型", "结果", "请求"], recoveries.map(x =>
      [date(x.at), txt(x.kind), txt(x.outcome), txt(x.request)]), [1, 2, 3])));
}
function discoveryView(report) {
  const d = report?.discovery;
  const heading = head("自主研究", "联网资料用于形成假设。研究结论以已核验的作业和裁决为准。");
  if (!d || d.schema_version !== 1 || (d.task && d.task !== task))
    return heading + empty("当前任务尚未发布自主研究记录");
  const rows = (xs) => Array.isArray(xs) ? xs.filter(x => x && typeof x === "object").slice(-64) : [];
  const states = { computing: "正在计算", researching: "正在研究", discovering: "正在联网探索",
    supplementing: "正在补证", ready: "后备就绪", waiting_evidence: "等待证据",
    blocked: "资源或授权受限", failed: "系统故障", paused: "已暂停" };
  const c = d.counts || {}, t = d.targets || {}, h = d.history || {}, a = d.acceptance || {}, u = d.usage || {};
  const gate = (val) => val === true ? "通过" : val === false ? "待验收" : "未核实";
  const count = (key) => ratioText(c[key], t[key]);
  const matches = Array.isArray(h.matches) ? h.matches.slice(-8).map(x => txt(x)).join("<br>") : "";
  const ratio = u.queries > 0 && has(u.accepted_searches) ? pct(100 * u.accepted_searches / u.queries) : "—";
  const status = Object.hasOwn(states, d.state) ? states[d.state] : "状态待核对";
  const verified = a.online === true && a.novel_search === true && a.reserves === true;
  return heading + block(status, info({ 当前说明: txt(d.reason), 更新: date(d.updated_at),
    下次检查: date(d.next_check_at) }), '<a href="#oversight">核对自动接续凭证</a>') +
    totals([["研究线索", count("ideas")], ["待验证假设", count("hypotheses")], ["可执行后备", count("ready")],
      ["已索引", num(h.indexed)], ["重复拦截", num(h.blocked)], ["证据缺口", num(h.unresolved)]]) +
    block("研究领域", table(["主题", "探索批次", "状态", "依据与待办"],
      rows(d.topics).map(r => [txt(r.name), num(r.attempts), txt(r.status), txt(r.reason)]), [0, 3])) +
    (matches ? block("相似历史记录", matches) : "") +
    block("研究事件与后继作业", table(["时间", "事件", "状态", "说明"],
      rows(d.events).reverse().map(r => [date(r.at), txt(r.kind), txt(r.status), txt(r.detail)]), [1, 3])) +
    block("联网资料", table(["时间", "主题", "标题", "公开来源"],
      rows(d.sources).map(r => [date(r.at), txt(r.topic), txt(r.title),
        typeof r.url === "string" && /^https:\/\/[a-z0-9.-]+\.[a-z]{2,}\/[^?#\s]*$/i.test(r.url) ? txt(r.url) : "—"]), [2, 3])) +
    block("研究用量", info({ 近24小时批次: ratioText(u.batches_24h, u.max_batches_24h), 联网查询: num(u.queries),
      模型调用: num(u.model_calls), 输入: num(u.input_tokens), 其中缓存: num(u.cached_input_tokens),
      输出: num(u.output_tokens), 研究耗时: duration(u.elapsed_seconds), 正式搜索: num(u.hyperopt_jobs),
      联网形成的搜索: num(u.accepted_searches), 每次查询形成搜索的比例: ratio })) +
    block("专项验收", info({ 联网探索: gate(a.online), 新机制正式搜索: gate(a.novel_search),
      后备就绪: gate(a.reserves), 有效接续: num(a.handoffs), 落选换方向: num(a.changes),
      连续健康: duration(a.seconds), 综合验收: gate(verified && a.passed === true) }),
      '<a href="#promotion">查看裁决</a>');
}

function policyReport(report, rows, full = false) {
  const find = (n) => rows.find((r) => r.iteration === n);
  const ref = (n) => find(n) ? link(find(n)) : num(n);
  const queue = Array.isArray(report.queue) ? report.queue : [];
  const reviews = Array.isArray(report.reviews) ? report.reviews : [];
  const searchRows = rows.filter((j) => searchReview(j).job).map((j) => {
    const r = searchReview(j);
    return [link(j), ref(r.baseline_iteration), ratioText(r.improved_all_three, r.saved),
      num(r.higher_net), num(r.higher_sharpe), num(r.lower_mdd), num(r.parent_improved_all_three)];
  });
  const reviewRows = (list) => table(["复核作业", "状态", "同费净利润变化 / USDT", "日度夏普变化", "回撤变化 / 百分点", "结论与待办"],
    list.map((v) => {
      const deltas = Object.entries(v.deltas || {});
      const column = (k, scale, digits) => deltas.map(([tier, d]) =>
        title(tier) + " " + (has(d[k]) ? num(+d[k] * scale, digits) : "—")).join("<br>") || "—";
      return [(v.iterations || []).map(ref).join("<br>"), title(v.state), column("net_usdt", 1, 2),
        column("daily_mtm_sharpe", 1, 4), column("mtm_max_drawdown_ratio", 100, 2), txt(v.reason)];
    }), [5]);
  return block("研究队列", table(["机制", "状态", "依据"], queue.map((v) =>
    [txt(v.mechanism), title(v.state), txt(v.reason)]), [0, 2]),
    full ? "" : '<a href="#promotion">查看全部裁决</a>') +
    block("相对基准 · " + esc(report.baseline), table(
      ["搜索", "基准作业", "三项改善 / 保存", "净利润更高", "夏普更高", "回撤更低", "父版归因 · 三项改善"], searchRows)) +
    (full ? reviewComparison(report, rows) : "") +
    block("候选裁决 · " + reviews.length,
      full ? pageRows("reviews", reviews, reviewRows) : reviewRows(reviews.slice(0, 3)));
}
function reviewComparison(report, rows) {
  const byId = new Map(rows.map((j) => [j.iteration, j]));
  const fields = [
    ["net_usdt", "净利润 / USDT", 2], ["cagr_pct", "复合年化 / %", 2], ["win_pct", "胜率 / %", 2],
    ["sharpe", "日度盯市年化夏普", 4], ["mdd_pct", "逐时最大回撤 / %", 2],
    ["loss_streak", "最长连亏", 0], ["trades", "交易次数", 0],
  ];
  const valid = (a, b) => a && b && a !== b && a.task === task && b.task === task &&
    a.validated === true && b.validated === true &&
    a.metrics_basis === "account_review" && b.metrics_basis === "account_review" &&
    has(a.fee) && a.fee === b.fee && has(a.window) && flat(a.window) === flat(b.window);
  const groups = [];
  for (const review of Array.isArray(report.reviews) ? report.reviews : []) {
    if (!Array.isArray(review.comparisons)) continue;
    const pairs = [];
    for (const ref of review.comparisons) {
      const a = byId.get(ref.control), b = byId.get(ref.trial), parent = byId.get(ref.parent);
      if (!valid(a, b)) continue;
      const p = valid(parent, b) ? parent : null;
      const delta = (r, k, digits) => {
        if (!has(r?.[k]) || !has(b[k])) return "—";
        const n = b[k] - r[k];
        return (n > 0 ? "+" : "") + num(n, digits);
      };
      pairs.push('<h3>' + link(b) + "　单边费率 " + esc(b.fee) + "　基准 " + link(a) +
        (p ? "　父版 " + link(p) : "") + "</h3>" + table(
        ["指标", report.baseline || "基准", "候选", "相对基准", "父版归因"],
        fields.map(([key, label, digits]) =>
          [label, num(a[key], digits), num(b[key], digits), delta(a, key, digits), delta(p, key, digits)])));
    }
    if (pairs.length) groups.push({review, body:pairs.join("")});
  }
  if (!groups.length) return "";
  return block("同窗同费训练对照", '<p>差值为候选减对照。年化收益、胜率、回撤的差值单位为百分点。父版只用于归因。</p>' +
    pageRows("comparisons", groups, ([g]) => '<p>' + txt(g.review.reason) + '</p>' + g.body, 1));
}
function deltaTable(a, b) {
  if (a.task !== b.task || a.validated !== true || b.validated !== true || !has(a.window) ||
      flat(a.window) !== flat(b.window) || !has(a.fee) || a.fee !== b.fee || a.iteration === b.iteration) return "";
  const keys = ["net_usdt", "cagr_pct", "win_pct", "sharpe", "mdd_pct", "loss_streak", "trades"];
  return table(["同窗同费", "净利润 / USDT", "年化 / 百分点", "胜率 / 百分点", "夏普", "回撤 / 百分点", "最长连亏", "笔数"],
    [[link(b) + " 减 " + link(a), ...keys.map((k) => {
      if (!has(b[k]) || !has(a[k])) return "—";
      const n = b[k] - a[k];
      return (n > 0 ? "+" : "") + num(n, k === "sharpe" ? 4 : 2);
    })]]);
}
function distribution(epochs) {
  const points = epochs.filter((e) => [e.net_usdt, e.mdd_pct].every((n) => has(n) && Number.isFinite(+n)));
  if (!points.length) return "";
  const span = (key) => {
    let min = Infinity, max = -Infinity;
    for (const p of points) { min = Math.min(min, +p[key]); max = Math.max(max, +p[key]); }
    return { min, max, at: (v) => max > min ? (v - min) / (max - min) : 0.5 };
  };
  const x = span("mdd_pct"), y = span("net_usdt");
  const bins = new Map();
  for (const e of epochs) {
    for (const [k, v] of Object.entries(e.params || e.parameters || {})) {
      if (!bins.has(k)) bins.set(k, new Map());
      const counts = bins.get(k), value = flat(v);
      counts.set(value, (counts.get(value) || 0) + 1);
    }
  }
  const cells = Array.from(bins, ([key, counts]) => [
    esc(key), num(counts.size), Array.from(counts).sort((a, b) => b[1] - a[1]).slice(0, 4)
      .map(([v, n]) => esc(v) + " × " + num(n)).join("　"),
  ]);
  return block("净利润与逐时回撤 · " + num(points.length) + " 轮",
    '<svg role="img" aria-label="横轴最大回撤，纵轴净利润" viewBox="0 0 800 260" width="100%">' +
    '<path d="M125 15V220H770" fill="none" stroke="#9fb4c4"/>' +
    '<g fill="#14334c" font-size="13"><text x="4" y="24">' + num(y.max) + '</text>' +
    '<text x="4" y="216">' + num(y.min) + '</text><text x="4" y="118">净利润 / USDT</text>' +
    '<text x="125" y="244">' + pct(x.min) + '</text><text x="414" y="244">最大回撤</text>' +
    '<text x="770" text-anchor="end" y="244">' + pct(x.max) + '</text></g>' +
    points.map((e) => '<circle cx="' + (132 + x.at(e.mdd_pct) * 628) + '" cy="' +
      (214 - y.at(e.net_usdt) * 193) + '" r="3" fill="#007a71" opacity="0.56"><title>' +
      esc(e.epoch) + " 轮 · " + num(e.net_usdt) + " USDT · " + pct(e.mdd_pct) + '</title></circle>').join("") +
    '</svg>' + table(["参数", "取值数", "最常见取值及次数"], cells, [0, 2]));
}
function budget(obj) {
  const names = { jobs: "作业", new_candidates: "候选", hyperopt_epochs: "Hyperopt 轮" };
  return typeof obj === "object" && obj !== null
    ? Object.entries(obj)
        .map(([k, v]) => esc(names[k] || k) + " " + txt(v))
        .join("　")
    : num(obj);
}
function history(rows, view) {
  const opt = view === "hyperopt",
    v = view === "versions";
  if (opt) rows = rows.filter((j) => j.kind === "hyperopt");
  const opts = (k) => [...new Set(rows.map((r) => r[k]).filter(has))].map((x) => [x, labels[x] || x]);
  const tools =
    '<div class="tools"><input type="search" data-query aria-label="查找作业" placeholder="搜索作业编号、版本或身份" value="' +
    esc(filters.q || "") +
    '">' +
    picker("stage", opts("stage"), "全部阶段") +
    picker("state", opts("state"), "全部状态") +
    picker("fee", opts("fee"), "全部费率") +
    "</div>";
  const list = rows.filter(
    (j) =>
      ["stage", "state", "fee"].every((k) => !filters[k] || String(j[k]) === filters[k]) &&
      [j.iteration, j.version, j.job_id, j.parent, j.kind]
        .join(" ")
        .toLowerCase()
        .includes((filters.q || "").trim().toLowerCase()),
  );
  return (
    head(
      views[view][0],
      opt
        ? "选择作业编号查看每一轮的参数、原生评分和账户排名。"
        : "点击作业编号查看冻结信息、逐笔交易和研究记录。",
    ) +
    block(
      (v ? "版本记录" : "作业清单") + " · " + list.length,
      tools +
        pageRows("jobs", list, (part) =>
          v
            ? table(
                ["作业", "策略版本", "父版本", "阶段", "单边费率", "净利润", "夏普", "回撤", "裁决"],
                part.map((j) => [
                  link(j),
                  esc(j.version),
                  esc(j.parent),
                  title(j.stage),
                  esc(j.fee),
                  signed(j.net_usdt),
                  num(j.sharpe, 4),
                  pct(j.mdd_pct),
                  txt(j.decision),
                ]),
                [8],
              )
            : ledger(part),
        ),
    )
  );
}
function efficiency(rows) {
  const runs = rows.filter((r) => r.kind === "hyperopt"),
    count = (re) => rows.filter((r) => r.kind !== "hyperopt" && re.test(r.stage || "")).length;
  return (
    head("搜索效率", "技术验收单列。覆盖率按去重参数与已登记有效空间计算。") +
    totals([
      ["正式搜索", runs.filter((r) => /search|extension|正式|追加/.test(r.stage)).length],
      ["技术验收", runs.filter((r) => /acceptance|验收/.test(r.stage)).length],
      ["普通训练", count(/train|训练/)],
      ["固定复验", count(/retest|复验/)],
      ["固定调研", count(/study|调研/)],
    ]) +
    block(
      "有效覆盖与账户改进",
      table(
        [
          "作业",
          "阶段",
          "基准三项改善 / 保存",
          "保存轮数",
          "唯一参数",
          "有效覆盖",
          "重复数",
          "重复率",
          "与验收重复",
          "原生跳过",
          "进出场路径",
          "仓位路径",
          "父版归因 · 改善数",
          "组 / 小时",
          "耗时 / 有效候选",
        ],
        runs.map((j) => {
          const r = searchReview(j), better = r.improved_all_three;
          const f = j.efficiency || {},
            n = j.progress?.epochs;
          return [
            link(j),
            title(j.stage),
            ratioText(better, r.saved),
            num(n),
            num(f.unique),
            f.space > 0 && has(f.unique) ? pct((f.unique / f.space) * 100) : "—",
            num(f.duplicates),
            n > 0 && has(f.duplicates) ? pct((f.duplicates / n) * 100) : "—",
            num(f.pilot_duplicates),
            num(f.skipped),
            num(f.entry_paths),
            num(f.size_paths),
            num(r.parent_improved_all_three ?? f.better),
            num(f.per_hour),
            better > 0 ? duration((moment(j.ended_at) - moment(j.started_at)) / 1000 / better) : "—",
          ];
        }),
      ),
    ) +
    block(
      "研究开销",
      pageRows("cost", rows, (x) =>
        table(
          ["作业", "类型", "运行耗时", "计算空闲", "AI 调用", "输入 Token", "缓存输入", "输出 Token"],
          x.map((j) => {
            const e = j.efficiency || {};
            return [
              link(j),
              title(j.kind),
              elapsed(j),
              duration(e.idle_seconds),
              num(e.ai_calls),
              num(e.token_input),
              num(e.token_cached),
              num(e.token_output),
            ];
          }),
        ),
      ),
    )
  );
}
function records(rows) {
  return (
    head("研究记录", "原生验证、研究假设和 AI 裁决按作业关联。") +
    block(
      "决策时间线",
      pageRows(
        "notes",
        rows,
        (part) =>
          part
            .map(
              (j) =>
                '<article class="article"><h3>' +
                link(j) +
                esc(j.version) +
                tag(j.state) +
                '</h3><div class="sub">' +
                date(j.ended_at || j.prepared_at) +
                " · " +
                title(j.stage || j.kind) +
                "</div><p>" +
                txt(j.decision || j.hypothesis || "完整分析见作业详情") +
                "</p></article>",
            )
            .join("") || empty(),
        12,
      ),
    )
  );
}
function events(arr) {
  return table(
    ["时间", "阶段", "记录"],
    arr.map((e) => [date(e.at), title(e.stage), txt(e.message)]),
    [2],
  );
}
const pretty = (v) => "<pre>" + esc(JSON.stringify(v, null, 2)) + "</pre>";
function months(rows) {
  const month = new Map(),
    year = new Map();
  for (const r of rows) {
    if (!has(r.equity) || !isFinite(moment(r.at))) continue;
    const d = new Date(moment(r.at)).toISOString().slice(0, 7);
    month.set(d, +r.equity);
    year.set(d.slice(0, 4), +r.equity);
  }
  const report = (m) => {
    let last;
    return table(
      ["期间 · UTC", "期末权益 / USDT", "较上期末变化", "收益率"],
      [...m]
        .map(([d, v]) => {
          const cells = [
            esc(d),
            num(v),
            has(last) ? signed(v - last) : "—",
            last > 0 ? pct((v / last - 1) * 100) : "—",
          ];
          last = v;
          return cells;
        })
        .reverse(),
    );
  };
  return month.size > 1
    ? '<details><summary>年度与月度表现</summary><p class="sub">从首个可核对的上期末开始计算。首尾可能是非完整期间。</p>' +
        report(year) +
        report(month) +
        "</details>"
    : "";
}
const metrics = ["净利润 / USDT", "年化收益", "日度夏普", "逐时回撤", "笔数", "胜率", "利润因子", "最长连亏"];
const values = (r) => [
  signed(r.net_usdt),
  pct(r.cagr_pct),
  num(r.sharpe, 4),
  pct(r.mdd_pct, 3),
  num(r.trades),
  pct(r.win_pct),
  num(r.profit_factor, 3),
  num(r.loss_streak),
];
function detail(j) {
  let html =
    head(
      "作业 #" + esc(j.iteration),
      esc(j.version) + " · " + title(j.stage || j.kind),
      '<a href="#history">返回作业历史</a>',
    ) +
    warn(j.error) +
    '<div class="split">' +
    stage(j) +
    block(
      "作业身份",
      info({
        "作业 ID": esc(j.job_id),
        对照基准: esc(taskPolicy().baseline || j.baseline),
        父版本: esc(j.parent),
        评分窗口: txt(j.window),
        单边费率: esc(j.fee),
        核验: j.validated === true ? "通过" : j.validated === false ? "未通过" : "待核对",
        指标来源: title(j.metrics_basis),
        起止时间: date(j.started_at) + " 至 " + date(j.ended_at),
      }),
    ) +
    "</div>";
  const validations = j.validations || j.validation_receipts;
  if (Array.isArray(validations) && validations.length) {
    html += block(
      "核验凭证",
      table(
        ["名称", "状态", "核验时间", "来源 SHA-256", "回执 SHA-256"],
        validations.map((v) => [
          txt(v.name || v.type),
          v.reported_validated === true ? "通过" : v.reported_validated === false ? "未通过" : txt(v.status),
          date(v.checked_at),
          esc(v.source_sha256),
          esc(v.receipt_sha256),
        ]),
        [3, 4],
      ),
    );
  }
  if (j.receipt && typeof j.receipt === "object") {
    const receipt = j.receipt;
    html += block(
      "作业回执身份",
      info({
        "输入 SHA-256": esc(receipt.input_sha256),
        "结果 SHA-256": esc(receipt.result_sha256),
        分析记录: num(receipt.analysis_ids?.length),
        归档文件: num(receipt.artifacts?.length),
      }) +
        (Array.isArray(receipt.artifacts) && receipt.artifacts.length
          ? table(
              ["类型", "SHA-256", "大小 / bytes"],
              receipt.artifacts.map((item) => [txt(item.kind), esc(item.sha256), num(item.size_bytes, 0)]),
            )
          : ""),
    );
  }
  if (j.epochs?.length) {
    const items = [...j.epochs];
    if (j.benchmarks?.length) {
      html += block(
        "同窗同费账户复盘",
        table(
          ["对象", ...metrics, "自然胜率", "期末结算", "最大盈利波段占比"],
          j.benchmarks.map((r) => [
            txt(r.label), ...values(r), pct(r.natural_win_pct), num(r.forced_count), pct(r.largest_block_share_pct),
          ]),
        ) + "<p>" + txt(j.analysis) + "</p>",
      );
    }
    html += distribution(items);
    const field = filters.sort || "epoch";
    items.sort((a, b) =>
      ["net_usdt", "sharpe"].includes(field) ? b[field] - a[field] : a[field] - b[field],
    );
    const tools =
      '<div class="tools">' +
      picker(
        "sort",
        [
          ["epoch", "按原始轮次"],
          ["rank", "原生排名优先"],
          ["account_rank", "账户排名优先"],
          ["net_usdt", "净利润优先"],
          ["sharpe", "夏普优先"],
          ["mdd_pct", "回撤较低优先"],
        ],
        "",
      ) +
      '<input type="number" min="1" data-epoch placeholder="查找轮次" aria-label="查找轮次" value="' +
      esc(filters.epoch || "") +
      '"></div>';
    const selected = items.filter((e) => !filters.epoch || String(e.epoch) === filters.epoch);
    html += block(
      "逐轮结果 · " + items.length,
      tools +
        pageRows("epochs", selected, (part) =>
          table(
            ["轮次", "原生排名", "账户排名", "原生损失", "参数", ...metrics, "自然胜率", "期末结算", "最大盈利波段占比"],
            part.map((e) => [
              num(e.epoch),
              num(e.rank),
              num(e.account_rank),
              num(e.loss, 7),
              txt(e.params || e.parameters),
              ...values(e),
              pct(e.natural_win_pct),
              num(e.forced_count),
              pct(e.largest_block_share_pct),
            ]),
            [4],
          ),
        ),
    );
  }
  if (has(j.net_usdt) || has(j.trades)) html += block("账户结果", table(metrics, [values(j)]));
  if (j.equity?.length && j.metrics_basis === "account_review") {
    const series = [{ name: "作业 #" + j.iteration, rows: j.equity }];
    html +=
      block("账户权益 · USDT", chart(series, "equity", "账户权益") + months(j.equity)) +
      block("逐时回撤", chart(series, "drawdown_pct", "逐时回撤", "%"));
  }
  if (j.trade_rows?.length) {
    const choices = (k) =>
      [...new Set(j.trade_rows.map((t) => t[k]).filter(has))].map((v) => [v, labels[v] || v]);
    const list = j.trade_rows.filter((t) =>
      ["pair", "side", "exit_reason"].every((k) => !filters[k] || t[k] === filters[k]),
    );
    html += block(
      "逐笔交易 · " + list.length,
      '<div class="tools">' +
        picker("pair", choices("pair"), "全部交易对") +
        picker("side", choices("side"), "全部方向") +
        picker("exit_reason", choices("exit_reason"), "全部退出原因") +
        "</div>" +
        pageRows("trades", list, (part) =>
          table(
            ["交易对", "方向", "开仓", "平仓", "盈亏 / USDT", "收益率", "退出原因"],
            part.map((t) => [
              esc(t.pair),
              title(t.side),
              date(t.opened_at),
              date(t.closed_at),
              signed(t.profit_usdt),
              pct(t.profit_pct),
              esc(t.exit_reason),
            ]),
          ),
        ),
    );
  }
  html += block(
    "研究假设与裁决",
    info({
      假设: txt(j.hypothesis),
      分析: txt(j.analysis),
      裁决: txt(j.decision),
      恢复记录: txt(j.recovery),
    }) +
      Object.entries({ 参数: j.parameters, 指标明细: j.metrics, 效率: j.efficiency })
        .filter(([, v]) => v && Object.keys(v).length)
        .map(([k, v]) => "<details><summary>" + k + "</summary>" + pretty(v) + "</details>")
        .join(""),
  );
  if (j.events?.length) html += block("执行事件", events(j.events));
  return html;
}
async function read(path, expected) {
  const headers = expected ? { "X-FSE-Snapshot": expected } : {};
  const response = await fetch(path, { cache: "no-store", credentials: "same-origin", headers });
  if (response.status === 409) {
    setTimeout(() => refresh(true), 200);
    throw Error("任务数据已更新，正在重新读取总览和明细。");
  }
  if (!response.ok) throw Error("快照读取失败，HTTP " + response.status);
  const body = await response.json();
  if (path === "/api/overview") body.snapshotId = response.headers.get("X-FSE-Snapshot");
  return body;
}
async function job(j) {
  const snapshot = data.snapshotId;
  const key = (snapshot || data.generated_at) + "/" + j.job_id;
  if (!cache.has(key)) {
    if (cache.size >= 5) cache.delete(cache.keys().next().value);
    const full = await read("/api/jobs/" + encodeURIComponent(j.job_id), snapshot);
    if (full.job_id !== j.job_id || snapshot !== data.snapshotId) throw Error("明细身份不匹配");
    cache.set(key, full);
  }
  const full = cache.get(key);
  return {
    ...j,
    ...full,
    progress: { ...full.progress, ...j.progress },
    efficiency: { ...full.efficiency, ...j.efficiency },
  };
}
async function compare(rows) {
  const list = rows.filter((j) => j.validated && has(j.net_usdt));
  if (list.length < 2) return empty("同一任务至少需要两份已验证的结果");
  const choices = list.map((j) => [j.job_id, "#" + j.iteration + " " + j.version + " · " + (j.fee || "—")]);
  const a = list.find((j) => j.job_id === filters.first) || list[0];
  const b =
    list.find((j) => j.job_id === filters.second) ||
    list.find((j) => a !== j && j.fee === a.fee && flat(j.window) === flat(a.window)) ||
    list[1];
  filters.first = a.job_id;
  filters.second = b.job_id;
  const bar = '<div class="tools">' + picker("first", choices, "") + picker("second", choices, "") + "</div>";
  const comparable = has(a.window) && has(a.fee) && flat(a.window) === flat(b.window) && a.fee === b.fee;
  let body =
    bar +
    (a === b
      ? warn("请选择两份不同作业。")
      : comparable
        ? ""
        : warn("窗口或费率不同，或缺少相应证据。仅并列查看，停用叠图。"));
  body += table(
    ["作业", "单边费率", "评分窗口", ...metrics],
    [a, b].map((j) => [link(j), esc(j.fee), txt(j.window), ...values(j)]),
    [2],
  );
  if (comparable && a !== b) body += deltaTable(a, b);
  if (comparable && a !== b && a.metrics_basis === "account_review" && b.metrics_basis === "account_review") {
    const series = (await Promise.all([job(a), job(b)])).map((j) => ({
      name: "#" + j.iteration + " " + j.version,
      rows: j.equity || [],
    }));
    if (series.every((s) => s.rows.length > 1))
      body += chart(series, "equity", "账户权益") + chart(series, "drawdown_pct", "逐时回撤", "%");
    else body += empty("选中作业尚未同时具备已复核的账户权益曲线");
  }
  return head("收益对比", "同窗同费、共享账户。盈亏单位为 USDT。") + block("选择作业", body);
}
function notice(message = "") {
  $("notice").textContent = message;
  $("notice").hidden = !message;
}
async function render() {
  const token = ++revision;
  const [path, id] = location.hash.slice(1).split("/");
  const view = Object.hasOwn(views, path) || path === "job" ? path : "overview";
  const rows = data.jobs.filter((j) => j.task === task).sort((a, b) => b.iteration - a.iteration);
  const t = data.tasks.find((r) => r.task === task) || {};
  const main = $("content");
  $("nav").innerHTML = Object.entries(views)
    .map(
      ([k, [name, icon]]) =>
        '<a href="#' +
        k +
        '" ' +
        (k === (view === "job" ? "history" : view) ? 'class="on" aria-current="page"' : "") +
        '><svg aria-hidden="true" viewBox="0 0 24 24"><path d="' +
        icon +
        '"/></svg>' +
        name +
        "</a>",
    )
    .join("");
  let output;
  try {
    if (view === "job") {
      const row = rows.find((j) => j.job_id === id);
      output = row ? detail(await job(row)) : empty("此任务中没有对应作业");
    } else if (view === "overview") output = overview(rows, t);
    else if (view === "tasks")
      output =
        head("任务中心", data.tasks.length + " 个研究任务") +
        data.tasks
          .map((x) =>
            block(
              esc(x.task),
              info({
                目标: txt(x.goal),
                当前阶段: title(x.phase),
                决策步数: num(x.step),
                剩余额度: budget(x.budget_remaining),
                截止时间: date(x.deadline),
                下一步: x.next_action === "verify_response" ? title(x.next_action) : txt(x.next_action),
                暂停原因: txt(x.pause_reason),
              }),
              tag(x.state),
            ),
          )
          .join("");
    else if (view === "efficiency") output = efficiency(rows);
    else if (view === "oversight") output = oversight(taskPolicy(t));
    else if (view === "discovery") output = discoveryView(taskPolicy(t));
    else if (view === "promotion") output = head("队列与晋级", "同窗同费训练复核。父版用于归因。") + policyReport(taskPolicy(t), rows, true);
    else if (view === "research") output = records(rows);
    else if (view === "alerts")
      output =
        head("异常中心", "异常按原作业留存。展开作业可查看恢复记录。") +
        warn(t.pause_reason) +
        block(
          "需核对的作业",
          table(
            ["作业", "状态", "阶段", "异常", "恢复记录"],
            rows
              .filter((r) => bad(r) || r.recovery || r.progress?.warning)
              .map((j) => [
                link(j),
                tag(j.state),
                title(j.progress?.phase || j.stage),
                txt(j.error || j.progress?.warning),
                txt(j.recovery),
              ]),
            [3, 4],
          ),
        ) +
        block(
          "事件记录",
          events(
            (data.events || [])
              .filter((e) => !e.task || e.task === task)
              .slice(-100)
              .reverse(),
          ),
        );
    else if (view === "compare") output = await compare(rows);
    else output = history(rows, view);
    if (token !== revision) return;
    main.innerHTML = output;
    const latest = $("latest-chart");
    if (latest) {
      const j = await job(rows.find((j) => has(j.net_usdt) && j.validated && j.metrics_basis === "account_review"));
      if (token === revision)
        latest.innerHTML = chart([{ rows: j.equity || [], name: j.version }], "equity", "账户权益");
    }
  } catch (err) {
    if (token === revision) notice(err.message);
  }
}
async function refresh(force = false) {
  if (loading) return;
  loading = true;
  try {
    const next = await read("/api/overview");
    if (next.schema_version !== 1 || !Array.isArray(next.jobs) || !Array.isArray(next.tasks))
      throw Error("不支持的快照格式");
    const changed = next.generated_at !== data.generated_at || next.snapshotId !== data.snapshotId;
    disconnected = false;
    data = next;
    if (!data.tasks.some((t) => t.task === task)) task = data.tasks[0]?.task || "";
    if (force || changed) {
      cache.clear();
      $("task").innerHTML = data.tasks.map((t) => option(t.task, t.task, task)).join("");
    }
    const age = Date.now() - moment(data.generated_at);
    $("sync").textContent = "快照 " + date(data.generated_at) + " · 15 秒刷新";
    notice(
      !Number.isFinite(age) || Math.abs(age) > 90000 || next.stale === true
        ? "快照已过期。当前为历史数据，请核对发布器和连接。"
        : next.snapshot?.consistent === false
          ? "快照读取期间事件流发生变化，请刷新核对。"
          : next.export_complete === false
            ? "快照尚未完整；部分作业详情或证据待导出。"
            : "",
    );
    if (location.hash === "#oversight") {
      // A previously current snapshot can expire without changing its identifier.
      await render();
    } else if (force || changed) {
      const reading =
        document.querySelector("details[open]") || document.activeElement.matches("input,select");
      if (force || !reading) await render();
    }
  } catch (err) {
    disconnected = true;
    if (location.hash === "#oversight") await render();
    notice(err.message + "。保留上次读取的内容。");
  } finally {
    loading = false;
  }
}
function reset() {
  for (const key of Object.keys(filters)) delete filters[key];
}
window.addEventListener("hashchange", () => {
  reset();
  window.scrollTo(0, 0);
  render();
});
$("task").onchange = (e) => {
  task = e.target.value;
  reset();
  if (location.hash.startsWith("#job/")) location.hash = "#history";
  else render();
};
$("refresh").onclick = () => refresh(true);
$("content").addEventListener("click", (e) => {
  const key = e.target.dataset.page;
  if (key) {
    filters[key] += Number(e.target.dataset.delta);
    render();
  }
});
$("content").addEventListener("change", (e) => {
  const key = e.target.dataset.filter;
  if (key) {
    filters[key] = e.target.value;
    filters.jobs = filters.epochs = filters.trades = 1;
    render();
  }
});
$("content").addEventListener("input", async (e) => {
  if (!e.target.matches("[data-query],[data-epoch]")) return;
  const query = e.target.matches("[data-query]");
  filters[query ? "q" : "epoch"] = e.target.value;
  filters.jobs = filters.epochs = 1;
  const cursor = e.target.selectionStart;
  await render();
  const next = document.querySelector(query ? "[data-query]" : "[data-epoch]");
  if (next) {
    next.focus({ preventScroll: true });
    if (query) next.setSelectionRange(cursor, cursor);
  }
});
refresh(true);
setInterval(() => refresh(), 15000);
