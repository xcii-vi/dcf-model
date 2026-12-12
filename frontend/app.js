/* Intrinsic: front end for the DCF API.
   No framework: small helpers build the DOM (always via textContent, never innerHTML
   with data) and hand-drawn SVG charts that re-draw on resize. */

"use strict";

const MAX_TICKERS = 5;
const DEFAULTS = { rf: 4.2, erp: 5.5, tg: 2.5, wacc: "", growth: "", years: "10", base: "latest" };

const state = {
  tickers: [],
  data: null,         // last /api/value response
  selected: null,     // ticker shown in detail
  inflight: null,     // AbortController of the running request
};

/* ------------------------------------------------------------------ helpers */

function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "style") node.style.cssText = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  appendAll(node, children);
  return node;
}

const SVGNS = "http://www.w3.org/2000/svg";
function s(tag, attrs = {}, ...children) {
  const node = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null) continue;
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  appendAll(node, children);
  return node;
}

function appendAll(node, children) {
  for (const c of children.flat()) {
    if (c == null || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
}

const $ = (sel) => document.querySelector(sel);
const isNum = (x) => typeof x === "number" && Number.isFinite(x);

const nf = (x, d = 2) =>
  isNum(x) ? x.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }) : "—";

function pct(x, d = 1, signed = false) {
  if (!isNum(x)) return "—";
  const v = (x * 100).toFixed(d);
  return (signed && x > 0 ? "+" : "") + v + "%";
}

/* Per-share money in the trading currency. GBp (pence) is not an ISO code. */
function money(x, cur) {
  if (!isNum(x)) return "—";
  if (cur === "GBp" || cur === "GBX") return nf(x, 2) + "p";
  try {
    return new Intl.NumberFormat("en-US", { style: "currency", currency: cur || "USD",
      minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(x);
  } catch { return nf(x, 2) + " " + (cur || ""); }
}

/* Company-level money (billions etc). */
function big(x, cur) {
  if (!isNum(x)) return "—";
  const code = cur === "GBp" || cur === "GBX" ? "GBP" : cur || "USD";
  try {
    return new Intl.NumberFormat("en-US", { style: "currency", currency: code,
      notation: "compact", maximumFractionDigits: 2 }).format(x);
  } catch { return new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 2 }).format(x) + " " + code; }
}

function niceTicks(min, max, count = 5) {
  if (min === max) { min -= 1; max += 1; }
  const span = max - min;
  const raw = span / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / mag;
  const step = (norm >= 5 ? 10 : norm >= 2 ? 5 : norm >= 1 ? 2 : 1) * mag;
  const start = Math.floor(min / step) * step;
  const ticks = [];
  for (let v = start; v <= max + step * 0.5; v += step) ticks.push(+v.toFixed(10));
  return ticks;
}

const reducedMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

/* ------------------------------------------------------------------ icons */

function icon(name, size = 16) {
  const paths = {
    up: "M8 3.5l4.5 6h-9z",
    down: "M8 12.5l-4.5-6h9z",
    alert: "M8 1.8l6.6 11.7H1.4zM8 6v3.6M8 11.6v.1",
    info: "M8 1.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13zM8 7v4.2M8 4.8v.1",
    download: "M8 2.5v7.5M4.8 7l3.2 3.2L11.2 7M3 13h10",
  };
  const filled = name === "up" || name === "down";
  return s("svg", { width: size, height: size, viewBox: "0 0 16 16", "aria-hidden": "true", class: "icon" },
    s("path", filled
      ? { d: paths[name], fill: "currentColor" }
      : { d: paths[name], fill: "none", stroke: "currentColor", "stroke-width": "1.5", "stroke-linecap": "round", "stroke-linejoin": "round" }));
}

function verdictPill(upside) {
  if (!isNum(upside)) return h("span", { class: "pill neutral" }, "n/a");
  const good = upside >= 0;
  return h("span", { class: "pill " + (good ? "good" : "bad") },
    icon(good ? "up" : "down", 12),
    `${pct(Math.abs(upside))} ${good ? "below model value" : "above model value"}`);
}

/* ------------------------------------------------------------------ tooltip */

const tip = { el: null };
function showTip(evt, title, rows, anchorEl) {
  const el = tip.el || (tip.el = $("#tooltip"));
  el.replaceChildren(
    h("div", { class: "tt-title" }, title),
    ...rows.map((r) => h("div", { class: "tt-row" },
      h("span", { class: "k" }, r.color ? h("i", { style: `background:${r.color}` }) : null, r.label),
      h("b", {}, r.value))));
  el.hidden = false;
  let x, y;
  if (evt && evt.clientX != null && evt.type !== "focus") { x = evt.clientX; y = evt.clientY; }
  else { const b = anchorEl.getBoundingClientRect(); x = b.left + b.width / 2; y = b.top; }
  const r = el.getBoundingClientRect();
  let left = x + 14, top = y - r.height - 12;
  if (left + r.width > window.innerWidth - 8) left = x - r.width - 14;
  if (top < 8) top = y + 16;
  el.style.left = Math.max(8, left) + "px";
  el.style.top = top + "px";
}
function hideTip() { if (tip.el) tip.el.hidden = true; }

