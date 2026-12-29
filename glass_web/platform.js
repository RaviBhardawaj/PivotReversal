// One platform (AJ, 28 Dec): every symbol in the header switch, ALL (every symbol's live trades in
// one table), the Symbols card and Generate for ALL. Loaded after glass.js and uses its helpers.
// Each symbol is still its own engine (glass_server.py starts them from platform_symbols.json);
// /api/platform on this page asks every engine on this Mac and returns their trades and modes.
"use strict";
const PLAT = {all: location.hash === "#all", data: null, busy: false, main: "", self: "", isMain: false};

async function platPoll() {
  if (PLAT.busy || document.hidden) return;
  PLAT.busy = true;
  try {
    const r = await api(PLAT.all ? "/api/platform?full=1" : "/api/platform");
    if (r && r.ok) { PLAT.data = r; renderSymbolsCard(); renderGen(); if (PLAT.all && S) render(S); }
  } catch (e) { /* the next round tries again */ }
  PLAT.busy = false;
}
setInterval(() => { if (PLAT.all || $("pl-card").open || !$("m-gen").hidden) platPoll(); }, 2000);
setInterval(platPoll, 15000);
setTimeout(platPoll, 300);                     // the Symbols card summary from the start

// ── header switch: every symbol, then ALL and + ──
async function loadPlatformSwitch() {
  let r;
  try { r = await api("/api/markets"); } catch (e) { return; }
  const rows = (r && r.markets) || [];
  PLAT.self = r.self || ""; PLAT.isMain = (r.symbol || "NIFTY") === "NIFTY";
  const main = rows.find((m) => m.order === 0 && !m.active);
  PLAT.main = PLAT.isMain ? "" : (main ? main.url : "");
  if (rows.length < 2 && !r.platform) return;
  const nav = $("mkt-switch");
  nav.innerHTML = rows.map((m) => m.active && !PLAT.all
    ? `<a class="on" aria-current="page" data-self="1">${esc(m.label)}</a>`
    : m.active ? `<a data-self="1" title="Only ${esc(m.label)}">${esc(m.label)}</a>`
      : `<a href="${esc(m.url)}" data-url="${esc(m.url)}" title="Open the ${esc(m.label)} dashboard">${esc(m.label)}</a>`).join("") +
    `<a data-all="1" class="${PLAT.all ? "on" : ""}" title="Every symbol's live trades together">ALL</a>` +
    `<a data-plus="1" class="plus" title="Add or switch off symbols">＋</a>`;
  nav.hidden = false;
  if (r.self && r.self !== "NIFTY") document.title = `Trap Reversal · ${r.self}`;
}
$("mkt-switch").addEventListener("click", (e) => {
  const a = e.target.closest("a"); if (!a) return;
  if (a.dataset.all) { e.preventDefault(); setAll(true); }
  else if (a.dataset.self) { e.preventDefault(); setAll(false); }
  else if (a.dataset.plus) {
    e.preventDefault();
    $("pl-card").open = true; $("pl-card").scrollIntoView({behavior: "smooth", block: "center"});
    platPoll(); setTimeout(() => $("pl-add") && $("pl-add").focus(), 300);
  }
});
function setAll(on) {
  PLAT.all = on;
  history.replaceState(null, "", on ? "#all" : location.pathname);
  $("mkt-switch").querySelectorAll("a").forEach((a) => a.classList.toggle("on", on ? !!a.dataset.all : !!a.dataset.self));
  $("live-card").classList.toggle("all", on);
  if (on) platPoll(); else if (S) render(S);
}
// replaces glass.js's NIFTY / CRUDE OIL switch (same element), after it has run
setTimeout(loadPlatformSwitch, 50);
setInterval(loadPlatformSwitch, 30000);

