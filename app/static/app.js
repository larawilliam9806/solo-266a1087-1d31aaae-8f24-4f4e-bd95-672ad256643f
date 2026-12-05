/* 跨主机时钟复盘台前端（原生 JS，无构建依赖） */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  wid: null,
  ws: null,
  history: [],
};

const VERDICT_META = {
  strict_b_before_a: {
    cls: "verdict-before", icon: "⏪", title: "B 严格早于 A",
    hist: "h-before", short: "B 早于 A（可判定）",
  },
  strict_b_after_a: {
    cls: "verdict-after", icon: "⏩", title: "B 严格晚于 A",
    hist: "h-after", short: "B 晚于 A（可判定）",
  },
  undetermined: {
    cls: "verdict-undetermined", icon: "❓", title: "范围包含零，无法判定严格先后",
    hist: "h-undet", short: "无法判定严格先后",
  },
  missing_evidence: {
    cls: "verdict-missing", icon: "🧭", title: "探测不连通，提示缺证",
    hist: "h-missing", short: "缺证",
  },
  conflict: {
    cls: "verdict-conflict", icon: "⛔", title: "探测矛盾，无可行偏差",
    hist: "h-conflict", short: "探测矛盾",
  },
  error: { cls: "verdict-conflict", icon: "⚠️", title: "请求出错", hist: "h-conflict", short: "错误" },
};

const HOST_COLORS = ["#2f5fe0", "#15803d", "#b45309", "#4338ca", "#0e7490", "#be185d", "#65a30d", "#9333ea"];
const hostColor = (h) => {
  let hsh = 0;
  for (const ch of String(h)) hsh = (hsh * 31 + ch.charCodeAt(0)) >>> 0;
  return HOST_COLORS[hsh % HOST_COLORS.length];
};

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function fmtMs(ts) {
  if (ts === null || ts === undefined || Number.isNaN(Number(ts))) return "—";
  const d = new Date(Number(ts));
  const p = (n, l = 2) => String(n).padStart(l, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ` +
    `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}.${p(d.getMilliseconds(), 3)}`;
}

function fmtRange(r) {
  if (!r) return "—";
  return `[${r[0]}, ${r[1]}] ms`;
}

let toastTimer = null;
function toast(message, kind = "") {
  const el = $("#toast") || (() => {
    const d = document.createElement("div");
    d.id = "toast";
    d.className = "toast";
    document.body.appendChild(d);
    return d;
  })();
  el.textContent = message;
  el.className = `toast show ${kind === "error" ? "toast-error" : kind === "ok" ? "toast-ok" : ""}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = "toast"; }, 3600);
}

function flashMessages(container, items, kind = "msg-warn") {
  const box = $(container);
  if (!items || !items.length) { box.innerHTML = ""; return; }
  const rows = items.map((i) => `<div class="msg ${kind}">⚠️ <div>${esc(i.message || JSON.stringify(i))}</div></div>`).join("");
  box.innerHTML = rows;
}

async function api(path, options = {}) {
  const opts = { headers: {}, ...options };
  if (state.wid) opts.headers["X-Workspace-Id"] = state.wid;
  if (opts.body && !(opts.body instanceof FormData)) {
    opts.headers["Content-Type"] = "application/json";
    if (typeof opts.body !== "string") opts.body = JSON.stringify(opts.body);
  }
  const resp = await fetch(path, opts);
  let data = null;
  try { data = await resp.json(); } catch (_) { /* non-json */ }
  if (!resp.ok) {
    const err = new Error((data && data.error) || `HTTP ${resp.status}`);
    err.data = data;
    throw err;
  }
  return data;
}