function hoverable(node, title, rowsFn) {
  node.setAttribute("tabindex", "0");
  const show = (e) => showTip(e, title, rowsFn(), node);
  node.addEventListener("pointermove", show);
  node.addEventListener("focus", show);
  node.addEventListener("pointerleave", hideTip);
  node.addEventListener("blur", hideTip);
  return node;
}

/* ------------------------------------------------------------------ charts */

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

/* Mount a chart that re-draws whenever its container changes width. */
function mountChart(container, draw) {
  let lastW = 0;
  const render = () => {
    const w = Math.floor(container.clientWidth);
    if (!w || w === lastW) return;
    lastW = w;
    container.replaceChildren(draw(w));
  };
  const ro = new ResizeObserver(() => requestAnimationFrame(render));
  ro.observe(container);
  requestAnimationFrame(render);
  return container;
}

/* Range ("football field") chart.
   rows: [{label, sub, low, high, mid, tipRows}]; ref = reference value (price or 0%). */
function rangeChart(width, { rows, ref, refLabel, fmt, tickFmt, midLabel }) {
  const left = 76, right = 84, top = 26, rowH = 44, barH = 12;
  const plotW = Math.max(120, width - left - right);
  const height = top + rows.length * rowH + 28;
  const values = rows.flatMap((r) => [r.low, r.high, r.mid]).concat([ref]).filter(isNum);
  let lo = Math.min(...values), hi = Math.max(...values);
  const pad = (hi - lo) * 0.08 || Math.abs(hi) * 0.1 || 1;
  const ticks = niceTicks(lo - pad, hi + pad, Math.max(3, Math.round(plotW / 110)));
  lo = ticks[0]; hi = ticks[ticks.length - 1];
  const x = (v) => left + ((v - lo) / (hi - lo)) * plotW;

  const svg = s("svg", { width, height, role: "img", "aria-label": "Range chart of bear to bull values" });
  for (const t of ticks) {
    svg.append(s("line", { x1: x(t), x2: x(t), y1: top - 6, y2: height - 22, stroke: css("--grid"), "stroke-width": 1 }));
    svg.append(s("text", { x: x(t), y: height - 6, "text-anchor": "middle", class: "tick" }, tickFmt(t)));
  }
  rows.forEach((r, i) => {
    const cy = top + i * rowH + rowH / 2;
    svg.append(s("text", { x: 0, y: cy - (r.sub ? 2 : -4), class: "label-strong" }, r.label));
    if (r.sub) svg.append(s("text", { x: 0, y: cy + 13 }, r.sub));
    const g = s("g", { class: "mark-group" });
    g.append(s("rect", { class: "hit", x: left, y: cy - rowH / 2, width: plotW, height: rowH }));
    if (isNum(r.low) && isNum(r.high)) {
      const x1 = x(Math.min(r.low, r.high)), x2 = x(Math.max(r.low, r.high));
      g.append(s("rect", { class: "mark", x: x1, y: cy - barH / 2, width: Math.max(2, x2 - x1), height: barH, rx: 4, fill: css("--range") }));
    }
    if (isNum(r.mid)) {
      g.append(s("circle", { class: "mark", cx: x(r.mid), cy, r: 6, fill: css("--series-1"), stroke: css("--surface"), "stroke-width": 2 }));
      svg.append(s("text", { x: left + plotW + 12, y: cy + 4, class: "label-strong" }, fmt(r.mid)));
    }
    hoverable(g, r.tipTitle || r.label, () => r.tipRows);
    svg.append(g);
  });
  // reference line (current price) on top
  svg.append(s("line", { x1: x(ref), x2: x(ref), y1: top - 10, y2: height - 22, stroke: css("--ink"), "stroke-width": 1.5 }));
  svg.append(s("text", { x: x(ref), y: top - 14, "text-anchor": "middle", class: "label-strong", style: "font-size:12px" }, refLabel));
  if (midLabel) svg.append(s("text", { x: left + plotW + 12, y: top - 14, style: "font-size:11px" }, midLabel));
  return svg;
}