// ── ALL: every symbol's live trades in the Live trades card ──
const _renderLive = renderLive, _contractCell = contractCell, _renderUnderlying = renderUnderlying;
contractCell = function (i, withSide) {
  return (i.sym ? `<span class="tag sym">${esc(i.sym)}</span>` : "") + _contractCell(i, withSide);
};
renderLive = function (s, infos) {
  if (!PLAT.all || !PLAT.data) return _renderLive(s, infos);
  const all = [], dp = {closed: 0, open: 0, wins: 0, losses: 0, closed_pts: 0, running_pts: 0, total_pts: 0};
  let running = false;
  for (const m of PLAT.data.markets || []) {
    if (!m.up) continue;
    running = running || m.feed_running;
    const d = m.day_points || {};
    for (const k of Object.keys(dp)) dp[k] += Number(d[k]) || 0;
    for (const r of m.rows || []) {
      const rr = Object.assign({}, r, {k: `${m.symbol}|${r.k || ((r.v || {}).Strike + (r.v || {}).Type + (r.v || {}).Side)}`});
      all.push(Object.assign(rowInfo(rr), {r: rr, sym: m.label || m.symbol}));
    }
  }
  for (const k of ["closed_pts", "running_pts", "total_pts"]) dp[k] = Math.round(dp[k] * 100) / 100;
  _renderLive(Object.assign({}, s, {day_points: dp, feed_running: running}), all);
};
renderUnderlying = function (s) {
  _renderUnderlying(s);
  if (!PLAT.all || !PLAT.data) return;
  const ms = (PLAT.data.markets || []).filter((m) => m.enabled);
  const up = ms.filter((m) => m.up);
  $("u-title").textContent = "All symbols";
  $("u-price").textContent = `${ms.length} symbols`;
  $("u-dir").textContent = `${up.filter((m) => m.test_mode).length} TEST · ${up.filter((m) => !m.test_mode).length} LIVE` +
    (up.length < ms.length ? ` · ${ms.length - up.length} starting` : "");
  $("u-dir").className = "mono";
};

// ALL: the top boxes add up every running symbol (each in its own mode: TEST trades or LIVE orders)
const _renderOrders = renderOrders;
renderOrders = function (o) {
  _renderOrders(o);
  if (!PLAT.all || !PLAT.data) return;
  const ms = (PLAT.data.markets || []).filter((m) => m.enabled && m.up && m.orders);
  if (!ms.length) return;
  let pnl = 0, trades = 0, open = 0;
  for (const m of ms) { pnl += Number(m.orders.pnl_rs) || 0; trades += Number(m.orders.trades) || 0; open += Number(m.orders.open) || 0; }
  const test = ms.filter((m) => m.test_mode).length;
  $("o-pnl").textContent = (pnl < 0 ? "-₹" : "₹") + Math.abs(pnl).toLocaleString("en-IN", {maximumFractionDigits: 0});
  $("o-pnl").className = "mono " + (pnl > 0 ? "up" : pnl < 0 ? "dn" : "");
  $("o-title").textContent = `All symbols · ${test} TEST · ${ms.length - test} LIVE`;
  $("o-trades").textContent = `${trades}`;
  $("o-open").textContent = open;
};