/* ---------------- 区间数轴图 ---------------- */
function rangeChart(lo, hi, status) {
  const W = 660, H = 140, padL = 58, padR = 58, yBar = 62, yAxis = 96;
  const vals = [lo, hi, 0];
  let mn = Math.min(...vals), mx = Math.max(...vals);
  if (mn === mx) { mn -= 1; mx += 1; }
  const spanPad = (mx - mn) * 0.22;
  mn -= spanPad; mx += spanPad;
  const x = (v) => padL + ((v - mn) / (mx - mn)) * (W - padL - padR);
  const color = status === "strict_b_before_a" ? "#4338ca"
    : status === "strict_b_after_a" ? "#15803d" : "#b45309";
  const x0 = x(0), xl = x(lo), xh = x(hi);
  const exact = lo === hi;
  const labelAnchorLo = xl < padL + 70 ? "start" : "middle";
  const labelAnchorHi = xh > W - padR - 70 ? "end" : "middle";

  return `
  <svg class="range-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="真实时间差范围数轴">
    <line class="axis" x1="${padL}" y1="${yAxis}" x2="${W - padR}" y2="${yAxis}"/>
    <line class="zero-line" x1="${x0}" y1="34" x2="${x0}" y2="${yAxis + 10}"/>
    <text x="${x0}" y="28" text-anchor="middle" fill="#dc2626" style="fill:#dc2626;font-weight:700">0（同时）</text>
    <text x="${padL - 8}" y="${yAxis + 4}" text-anchor="end">${Math.round(mn)}</text>
    <text x="${W - padR + 8}" y="${yAxis + 4}" text-anchor="start">${Math.round(mx)}</text>
    <text x="${padL}" y="${yAxis + 24}" text-anchor="start">D = T_B − T_A（毫秒）</text>
    ${exact
      ? `<circle class="endpoint" cx="${xl}" cy="${yBar}" r="7" fill="${color}"/>
         <text x="${xl}" y="${yBar - 16}" text-anchor="middle" style="font-weight:700;fill:${color}">${lo} ms（同一主机精确值）</text>`
      : `<line class="range-bar" x1="${xl}" y1="${yBar}" x2="${xh}" y2="${yBar}" stroke="${color}"/>
         <circle class="endpoint" cx="${xl}" cy="${yBar}" fill="#fff" stroke="${color}" stroke-width="3"/>
         <circle class="endpoint" cx="${xh}" cy="${yBar}" fill="#fff" stroke="${color}" stroke-width="3"/>
         <text x="${xl}" y="${yBar - 16}" text-anchor="${labelAnchorLo}" style="font-weight:700;fill:${color}">${lo}</text>
         <text x="${xh}" y="${yBar - 16}" text-anchor="${labelAnchorHi}" style="font-weight:700;fill:${color}">${hi}</text>`}
  </svg>`;
}

function chainHtml(chains) {
  const renderChain = (steps, title) => {
    if (!steps || !steps.length) return "";
    const nodes = [];
    steps.forEach((s, i) => {
      nodes.push(`<span class="chain-step" title="${esc(s.constraint)}｜权 ${s.weight} ms｜探测 ${esc(s.probe_id)}">
        ${esc(s.from)} → ${esc(s.to)} <span style="opacity:.75">[${esc(s.probe_id)}, ${s.weight >= 0 ? "+" : ""}${s.weight}]</span></span>`);
      if (i < steps.length - 1) nodes.push(`<span class="chain-arrow">→</span>`);
    });
    return `<div class="chain-box"><div class="chain-title">${title}</div>
      <div class="chain-steps">${nodes.join("")}</div></div>`;
  };
  return renderChain(chains.upper, "上界链（沿约束 a→b 的最短路，给出 o_B−o_A 上界）") +
         renderChain(chains.lower, "下界链（反向最短路，给出 o_B−o_A 下界）");
}

function conflictsHtml(conflicts) {
  if (!conflicts || !conflicts.length) return "";
  return conflicts.map((g) => `
    <div class="conflict-panel">
      <h3>⚠️ ${esc(g.summary || "存在相互冲突的探测")}</h3>
      <div class="conflict-probe-list">
        ${(g.probes || []).map((p) => {
          const origin = p.source === "supplement"
            ? `<span class="status-pill status-sup">补交${p.batch_id ? " · " + esc(p.batch_id.slice(0, 14)) : ""}</span>`
            : `<span class="status-pill status-ok">原记录</span>`;
          const resolving = p.is_resolving ? `<span class="status-pill status-bad">移除它可消除负环</span>` : "";
          const reasons = (p.structural_issues || []).map((r) => `<div class="cp-reason">· ${esc(r)}</div>`).join("");
          return `<div class="conflict-probe">
            <div class="cp-head">
              <span class="event-id">${esc(p.probe_id)}</span>
              ${origin}${resolving}
              <span class="host-tag">${esc(p.src)} → ${esc(p.dst)}</span>
              <span class="status-pill ${p.interval && p.interval[0] <= p.interval[1] ? "status-ok" : "status-bad"}">
                偏差区间 [${p.interval?.[0]}, ${p.interval?.[1]}]
              </span>
            </div>
            <div class="cp-meta">四时刻约束区间 L=${p.interval?.[0]}，U=${p.interval?.[1]}（ms）</div>
            ${reasons}
          </div>`;
        }).join("")}
      </div>
      ${g.cycle && g.cycle.length ? `
        <div class="cycle-box">
          <div class="chain-title" style="color:#991b1b">负环上的约束边（权值之和 &lt; 0）：</div>
          <div class="chain-steps">
            ${g.cycle.map((e) => `<span class="cycle-step" title="${esc(e.constraint)}">${esc(e.from)}→${esc(e.to)} w=${e.weight}（${esc(e.probe_id)}）</span>`).join('<span class="chain-arrow" style="color:#b91c1c">→</span>')}
          </div>
        </div>` : ""}
    </div>`).join("");
}