/* Grouped columns: categories on x, 2 series side by side, one axis from 0. */
function columnChart(width, { categories, series, fmt, tickFmt, tipTitle }) {
  const left = 56, right = 8, top = 12, bottom = 28, height = 240;
  const plotW = Math.max(120, width - left - right), plotH = height - top - bottom;
  const all = series.flatMap((sr) => sr.values).filter(isNum);
  const minV = Math.min(0, ...all), maxV = Math.max(0, ...all);
  const ticks = niceTicks(minV, maxV, 4);
  const lo = ticks[0], hi = ticks[ticks.length - 1];
  const y = (v) => top + plotH - ((v - lo) / (hi - lo)) * plotH;
  const band = plotW / categories.length;
  const gap = 2;
  const barW = Math.min(24, (band * 0.7 - gap * (series.length - 1)) / series.length);
  const groupW = barW * series.length + gap * (series.length - 1);

  const svg = s("svg", { width, height, role: "img", "aria-label": "Projected free cash flow and present value by year" });
  for (const t of ticks) {
    svg.append(s("line", { x1: left, x2: left + plotW, y1: y(t), y2: y(t), stroke: t === 0 ? css("--axis") : css("--grid"), "stroke-width": 1 }));
    svg.append(s("text", { x: left - 8, y: y(t) + 4, "text-anchor": "end", class: "tick" }, tickFmt(t)));
  }
  categories.forEach((cat, i) => {
    const cx = left + band * i + band / 2;
    svg.append(s("text", { x: cx, y: height - 8, "text-anchor": "middle" }, cat));
    const g = s("g", { class: "mark-group" });
    g.append(s("rect", { class: "hit", x: left + band * i, y: top, width: band, height: plotH }));
    series.forEach((sr, j) => {
      const v = sr.values[i];
      if (!isNum(v)) return;
      const bx = cx - groupW / 2 + j * (barW + gap);
      const y0 = y(0), y1 = y(v);
      const hgt = Math.abs(y0 - y1);
      const rr = Math.min(4, hgt, barW / 2);
      // rounded data-end, square at the baseline
      const d = v >= 0
        ? `M${bx},${y0} V${y1 + rr} Q${bx},${y1} ${bx + rr},${y1} H${bx + barW - rr} Q${bx + barW},${y1} ${bx + barW},${y1 + rr} V${y0} Z`
        : `M${bx},${y0} V${y1 - rr} Q${bx},${y1} ${bx + rr},${y1} H${bx + barW - rr} Q${bx + barW},${y1} ${bx + barW},${y1 - rr} V${y0} Z`;
      g.append(s("path", { class: "mark", d, fill: sr.color }));
    });
    hoverable(g, tipTitle(i), () => series.map((sr) => ({ label: sr.name, value: fmt(sr.values[i]), color: sr.color })));
    svg.append(g);
  });
  return svg;
}

/* ------------------------------------------------------------------ inputs */

function readPercent(id) {
  const el = $("#" + id);
  const raw = el.value.trim();
  const wrap = el.closest(".input-wrap");
  if (raw === "") { wrap.classList.remove("invalid"); return null; }
  const v = Number(raw);
  const ok = Number.isFinite(v);
  wrap.classList.toggle("invalid", !ok);
  return ok ? v / 100 : null;
}

function segValue(name) {
  return document.querySelector(`.segmented[data-name="${name}"] [aria-checked="true"]`).dataset.value;
}
function setSeg(name, value) {
  document.querySelectorAll(`.segmented[data-name="${name}"] button`).forEach((b) =>
    b.setAttribute("aria-checked", String(b.dataset.value === String(value))));
}

function readSettings() {
  return {
    rf: readPercent("rf") ?? DEFAULTS.rf / 100,
    erp: readPercent("erp") ?? DEFAULTS.erp / 100,
    tg: readPercent("tg") ?? DEFAULTS.tg / 100,
    wacc: readPercent("wacc"),
    growth: readPercent("growth"),
    years: Number(segValue("years")),
    base: segValue("base"),
  };
}

function queryString(tickers, st) {
  const q = new URLSearchParams({ tickers: tickers.join(","), rf: st.rf, erp: st.erp, tg: st.tg, years: st.years, base: st.base });
  if (st.wacc != null) q.set("wacc", st.wacc);
  if (st.growth != null) q.set("growth", st.growth);
  return q.toString();
}

function updateAssumptionSummary() {
  const st = readSettings();
  const parts = [
    `Rf ${pct(st.rf)}`, `ERP ${pct(st.erp)}`, `g ${pct(st.tg)}`, `${st.years}y`,
    st.wacc != null ? `WACC ${pct(st.wacc)}` : "WACC auto",
  ];
  $("#assumptionSummary").textContent = parts.join(" · ");
}

/* chips */
function renderChips() {
  const box = $("#chips");
  box.replaceChildren(...state.tickers.map((t) =>
    h("span", { class: "chip" }, t,
      h("button", { type: "button", "aria-label": `Remove ${t}`, onclick: (e) => { e.stopPropagation(); removeTicker(t); } },
        s("svg", { width: 10, height: 10, viewBox: "0 0 10 10", "aria-hidden": "true" },
          s("path", { d: "M2 2l6 6M8 2l-6 6", stroke: "currentColor", "stroke-width": "1.6", "stroke-linecap": "round" }))))));
  $("#tickerInput").placeholder = state.tickers.length ? (state.tickers.length < MAX_TICKERS ? "Add another" : "") : "Add tickers: AAPL, MSFT, VOD.L";
}
function addTickers(text) {
  const found = text.toUpperCase().split(/[\s,;]+/).map((t) => t.trim()).filter(Boolean);
  for (const t of found) {
    if (!/^[A-Z0-9.\-^=]{1,12}$/.test(t)) continue;
    if (!state.tickers.includes(t) && state.tickers.length < MAX_TICKERS) state.tickers.push(t);
  }
  renderChips();
}
function removeTicker(t) {
  state.tickers = state.tickers.filter((x) => x !== t);
  renderChips();
  $("#tickerInput").focus();
}