// ── Symbols card ──
const levelTxt = (v) => (!v || v === "OFF") ? "Off" : String(v).replace("S1S2", "S1 → S2").replace("R1R2", "R1 → R2");
function renderSymbolsCard() {
  const d = PLAT.data; if (!d) return;
  const ms = d.markets || [];
  $("pl-now").textContent = ms.filter((m) => m.enabled).map((m) => `${m.label || m.symbol} ${!m.up ? "…" : m.test_mode ? "TEST" : "LIVE"}`).join(" · ");
  $("pl-add-row").hidden = !PLAT.isMain;
  $("pl-main-note").hidden = PLAT.isMain;
  const html = ms.map((m) => {
    const el = m.entry_levels || {};
    const buy = el.CE || el.PE ? `CE ${levelTxt(el.CE)} · PE ${levelTxt(el.PE)}` : "-";
    const open = m.self ? "this page" : m.url ? `<a href="${esc(m.url)}">open ↗</a>` : "-";
    const mode = !m.enabled ? `<span class="tag">OFF</span>` : !m.up ? `<span class="tag">starting…</span>`
      : `<span class="tag ${m.test_mode ? "test" : "live"}">${m.test_mode ? "TEST" : "LIVE"}</span>`;
    const ctl = !PLAT.isMain || m.symbol === "NIFTY" ? "" :
      `<button class="btn sm" data-pl="${m.enabled ? "off" : "on"}" data-sym="${esc(m.symbol)}">${m.enabled ? "Switch off" : "Switch on"}</button>` +
      (m.enabled ? "" : ` <button class="btn sm stop" data-pl="remove" data-sym="${esc(m.symbol)}">Remove</button>`);
    return `<tr><td class="l"><b>${esc(m.label || m.symbol)}</b></td><td class="l">${esc(m.exchange === "BFO" ? "BSE" : m.exchange === "MCX" ? "MCX" : "NSE")}</td>
      <td class="c">${mode}</td><td class="l">${esc(buy)}</td><td class="l">${esc(levelTxt(el.SELL))}</td>
      <td class="l small"><a href="#fu-card" title="Futures are traded in TEST on the Futures watchlist card">Futures watchlist</a></td>
      <td class="mono ${(m.day_points || {}).total_pts > 0 ? "up" : (m.day_points || {}).total_pts < 0 ? "dn" : ""}">${m.up ? signed(Number((m.day_points || {}).total_pts) || 0) : "-"}</td>
      <td class="l small">${open}</td><td class="r">${ctl}</td></tr>`;
  }).join("");
  if ($("pl-body")._h !== html) { $("pl-body")._h = html; $("pl-body").innerHTML = html; }
  // Entry levels card: every symbol keeps its own levels, so show where SELL is on and where it is Off
  const on = ms.filter((m) => m.enabled && m.up);
  $("el-all").hidden = on.length < 2;
  const now = "Each symbol has its own levels · SELL: " + on.map((m) => `${m.label || m.symbol} <b class="${(m.entry_levels || {}).SELL && (m.entry_levels || {}).SELL !== "OFF" ? "dn" : ""}">${esc(levelTxt((m.entry_levels || {}).SELL))}</b>`).join(" · ");
  if ($("el-all-now")._h !== now) { $("el-all-now")._h = now; $("el-all-now").innerHTML = now; }
}
$("el-apply-all").addEventListener("click", async () => {
  if (typeof pendingCount === "function" && pendingCount()) { toast("Save or discard this page's changes first", true); return; }
  const b = $("el-apply-all"); b.disabled = true;
  try {
    const r = await api("/api/platform/entry-levels", {});
    toast(r.message || r.error || "Done", !r.ok); platPoll();
  } finally { b.disabled = false; }
});
$("pl-body").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-pl]"); if (!b) return;
  const r = await api("/api/platform/change", {action: b.dataset.pl, symbol: b.dataset.sym});
  toast(r.message || r.error || "Done", !r.ok); platPoll(); loadPlatformSwitch();
});
async function addSymbol() {
  const v = $("pl-add").value.trim(); if (!v) return;
  const r = await api("/api/platform/change", {action: "add", symbol: v});
  toast(r.message || r.error || "Done", !r.ok);
  if (r.ok) { $("pl-add").value = ""; setTimeout(() => { platPoll(); loadPlatformSwitch(); }, 1500); }
}
$("pl-addb").addEventListener("click", addSymbol);
$("pl-add").addEventListener("keydown", (e) => { if (e.key === "Enter") addSymbol(); });
$("pl-card").addEventListener("toggle", () => { if ($("pl-card").open) platPoll(); });

// ── Generate for ALL ──
function renderGen() {
  const g = (PLAT.data || {}).gen || {};
  const tot = g.total || 0, done = g.done || 0;
  $("gen-bar").style.width = tot ? `${Math.round(done / tot * 100)}%` : "0";
  $("gen-note").textContent = g.running ? `Building ${g.current || ""}… ${done} of ${tot} (one symbol at a time, within Dhan's request limit)`
    : tot ? `Done at ${g.finished || ""}: ${done} of ${tot} symbols. The orders are in each symbol's Next-day plan.` : "Not run yet today.";
  const rows = (g.results || []).map((x) => `<tr><td class="l"><b>${esc(x.symbol || "")}</b></td><td class="l">${esc(x.session || "-")}</td>
    <td>${x.ok ? esc(x.orders) : "-"}</td><td class="l small ${x.ok ? "" : "dn"}">${esc(x.ok ? (x.waiting ? (x.message || "market open: built after the close")
      : x.missing && x.missing.length ? `waiting for levels of ${x.missing.length} strike(s)${x.why ? ": " + x.why : ""}${x.retrying ? " (fetched again every 5 min by itself)" : ""}` : "ready") : x.error || "failed")}</td></tr>`).join("");
  $("gen-body").innerHTML = rows || `<tr class="empty"><td colspan="4">Press Generate to build every symbol's next-day plan.</td></tr>`;
  $("gen-run").disabled = !!g.running;
}
$("b-genall").addEventListener("click", () => { $("m-gen").hidden = false; platPoll(); });
$("gen-run").addEventListener("click", async () => {
  const r = PLAT.main ? {ok: false, error: "Run Generate for ALL from the NIFTY dashboard"} : await api("/api/platform/generate-all", {});
  toast(r.message || r.error || "Started", !r.ok); setTimeout(platPoll, 500);
});
$("m-gen").addEventListener("click", (e) => { if (e.target === $("m-gen") || e.target.closest("[data-close]")) $("m-gen").hidden = true; });

if (PLAT.all) setAll(true);