function resultCardHtml(result, opts = {}) {
  const meta = VERDICT_META[result.status] || VERDICT_META.error;
  const a = result.event_a, b = result.event_b;
  const range = result.true_diff_range;
  const chart = range ? rangeChart(range[0], range[1], result.status) : "";
  const metrics = range ? `
    <div class="result-grid">
      <div class="metric"><div class="m-label">本地时刻差 t_B − t_A</div>
        <div class="m-value">${result.raw_local_diff_ms} ms</div></div>
      <div class="metric"><div class="m-label">偏差差 o_${b.host} − o_${a.host}</div>
        <div class="m-value">${fmtRange(result.offset_diff_range)}</div></div>
      <div class="metric"><div class="m-label">真实时间差 D = T_B − T_A</div>
        <div class="m-value" style="color:${meta.cls.includes("after") ? "#15803d" : meta.cls.includes("before") ? "#4338ca" : "#b45309"}">${fmtRange(range)}</div></div>
      <div class="metric"><div class="m-label">推算方式</div>
        <div class="m-value" style="font-size:12px;font-family:inherit">${result.same_host ? "同主机抵消" : "多跳约束最短路"}</div></div>
    </div>` : "";

  return `
  <div class="verdict-card ${meta.cls}">
    <div class="verdict-top">
      <span class="verdict-icon">${meta.icon}</span>
      <span class="verdict-title">${esc(result.verdict_label || meta.title)}</span>
      ${range ? `<span class="verdict-range">D ∈ ${fmtRange(range)}</span>` : ""}
    </div>
    <div class="verdict-sub">
      A = <strong>${esc(a.id)}</strong>（${esc(a.host)}，${fmtMs(a.ts_ms)}）
      B = <strong>${esc(b.id)}</strong>（${esc(b.host)}，${fmtMs(b.ts_ms)}）
    </div>
    ${chart}
    ${metrics}
    ${result.method ? `<div class="method-box">${esc(result.method)}</div>` : ""}
    ${chainHtml(result.bound_chains || { upper: [], lower: [] })}
  </div>`;
}

/* ---------------- 渲染工作区 ---------------- */
function applyWorkspace(data) {
  state.wid = data.wid || state.wid;
  state.ws = data.workspace;
  renderWorkspace();
}

function renderWorkspace() {
  const ws = state.ws;
  const badge = $("#workspaceBadge");
  if (!ws) {
    badge.className = "chip chip-muted";
    badge.textContent = "未载入数据";
    return;
  }
  badge.className = "chip chip-ok";
  badge.innerHTML = `<span class="dot"></span>已载入：${esc(ws.name)}（${ws.events.length} 事件 / ${ws.probes.length} 原探测 / ${ws.batches.length} 补交批次）`;

  $("#eventCount").textContent = ws.events.length;
  $("#probeCount").textContent = ws.probes.length;
  renderGraph();
  renderEvents();
  renderProbes();
  populateSelects();
  renderBatches();
  renderHistory();

  if (ws.parse_issues && ws.parse_issues.length) {
    flashMessages("#loadMessages", ws.parse_issues, "msg-warn");
  } else {
    $("#loadMessages").innerHTML = "";
  }
}