/* ------------------------------------------------------------------ API */

async function run({ keepFrame = false } = {}) {
  const input = $("#tickerInput");
  if (input.value.trim()) { addTickers(input.value); input.value = ""; }
  if (!state.tickers.length) { input.focus(); return; }

  const st = readSettings();
  const qs = queryString(state.tickers, st);
  history.replaceState(null, "", "?" + qs);

  if (state.inflight) state.inflight.abort();
  const ctrl = new AbortController();
  state.inflight = ctrl;

  const btn = $("#goBtn"), results = $("#results"), status = $("#status");
  btn.setAttribute("aria-busy", "true");
  if (keepFrame && !results.hidden) results.classList.add("refreshing");
  else status.replaceChildren(notice("loading", `Fetching SEC filings and prices for ${state.tickers.join(", ")}`,
    "First load downloads the latest annual filings; changes after that are instant.", true));

  try {
    const res = await fetch("/api/value?" + qs, { signal: ctrl.signal });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw apiError(body, res.status);
    state.data = body;
    state.data.query = qs;
    if (!body.results.some((r) => r.ticker === state.selected)) state.selected = body.results[0].ticker;
    status.replaceChildren();
    renderResults();
    if (!keepFrame) results.scrollIntoView({ behavior: reducedMotion() ? "auto" : "smooth", block: "start" });
  } catch (err) {
    if (err.name === "AbortError") return;
    status.replaceChildren(notice("error", err.message, err.detail));
    if (!keepFrame) results.hidden = true;
  } finally {
    if (state.inflight === ctrl) {
      state.inflight = null;
      btn.removeAttribute("aria-busy");
      results.classList.remove("refreshing");
    }
  }
}

function apiError(body, code) {
  const d = body && body.detail;
  const err = new Error("Something went wrong.");
  if (typeof d === "string") err.message = d;
  else if (Array.isArray(d)) err.message = "One of the assumptions is out of range: " + d.map((x) => (x.loc || []).slice(-1)[0]).join(", ") + ".";
  else if (d && d.message) {
    err.message = d.message;
    err.detail = Object.entries(d.failures || {}).map(([t, m]) => `${t}: ${m}`).join(" ");
  } else if (code >= 500) err.message = "The server had a problem. Try again in a moment.";
  return err;
}

function notice(kind, title, detail, progress = false) {
  return h("div", { class: "notice " + kind },
    icon(kind === "error" ? "alert" : "info", 18),
    h("div", {}, h("p", {}, title), detail ? h("p", { class: "muted" }, detail) : null,
      progress ? h("div", { class: "progress" }) : null));
}

/* ------------------------------------------------------------------ render */

function renderResults() {
  const { results, failures, settings } = state.data;
  const root = $("#results");
  root.hidden = false;
  const multi = results.length > 1;

  const head = h("div", { class: "results-head" },
    h("div", {},
      h("h2", {}, multi ? "Comparison" : "Valuation"),
      h("div", { class: "meta" },
        `${results.length} ${results.length === 1 ? "company" : "companies"} · ${settings.years}-year forecast · terminal growth ${pct(settings.terminal_growth)} · scenarios weighted 25/50/25`)),
    h("a", { class: "btn btn-secondary", href: "/api/excel?" + state.data.query, download: "" },
      icon("download"), "Download Excel model"));

  const parts = [head];
  const failed = Object.entries(failures || {});
  if (failed.length) parts.push(notice("error", `Skipped ${failed.map(([t]) => t).join(", ")}`, failed.map(([t, m]) => `${t}: ${m}`).join(" ")));
  if (multi) parts.push(comparisonCard(results));
  if (multi) parts.push(tabs(results));
  parts.push(h("div", { id: "company" }));
  root.replaceChildren(...parts);
  renderCompany();
}