function renderGraph() {
  const ws = state.ws;
  const g = ws.graph || { hosts: [], components: [] };
  const base = ws.base_graph || g;
  const compColor = (i) => HOST_COLORS[i % HOST_COLORS.length];
  let html = `<div class="graph-meta">有效探测图：${g.probe_count} 条探测，${g.hosts.length} 台主机，` +
    `${g.components.length} 个连通分量${g.feasible ? "，约束一致" : "，<strong style='color:#b91c1c'>存在矛盾</strong>"}；` +
    `原记录图含 ${base.probe_count} 条探测。</div>`;
  g.components.forEach((comp, ci) => {
    html += comp.map((h) => `<span class="host-chip"><span class="comp-dot" style="background:${compColor(ci)}"></span>${esc(h)}</span>`).join("");
  });
  $("#graphOverview").innerHTML = html;
}

function renderEvents() {
  const tbody = $("#eventsTable tbody");
  const selA = $("#selectA").value;
  const selB = $("#selectB").value;
  tbody.innerHTML = state.ws.events.map((e, i) => {
    const rowCls = e.id === selA ? "row-selected-a" : e.id === selB ? "row-selected-b" : "";
    return `<tr class="${rowCls}">
      <td class="mono-cell" style="color:#98a2b3">${i + 1}</td>
      <td><span class="event-id">${esc(e.id)}</span></td>
      <td><span class="host-tag" style="border-color:${hostColor(e.host)}55;color:${hostColor(e.host)}">${esc(e.host)}</span></td>
      <td class="time-cell">
        <div class="time-full">${fmtMs(e.ts_ms)}</div>
        <div class="time-raw">${e.ts_ms}</div>
      </td>
      <td><span class="type-tag type-${esc(e.type)}">${esc(e.type)}</span>
          <div class="event-msg">${esc(e.message || "")}</div></td>
      <td><div class="select-btns">
        <button class="btn btn-primary btn-tiny" data-set-a="${esc(e.id)}">设为 A</button>
        <button class="btn btn-secondary btn-tiny" data-set-b="${esc(e.id)}">设为 B</button>
      </div></td>
    </tr>`;
  }).join("");
}