function comparisonCard(results) {
  const chart = h("div", { class: "chart" });
  mountChart(chart, (w) => rangeChart(w, {
    rows: results.map((r) => ({
      label: r.ticker,
      sub: money(r.price, r.currency),
      low: r.scenarios[0].upside, high: r.scenarios[2].upside, mid: r.weighted_upside,
      tipTitle: r.name,
      tipRows: [
        { label: "Bear", value: `${money(r.scenarios[0].value_per_share, r.currency)} (${pct(r.scenarios[0].upside, 1, true)})` },
        { label: "Weighted", value: `${money(r.weighted_value, r.currency)} (${pct(r.weighted_upside, 1, true)})`, color: css("--series-1") },
        { label: "Bull", value: `${money(r.scenarios[2].value_per_share, r.currency)} (${pct(r.scenarios[2].upside, 1, true)})` },
        { label: "Price", value: money(r.price, r.currency) },
      ],
    })),
    ref: 0, refLabel: "Today's price",
    fmt: (v) => pct(v, 0, true), tickFmt: (v) => pct(v, 0, true),
  }));

  const table = h("table", { class: "data" },
    h("thead", {}, h("tr", {}, ...["Company", "Price", "Bear", "Base", "Bull", "Weighted", "vs price", "WACC", "Hist. growth", "Implied growth"].map((c) => h("th", { scope: "col" }, c)))),
    h("tbody", {}, ...results.map((r) => {
      const tr = h("tr", { class: "clickable" + (r.ticker === state.selected ? " selected" : ""), tabindex: "0",
        onclick: () => select(r.ticker), onkeydown: (e) => { if (e.key === "Enter") select(r.ticker); } },
        h("td", { class: "tk" }, r.ticker, h("small", {}, r.name)),
        h("td", {}, money(r.price, r.currency)),
        ...r.scenarios.map((sc) => h("td", {}, money(sc.value_per_share, r.currency))),
        h("td", {}, h("b", {}, money(r.weighted_value, r.currency))),
        h("td", { class: r.weighted_upside >= 0 ? "up" : "down" }, pct(r.weighted_upside, 1, true)),
        h("td", {}, pct(r.base.wacc, 2)),
        h("td", {}, pct(r.historical_cagr)),
        h("td", {}, pct(r.base.market_implied_growth)));
      return tr;
    })));

  return h("div", { class: "card" },
    h("div", { class: "card-head" },
      h("div", {}, h("h3", {}, "Value vs today's price"),
        h("p", { class: "sub" }, "Ranked by probability-weighted upside. Bars span bear to bull; the line is today's price.")),
      h("div", { class: "legend" },
        h("span", {}, h("i", { class: "key-rect", style: "background:var(--range)" }), "Bear to bull"),
        h("span", {}, h("i", { class: "key-dot", style: "background:var(--series-1)" }), "Probability-weighted"),
        h("span", {}, h("i", { class: "key-line" }), "Today's price"))),
    chart,
    h("div", { class: "table-wrap" }, table));
}

function tabs(results) {
  return h("div", { class: "tabs", role: "tablist", "aria-label": "Company detail" },
    ...results.map((r) => h("button", { role: "tab", "aria-selected": String(r.ticker === state.selected), onclick: () => select(r.ticker) }, r.ticker)));
}