function renderProbes() {
  const tbody = $("#probesTable tbody");
  const probes = state.ws.probes; // 原记录表只展示原始上传；补交在批次区展示
  if (!probes.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="empty-cell">本次未上传探测记录；跨主机事件核对将提示缺证（同主机事件仍可直接比较）。</td></tr>`;
    return;
  }
  tbody.innerHTML = probes.map((p) => {
    const bad = p.structural_issues && p.structural_issues.length;
    return `<tr>
      <td><span class="event-id">${esc(p.id)}</span></td>
      <td class="probe-src-dst"><span class="host-tag">${esc(p.src)}</span><span class="arrow">→</span><span class="host-tag">${esc(p.dst)}</span></td>
      <td class="time-cell"><div class="time-full">${fmtMs(p.t_req_send_src)}</div><div class="time-raw">${p.t_req_send_src}</div></td>
      <td class="time-cell"><div class="time-full">${fmtMs(p.t_req_recv_dst)}</div><div class="time-raw">${p.t_req_recv_dst}</div></td>
      <td class="time-cell"><div class="time-full">${fmtMs(p.t_resp_send_dst)}</div><div class="time-raw">${p.t_resp_send_dst}</div></td>
      <td class="time-cell"><div class="time-full">${fmtMs(p.t_resp_recv_src)}</div><div class="time-raw">${p.t_resp_recv_src}</div></td>
      <td class="mono-cell" style="font-weight:700">[${p.lower}, ${p.upper}]</td>
      <td>${bad
        ? `<span class="status-pill status-bad" title="${esc(p.structural_issues.map((x) => x.message).join("\n"))}">✗ 结构矛盾</span>`
        : `<span class="status-pill status-ok">✓ 可行</span>`}</td>
    </tr>`;
  }).join("");
}

function populateSelects() {
  const events = state.ws.events;
  const opts = events.map((e) =>
    `<option value="${esc(e.id)}">${esc(e.id)} ｜ ${esc(e.host)} ｜ ${fmtMs(e.ts_ms)}</option>`).join("");
  const aSel = $("#selectA"), bSel = $("#selectB");
  const prevA = aSel.value, prevB = bSel.value;
  aSel.innerHTML = opts;
  bSel.innerHTML = opts;
  // 默认选中样例中的头条事件对；否则取前两条。
  const defaultA = events.some((e) => e.id === "evt-gw-retry-01") ? "evt-gw-retry-01" : events[0]?.id;
  const defaultB = events.some((e) => e.id === "evt-ds-disconnect-01") ? "evt-ds-disconnect-01"
    : events.length > 1 ? events[1].id : events[0]?.id;
  aSel.value = events.some((e) => e.id === prevA) ? prevA : defaultA;
  bSel.value = events.some((e) => e.id === prevB) ? prevB : defaultB;
}

/* ---------------- 核对 ---------------- */
async function runCheck(aId, bId) {
  if (!state.ws) { toast("请先载入复盘数据", "error"); return; }
  aId = aId || $("#selectA").value;
  bId = bId || $("#selectB").value;
  if (!aId || !bId) { toast("请选择两条事件", "error"); return; }
  if (aId === bId) { toast("请选择两条不同的事件", "error"); return; }

  const btn = $("#checkBtn");
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner"></span> 推算中…`;
  $("#checkResult").innerHTML = `<div class="placeholder">正在按差分约束推算时间差范围…</div>`;
  $("#conflictPanel").innerHTML = "";
  try {
    const resp = await api("/api/check", { method: "POST", body: { event_a: aId, event_b: bId } });
    renderCheckResponse(resp);
    pushHistory(resp);
  } catch (e) {
    $("#checkResult").innerHTML = `<div class="verdict-card verdict-conflict">
      <div class="verdict-top"><span class="verdict-icon">⚠️</span>
      <span class="verdict-title">核对失败：${esc(e.message)}</span></div></div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "核对先后";
  }
}

function renderCheckResponse(resp) {
  const result = resp.result;
  $("#checkResult").innerHTML = resultCardHtml(result);

  // 冲突面板（含保留的原结论）
  let conflictHtml = "";
  if (result.status === "conflict") {
    conflictHtml = conflictsHtml(result.conflicts);
    if (resp.preserved_result) {
      conflictHtml += `<div class="anchor-box">
        <div class="anchor-title">🛟 已保留的原记录结论 <span class="chip chip-info">${esc(resp.base_result.verdict_label || "")}</span></div>
        ${resultCardHtml(resp.preserved_result)}
      </div>`;
    }
  } else if (resp.using === "merged" && resp.base_result &&
             (resp.base_result.status !== result.status ||
              JSON.stringify(resp.base_result.true_diff_range) !== JSON.stringify(result.true_diff_range))) {
    // 合并后范围变化时，展示原记录锚点，便于复盘对比。
    conflictHtml = `<div class="anchor-box">
      <div class="anchor-title">📌 原记录结论（校验前锚点，未删除）
        <span class="chip chip-muted">${esc(resp.base_result.verdict_label || "")} · ${fmtRange(resp.base_result.true_diff_range)}</span>
      </div>
      当前页面主结论已按校验通过的合并记录计算；原两跳结论为 ${fmtRange(resp.base_result.true_diff_range)}。
    </div>`;
  } else if (resp.pending_batches && resp.pending_batches.length) {
    const verifying = resp.pending_batches.some((b) => b.status === "verifying");
    conflictHtml = `<div class="anchor-box">
      <div class="anchor-title">${verifying ? "⏳ 有补交批次正在校验" : "⏳ 有补交批次待校验"}（${resp.pending_batches.length} 个）</div>
      本次核对的结论依据<strong>${resp.using === "merged" ? "已通过的合并记录" : "原记录（及已通过的补交）"}</strong>计算，
      依据的探测集合与批次状态均为同一快照（r${resp.snapshot ? resp.snapshot.revision : "?"}）；
      待校验补交未参与推算。
    </div>`;
  }
  $("#conflictPanel").innerHTML = conflictHtml;

  // 同步表格高亮与下拉
  $("#selectA").value = resp.event_a_id;
  $("#selectB").value = resp.event_b_id;
  renderEvents();
}

function pushHistory(resp) {
  const r = resp.result;
  state.history.unshift({
    time: new Date().toLocaleTimeString("zh-CN", { hour12: false }),
    a: resp.event_a_id, b: resp.event_b_id,
    status: r.status,
    range: r.true_diff_range ? fmtRange(r.true_diff_range) : "—",
    using: resp.using,
    revision: resp.snapshot ? resp.snapshot.revision : null,
  });
  state.history = state.history.slice(0, 20);
  renderHistory();
}

function renderHistory() {
  const tbody = $("#historyTable tbody");
  if (!state.history.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="empty-cell">暂无核对记录</td></tr>`;
    return;
  }
  tbody.innerHTML = state.history.map((h, i) => {
    const meta = VERDICT_META[h.status] || VERDICT_META.error;
    return `<tr>
      <td class="mono-cell">${esc(h.time)}</td>
      <td class="event-id">${esc(h.a)}</td>
      <td class="event-id">${esc(h.b)}</td>
      <td class="h-verdict ${meta.hist}">${meta.icon} ${esc(meta.short)}</td>
      <td class="mono-cell">${esc(h.range)}</td>
      <td>${h.using === "merged" ? '<span class="status-pill status-sup">合并记录</span>' : '<span class="status-pill status-ok">原记录</span>'}</td>
      <td class="mono-cell">${h.revision === null || h.revision === undefined ? "—" : "r" + h.revision}</td>
      <td><button class="btn btn-ghost btn-tiny" data-recheck="${i}">重新核对</button></td>
    </tr>`;
  }).join("");
}

/* ---------------- 补交批次 ---------------- */
function renderBatches() {
  const box = $("#batchList");
  const batches = state.ws ? state.ws.batches : [];
  if (!batches.length) {
    box.innerHTML = `<div class="placeholder" style="padding:16px">暂无补交探测。可上传补交 JSON，或点击上方样例按钮体验“提交 → 校验 → 合并/拦截”流程。</div>`;
    return;
  }
  box.innerHTML = batches.map((b) => {
    const statusMap = {
      pending: ['<span class="status-pill status-bad" style="background:var(--amber-soft);color:var(--amber)">⏳ 待校验</span>',
        `<div class="verdict-inline pending">补交已提交但尚未校验，<strong>核对无需等待，仍用已生效的探测</strong>；点击“执行校验”进行结构与全局一致性检查。</div>`],
      verifying: ['<span class="status-pill status-bad" style="background:var(--amber-soft);color:var(--amber)"><span class="spinner" style="border-color:#b4530955;border-top-color:#b45309"></span> 校验中</span>',
        `<div class="verdict-inline pending">校验正在后台执行（${esc(b.verifying_since || "刚刚")} 开始），本批次<strong>尚未并入</strong>；核对无需等待，仍用已生效的探测。</div>`],
      verified: ['<span class="status-pill status-ok">✓ 校验通过 · 已合并</span>',
        `<div class="verdict-inline ok">${esc(b.verification?.message || "校验通过，已合并")}（合并后共 ${b.verification?.merged_probe_count ?? b.probe_count} 条探测）</div>`],
      rejected: ['<span class="status-pill status-bad">✗ 校验未通过 · 未合并</span>',
        `<div class="verdict-inline bad">${esc(b.verification?.message || "校验未通过")}</div>`],
    };
    const [badge, inline] = statusMap[b.status] || ["", ""];
    const issues = (b.issues || []).filter((i) => i.code !== "probe_id_generated" && i.code !== "event_id_generated");
    return `<div class="batch-card" data-batch="${esc(b.id)}">
      <div class="batch-head">
        <span class="batch-name">📎 ${esc(b.filename)}</span>
        ${badge}
        <span class="batch-time">提交于 ${esc(b.created_at)}${b.verified_at ? " ｜ 校验于 " + esc(b.verified_at) : ""}</span>
        <span class="batch-actions">
          ${b.status === "pending" ? `<button class="btn btn-primary btn-sm" data-verify="${esc(b.id)}">执行校验</button>` : ""}
          ${b.status === "verifying" ? `<button class="btn btn-primary btn-sm" disabled>校验中…</button>` : ""}
          ${b.status !== "verifying" ? `<button class="btn btn-danger-ghost btn-sm" data-discard="${esc(b.id)}">丢弃</button>` : ""}
        </span>
      </div>
      <div class="batch-body">
        <div class="batch-probe-ids">${b.probe_ids.map((id) => `<span class="host-chip">${esc(id)}</span>`).join("")}</div>
        ${issues.length ? `<div class="msg msg-warn" style="margin:6px 0">⚠️ <div><ul>${issues.map((i) => `<li>${esc(i.message)}</li>`).join("")}</ul></div></div>` : ""}
        ${inline}
        ${b.status === "rejected" && b.verification ? conflictsHtml(b.verification.conflicts || []) : ""}
      </div>
    </div>`;
  }).join("");
}

async function submitSupplementFile(file) {
  if (!state.ws) { toast("请先载入主复盘数据，再提交补交探测", "error"); return; }
  if (!file) return;
  const fd = new FormData();
  fd.append("probes", file);
  try {
    const resp = await api("/api/supplements", { method: "POST", body: fd });
    applyWorkspace(resp);
    toast(`补交批次 ${resp.batch.id.slice(0, 12)} 已提交，等待校验`, "ok");
  } catch (e) {
    toast("补交提交失败：" + e.message, "error");
  }
}

async function loadSupplementSample(key) {
  if (!state.ws) { toast("请先点击“一键载入内置样例”建立复盘", "error"); return; }
  try {
    const resp = await api("/api/supplements", { method: "POST", body: { sample: key } });
    applyWorkspace(resp);
    toast(`已载入补交样例：${key}（待校验）`, "ok");
  } catch (e) {
    toast("载入补交样例失败：" + e.message, "error");
  }
}

async function verifyBatch(bid) {
  try {
    const resp = await api(`/api/supplements/${encodeURIComponent(bid)}/verify`, { method: "POST", body: {} });
    applyWorkspace(resp);
    const b = resp.batch;
    if (b.status === "verified") {
      toast("校验通过，已合并；后续核对使用合并记录", "ok");
    } else {
      toast("校验未通过：发现相互冲突的探测，原结论保留", "error");
    }
    await runCheck();
  } catch (e) {
    toast("校验请求失败：" + e.message, "error");
  }
}

async function discardBatch(bid) {
  if (!confirm("确定丢弃该补交批次？")) return;
  try {
    const resp = await api(`/api/supplements/${encodeURIComponent(bid)}/discard`, { method: "POST", body: {} });
    applyWorkspace(resp);
    toast("批次已丢弃", "ok");
    await runCheck();
  } catch (e) {
    toast("丢弃失败：" + e.message, "error");
  }
}

/* ---------------- 主数据上传 ---------------- */
async function uploadMainData() {
  const evFile = $("#eventsFile").files[0];
  const prFile = $("#probesFile").files[0];
  if (!evFile && !prFile) { toast("请至少选择事件日志或探测记录文件", "error"); return; }
  const fd = new FormData();
  if (evFile) fd.append("events", evFile);
  if (prFile) fd.append("probes", prFile);
  try {
    const resp = await api("/api/workspace/upload", { method: "POST", body: fd });
    state.history = [];
    applyWorkspace(resp);
    flashMessages("#loadMessages", resp.issues || [], "msg-warn");
    toast("复盘数据已建立", "ok");
    await runCheck();
  } catch (e) {
    toast("上传失败：" + e.message, "error");
    flashMessages("#loadMessages", [{ message: e.message }], "msg-error");
  }
}

async function loadMainSample() {
  try {
    const resp = await api("/api/workspace/load", { method: "POST", body: { sample: "incident" } });
    state.history = [];
    applyWorkspace(resp);
    flashMessages("#loadMessages", resp.issues || [], "msg-warn");
    toast("内置样例已载入：默认核对网关重试 vs 下游断连", "ok");
    await runCheck("evt-gw-retry-01", "evt-ds-disconnect-01");
  } catch (e) {
    toast("样例载入失败：" + e.message, "error");
  }
}

/* ---------------- 事件绑定 ---------------- */
function bindEvents() {
  $("#loadSampleBtn").addEventListener("click", loadMainSample);
  $("#reloadSampleBtn").addEventListener("click", loadMainSample);
  $("#uploadBtn").addEventListener("click", uploadMainData);
  $("#checkBtn").addEventListener("click", () => runCheck());
  $("#swapBtn").addEventListener("click", () => {
    const a = $("#selectA").value, b = $("#selectB").value;
    $("#selectA").value = b;
    $("#selectB").value = a;
    renderEvents();
    runCheck();
  });
  $("#selectA").addEventListener("change", renderEvents);
  $("#selectB").addEventListener("change", renderEvents);

  // 事件表 A/B 按钮（事件委托）
  $("#eventsTable tbody").addEventListener("click", (ev) => {
    const aBtn = ev.target.closest("[data-set-a]");
    const bBtn = ev.target.closest("[data-set-b]");
    if (aBtn) { $("#selectA").value = aBtn.dataset.setA; renderEvents(); runCheck(); }
    if (bBtn) { $("#selectB").value = bBtn.dataset.setB; renderEvents(); runCheck(); }
  });

  $("#submitSupplementBtn").addEventListener("click", () => submitSupplementFile($("#supplementFile").files[0]));
  $("#supplementFile").addEventListener("change", (e) => {
    if (e.target.files[0]) submitSupplementFile(e.target.files[0]).then(() => { e.target.value = ""; });
  });
  $$("[data-sample]").forEach((btn) =>
    btn.addEventListener("click", () => loadSupplementSample(btn.dataset.sample)));

  // 批次列表操作委托
  $("#batchList").addEventListener("click", (ev) => {
    const v = ev.target.closest("[data-verify]");
    const d = ev.target.closest("[data-discard]");
    if (v) verifyBatch(v.dataset.verify);
    if (d) discardBatch(d.dataset.discard);
  });

  // 历史重新核对
  $("#historyTable tbody").addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-recheck]");
    if (!btn) return;
    const h = state.history[Number(btn.dataset.recheck)];
    if (h) {
      $("#selectA").value = h.a;
      $("#selectB").value = h.b;
      runCheck(h.a, h.b);
      $("#checkCard").scrollIntoView({ behavior: "smooth", block: "start" });
    }
  });

  // 拖拽上传 JSON 到载入区
  const zone = $("#dropZone");
  ["dragenter", "dragover"].forEach((t) => zone.addEventListener(t, (e) => {
    e.preventDefault(); zone.classList.add("dragover");
  }));
  ["dragleave", "drop"].forEach((t) => zone.addEventListener(t, (e) => {
    e.preventDefault(); zone.classList.remove("dragover");
  }));
  zone.addEventListener("drop", async (e) => {
    const files = Array.from(e.dataTransfer.files || []).filter((f) => f.name.endsWith(".json"));
    if (!files.length) { toast("请拖入 .json 文件", "error"); return; }
    let events = [], probes = [];
    for (const f of files) {
      try {
        const data = JSON.parse(await f.text());
        if (Array.isArray(data)) {
          const looksLikeProbe = data.some((x) => x && ("t_req_send_src" in x || "req_send_src" in x || "t1" in x));
          if (looksLikeProbe) probes.push(...data); else events.push(...data);
        } else if (data && typeof data === "object") {
          if (Array.isArray(data.events)) events.push(...data.events);
          if (Array.isArray(data.probes)) probes.push(...data.probes);
          if (Array.isArray(data.event_logs)) events.push(...data.event_logs);
          if (Array.isArray(data.probe_records)) probes.push(...data.probe_records);
        }
      } catch (err) { toast(`文件 ${f.name} JSON 解析失败`, "error"); }
    }
    const fd = new FormData();
    if (events.length) fd.append("events", new Blob([JSON.stringify(events)], { type: "application/json" }), "events.json");
    if (probes.length) fd.append("probes", new Blob([JSON.stringify(probes)], { type: "application/json" }), "probes.json");
    if (!events.length && !probes.length) { toast("未从拖入文件识别到事件或探测记录", "error"); return; }
    try {
      const resp = await api("/api/workspace/upload", { method: "POST", body: fd });
      state.history = [];
      applyWorkspace(resp);
      toast("拖拽数据已建立复盘", "ok");
      await runCheck();
    } catch (e) { toast("拖拽上传失败：" + e.message, "error"); }
  });
}

async function init() {
  bindEvents();
  try {
    const h = await api("/api/health");
    const chip = $("#apiHealth");
    chip.className = "chip chip-ok";
    chip.innerHTML = `<span class="dot"></span>后端已连接 · ${esc(h.service)}`;
  } catch (_) {
    const chip = $("#apiHealth");
    chip.className = "chip chip-err";
    chip.textContent = "后端不可用";
  }
  // 尝试恢复本会话工作区（cookie 会话）。
  try {
    const resp = await api("/api/state");
    if (resp.workspace) applyWorkspace(resp);
  } catch (_) { /* 首次访问无工作区 */ }
}

document.addEventListener("DOMContentLoaded", init);