function select(ticker) {
  state.selected = ticker;
  document.querySelectorAll(".tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.textContent === ticker)));
  document.querySelectorAll("table.data tbody tr.clickable").forEach((tr) =>
    tr.classList.toggle("selected", tr.querySelector(".tk").firstChild.textContent === ticker));
  renderCompany();
}

function renderCompany() {
  const r = state.data.results.find((x) => x.ticker === state.selected);
  const b = r.base, cur = r.currency;
  const company = $("#company");

  const head = h("div", { class: "company-head" },
    h("div", {}, h("h2", {}, r.name),
      h("div", { class: "meta" }, `${r.ticker} · ${cur} · price ${money(r.price, cur)} · market cap ${big(r.market_cap, cur)}`)));

  const tiles = h("div", { class: "tiles" },
    h("div", { class: "tile hero" },
      h("div", { class: "t-label" }, "Intrinsic value, probability-weighted"),
      h("div", { class: "t-value" }, money(r.weighted_value, cur)),
      verdictPill(r.weighted_upside),
      h("div", { class: "t-sub" }, `Price today ${money(r.price, cur)}`)),
    tile("Base case", money(b.value_per_share, cur), pct(b.upside, 1, true) + " vs price"),
    tile("Discount rate (WACC)", pct(b.wacc, 2), b.wacc_parts ? `Cost of equity ${pct(b.wacc_parts.cost_of_equity, 2)} · beta ${nf(b.wacc_parts.beta, 2)}` : "Your override"),
    tile("Implied growth", pct(b.market_implied_growth), `Priced in today, vs ${pct(r.historical_cagr)} historical`),
    tile("Terminal value share", pct(b.ev.tv_share, 0), "of enterprise value"));

  company.replaceChildren(head, tiles,
    h("div", { class: "grid grid-2" },
      scenariosCard(r), projectionCard(r),
      bridgeCard(r), waccCard(r),
      sensitivityCard(r), reverseCard(r),
      notesCard(r)));
}

function tile(label, value, sub) {
  return h("div", { class: "tile" },
    h("div", { class: "t-label" }, label), h("div", { class: "t-value" }, value), h("div", { class: "t-sub" }, sub));
}

function scenariosCard(r) {
  const cur = r.currency;
  const cards = h("div", { class: "scenarios" }, ...r.scenarios.map((sc) =>
    h("div", { class: "scenario" + (sc.name === "Base" ? " base" : "") },
      h("div", { class: "s-name" }, h("span", {}, sc.name), h("span", {}, pct(sc.probability, 0))),
      h("div", { class: "s-value" }, money(sc.value_per_share, cur)),
      h("div", { class: "s-up " + (sc.upside >= 0 ? "up" : "down") }, pct(sc.upside, 1, true) + " vs price"),
      h("dl", {},
        h("dt", {}, "Growth"), h("dd", {}, pct(sc.start_growth)),
        h("dt", {}, "WACC"), h("dd", {}, pct(sc.wacc, 2)),
        h("dt", {}, "Terminal"), h("dd", {}, pct(sc.terminal_growth)),
        h("dt", {}, "FCF"), h("dd", {}, big(sc.base_fcf, cur))))));

  const chart = h("div", { class: "chart" });
  mountChart(chart, (w) => rangeChart(w, {
    rows: [{
      label: r.ticker, low: r.scenarios[0].value_per_share, high: r.scenarios[2].value_per_share, mid: r.weighted_value,
      tipTitle: `${r.name}, per share`,
      tipRows: [
        ...r.scenarios.map((sc) => ({ label: sc.name, value: money(sc.value_per_share, cur) })),
        { label: "Weighted", value: money(r.weighted_value, cur), color: css("--series-1") },
        { label: "Price", value: money(r.price, cur) },
      ],
    }],
    ref: r.price, refLabel: "Price " + money(r.price, cur),
    fmt: (v) => money(v, cur), tickFmt: (v) => money(v, cur).replace(/\.00$/, ""),
  }));

  return h("div", { class: "card" },
    h("div", { class: "card-head" },
      h("div", {}, h("h3", {}, "Scenarios"), h("p", { class: "sub" }, "Bear, base and bull, blended 25 / 50 / 25.")),
      h("div", { class: "legend" },
        h("span", {}, h("i", { class: "key-rect", style: "background:var(--range)" }), "Bear to bull"),
        h("span", {}, h("i", { class: "key-dot", style: "background:var(--series-1)" }), "Weighted"),
        h("span", {}, h("i", { class: "key-line" }), "Price"))),
    cards, chart);
}

function projectionCard(r) {
  const b = r.base, cur = r.currency;
  const cats = b.years.map((y) => "Y" + y);
  const chart = h("div", { class: "chart" });
  mountChart(chart, (w) => columnChart(w, {
    categories: cats,
    series: [
      { name: "Free cash flow", values: b.fcfs, color: css("--series-1") },
      { name: "Present value", values: b.pvs, color: css("--series-2") },
    ],
    fmt: (v) => big(v, cur), tickFmt: (v) => big(v, cur),
    tipTitle: (i) => `Year ${b.years[i]} · growth ${pct(b.growth_rates[i])}`,
  }));
  const table = h("table", { class: "data" },
    h("thead", {}, h("tr", {}, h("th", {}, "Year"), h("th", {}, "Growth"), h("th", {}, "FCF"), h("th", {}, "Discount factor"), h("th", {}, "Present value"))),
    h("tbody", {}, ...b.years.map((y, i) => h("tr", {},
      h("td", {}, "Year " + y), h("td", {}, pct(b.growth_rates[i])), h("td", {}, big(b.fcfs[i], cur)),
      h("td", {}, nf(b.discount_factors[i], 4)), h("td", {}, big(b.pvs[i], cur))))));
  return h("div", { class: "card" },
    h("div", { class: "card-head" },
      h("div", {}, h("h3", {}, "Cash flow projection"),
        h("p", { class: "sub" }, `From ${big(b.base_fcf, cur)} (${b.base_note}); growth ${b.growth_note}.`)),
      h("div", { class: "legend" },
        h("span", {}, h("i", { class: "key-rect", style: "background:var(--series-1)" }), "Free cash flow"),
        h("span", {}, h("i", { class: "key-rect", style: "background:var(--series-2)" }), "Present value"))),
    chart, h("div", { class: "table-wrap" }, table));
}

function bridgeCard(r) {
  const b = r.base, cur = r.currency;
  const li = (label, value, cls, note) => h("li", { class: cls || null }, h("span", {}, label, note ? h("span", { class: "note" }, note) : null), h("span", {}, value));
  return h("div", { class: "card" },
    h("h3", {}, "From cash flows to a share price"),
    h("p", { class: "sub" }, "Enterprise value belongs to everyone who funds the business; equity is what's left for shareholders."),
    h("ul", { class: "lines" },
      li("PV of forecast cash flows", big(b.ev.pv_fcfs, cur)),
      li("PV of terminal value", big(b.ev.pv_terminal_value, cur), null, `${pct(b.ev.tv_share, 0)} of EV · terminal value ${big(b.ev.terminal_value, cur)} in year ${b.years.length}`),
      li("Enterprise value", big(b.ev.enterprise_value, cur), "total"),
      li("Less debt", "−" + big(r.debt, cur)),
      li("Plus cash", "+" + big(r.cash, cur)),
      li("Equity value", big(b.equity, cur), "total"),
      li("Shares outstanding", new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 2 }).format(r.shares)),
      li("Value per share (base case)", money(b.value_per_share, cur), "total")));
}

function waccCard(r) {
  const b = r.base, w = b.wacc_parts;
  const li = (label, value, cls, note) => h("li", { class: cls || null }, h("span", {}, label, note ? h("span", { class: "note" }, note) : null), h("span", {}, value));
  const s0 = state.data.settings;
  const items = w ? [
    li("Risk-free rate", pct(s0.risk_free, 2)),
    li("Beta (raw → adjusted)", `${nf(w.raw_beta, 2)} → ${nf(w.beta, 2)}`, null, "Measured beta pulled ⅓ toward the market's 1.0, as Bloomberg does"),
    li("Equity risk premium", pct(s0.equity_risk_premium, 2)),
    li("Cost of equity (CAPM)", pct(w.cost_of_equity, 2), "total", "Risk-free + beta × premium"),
    li("Pre-tax cost of debt", pct(w.pre_tax_cost_of_debt, 2), null,
      w.pre_tax_cost_of_debt > w.interest_over_debt + 1e-9
        ? `Interest ÷ debt is ${pct(w.interest_over_debt, 2)}; raised to the risk-free rate`
        : "Interest expense ÷ debt"),
    li("Tax rate", pct(r.tax_rate, 1)),
    li("After-tax cost of debt", pct(w.after_tax_cost_of_debt, 2)),
    li("Weights: equity / debt", `${pct(w.weight_equity, 0)} / ${pct(w.weight_debt, 0)}`, null, "Market cap vs total debt"),
    li("WACC", pct(b.wacc, 2), "total"),
  ] : [li("WACC (your override)", pct(b.wacc, 2), "total"), li("Beta (not used)", nf(r.beta, 2))];
  return h("div", { class: "card" },
    h("h3", {}, "Discount rate"),
    h("p", { class: "sub" }, "The return investors need, used to translate future cash into today's money."),
    h("ul", { class: "lines" }, ...items));
}

function sensitivityCard(r) {
  const b = r.base, cur = r.currency, g = b.grid;
  const midRow = Math.floor(g.rates.length / 2), midCol = Math.floor(g.growths.length / 2);
  const cell = (v, i, j) => {
    if (!isNum(v)) return hoverable(h("td", { class: "na" }, "n/m"), `WACC ${pct(g.rates[i], 2)} · terminal g ${pct(g.growths[j], 1)}`, () => [
      { label: "Not meaningful", value: "WACC within 1 pt of growth" },
    ]);
    const rel = v / r.price - 1;
    const t = Math.max(-1, Math.min(1, rel / 0.5));
    const p = Math.round(Math.abs(t) * 70);  // capped so the ink text stays readable
    const color = t >= 0 ? "var(--div-pos)" : "var(--div-neg)";
    const td = h("td", {
      class: i === midRow && j === midCol ? "base-cell" : null,
      style: `background:color-mix(in oklab, ${color} ${p}%, var(--div-mid))`,
    }, money(v, cur).replace(/\.\d+$/, (m) => (v >= 1000 ? "" : m)));
    return hoverable(td, `WACC ${pct(g.rates[i], 2)} · terminal g ${pct(g.growths[j], 1)}`, () => [
      { label: "Value per share", value: money(v, cur) },
      { label: "vs price", value: pct(rel, 1, true) },
    ]);
  };
  return h("div", { class: "card span-2" },
    h("div", { class: "card-head" },
      h("div", {}, h("h3", {}, "Sensitivity"),
        h("p", { class: "sub" }, "Base-case value per share as the two biggest assumptions move. Outlined cell = base case. n/m = WACC too close to growth for a meaningful value.")),
      h("div", { class: "heat-legend" }, h("span", {}, "Below price"), h("span", { class: "bar" }), h("span", {}, "Above price"),
        h("span", {}, `(±50% saturates; grey ≈ ${money(r.price, cur)})`))),
    h("div", { class: "table-wrap", style: "border:0" },
      h("table", { class: "heat" },
        h("thead", {}, h("tr", {}, h("th", { class: "corner" }, "WACC ↓ · growth →"), ...g.growths.map((x) => h("th", { scope: "col" }, pct(x, 1))))),
        h("tbody", {}, ...g.values.map((row, i) => h("tr", {},
          h("th", { scope: "row" }, pct(g.rates[i], 2)), ...row.map((v, j) => cell(v, i, j))))))));
}

function reverseCard(r) {
  const b = r.base, cur = r.currency;
  const mg = b.market_implied_growth, hg = r.historical_cagr, used = b.growth_rates[0];
  const bars = [
    { label: "Historical FCF growth", v: hg, color: "var(--range)" },
    { label: "Used in base case", v: used, color: "var(--range)" },
    { label: "Implied by price", v: mg, color: "var(--series-1)" },
  ];
  const max = Math.max(0.01, ...bars.map((x) => (isNum(x.v) ? Math.abs(x.v) : 0)));
  return h("div", { class: "card" },
    h("h3", {}, "Reverse DCF"),
    h("p", { class: "sub" }, "Instead of asking what it's worth, ask what the price already assumes."),
    isNum(mg)
      ? h("p", { class: "callout" }, "At a ", h("strong", {}, pct(b.wacc, 2)), " discount rate, today's price of ",
          h("strong", {}, money(r.price, cur)), " needs free cash flow to start growing ",
          h("strong", {}, pct(mg) + " a year"), `, fading to ${pct(b.terminal_growth)} over ${b.years.length} years.`)
      : h("p", { class: "callout" }, "No growth rate between −50% and +100% reproduces today's price (or the starting cash flow is negative)."),
    h("div", { class: "compare-bars" }, ...bars.map((x) => h("div", { class: "cbar" },
      h("span", {}, x.label),
      h("span", { class: "track" }, h("span", { class: "fill", style: `display:block;width:${isNum(x.v) ? Math.max(1, (Math.max(0, x.v) / max) * 100) : 0}%;background:${x.color}` })),
      h("b", {}, pct(x.v))))));
}

function notesCard(r) {
  const sources = Object.entries(r.sources || {});
  const official = (r.sources?.["Free cash flow"] || "").startsWith("SEC");
  return h("div", { class: "card" },
    h("h3", {}, "Data sources"),
    h("p", { class: "sub" }, official
      ? "Financials are the official figures from the company's SEC filings."
      : "Financials from Yahoo Finance (the SEC only covers US-listed filers)."),
    h("dl", { class: "sources" }, ...sources.flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])),
    r.warnings.length ? h("h4", { class: "notes-title" }, "Notes") : null,
    r.warnings.length ? h("ul", { class: "notes" }, ...r.warnings.map((w) => h("li", {}, icon("alert"), h("span", {}, w)))) : null);
}

/* ------------------------------------------------------------------ wiring */

function restoreFromUrl() {
  const q = new URLSearchParams(location.search);
  const t = q.get("tickers");
  if (!t) return false;
  addTickers(t);
  const setPct = (id, key) => { if (q.has(key) && q.get(key) !== "") $("#" + id).value = +(Number(q.get(key)) * 100).toFixed(4); };
  setPct("rf", "rf"); setPct("erp", "erp"); setPct("tg", "tg"); setPct("wacc", "wacc"); setPct("growth", "growth");
  if (q.get("years")) setSeg("years", q.get("years"));
  if (q.get("base")) setSeg("base", q.get("base"));
  return state.tickers.length > 0;
}

function init() {
  const input = $("#tickerInput");
  $("#tickerField").addEventListener("click", () => input.focus());
  input.addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === "," || e.key === " ") && input.value.trim()) {
      e.preventDefault(); addTickers(input.value); input.value = "";
      if (e.key === "Enter") run();
    } else if (e.key === "Backspace" && !input.value && state.tickers.length) {
      removeTicker(state.tickers[state.tickers.length - 1]);
    }
  });
  input.addEventListener("paste", (e) => {
    const text = e.clipboardData.getData("text");
    if (/[\s,;]/.test(text)) { e.preventDefault(); addTickers(text); }
  });
  $("#search").addEventListener("submit", (e) => { e.preventDefault(); run(); });

  document.querySelectorAll(".examples button").forEach((b) => b.addEventListener("click", () => {
    state.tickers = []; addTickers(b.dataset.tickers); run();
  }));

  const rerun = debounce(() => { updateAssumptionSummary(); if (state.data) run({ keepFrame: true }); }, 450);
  document.querySelectorAll(".assumption-grid input").forEach((el) => el.addEventListener("input", rerun));
  document.querySelectorAll(".segmented").forEach((group) => group.addEventListener("click", (e) => {
    const btn = e.target.closest("button"); if (!btn) return;
    setSeg(group.dataset.name, btn.dataset.value); rerun();
  }));
  $("#resetBtn").addEventListener("click", () => {
    for (const id of ["rf", "erp", "tg", "wacc", "growth"]) $("#" + id).value = DEFAULTS[id];
    setSeg("years", DEFAULTS.years); setSeg("base", DEFAULTS.base); rerun();
  });

  // charts read CSS colours: redraw when the OS theme flips
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => { if (state.data) renderResults(); });

  renderChips();
  updateAssumptionSummary();
  if (restoreFromUrl()) run();
}

document.addEventListener("DOMContentLoaded", init);
