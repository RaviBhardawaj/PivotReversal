// Glass dashboard page. All state comes from /api/state (glass_server.py).
"use strict";
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const num = (v, d = 2) => (v || v === 0) && isFinite(v) && Number(v) !== 0 ? Number(v).toLocaleString("en-IN", {minimumFractionDigits: d, maximumFractionDigits: d}) : "--";
let S = null;                 // last state
const hold = {};              // control -> time until which server values must not overwrite local edits
const held = (k) => (hold[k] || 0) > Date.now();
const holdFor = (k, ms = 2500) => { hold[k] = Date.now() + ms; };

async function api(path, body) {
  const opt = body === undefined ? {} : {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)};
  const r = await fetch(path, opt);
  let j = {};
  try { j = await r.json(); } catch (e) { j = {ok: false, error: `HTTP ${r.status}`}; }
  if (!r.ok && j.ok === undefined) j.ok = false;
  return j;
}

function toast(text, err = false) {
  const t = $("toast");
  t.textContent = text; t.className = "toast" + (err ? " err" : ""); t.hidden = false;
  clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), 4000);
}
function openModal(id) { $(id).hidden = false; }
function closeModal(id) { $(id).hidden = true; }
document.addEventListener("click", (e) => {
  const c = e.target.closest("[data-close]");
  if (c) closeModal(c.closest(".modal").id);
  else if (e.target.classList.contains("modal")) closeModal(e.target.id);
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape") document.querySelectorAll(".modal:not([hidden])").forEach((m) => closeModal(m.id)); });

function message(title, text) { $("mm-title").textContent = title; $("mm-text").textContent = text; openModal("m-msg"); }
function confirmBox(title, text, okLabel = "Continue") {
  return new Promise((res) => {
    $("mc-title").textContent = title; $("mc-text").textContent = text; $("mc-ok").textContent = okLabel;
    const m = $("m-confirm");
    const done = (v) => { m.hidden = true; $("mc-ok").onclick = null; m.removeEventListener("click", onBg); res(v); };
    const onBg = (e) => { if (e.target === m || e.target.closest("[data-close]")) done(false); };
    $("mc-ok").onclick = () => done(true);
    m.addEventListener("click", onBg);
    m.hidden = false;
  });
}
async function act(path, body, okMsg) {
  const r = await api(path, body);
  if (r.ok === false && r.error) toast(r.error, true);
  else if (r.message || okMsg) toast(r.message || okMsg);
  poll();
  return r;
}

// ── rendering ────────────────────────────────────────────
function setSelect(el, values, cur) {
  const want = values.join("\u0001") + "\u0002" + cur;
  if (el.dataset.k === want) return;
  el.dataset.k = want;
  const vals = values.slice();
  if (cur && !vals.includes(cur)) vals.unshift(cur);
  el.innerHTML = (vals.length ? "" : '<option value="">--</option>') + vals.map((v) => `<option${v === cur ? " selected" : ""}>${esc(v)}</option>`).join("");
  el.value = cur;
}

function renderControls(c) {
  if (!c) return;
  const busy = (el) => document.activeElement === el;
  if (!held("exchange") && !busy($("c-exchange"))) setSelect($("c-exchange"), c.exchanges || [], c.exchange);
  if (!held("symbol") && !busy($("c-symbol"))) $("c-symbol").value = c.symbol || "";
  const dl = $("c-symbols"), k = (c.symbols || []).join(",");
  if (dl.dataset.k !== k) { dl.dataset.k = k; dl.innerHTML = (c.symbols || []).map((s) => `<option value="${esc(s)}">`).join(""); }
  if (!held("expiry") && !busy($("c-expiry"))) setSelect($("c-expiry"), c.expiries || [], c.expiry);
  if (!held("next") && !busy($("c-next"))) setSelect($("c-next"), [""].concat(c.expiries || []), c.next_expiry || "");
  if (!held("usenext")) $("c-usenext").checked = !!c.use_next;
  if (!held("strikes") && !busy($("c-strikes"))) { $("c-strikes").value = c.strikes; $("c-strikes-val").textContent = c.strikes; }
}

function renderHeader(s) {
  $("pill-market").className = "pill " + (s.market_open ? "on" : "off");
  $("pill-market").lastElementChild.textContent = s.market_open ? "Market open" : "Market closed";
  $("pill-feed").className = "pill " + (s.feed_running ? "on" : "off");
  $("pill-feed").lastElementChild.textContent = s.feed_running ? "Scanner live" : "Scanner stopped";
  $("pill-clock").textContent = (s.now || "--") + " IST";
  const st = s.status || {};
  $("status-text").textContent = String(st.text || "Ready").replace(/^\s*[●•]\s*/, "");
  $("statusbar").style.color = st.color || "";
  $("launcher-banner").hidden = !s.launcher_running;
  $("b-start").disabled = !s.start_enabled;
  $("b-stop").disabled = !s.stop_enabled;
  $("b-stop").classList.toggle("live", !!s.stop_enabled);
}

function dirClass(d) { d = String(d || "").toUpperCase(); return /BULL|BREAKOUT|CE/.test(d) ? "up" : /BEAR|REVERSAL|PE/.test(d) ? "dn" : "neu"; }

function renderUnderlying(s) {
  const u = s.spot || {};
  $("u-title").textContent = (u.symbol || "Underlying") + " spot";
  $("u-price").textContent = u.price ? num(u.price) : "--";
  $("u-dir").textContent = u.direction || "";
  $("u-dir").className = "mono " + dirClass(u.direction);
  $("u-zone").textContent = u.zone || "--";
  $("u-direction").textContent = u.direction || "--";
  $("u-direction").className = dirClass(u.direction);
  $("u-h1").textContent = u.h1_bias ? `${u.h1_bias}${u.h1_zone ? " · " + u.h1_zone : ""}` : "--";
  $("u-h1").className = dirClass(u.h1_bias);
  const fl = (f) => f ? `CE ${f.ce.join(" / ") || "-"} · PE ${f.pe.join(" / ") || "-"} · P ${f.p.join(" / ") || "-"}` : "-";
  $("u-f15").textContent = "⭐ 15M · " + fl((s.focus || {})["15M"]);
  $("u-f1h").textContent = "⏳ 1H · " + fl((s.focus || {})["1H"]);
  $("u-desc").textContent = [u.dir_desc, u.h1_action].filter(Boolean).join(" · ");
  $("u-f15").title = s.sec_15m || ""; $("u-f1h").title = s.sec_1h || "";
}

function renderOrders(o) {
  o = o || {};
  $("o-title").textContent = (o.auto ? "Auto-trade ON · " : "Auto-trade off · ") + (o.broker || "-");
  $("o-trades").textContent = o.trades !== undefined ? `${o.trades} / ${o.max_trades ?? "-"}` : "--";
  const pnl = Number(o.pnl_rs || 0);
  $("o-pnl").textContent = o.pnl_rs !== undefined ? "₹" + pnl.toLocaleString("en-IN", {maximumFractionDigits: 0}) : "--";
  $("o-pnl").className = "mono " + (pnl > 0 ? "up" : pnl < 0 ? "dn" : "");
  $("o-open").textContent = o.open ?? "--";
  $("o-limit").textContent = Number(o.max_loss_rs) > 0 ? "₹" + Number(o.max_loss_rs).toLocaleString("en-IN") : "No loss limit";
  $("o-note").textContent = o.error || (!o.connected ? (o.status || "") : (o.note || "")).slice(0, 160);
  $("o-conn").className = "pill " + (o.connected ? "on" : "off");
  $("o-conn").lastElementChild.textContent = o.connected ? "Broker connected" : "Broker not connected";
  $("b-auto").textContent = "AUTO-TRADE: " + (o.auto ? "ON" : "OFF");
  $("b-auto").classList.toggle("autoon", !!o.auto);
  const test = !!o.test_mode;
  $("b-mode").textContent = test ? "BROKER OFF · TEST" : "BROKER ON · LIVE";
  $("b-mode").classList.toggle("test", test);
  $("b-mode").title = test ? "Broker OFF: orders are simulated on live prices, nothing goes to Dhan. Click to switch the broker ON (real orders)."
    : "Broker ON: orders go to Dhan. Click to switch the broker OFF (TEST, simulated on live prices).";
  $("test-banner").hidden = !test && !o.broker_note;
  $("test-banner").textContent = o.broker_note ? o.broker_note
    : "TEST MODE (broker OFF): orders run like live but are simulated on live prices. Nothing goes to Dhan.";
  if (o.broker_note) $("o-note").textContent = o.broker_note.slice(0, 160);
}

function renderPivots(p) {
  const col = {"Weekly": "var(--p)", "Daily": "#93c5fd", "1-Hour": "var(--y)", "15-Min": "#86efac"};
  const cell = (v, cls) => `<td class="${cls}">${v ? num(v) : "--"}</td>`;
  const html = (p || []).map((r) => `<tr><td class="l" style="color:${col[r.tf]}">${esc(r.tf)}</td><td class="l">${esc(r.zone)}</td>` +
    cell(r.S3, "lvl-s") + cell(r.S2, "lvl-s") + cell(r.S1, "lvl-s") + cell(r.P, "lvl-p") + cell(r.R1, "lvl-r") + cell(r.R2, "lvl-r") + cell(r.R3, "lvl-r") + "</tr>").join("");
  if ($("mtf-body").dataset.k !== html) { $("mtf-body").dataset.k = html; $("mtf-body").innerHTML = html; }
}

// ── live trades + watchlist (current expiry only) ─────────
const LV = ["S3", "S2", "S1", "P", "R1", "R2", "R3"], PLAN = ["Plan S2", "Plan P", "Plan R2", "Plan Signal", "vs Plan"];
let localFilters = null;
const pref = (k, d) => { try { const v = localStorage.getItem("glass." + k); return v === null ? d : v; } catch (e) { return d; } };
const setPref = (k, v) => { try { localStorage.setItem("glass." + k, v); } catch (e) {} };
let wSort = pref("sort2", "entry"), wFull = pref("full", "0") === "1";
$("w-sort").value = wSort;
$("w-sort").addEventListener("change", (e) => { wSort = e.target.value; setPref("sort2", wSort); if (S) renderDash(S); });
let wHL = pref("hl", "0") === "1";
$("w-hl").checked = wHL;
$("w-hl").addEventListener("change", (e) => { wHL = e.target.checked; setPref("hl", wHL ? "1" : "0"); if (S) renderDash(S); });

function filterState(s) {
  if (localFilters && held("filters")) return localFilters;
  localFilters = null;
  return {filters: s.filters || {}, show_plan: !!s.show_plan, expiry_view: s.expiry_view || "CURRENT"};
}

function renderFilters(s) {
  const f = filterState(s);
  const chip = (attrs, label, on, extra = "") => `<button class="chip${on ? " a" : ""}${extra}" ${attrs}>${esc(label)}</button>`;
  let h = "";
  for (const g of s.filter_groups || []) {
    const ticked = new Set(f.filters[g.group] || []);
    h += `<span class="fg"><span class="g">${esc(g.group)}</span>` +
      g.options.map((o) => chip(`data-g="${esc(g.group)}" data-k="${esc(o.key)}"`, o.label, ticked.has(o.key), o.key === "P" ? " p" : "")).join("") + "</span>";
  }
  const ev = f.expiry_view || "CURRENT";
  h += `<span class="fg"><span class="g">Expiry</span>` +
    chip('data-ev="CURRENT"', `Current${s.current_expiry ? " · " + s.current_expiry : ""}`, ev === "CURRENT") +
    chip('data-ev="NEXT"', `Next${s.next_expiry ? " · " + s.next_expiry : ""}`, ev === "NEXT") +
    chip('data-ev="ALL"', "All expiries", ev === "ALL") + "</span>";
  h += chip('data-x="show_plan"', "📅 Plan columns", f.show_plan) + '<button class="chip" data-clear>✖ Clear filters</button>';
  const el = $("d-filters");
  if (el.dataset.k !== h) { el.dataset.k = h; el.innerHTML = h; }
  $("d-info").textContent = s.filter_info || "";
}

$("d-filters").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b || !S) return;
  const f = JSON.parse(JSON.stringify(filterState(S)));
  if (b.hasAttribute("data-clear")) {
    localFilters = {filters: {}, show_plan: false, expiry_view: filterState(S).expiry_view}; holdFor("filters");
    renderFilters(S); renderDash(S); act("/api/filters", {clear: true}); return;
  }
  if (b.dataset.g) {
    const set = new Set(f.filters[b.dataset.g] || []);
    set.has(b.dataset.k) ? set.delete(b.dataset.k) : set.add(b.dataset.k);
    f.filters[b.dataset.g] = [...set];
  } else if (b.dataset.ev) f.expiry_view = b.dataset.ev;
  else if (b.dataset.x) f[b.dataset.x] = !f[b.dataset.x];
  localFilters = f; holdFor("filters");
  renderFilters(S); renderDash(S);
  api("/api/filters", f).then((r) => { if (r.ok === false) toast(r.error || "Filter not applied", true); });
});

// ── row model ──
const fnum = (v) => { const m = String(v ?? "").replace(/,/g, "").match(/-?\d+(?:\.\d+)?/); return m ? parseFloat(m[0]) : 0; };
const f2 = (v) => v > 0 ? v.toFixed(2) : "-";
const strikeNum = (v) => String(v ?? "").replace(/[^\d.]/g, "");

// ── Dhan orders: positions with Exit, and the manual order form ──
function renderPositions(s) {
  const ps = ((s.orders || {}).positions) || [];
  $("po-count").textContent = ps.filter((p) => p.can_exit).length;
  const items = ps.map((p) => ({key: p.id, cls: p.can_exit ? "" : "closed", cells: [
    {h: `<span class="stk">${esc(p.strike ?? "")}</span><span class="tag ${p.type === "PE" ? "pe" : "ce"}">${esc(p.type || "")}</span> <span class="tag ${p.side === "BUY" ? "buy" : "sell"}">${esc(p.side)}</span><span class="sub">${esc(p.contract)}</span>`, c: "l"},
    {h: esc(p.source), c: "l small"},
    {h: `${esc(p.filled || 0)}/${esc(p.qty)}`},
    {h: f2(p.entry) + (p.fill_ms != null && p.entry ? `<span class="sub" title="signal to order sent, order sent to fill, price paid vs the signal">${esc(p.send_ms ?? 0)}+${esc(p.fill_ms)} ms${p.slip != null && !p.manual ? ` · ${p.slip >= 0 ? "+" : ""}${Number(p.slip).toFixed(2)}` : ""}</span>` : "")},
    {h: `<span class="big">${f2(p.ltp)}</span>`, tick: p.ltp},
    {h: p.sl ? `${f2(p.sl)}${p.sl_at_broker ? ' <span class="tag tf" title="SL order live at Dhan">Dhan</span>' : ""}` : "-"},
    {h: p.target ? f2(p.target) : "-"},
    {h: p.entry ? `<span class="${p.pnl >= 0 ? "up" : "dn"}">${Number(p.pnl).toLocaleString("en-IN", {maximumFractionDigits: 0})}</span>` : "-"},
    {h: esc(p.state) + (p.reason ? `<span class="sub">${esc(p.reason)}</span>` : "") + (p.note ? `<span class="sub dn">${esc(p.note)}</span>` : ""), c: "l small"},
    {h: p.can_exit ? `<button class="btn sm" data-edit="${esc(p.id)}">Edit</button> <button class="btn kill sm" data-exit="${esc(p.id)}">Exit</button>` : ""},
  ]}));
  syncRows($("po-body"), items, "po", `<tr class="empty"><td colspan="10">No Dhan orders today</td></tr>`);
}

let MO_ROWS = new Map();     // "expiry|type|strike" -> {ltp, sl, t1, bid, ask}
function renderManualForm(s) {
  const o = s.orders || {};
  const rows = new Map();
  (s.rows || []).forEach((r) => {
    const v = r.v || {}, stk = strikeNum(v.Strike);
    if (!stk || !v.Type) return;
    const k = `${v.Expiry || ""}|${v.Type}|${stk}`;
    if (!rows.has(k)) rows.set(k, {exp: v.Expiry || "", type: v.Type, strike: stk, ltp: fnum(v.LTP), sl: fnum(v.SL) || fnum(v.LL), t1: fnum(v.T1)});
  });
  MO_ROWS = rows;
  const sel = $("mo-contract"), cur = sel.value;
  const keys = [...rows.keys()];
  const sig = keys.join(",");
  if (sel.dataset.k !== sig) {
    sel.dataset.k = sig;
    sel.innerHTML = keys.map((k) => { const r = rows.get(k); return `<option value="${esc(k)}">${esc(r.strike)} ${esc(r.type)} ${esc(r.exp)}</option>`; }).join("") ||
      '<option value="">Start the scanner to pick a strike</option>';
    if (cur && rows.has(cur)) sel.value = cur;
  }
  $("mo-lots").max = o.max_lots || 20;
  const r = rows.get(sel.value);
  $("mo-hint").textContent = (o.connected ? "" : "Dhan not connected. ") + (r ? `LTP ${f2(r.ltp)}` : "");
  $("mo-place").disabled = !o.connected || !r;
  $("mo-price").disabled = $("mo-type").value === "MARKET";
}
function fillManual(force) {
  const r = MO_ROWS.get($("mo-contract").value);
  if (!r) return;
  if (force || !$("mo-price").value) $("mo-price").value = r.ltp ? r.ltp.toFixed(2) : "";
  if (force || !$("mo-sl").value) $("mo-sl").value = r.sl ? r.sl.toFixed(2) : "";
}
$("mo-contract").addEventListener("change", () => { fillManual(true); $("mo-target").value = ""; });
$("mo-type").addEventListener("change", () => { $("mo-price").disabled = $("mo-type").value === "MARKET"; });
$("mo-contract").addEventListener("focus", () => fillManual(false));
$("mo-place").addEventListener("click", async () => {
  const r = MO_ROWS.get($("mo-contract").value);
  if (!r) return;
  const body = {type: r.type, strike: r.strike, expiry: r.exp, side: $("mo-side").value,
    lots: parseInt($("mo-lots").value || "1", 10), order_type: $("mo-type").value,
    price: parseFloat($("mo-price").value || "0"), sl: parseFloat($("mo-sl").value || "0"),
    target: parseFloat($("mo-target").value || "0"), ltp: r.ltp};
  const what = `${body.side} ${body.lots} lot(s) ${r.strike} ${r.type} ${r.exp}\n` +
    (body.order_type === "LIMIT" ? `LIMIT @ ${body.price}` : `MARKET (LTP ${f2(r.ltp)})`) +
    `\nSL at Dhan: ${body.sl || "none"}   Target: ${body.target || "none"}`;
  const test = !!(S && S.orders && S.orders.test_mode);
  if (!(await confirmBox(test ? "Place this TEST order (nothing goes to Dhan)?" : "Send this order to Dhan?", what, test ? "Place test order" : "Send order"))) return;
  $("mo-place").disabled = true;
  const res = await api("/api/orders/manual", body);
  res.ok === false ? message("Order not sent", res.error || res.message || "Not sent") : toast(res.message || "Order sent");
  poll();
});
let editId = "";
$("po-body").addEventListener("click", (e) => {
  const b = e.target.closest("[data-edit]"); if (!b) return;
  const p = (((S || {}).orders || {}).positions || []).find((x) => x.id === b.dataset.edit);
  if (!p) return;
  editId = p.id;
  const manual = p.source === "Manual", pendingLimit = manual && p.state === "Pending";
  $("me-title").textContent = `Edit ${p.strike} ${p.type} (${p.source})`;
  $("me-info").textContent = `LTP ${f2(p.ltp)} · entry ${p.entry ? f2(p.entry) : "not filled"} · qty ${p.filled}/${p.qty}` +
    (manual ? "" : " · strategy trade: the new SL is also used by the strategy");
  $("me-price-l").hidden = !pendingLimit; $("me-price").value = "";
  $("me-target-l").hidden = !manual; $("me-target").value = p.target || "";
  $("me-sl").value = p.sl || "";
  openModal("m-edit");
});
$("me-ok").addEventListener("click", async () => {
  const p = (((S || {}).orders || {}).positions || []).find((x) => x.id === editId) || {};
  const body = {id: editId};
  const v = (id) => $(id).value.trim();
  if (v("me-sl") !== "" && Number(v("me-sl")) !== Number(p.sl)) body.sl = parseFloat(v("me-sl"));
  if (!$("me-target-l").hidden && Number(v("me-target") || 0) !== Number(p.target || 0)) body.target = parseFloat(v("me-target") || "0");
  if (!$("me-price-l").hidden && v("me-price") !== "") body.price = parseFloat(v("me-price"));
  if (Object.keys(body).length === 1) { closeModal("m-edit"); return; }
  const res = await api("/api/orders/modify", body);
  if (res.ok === false) { toast(res.error || "Not changed", true); return; }
  closeModal("m-edit"); toast(res.message || "Updated"); poll();
});
$("po-body").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-exit]"); if (!b) return;
  const p = (((S || {}).orders || {}).positions || []).find((x) => x.id === b.dataset.exit);
  const label = p ? `${p.strike} ${p.type} (${p.source}), ${p.filled}/${p.qty} filled` : b.dataset.exit;
  if (!(await confirmBox("Exit this position now?", `${label}\n\nA pending entry is cancelled, the Dhan SL is cancelled, then the filled quantity is sold.`, "Exit"))) return;
  b.disabled = true;
  const res = await api("/api/orders/exit", {id: b.dataset.exit});
  res.ok === false ? toast(res.error || "Not sent", true) : toast(res.message || "Exit sent");
  poll();
});

function rowInfo(r) {
  const v = r.v, tag = r.tag || "", status = String(v.Status || "");
  const buy = /BUY/.test(v.Side || "");
  const hits = /T5|Target 5/.test(status) ? 5 : /T4|Target 4/.test(status) ? 4 : /T3|Target 3|All Targets/.test(status) ? 3 : /T2|Target 2/.test(status) ? 2 : /T1|Target 1/.test(status) ? 1 : 0;
  // a trailed SL closes in profit (AJ, 28 Dec): a win, not a loss
  const isTrail = /Trailing SL|TRAILING SL/.test(status) || /TRAILING SL/.test(String(v.Signal || ""));
  const isSL = !isTrail && (tag === "sl" || /SL Hit|SL HIT/.test(status));
  const isExit = isTrail || /Exit|Closed|Square/i.test(status);
  const live = tag === "active_buy" || tag === "active_sell";
  const trade = live || tag === "target" || isSL || (hits > 0);
  // a trade is closed only when its exit is recorded (5-lot exit: it runs on after T3 / T5)
  const closed = isSL || isExit;
  const setup = /ready/.test(tag);
  const entry = fnum(v.Entry), ltp = fnum(v.LTP), sl = fnum(v.SL);
  const tg = ["T1", "T2", "T3", "T4", "T5"].map((t) => fnum(v[t]));
  const move = entry > 0 && ltp > 0 ? (buy ? ltp - entry : entry - ltp) : null;
  const gap = entry > 0 && ltp > 0 ? (ltp - entry) / entry * 100 : null;   // LTP vs planned entry
  const zone = String(v["Trading Zone"] || "");
  return {v, tag, status, buy, hits, isSL, isTrail, live, trade, closed, setup, entry, ltp, sl, tg, move, gap,
    is15: /15M/.test(zone), is1h: /1H/.test(zone), isP: /🔷/.test(String(v.Strike)) || /🔷P/.test(zone)};
}

// Strike highlights from setup_insights.py (ATM / near-ITM only): ▲ rising, ▼ rejected at P, ▲ held P.
const HL_LABEL = {up: "▲ Rising", rej: "▼ Rej P", hold: "▲ Held P"};
const hlMain = (h) => (h.flags.includes("rej") ? "rej" : h.flags.includes("hold") ? "hold" : "up");
function hlBadges(h) {
  if (!h) return "";
  return h.flags.map((f) => `<span class="hl ${f}">${HL_LABEL[f]}</span>`).join("") + `<span class="hl mn">${esc(h.moneyness)}</span>`;
}

function contractCell(i, withSide) {
  const v = i.v;
  return `<span class="stk">${esc(strikeNum(v.Strike))}</span><span class="tag ${v.Type === "PE" ? "pe" : "ce"}">${esc(v.Type)}</span>` +
    (withSide ? ` <span class="tag ${i.buy ? "buy" : "sell"}">${i.buy ? "BUY" : "SELL"}</span>` : "") +
    (i.isP ? `<span class="tag p">P</span>` : "") + (i.is15 ? `<span class="tag tf">15M</span>` : "") + (i.is1h ? `<span class="tag tf">1H</span>` : "") +
    (withSide && v.Expiry ? `<span class="sub">${esc(v.Expiry)}</span>` : "");
}
function statusPill(i) {
  const s = esc(String(i.status).replace(/^[^\w]+/u, "") || "Pending");
  if (i.isSL) return `<span class="st loss">🛑 ${s}</span>`;
  if (i.closed) return `<span class="st win">🏆 ${s}</span>`;
  if (i.live || i.hits) return `<span class="st live${i.buy ? "" : " sell"}">● ${i.hits ? `LIVE · T${i.hits} hit` : "LIVE"}</span>`;
  if (i.setup) return `<span class="st setup">⚡ ${esc(i.v["5M State"] || "Setup")}</span>`;
  return `<span class="st">${esc(i.v["5M State"] || "Waiting")}</span>`;
}
const signed = (x, d = 2) => (x > 0 ? "+" : "") + x.toFixed(d);

// Keyed table sync: rows are created once and only the cells that changed are rewritten,
// so hover, tooltips and checkboxes stay put and the browser does far less work each second.
function syncRows(tbody, items, sig, emptyHTML) {
  if (tbody._sig !== sig) { tbody._sig = sig; tbody._map = new Map(); tbody.innerHTML = ""; }
  const map = tbody._map;
  if (!items.length) {
    if (!tbody._empty || tbody._emptyHTML !== emptyHTML) { map.clear(); tbody.innerHTML = emptyHTML; tbody._empty = true; tbody._emptyHTML = emptyHTML; }
    return;
  }
  if (tbody._empty) { tbody.innerHTML = ""; tbody._empty = false; }
  const seen = new Set();
  items.forEach((it, idx) => {
    seen.add(it.key);
    let e = map.get(it.key);
    if (!e) {
      const tr = document.createElement("tr");
      it.cells.forEach(() => tr.appendChild(document.createElement("td")));
      e = {tr, h: [], c: [], n: []}; map.set(it.key, e);
    }
    if (e.tr.className !== it.cls) e.tr.className = it.cls;
    it.cells.forEach((c, j) => {
      const td = e.tr.children[j];
      if (e.c[j] !== c.c) { e.c[j] = c.c; td.className = c.c || ""; }
      if (e.h[j] !== c.h) {
        e.h[j] = c.h; td.innerHTML = c.h;
        if (c.tick !== undefined && e.n[j] !== undefined && c.tick !== e.n[j]) {
          const up = c.tick > e.n[j], a = td._f === 1 ? 2 : 1; td._f = a;
          td.classList.remove("fu1", "fu2", "fd1", "fd2"); td.classList.add((up ? "fu" : "fd") + a);
        }
        if (c.title !== undefined) td.title = c.title;
      }
      if (c.tick !== undefined) e.n[j] = c.tick;
    });
    if (tbody.children[idx] !== e.tr) tbody.insertBefore(e.tr, tbody.children[idx] || null);
  });
  for (const [k, e] of map) if (!seen.has(k)) { e.tr.remove(); map.delete(k); }
}

function renderLive(s, infos) {
  const trades = infos.filter((i) => i.trade);
  trades.sort((a, b) => (a.closed - b.closed));
  const running = trades.filter((i) => !i.closed);
  $("lt-count").textContent = running.length;
  $("k-live").textContent = running.length;
  $("live-card").classList.toggle("has", running.length > 0);
  const pts = running.reduce((t, i) => t + (i.move || 0), 0);
  // Day total from the trade file (closed today, also before a restart) plus the running points
  const dp = s.day_points || {}, ptsB = (x) => `<b class="mono ${x > 0 ? "up" : x < 0 ? "dn" : ""}">${signed(Number(x) || 0)} pts</b>`;
  const hasDay = dp.total_pts !== undefined && (dp.closed || dp.open);
  const sumHTML = hasDay
    ? `<span class="day-tot">Day total ${ptsB(dp.total_pts)}</span> · closed ${ptsB(dp.closed_pts)} <span class="muted">(${dp.closed}: ${dp.wins}W ${dp.losses}L)</span>` +
      ` · running ${ptsB(dp.running_pts)} <span class="muted">(${dp.open} open)</span>` +
      ` <button class="btn sm" data-report="1" title="Points report for every symbol">📊 Report</button>`
    : trades.length ? `${running.length} running · ${trades.length - running.length} closed today` +
      (running.length ? ` · open move <b class="mono ${pts >= 0 ? "up" : "dn"}">${signed(pts)} pts</b>` : "") : "";
  if ($("lt-summary").dataset.k !== sumHTML) { $("lt-summary").dataset.k = sumHTML; $("lt-summary").innerHTML = sumHTML; }
  const items = trades.map((i) => {
    const nx = i.closed ? 0 : Math.min(i.hits + 1, 5);
    const nxv = nx ? i.tg[nx - 1] : 0;
    const risk = !i.closed && i.sl > 0 && i.ltp > 0 ? (i.buy ? i.ltp - i.sl : i.sl - i.ltp) : null;
    const pct = i.move !== null && i.entry > 0 ? i.move / i.entry * 100 : null;
    const ladder = `<span class="ladder">${i.tg.map((t, j) => t > 0 ? `<span class="${j < i.hits ? "hit" : j + 1 === nx ? "nx" : ""}">T${j + 1} ${t.toFixed(1)}</span>` : "").join("")}</span>`;
    return {key: i.r.k || i.r.v.Strike + i.r.v.Type + i.r.v.Side, cls: i.closed ? "closed" : "",
      cells: [
        {h: contractCell(i, true), c: "l"},
        {h: statusPill(i), c: "l", title: i.v.Signal || ""},
        {h: f2(i.entry)},
        {h: `<span class="big">${f2(i.ltp)}</span>`, tick: i.ltp},
        {h: i.isTrail && i.closed && i.entry > 0 && i.sl > 0 ? `<span class="big up">${signed(i.buy ? i.sl - i.entry : i.entry - i.sl)}</span><span class="sub up">locked</span>`
          : i.move === null || i.closed ? "-" : `<span class="big ${i.move >= 0 ? "up" : "dn"}">${signed(i.move)}</span><span class="sub ${i.move >= 0 ? "up" : "dn"}">${signed(pct, 1)}%</span>`},
        {h: esc(i.v.SL || "-")},
        {h: risk === null ? "-" : `<span class="${risk >= 0 ? "" : "dn"}">${risk.toFixed(2)}</span>`},
        {h: nxv > 0 ? `T${nx} <b>${nxv.toFixed(2)}</b>${i.ltp > 0 ? `<span class="sub">${(i.buy ? nxv - i.ltp : i.ltp - nxv).toFixed(2)} away</span>` : ""}` : "-"},
        {h: ladder, c: "l"},
        {h: esc(i.v.Order || "-"), c: "l small"},
      ]};
  });
  syncRows($("lt-body"), items, "lt",
    `<tr class="empty"><td colspan="10">${s.feed_running ? "No live trades yet. Entries appear here the moment a setup triggers." : "Start the live scanner to see live trades"}</td></tr>`);
}

let dashSelectedKeys = new Map();    // row key -> {strike, type, expiry}

function renderDash(s) {
  const cols = s.columns || [];
  const showPlan = filterState(s).show_plan;
  const HL = s.highlights || {};
  if (!$("m-ai").hidden) renderHL(s);
  const infos = (s.rows || []).map((r) => Object.assign(rowInfo(r), {r, hl: HL[strikeNum(r.v.Strike) + "|" + r.v.Type] || null}));
  renderLive(s, infos);
  const ev = filterState(s).expiry_view;
  $("w-exp").textContent = ev === "ALL" ? "all expiries" : ev === "NEXT" ? `${s.next_expiry || "next"} expiry` : `${s.current_expiry || "current"} expiry`;

  // The launcher's columns, with the trade plan (SL, Entry, T1-T5, Status) right after Vol.
  const LCOLS = ["Expiry", "Type", "Strike", "Side", "LTP", "OI", "Vol", "SL", "Entry", "T1", "T2", "T3", "T4", "T5", "Status",
    "Trading Zone", "S3", "S2", "S1", "P", "R1", "R2", "R3", "5M State", "LL", "HH", "Signal", "Order"];
  const dcols = LCOLS.filter((c) => !cols.length || cols.includes(c)).concat(showPlan ? PLAN.filter((c) => cols.includes(c)) : []);
  const LEFTC = new Set(["Expiry", "Type", "Strike", "Side", "Trading Zone", "5M State", "Signal", "Status", "Order", "Plan Signal", "vs Plan"]);
  const GROUPS = [["Contract", ["Expiry", "Type", "Strike", "Side", "LTP", "OI", "Vol"]],
    ["Trade plan", ["SL", "Entry", "T1", "T2", "T3", "T4", "T5", "Status"]], ["Strike pivots", ["Trading Zone"].concat(LV)],
    ["5M setup", ["5M State", "LL", "HH", "Signal"]], ["Broker", ["Order"]], ["Today's plan", PLAN]];
  const grpOf = (c) => (GROUPS.find(([, cs]) => cs.includes(c)) || ["", []])[0];
  let grow = `<tr class="grp"><th class="c"></th>`;
  for (let j = 0; j < dcols.length;) {
    const g = grpOf(dcols[j]); let n = 0;
    while (j < dcols.length && grpOf(dcols[j]) === g) { j++; n++; }
    grow += `<th colspan="${n}" class="c g-${esc(g.split(" ")[0].replace(/'/g, "").toLowerCase())}">${esc(g)}</th>`;
  }
  grow += "</tr>";
  const heads = [["☑", "c"]].concat(dcols.map((c) => [c, (LEFTC.has(c) ? "l" : "") + (LV.includes(c) ? " lv-h" : "")]));
  const sig = heads.map((h) => h[0]).join("|");
  const PIN = Math.min(4, heads.length);   // checkbox, Expiry, Type, Strike stay in view while scrolling right
  const pinCls = (j) => (j < PIN ? ` pin p${j}` : "");
  const head = grow + "<tr>" + heads.map(([c, cl], j) => j === 0 ? `<th class="c pin p0"><input type="checkbox" id="dash-chk-all" title="Select all"></th>` : `<th class="${cl}${pinCls(j)}">${esc(c)}</th>`).join("") + "</tr>";
  if ($("d-head").dataset.k !== head) { $("d-head").dataset.k = head; $("d-head").innerHTML = head; }

  let list = wHL ? infos.filter((i) => i.hl) : infos.slice();
  if (wSort === "entry") {
    list = GlassSort.entryFirst(list);
  } else if (wSort === "setup") {
    const rank = (i) => (i.trade && !i.closed ? 0 : i.setup ? 1 : i.trade ? 3 : 2);
    list.sort((a, b) => rank(a) - rank(b));
  } else if (wSort === "near") {
    const d = (i) => (i.gap === null ? 1e9 : Math.abs(i.gap));
    list.sort((a, b) => d(a) - d(b));
  }
  const live = new Set(list.map((i) => i.r.k));
  for (const k of [...dashSelectedKeys.keys()]) if (!live.has(k)) dashSelectedKeys.delete(k);

  const lvCls = {S3: "lvl-s", S2: "lvl-s", S1: "lvl-s", P: "lvl-p", R1: "lvl-r", R2: "lvl-r", R3: "lvl-r"};
  const items = list.map((i) => {
    const v = i.v, k = i.r.k;
    const gapTxt = i.gap === null || i.trade ? "" : `<span class="sub${GlassSort.isNear(i) ? " near" : ""}">${signed(i.gap, 1)}% vs entry</span>`;
    const cell = (c) => {
      const x = v[c] ?? "";
      switch (c) {
        case "Expiry": return {h: esc(x || "-"), c: "l small"};
        case "Type": return {h: `<span class="tag ${x === "PE" ? "pe" : "ce"}">${esc(x)}</span>`, c: "l"};
        case "Strike": return {h: `<span class="stk">${esc(strikeNum(x))}</span>` + (i.isP ? `<span class="tag p">P</span>` : "") +
          (i.is15 ? `<span class="tag tf">15M</span>` : "") + (i.is1h ? `<span class="tag tf">1H</span>` : "") + hlBadges(i.hl), c: "l",
          title: i.hl ? `${i.hl.moneyness}: ${i.hl.why}` : undefined};
        case "Side": return {h: `<span class="tag ${i.buy ? "buy" : "sell"}">${i.buy ? "BUY" : "SELL"}</span>`, c: "l"};
        case "LTP": return {h: `<b>${f2(i.ltp)}</b>${gapTxt}`, tick: i.ltp};
        case "Trading Zone": return {h: esc(String(x).replace(/\[[^\]]*\]\s*/g, "")), c: "l small zone", title: x};
        case "5M State": return {h: statusPill(i), c: "l"};
        case "Signal": return {h: esc(x), c: "l sig", title: x};
        case "Status": case "Order": case "Plan Signal": case "vs Plan": return {h: esc(x || "-"), c: "l small"};
        default: return {h: esc(x || "-"), c: lvCls[c] || (/^T\d$/.test(c) ? "tgt" : c === "SL" ? "slc" : c === "Entry" ? "ent" : "")};
      }
    };
    const cells0 = [{h: `<input type="checkbox" class="dash-row-chk" data-key="${esc(k)}"${dashSelectedKeys.has(k) ? " checked" : ""}> <button class="del" title="Delete this strike: removed, no new entries today" data-del="${esc(k)}">🗑</button>`, c: "c"}]
      .concat(dcols.map(cell));
    const cells = cells0.map((c, j) => (j < PIN ? {...c, c: `${c.c || ""} pin p${j}`} : c));
    return {key: k, cls: i.tag + (i.hl ? " hl-" + hlMain(i.hl) : ""), cells};
  });
  syncRows($("d-body"), items, sig,
    `<tr class="empty"><td colspan="${heads.length}">${s.feed_running ? "No rows match the filters" : "Start the live scanner to fill the dashboard"}</td></tr>`);
  $("d-maxoi").textContent = s.max_oi || "";
  pinColumns(PIN);

  const allChk = $("dash-chk-all");
  if (allChk) {
    allChk.checked = list.length > 0 && list.every((i) => dashSelectedKeys.has(i.r.k));
    allChk.indeterminate = !allChk.checked && list.some((i) => dashSelectedKeys.has(i.r.k));
  }
  renderBulk(s);
}

function pinColumns(n) {
  // left offsets for the pinned columns, measured from the header (only when widths change)
  const ths = [...document.querySelectorAll("#d-head tr:last-child th")].slice(0, n);
  let left = 0; const t = $("d-table"); const w = [];
  ths.forEach((th, j) => { w.push(left); left += th.offsetWidth; });
  const key = w.join(",");
  if (t.dataset.pin !== key) { t.dataset.pin = key; w.forEach((x, j) => t.style.setProperty(`--p${j}`, x + "px")); }
}

function renderBulk(s) {
  const n = dashSelectedKeys.size;
  $("bulk").hidden = n === 0;
  $("dash-del-num").textContent = n;
  $("dash-sel-count").textContent = `${n} selected`;
}

function rowItem(k) {
  const r = ((S && S.rows) || []).find((x) => x.k === k);
  return r ? {strike: strikeNum(r.v.Strike), type: r.v.Type, expiry: r.v.Expiry || (S.current_expiry || "")} : null;
}
async function deleteItems(items, label) {
  if (!items.length) return false;
  const ok = await confirmBox("Delete strike" + (items.length > 1 ? "s" : ""),
    `Delete ${label}?\n\nIt is removed from the dashboard and the strategy takes no new entry on it today (saved, also after a restart). A trade that is already open is not touched.`, "Delete");
  if (!ok) return false;
  const r = await api("/api/strikes/delete-multiple", {strikes: items.map((it) => ({strike: it.strike, opt_type: it.type, expiry: it.expiry}))});
  if (r.ok === false) { toast(r.error || "Delete failed", true); return false; }
  toast(`🗑 ${r.message || "Deleted"}`);
  poll();
  return true;
}

$("d-head").addEventListener("change", (e) => {
  if (e.target.id !== "dash-chk-all" || !S) return;
  for (const r of S.rows || []) {
    if (e.target.checked) { const it = rowItem(r.k); if (it) dashSelectedKeys.set(r.k, it); } else dashSelectedKeys.delete(r.k);
  }
  renderDash(S);
});
$("d-body").addEventListener("change", (e) => {
  const chk = e.target.closest(".dash-row-chk"); if (!chk) return;
  const k = chk.dataset.key;
  if (chk.checked) { const it = rowItem(k); if (it) dashSelectedKeys.set(k, it); } else dashSelectedKeys.delete(k);
  if (S) renderDash(S);
});
$("d-body").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-del]"); if (!b) return;
  const it = rowItem(b.dataset.del); if (!it) return;
  if (await deleteItems([it], `${it.strike} ${it.type} ${it.expiry}`)) dashSelectedKeys.delete(b.dataset.del);
});
$("dash-del-selected").addEventListener("click", async () => {
  const items = [...dashSelectedKeys.values()];
  const uniq = [...new Map(items.map((it) => [`${it.strike}|${it.type}|${it.expiry}`, it])).values()];
  if (await deleteItems(uniq, `${uniq.length} selected strike(s)`)) { dashSelectedKeys.clear(); if (S) renderDash(S); }
});
$("dash-sel-clear").addEventListener("click", () => { dashSelectedKeys.clear(); if (S) renderDash(S); });
function renderTools(s) {
  if (!held("source") && document.activeElement !== $("t-source")) setSelect($("t-source"), s.level_sources || [], s.level_source || "");
  if (!held("live") && document.activeElement !== $("t-live")) setSelect($("t-live"), s.live_sources || [], s.live_source || "");
  $("b-sheet").href = s.sheet_url || "#";
  const opts = [["ALL", "ALL"], ["15M Intraday", "15M"], ["1H Structure", "1H"]];
  const cur = held("ft") ? hold.ftv : s.ft_filter;
  const h = opts.map(([v, t]) => `<button class="chip${v === cur ? " a" : ""}" data-v="${esc(v)}">${t}</button>`).join("");
  if ($("t-ft").dataset.k !== h) { $("t-ft").dataset.k = h; $("t-ft").innerHTML = h; }
}

let lastNote = 0;
function renderNotes(s) {
  for (const n of s.notes || []) if (n.t > lastNote) { lastNote = n.t; toast(n.text, n.kind === "error"); }
}

// ── entry levels (CE / PE BUY, SELL) ──
const EL = {
  CE: {name: "CE BUY", tag: "buy", opts: [["S1", "S1"], ["S2", "S2"], ["S1S2", "S1 → S2"], ["OFF", "Off"]]},
  PE: {name: "PE BUY", tag: "buy", opts: [["S1", "S1"], ["S2", "S2"], ["S1S2", "S1 → S2"], ["OFF", "Off"]]},
  SELL: {name: "SELL (CE & PE)", tag: "sell", opts: [["R2", "R2"], ["R1", "R1"], ["OFF", "Off"]]},
};
const EL_RULE = {
  S1: "Sweep of S1 (or within 1%), reclaim, green 5M close above S1, retest, break of its high. SL = LL. Targets P, R1, R2, R3.",
  S2: "Sweep of S2, reclaim, green 5M close above S2, retest, break of its high. SL = LL. Targets S1, P, R1, R2, R3. S3 takes over if S2 doesn't hold.",
  S1S2: "S1 first. Once price reaches S2, the S1 setup is dropped and S2 is the level for the rest of the day.",
  R2: "Sweep of R2, rejection, red 5M close below R2, retest, break of its low. SL = HH. Targets R1, P, S1, S2, S3. R3 takes over above R2.",
  R1: "Same structure at R1. SL = HH. Targets P, S1, S2, S3, S3 − 5%.",
  OFF: "No new entries on this side.",
};
let localEL = null;
function renderEntryLevels(s) {
  const cur = (localEL && held("el")) ? localEL : (s.entry_levels || {});
  if (!(localEL && held("el"))) localEL = null;
  let h = "";
  for (const side of ["CE", "PE", "SELL"]) {
    const d = EL[side], v = cur[side] || "";
    h += `<div class="el-side"><div><b>${esc(d.name)}</b><span class="tag ${d.tag}">${d.tag.toUpperCase()}</span></div>` +
      `<div class="el-opts">` + d.opts.map(([k, l]) => `<button class="chip${v === k ? " a" : ""}" data-el="${side}" data-v="${k}" aria-pressed="${v === k}">${esc(l)}</button>`).join("") +
      `</div><div class="el-rule">${esc(EL_RULE[v] || "")}</div></div>`;
  }
  const el = $("el-body");
  if (el.dataset.k !== h) { el.dataset.k = h; el.innerHTML = h; }
  const lbl = {S1S2: "S1 → S2", OFF: "Off"};
  const now = ["CE", "PE", "SELL"].map((k) => `${k === "SELL" ? "SELL" : k + " BUY"} <b>${esc(lbl[cur[k]] || cur[k] || "--")}</b>`).join(" · ");
  if ($("el-now").innerHTML !== now) $("el-now").innerHTML = now;
}
// closed by default; remembers whether you left it open
if (pref("el_open", "0") === "1") $("el-card").open = true;
$("el-card").addEventListener("toggle", () => setPref("el_open", $("el-card").open ? "1" : "0"));
$("el-body").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-el]"); if (!b || !S) return;
  const side = b.dataset.el, v = b.dataset.v;
  if ((S.entry_levels || {})[side] === v && !localEL) return;
  localEL = {...(S.entry_levels || {}), ...(localEL || {}), [side]: v}; holdFor("el", 4000);
  renderEntryLevels(S);
  act("/api/entry-levels", {[side]: v});
});

// ── strike zones (which index zones give the traded strikes, per timeframe and side) ──
let localSZ = null;
function renderStrikeZones(s) {
  const sz = s.strike_zones || {};
  if (!sz.zones) return;
  const cur = (localSZ && held("sz")) ? localSZ : sz.zones;
  if (!(localSZ && held("sz"))) localSZ = null;
  const choices = sz.choices || ["S3", "S2", "S1", "P", "R1", "R2", "R3"];
  let h = "";
  for (const tf of ["15M", "1H"]) {
    const st = (sz.strikes || {})[tf] || {};
    h += `<div class="el-side"><div><b>${tf}</b></div>`;
    for (const side of ["CE", "PE"]) {
      const on = new Set((cur[tf] || {})[side] || []);
      h += `<div><span class="tag buy">${side === "CE" ? "CALL" : "PUT"} BUY</span></div><div class="el-opts">` +
        choices.map((z) => `<button class="chip${on.has(z) ? " a" : ""}" data-sz-tf="${tf}" data-sz-side="${side}" data-v="${z}" aria-pressed="${on.has(z)}">${esc(z)}<small>${st[z] ? esc(String(st[z])) : "--"}</small></button>`).join("") +
        `</div>`;
    }
    h += `</div>`;
  }
  const el = $("sz-body");
  if (el.dataset.k !== h) { el.dataset.k = h; el.innerHTML = h; }
  const now = ["15M", "1H"].map((tf) => `${tf} CE <b>${esc(((cur[tf] || {}).CE || []).join("+") || "none")}</b> PE <b>${esc(((cur[tf] || {}).PE || []).join("+") || "none")}</b>`).join(" · ");
  if ($("sz-now").innerHTML !== now) $("sz-now").innerHTML = now;
}
if (pref("sz_open", "0") === "1") $("sz-card").open = true;
$("sz-card").addEventListener("toggle", () => setPref("sz_open", $("sz-card").open ? "1" : "0"));
$("sz-body").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-sz-tf]"); if (!b || !S || !S.strike_zones) return;
  const tf = b.dataset.szTf, side = b.dataset.szSide, z = b.dataset.v;
  const base = JSON.parse(JSON.stringify(localSZ || S.strike_zones.zones));
  const set = new Set((base[tf] || {})[side] || []);
  if (set.has(z)) set.delete(z); else set.add(z);
  base[tf][side] = (S.strike_zones.choices || []).filter((x) => set.has(x));
  localSZ = base; holdFor("sz", 4000);
  renderStrikeZones(S);
  act("/api/strike-zones", {[tf]: {[side]: base[tf][side]}});
});

function render(s) {
  S = s;
  renderHeader(s); renderControls(s.controls); renderUnderlying(s); renderOrders(s.orders);
  renderPositions(s); renderManualForm(s);
  renderPivots(s.pivots); renderEntryLevels(s); renderStrikeZones(s); renderFilters(s); renderDash(s); renderTools(s); renderNotes(s);
}

let failures = 0;
async function poll() {
  try {
    const s = await api("/api/state");
    if (s.ready === false && !s.controls) { $("status-text").textContent = "Starting up…"; return; }
    failures = 0; render(s);
  } catch (e) {
    if (++failures >= 2) {
      $("status-text").textContent = "Cannot reach the glass dashboard server. Start it with run_glass_dashboard.command.";
      $("statusbar").style.color = "#f87171";
      $("pill-feed").className = "pill off"; $("pill-feed").lastElementChild.textContent = "Server offline";
    }
  }
}
// One request at a time (a slow reply no longer stacks up more requests behind it), and no
// polling while the tab is hidden; it refreshes at once when you come back to it.
let pollTimer = null;
async function pollLoop() {
  clearTimeout(pollTimer);
  if (!document.hidden) await poll();
  pollTimer = setTimeout(pollLoop, 1000);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) pollLoop(); });
pollLoop();

// ── controls ─────────────────────────────────────────────
const sendCtl = (key, body) => { holdFor(key, 4000); return act("/api/controls", body); };
$("c-exchange").addEventListener("change", (e) => sendCtl("exchange", {exchange: e.target.value}));
$("c-symbol").addEventListener("change", (e) => { const v = e.target.value.trim().toUpperCase(); if (v) sendCtl("symbol", {symbol: v}); });
$("c-symbol").addEventListener("keydown", (e) => { if (e.key === "Enter") e.target.blur(); });
$("c-expiry").addEventListener("change", (e) => sendCtl("expiry", {expiry: e.target.value}));
$("c-next").addEventListener("change", (e) => sendCtl("next", {next_expiry: e.target.value}));
$("c-usenext").addEventListener("change", (e) => sendCtl("usenext", {use_next: e.target.checked}));
$("c-strikes").addEventListener("input", (e) => { holdFor("strikes"); $("c-strikes-val").textContent = e.target.value; });
$("c-strikes").addEventListener("change", (e) => sendCtl("strikes", {strikes: Number(e.target.value)}));
$("b-start").addEventListener("click", () => { $("b-start").disabled = true; act("/api/start", {}, "Starting the live scanner…"); });
$("b-stop").addEventListener("click", () => act("/api/stop", {}, "Scanner stopped"));

$("b-auto").addEventListener("click", async () => {
  const on = !(S && S.orders && S.orders.auto);
  let r = await api("/api/auto-trade", {on});
  if (r.confirm) {
    const test = !!(S && S.orders && S.orders.test_mode);
    if (!(await confirmBox(test ? "Turn on TEST auto-trading (nothing goes to Dhan)?" : "Turn on LIVE auto-trading?", r.confirm, "Turn on"))) return;
    r = await api("/api/auto-trade", {on: true, confirmed: true});
  }
  if (r.ok === false) message("Auto-trade", r.error || r.message || "Not changed"); else toast(r.message || "Done");
  poll();
});
$("b-mode").addEventListener("click", async () => {
  const test = !(S && S.orders && S.orders.test_mode);
  let r = await api("/api/orders/mode", {test});
  if (r.confirm) {
    if (!(await confirmBox(test ? "Switch the broker OFF (TEST)?" : "Switch the broker ON (real orders)?", r.confirm, test ? "Broker OFF" : "Broker ON"))) return;
    r = await api("/api/orders/mode", {test, confirmed: true});
  }
  if (r.ok === false) message(test ? "Broker not switched off" : "Broker not connected", r.error || r.message || "Not changed"); else toast(r.message || "Done");
  poll();
});
$("b-kill").addEventListener("click", async () => {
  let r = await api("/api/kill", {});
  if (r.confirm) {
    if (!(await confirmBox("STOP all trading?", r.confirm, "STOP"))) return;
    r = await api("/api/kill", {confirmed: true});
  }
  r.ok === false ? toast(r.error || "Not sent", true) : toast(r.message || "STOP sent");
  poll();
});

// ── tools ────────────────────────────────────────────────
$("b-map").addEventListener("click", () => act("/api/map-levels", {}));
$("t-source").addEventListener("change", (e) => { holdFor("source", 4000); act("/api/level-source", {label: e.target.value}); });
$("t-live").addEventListener("change", (e) => { holdFor("live", 4000); act("/api/live-source", {label: e.target.value}); });
$("b-gap").addEventListener("click", async () => { const r = await api("/api/gap-check", {}); message(r.title || "Gap Check", r.message || r.error || ""); });
$("t-ft").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  hold.ftv = b.dataset.v; holdFor("ft"); renderTools(S || {}); act("/api/ft-filter", {value: b.dataset.v});
});

// ── next-day plan ────────────────────────────────────────
let planMode = "";
async function loadPlan(refresh = false) {
  $("mp-body").innerHTML = `<tr class="empty"><td colspan="22">${refresh ? "Refreshing focus levels…" : "Loading…"}</td></tr>`;
  const q = new URLSearchParams({mode: planMode, s3: $("mp-s3").checked ? "1" : "0", refresh: refresh ? "1" : "0"});
  const r = await api("/api/next-day-plan?" + q);
  if (r.ok === false) { $("mp-body").innerHTML = `<tr class="empty"><td colspan="22">${esc(r.error || "Plan not available")}</td></tr>`; return; }
  planMode = r.mode;
  $("mp-title").textContent = `Next-day plan & strike levels · ${r.symbol}`;
  const p = (o) => `P=${num(o.P, 1)} | R1=${num(o.R1, 1)} R2=${num(o.R2, 1)} R3=${num(o.R3, 1)} | S1=${num(o.S1, 1)} S2=${num(o.S2, 1)} S3=${num(o.S3, 1)}`;
  $("mp-info").innerHTML = `Session ${esc(r.session)} · Status ${esc(r.status)}${r.ref_spot ? " · Ref spot " + num(r.ref_spot) : ""}<br>` +
    `Index 15M pivots: ${p(r.piv15)}<br>Index 1H pivots: ${p(r.piv1h)}` +
    ((r.focus_ce || []).length || (r.focus_pe || []).length ? `<br>Plan focus: CE ${esc((r.focus_ce || []).join(", "))} | PE ${esc((r.focus_pe || []).join(", "))}` : "");
  $("mp-modes").innerHTML = r.modes.map((m) => `<button class="chip${m.key === r.mode ? " a" : ""}" data-m="${m.key}">${esc(m.label)}</button>`).join("");
  $("mp-head").innerHTML = "<tr><th></th>" + r.columns.map((c, i) => `<th class="${i < 3 ? "l" : ""}">${esc(c)}</th>`).join("") + "</tr>";
  $("mp-body").innerHTML = r.rows.length ? r.rows.map((row) => `<tr class="${row.type === "PE" ? "pe" : "ce"}"><td><button class="del" title="Delete this strike" data-plan-del="${esc(strikeNum(row.v.Strike))}|${esc(row.type)}|${esc(row.v.Expiry || "")}">🗑</button></td>` +
    r.columns.map((c, i) => `<td class="${i < 3 ? "l" : ""}">${esc(row.v[c])}</td>`).join("") + "</tr>").join("")
    : `<tr class="empty"><td colspan="${r.columns.length + 1}">No rows for this view yet</td></tr>`;
}
$("b-plan").addEventListener("click", () => { openModal("m-plan"); loadPlan(); });
$("mp-modes").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) { planMode = b.dataset.m; loadPlan(); } });
$("mp-s3").addEventListener("change", () => loadPlan());
$("mp-refresh").addEventListener("click", () => loadPlan(true));
$("mp-regen").addEventListener("click", async () => {
  // Rebuild every strike's levels (the plan and orders come from them); deleted strikes stay removed.
  const r = await api("/api/map-levels", {});
  if (r.ok === false) { toast(r.error || "Regenerate failed", true); return; }
  toast("↻ Regenerating strike levels and plan (the status line shows progress)");
  loadPlan(true);
});
$("mp-body").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-plan-del]"); if (!b) return;
  const [strike, type, expiry] = b.dataset.planDel.split("|");
  if (await deleteItems([{strike, type, expiry}], `${strike} ${type} ${expiry}`)) loadPlan();
});

// ── settings ─────────────────────────────────────────────
let SET = null, setBroker = "", todayTimer = null;
const HINTS = {XTS_ROOT_URL: "blank = Jainam (https://jtrade.jainam.in:5000)", XTS_CLIENT_ID: "only for dealer accounts; blank otherwise",
  DHAN_ACCESS_TOKEN: "optional: made automatically from PIN + TOTP", DHAN_TOTP_SECRET: "Google Authenticator secret (base32)",
  ANGEL_CLIENT_ID: "uses the same login as the price feed"};
const ORDER_ROWS = [
  ["Lots per trade", "num", "lots"], ["Lots for 15M (0 = same)", "num", "lots_15m"], ["Lots for 1H (0 = same)", "num", "lots_1h"],
  ["Entry order", "radio", "entry_type", [["SMART_LIMIT", "Smart limit (bid/ask)"], ["LIMIT", "Limit, then market"], ["MARKET", "Market"]]],
  ["Limit buffer %", "dec", "limit_buffer_pct"], ["Price step every (s)", "dec", "chase_after_s"],
  ["Max pay above order-time price % (0 = MARKET last)", "dec", "entry_cap_pct"],
  ["Product", "radio", "product", [["INTRADAY", "Intraday"], ["CARRY", "Carry"]]],
  ["Stop-loss order at broker", "check", "sl_at_broker"], ["SL limit gap %", "dec", "sl_limit_gap_pct"],
  ["Trade timeframes", "tf"], ["Take SELL setups (short)", "check", "take_sell_setups"],
  ["Max trades per day", "num", "max_trades"], ["Max loss per day (₹, 0 = no limit)", "num", "max_loss_rs"],
  ["Max value per order (₹, 0 = no cap)", "num", "max_order_value"],
  ["At T5: book half, run the rest with SL at T4 (off: NIFTY and Crude close in full at T5)", "check", "t5_runner"],
];

async function openSettings() {
  openModal("m-settings");
  SET = await api("/api/settings");
  if (SET.ok === false) { $("s-bmsg").textContent = SET.error || "Settings not available"; return; }
  setBroker = SET.broker && SET.brokers[SET.broker] ? SET.broker : "DHAN";
  drawBrokers(); drawOrders(); drawStrikes();
  $("s-bmsg").textContent = SET.status_msg || "";
}
function drawBrokers() {
  $("s-brokers").innerHTML = Object.entries(SET.brokers).map(([code, b]) =>
    `<label class="toggle"><input type="radio" name="brk" value="${code}"${code === setBroker ? " checked" : ""}> ${esc(b.label)}</label>`).join("");
  const keys = SET.brokers[setBroker].keys;
  $("s-keys").innerHTML = keys.map((k) => {
    const hint = (k.secret && k.saved) ? "saved; type to replace" : (HINTS[k.key] || "");
    return `<label for="k-${k.key}">${k.key}</label><input id="k-${k.key}" data-key="${k.key}" type="${k.secret ? "password" : "text"}" value="${esc(k.value)}" autocomplete="off">` +
      (hint ? `<div class="hint">${esc(hint)}</div>` : "");
  }).join("");
}
$("s-brokers").addEventListener("change", (e) => { setBroker = e.target.value; drawBrokers(); });
const keyBody = () => ({broker: setBroker, keys: Object.fromEntries([...document.querySelectorAll("#s-keys input")].map((i) => [i.dataset.key, i.value]))});
$("s-test").addEventListener("click", async () => { $("s-bmsg").textContent = "Testing connection…"; const r = await api("/api/settings/test", keyBody()); $("s-bmsg").textContent = r.message || r.error || ""; });
$("s-use").addEventListener("click", async () => {
  $("s-bmsg").textContent = "Connecting…";
  const r = await api("/api/settings/use", keyBody());
  $("s-bmsg").textContent = r.message || r.error || "";
  if (r.broker && r.broker !== setBroker) { setBroker = r.broker; drawBrokers(); }
  poll();
});

function drawOrders() {
  const s = SET.settings;
  $("s-orders").innerHTML = ORDER_ROWS.map(([label, kind, key, opts]) => {
    let cell = "";
    if (kind === "num" || kind === "dec") cell = `<input type="number" data-o="${key}" data-kind="${kind}" value="${esc(s[key])}" step="${kind === "dec" ? "0.1" : "1"}" min="0">`;
    else if (kind === "radio") cell = opts.map(([v, t]) => `<label class="inl"><input type="radio" name="o-${key}" data-o="${key}" value="${v}"${s[key] === v ? " checked" : ""}> ${t}</label>`).join("");
    else if (kind === "check") cell = `<label class="inl"><input type="checkbox" data-o="${key}"${s[key] ? " checked" : ""}></label>`;
    else if (kind === "tf") cell = ["trade_15m", "trade_1h"].map((k) => `<label class="inl"><input type="checkbox" data-o="${k}"${s[k] ? " checked" : ""}> ${k === "trade_15m" ? "15M" : "1H"}</label>`).join("");
    return `<label>${esc(label)}</label><div class="cell">${cell}</div>`;
  }).join("");
}
$("s-osave").addEventListener("click", async () => {
  const body = {};
  document.querySelectorAll("#s-orders [data-o]").forEach((i) => {
    const k = i.dataset.o;
    if (i.type === "radio") { if (i.checked) body[k] = i.value; }
    else if (i.type === "checkbox") body[k] = i.checked;
    else body[k] = i.dataset.kind === "dec" ? parseFloat(i.value || "0") : parseInt(i.value || "0", 10);
  });
  const r = await api("/api/settings/save", body);
  $("s-omsg").textContent = r.message || r.error || "";
});

function strikeSel() {
  const lv = [...document.querySelectorAll("#s-strikes [data-lv]:checked")].map((i) => i.dataset.lv);
  const ty = [...document.querySelectorAll("#s-strikes [data-ty]:checked")].map((i) => i.dataset.ty);
  const tf = (document.querySelector("#s-strikes [name=stf]:checked") || {}).value || "ANY";
  return {levels: lv.join(","), opt_types: ty.join(","), strike_tf: tf, symbols: $("s-sym").value.trim(), strikes: $("s-stk").value.trim()};
}
function drawStrikes() {
  const s = SET.settings, on = new Set(SET.levels_on), types = new Set(String(s.opt_types || "").split(",").map((x) => x.trim().toUpperCase()));
  let h = SET.timeframes.map((tf) => `<label>${tf} pivot levels</label><div class="cell">` +
    SET.levels.map((lv) => `<label class="inl"><input type="checkbox" data-lv="${tf}:${lv}"${on.has(tf + ":" + lv) ? " checked" : ""}> ${esc(SET.level_labels[lv])}</label>`).join("") + "</div>").join("");
  h += `<label>Option type</label><div class="cell">` + ["CE", "PE"].map((t) => `<label class="inl"><input type="checkbox" data-ty="${t}"${types.has(t) ? " checked" : ""}> ${t}</label>`).join("") + "</div>";
  const stf = String(s.strike_tf || "ANY").toUpperCase();
  h += `<label>Timeframe match</label><div class="cell">` + [["ANY", "Any 15M or 1H strike"], ["BOTH", "Only strikes on both 15M and 1H"]]
    .map(([v, t]) => `<label class="inl"><input type="radio" name="stf" value="${v}"${stf === v ? " checked" : ""}> ${t}</label>`).join("") + "</div>";
  h += `<label for="s-sym">Symbols</label><div class="cell"><input id="s-sym" class="wide" type="text" value="${esc(s.symbols || "")}"><span class="small">e.g. NIFTY,SENSEX (blank = all)</span></div>`;
  h += `<label for="s-stk">Only these strikes</label><div class="cell"><input id="s-stk" class="wide" type="text" value="${esc(s.strikes || "")}"><span class="small">e.g. 22600,22650 (blank = all)</span></div>`;
  $("s-strikes").innerHTML = h;
  preview();
}
async function preview() {
  const r = await api("/api/settings/strikes-preview", strikeSel());
  if (r.ok === false) { $("s-preview").textContent = r.error || ""; return; }
  const lines = [];
  let any = false;
  for (const g of r.groups) {
    lines.push(`── ${g.tf} strikes ──`);
    if (!g.items.length) lines.push("   (none yet)");
    for (const it of g.items) { any = true; lines.push(`${it.ok ? "✅" : "✖"} ${it.symbol} ${String(it.strike).padStart(7)} ${it.type}  ${it.levels.padEnd(14)} ${it.why || ""}`); }
  }
  $("s-preview").textContent = any ? lines.join("\n") : "Start the feed to see today's strikes.";
}
$("s-strikes").addEventListener("change", preview);
$("s-strikes").addEventListener("input", (e) => { if (e.target.type === "text") { clearTimeout(preview._t); preview._t = setTimeout(preview, 300); } });
$("s-ssave").addEventListener("click", async () => { const r = await api("/api/settings/save", strikeSel()); $("s-smsg").textContent = r.message || r.error || ""; });

async function fillToday() {
  const r = await api("/api/orders/recent");
  const rows = (r.orders || []).map((o) => `<tr><td class="l">${esc(o.time)}</td><td class="l">${esc(o.contract)}</td><td class="l">${esc(o.action)}</td><td>${esc(o.qty)}</td><td>${esc(o.price)}</td><td class="l">${esc(o.status)}</td><td class="l">${esc(o.remark)}</td></tr>`);
  $("s-today").innerHTML = rows.join("") || '<tr class="empty"><td colspan="7">No orders today</td></tr>';
}
$("s-tabs").addEventListener("click", (e) => {
  const b = e.target.closest(".tab"); if (!b) return;
  document.querySelectorAll("#s-tabs .tab").forEach((t) => t.classList.toggle("a", t === b));
  document.querySelectorAll("#m-settings .tabpane").forEach((p) => (p.hidden = p.dataset.pane !== b.dataset.tab));
  clearInterval(todayTimer);
  if (b.dataset.tab === "today") { fillToday(); todayTimer = setInterval(() => { if ($("m-settings").hidden) clearInterval(todayTimer); else fillToday(); }, 2000); }
  if (b.dataset.tab === "strikes" && SET) preview();
});
$("b-settings").addEventListener("click", openSettings);

// ── mapped strikes & radar ───────────────────────────────
let mappedConfig = null;
let mmSelectedIds = new Set();
let mmCurrentExp = "ALL";

async function loadMappedStrikes() {
  $("mm-tbody").innerHTML = '<tr class="empty"><td colspan="10">Loading mapped strikes…</td></tr>';
  const r = await api("/api/mapped-strikes");
  if (r.ok === false) {
    $("mm-tbody").innerHTML = `<tr class="empty"><td colspan="10">${esc(r.error || "Failed to load")}</td></tr>`;
    return;
  }
  mappedConfig = r.config || {strikes: []};
  
  // Expiry dropdown
  const expList = mappedConfig.all_expiries || [];
  const expOpts = ["ALL", ...expList.filter((e) => e && e !== "ALL")];
  const curExpVal = expOpts.includes(mmCurrentExp) ? mmCurrentExp : "ALL";
  $("mm-exp-filter").innerHTML = expOpts.map((e) => `<option value="${esc(e)}"${e === curExpVal ? " selected" : ""}>${e === "ALL" ? "All Expiries" : esc(e)}</option>`).join("");
  mmCurrentExp = curExpVal;

  // Add card expiry options
  $("mma-expiry").innerHTML = expList.map((e) => `<option value="${esc(e)}">${esc(e)}</option>`).join("") || '<option value="">(None)</option>';
  if (mappedConfig.current_expiry && expList.includes(mappedConfig.current_expiry)) {
    $("mma-expiry").value = mappedConfig.current_expiry;
  }

  // Symbol default
  if (S && S.spot && S.spot.symbol) {
    $("mma-symbol").value = S.spot.symbol;
  }

  // Restriction mode toggle
  const restr = Boolean(mappedConfig.restrict_to_selected_only);
  $("mm-restricted-toggle").checked = restr;
  $("mm-restricted-label").textContent = restr ? "ON" : "OFF";
  $("mm-restricted-label").className = restr ? "up" : "dn";

  renderMappedTable();
}

function renderMappedTable() {
  if (!mappedConfig) return;
  const strikes = mappedConfig.strikes || [];
  const filtered = strikes.filter((s) => {
    if (mmCurrentExp === "ALL") return true;
    return String(s.expiry || "").toUpperCase() === mmCurrentExp.toUpperCase();
  });

  $("mm-del-exp-name").textContent = mmCurrentExp;
  $("mm-select-all").checked = filtered.length > 0 && filtered.every((s) => mmSelectedIds.has(s.id));

  updateDelSelectedBtn();

  if (!filtered.length) {
    $("mm-tbody").innerHTML = `<tr class="empty"><td colspan="10">No strikes mapped${mmCurrentExp !== "ALL" ? " for expiry " + esc(mmCurrentExp) : ""}. Click ⚡ Import Focus Strikes or ➕ Add Custom Strike.</td></tr>`;
    return;
  }

  $("mm-tbody").innerHTML = filtered.map((s) => {
    const isChecked = mmSelectedIds.has(s.id);
    const ot = esc(s.opt_type || "CE");
    const otClass = ot === "PE" ? "pe" : (ot === "CE" ? "ce" : "buy");
    const ltpStr = s.ltp ? num(s.ltp, 2) : "-";
    return `<tr data-id="${esc(s.id)}" style="${s.enabled ? "" : "opacity:0.55;"}">
      <td style="text-align:center;"><input type="checkbox" class="mm-chk" data-id="${esc(s.id)}"${isChecked ? " checked" : ""}></td>
      <td style="text-align:center;"><label class="toggle" style="margin:0;"><input type="checkbox" class="mm-act" data-id="${esc(s.id)}"${s.enabled ? " checked" : ""}></label></td>
      <td class="l"><b>${esc(s.symbol || "NIFTY")}</b></td>
      <td class="l mono small">${esc(s.expiry || "-")}</td>
      <td><b>${esc(s.strike)}</b></td>
      <td class="l"><span class="tag ${otClass}">${ot}</span></td>
      <td style="text-align:center;"><input type="number" class="mm-lot-inp" data-id="${esc(s.id)}" value="${s.lots || 1}" min="1" max="50" style="width:58px;text-align:center;padding:4px 6px;"></td>
      <td class="mono ${s.ltp ? "accent" : "muted"}">${ltpStr}</td>
      <td class="l small muted" title="${esc(s.notes || "")}">${esc(s.source || "Manual")}: ${esc(s.notes || "-")}</td>
      <td style="text-align:center;"><button class="btn icon stop mm-del-btn" data-id="${esc(s.id)}" title="Delete Strike">🗑️</button></td>
    </tr>`;
  }).join("");
}

function updateDelSelectedBtn() {
  const count = mmSelectedIds.size;
  $("mm-del-count").textContent = count;
  $("mm-del-selected-btn").disabled = count === 0;
  $("mm-sel-info").textContent = `${count} selected`;
}

// ── Event bindings for Mapped Strikes modal ──
$("b-mapped").addEventListener("click", () => {
  openModal("m-mapped");
  mmSelectedIds.clear();
  loadMappedStrikes();
});

$("mm-exp-filter").addEventListener("change", (e) => {
  mmCurrentExp = e.target.value;
  renderMappedTable();
});

$("mm-restricted-toggle").addEventListener("change", async (e) => {
  const on = e.target.checked;
  const r = await api("/api/mapped-strikes/toggle", {enabled: on});
  if (r.ok === false) {
    toast(r.error || "Toggle failed", true);
    e.target.checked = !on;
    return;
  }
  mappedConfig = r.config;
  $("mm-restricted-label").textContent = on ? "ON" : "OFF";
  $("mm-restricted-label").className = on ? "up" : "dn";
  toast(`Restriction mode: ${on ? "ON (Only mapped strikes traded)" : "OFF (All focus strikes traded)"}`);
});

$("mm-toggle-add-btn").addEventListener("click", () => {
  const card = $("mm-add-card");
  card.hidden = !card.hidden;
});

$("mma-cancel-btn").addEventListener("click", () => {
  $("mm-add-card").hidden = true;
});

$("mma-submit-btn").addEventListener("click", async () => {
  const sym = $("mma-symbol").value.trim().toUpperCase() || "NIFTY";
  const exp = $("mma-expiry").value.trim().toUpperCase();
  const stk = parseFloat($("mma-strike").value);
  const ot = $("mma-type").value;
  const lots = parseInt($("mma-lots").value, 10) || 1;
  const note = $("mma-note").value.trim();

  if (!stk || stk <= 0) {
    toast("Please enter a valid strike price", true);
    return;
  }

  const r = await api("/api/mapped-strikes/add", {symbol: sym, expiry: exp, strike: stk, opt_type: ot, lots, note});
  if (r.ok === false) {
    toast(r.error || "Failed to add strike", true);
    return;
  }
  mappedConfig = r.config;
  $("mma-strike").value = "";
  $("mma-note").value = "";
  $("mm-add-card").hidden = true;
  toast(`✅ Added ${sym} ${stk} ${ot} (${exp || "All"})`);
  loadMappedStrikes();
});

$("mm-select-all").addEventListener("change", (e) => {
  const checked = e.target.checked;
  const filtered = (mappedConfig?.strikes || []).filter((s) => {
    if (mmCurrentExp === "ALL") return true;
    return String(s.expiry || "").toUpperCase() === mmCurrentExp.toUpperCase();
  });
  filtered.forEach((s) => {
    if (checked) mmSelectedIds.add(s.id);
    else mmSelectedIds.delete(s.id);
  });
  renderMappedTable();
});

// Delegation for table checkboxes, lot inputs, active toggle & single delete
$("mm-tbody").addEventListener("change", (e) => {
  const chk = e.target.closest(".mm-chk");
  if (chk) {
    const id = chk.dataset.id;
    if (chk.checked) mmSelectedIds.add(id);
    else mmSelectedIds.delete(id);
    updateDelSelectedBtn();
    return;
  }
  const actInp = e.target.closest(".mm-act");
  if (actInp) {
    const id = actInp.dataset.id;
    const st = (mappedConfig?.strikes || []).find((x) => x.id === id);
    if (st) {
      st.enabled = actInp.checked;
      const tr = actInp.closest("tr");
      if (tr) tr.style.opacity = st.enabled ? "1" : "0.55";
    }
    return;
  }
  const lotInp = e.target.closest(".mm-lot-inp");
  if (lotInp) {
    const id = lotInp.dataset.id;
    const val = parseInt(lotInp.value, 10);
    const st = (mappedConfig?.strikes || []).find((x) => x.id === id);
    if (st && val > 0) st.lots = val;
    return;
  }
});

// Single Delete Button (🗑️ in row)
$("mm-tbody").addEventListener("click", async (e) => {
  const btn = e.target.closest(".mm-del-btn");
  if (!btn) return;
  const id = btn.dataset.id;
  const st = (mappedConfig?.strikes || []).find((x) => x.id === id);
  const label = st ? `${st.symbol} ${st.strike} ${st.opt_type} (${st.expiry || "ALL"})` : id;
  if (!(await confirmBox("Delete Strike?", `Remove ${label} from mapped radar?`, "Delete"))) return;
  
  const r = await api("/api/mapped-strikes/delete", {id});
  if (r.ok === false) {
    toast(r.error || "Delete failed", true);
    return;
  }
  mmSelectedIds.delete(id);
  mappedConfig = r.config;
  toast("🗑️ Strike deleted");
  renderMappedTable();
});

// Multiple Delete: Delete Selected
$("mm-del-selected-btn").addEventListener("click", async () => {
  const count = mmSelectedIds.size;
  if (count === 0) return;
  if (!(await confirmBox("Delete Selected Strikes?", `Delete ${count} selected strike(s) from mapped radar?`, `Delete (${count})`))) return;

  const r = await api("/api/mapped-strikes/delete-multiple", {ids: [...mmSelectedIds]});
  if (r.ok === false) {
    toast(r.error || "Failed to delete strikes", true);
    return;
  }
  mmSelectedIds.clear();
  mappedConfig = r.config;
  toast(`🗑️ ${r.message || "Selected strikes deleted"}`);
  renderMappedTable();
});

// Bulk Delete by Expiry: Delete All for Expiry
$("mm-del-expiry-btn").addEventListener("click", async () => {
  if (!(await confirmBox("Delete All for Expiry?", `Delete all mapped strikes for expiry "${mmCurrentExp}"?`, "Delete Expiry"))) return;

  const r = await api("/api/mapped-strikes/delete-expiry", {
    expiry: mmCurrentExp,
    symbol: S?.spot?.symbol || "NIFTY"
  });
  if (r.ok === false) {
    toast(r.error || "Delete failed", true);
    return;
  }
  mmSelectedIds.clear();
  mappedConfig = r.config;
  toast(`🗑️ ${r.message || "Deleted strikes for expiry"}`);
  loadMappedStrikes();
});

// Clear All
$("mm-clear-all-btn").addEventListener("click", async () => {
  if (!(await confirmBox("Clear All Mapped Strikes?", "Are you sure you want to remove ALL mapped strikes across all expiries?", "Clear All"))) return;
  const r = await api("/api/mapped-strikes/clear", {});
  if (r.ok === false) {
    toast(r.error || "Clear failed", true);
    return;
  }
  mmSelectedIds.clear();
  mappedConfig = r.config;
  toast("🗑️ Cleared all mapped strikes");
  loadMappedStrikes();
});

// Import Focus Strikes
$("mm-import-btn").addEventListener("click", async () => {
  const exp = mmCurrentExp === "ALL" ? "" : mmCurrentExp;
  const r = await api("/api/mapped-strikes/import-focus", {
    symbol: S?.spot?.symbol || "NIFTY",
    expiry: exp
  });
  if (r.ok === false) {
    toast(r.error || "Import failed", true);
    return;
  }
  mappedConfig = r.config;
  toast(`⚡ ${r.message || "Imported focus strikes"}`);
  loadMappedStrikes();
});

// Save Lots & Strikes
$("mm-save-btn").addEventListener("click", async () => {
  if (!mappedConfig) return;
  const r = await api("/api/mapped-strikes/save", {
    strikes: mappedConfig.strikes,
    restrict_to_selected_only: mappedConfig.restrict_to_selected_only,
    default_lots: mappedConfig.default_lots
  });
  if (r.ok === false) {
    toast(r.error || "Save failed", true);
    return;
  }
  mappedConfig = r.config;
  toast("💾 Saved mapped strikes and lots to disk");
});

// ── AI reversal analyst and daily report (insights_runner.py) ──
let AI = null;
const KIND = {BUY_CE: "Reversal: BUY CE", BUY_PE: "Reversal: BUY PE", WATCH: "Watch", AVOID: "Caution", NO_TRADE: "No trade"};
let aiSeen = pref("ai_seen", "");     // key of the newest suggestion already looked at
const aiKey = (x) => x ? `${x.time}|${x.title}` : "";
function aiBadge(a) {
  const items = a.items || [];
  if (!$("m-ai").hidden) { aiSeen = aiKey(items[0]); setPref("ai_seen", aiSeen); }
  let unseen = items.findIndex((x) => aiKey(x) === aiSeen);
  if (unseen < 0) unseen = items.length;
  $("ai-badge").hidden = unseen <= 0; $("ai-badge").textContent = unseen;
  $("ai-open").classList.toggle("busy", !!a.busy);
}
function renderHL(s) {
  const H = (s && s.highlights) || {};
  const L = {up: "▲ Rising", rej: "▼ Rejected at P", hold: "▲ Held P"};
  const rows = Object.entries(H).sort();
  const html = rows.length ? rows.map(([k, h]) => { const [stk, ot] = k.split("|");
    return `<div class="hl-row"><span class="stk mono">${esc(stk)}</span><span class="tag ${ot === "PE" ? "pe" : "ce"}">${esc(ot)}</span>` +
      h.flags.map((f) => `<span class="hl ${f}">${L[f]}</span>`).join("") + `<span class="hl mn">${esc(h.moneyness)}</span><span class="small">${esc(h.why)}</span></div>`; }).join("")
    : `<div class="small">No strike is rising, rejected at P or holding P right now.</div>`;
  if ($("hl-list")._h !== html) { $("hl-list")._h = html; $("hl-list").innerHTML = html; }
}
function renderAI(a) {
  AI = a;
  aiBadge(a);
  $("ai-model").textContent = a.model ? "· " + a.model : "";
  $("ai-auto").checked = !!a.auto;
  const st = [];
  if (!a.sdk) st.push("The anthropic package is missing: run python3 -m pip install anthropic, then restart the dashboard.");
  if (!a.has_key) st.push("Add your Anthropic API key (🔑) to turn the analyst on.");
  if (a.busy) st.push("✨ Thinking…");
  if (a.error) st.push("⚠️ " + a.error);
  $("ai-status").textContent = st.join(" ");
  $("ai-keyrow").hidden = a.has_key && $("ai-keyrow").dataset.open !== "1";
  $("ai-read").hidden = !a.market_read;
  $("ai-read").textContent = a.market_read ? `${a.market_read_at} · ${a.market_read}` : "";
  const items = a.items || [];
  const html = items.length ? items.map((x) => {
    const lv = [x.strike ? `${x.strike} ${x.opt_type} ${x.level || ""}`.trim() : "", x.entry ? `entry ${x.entry}` : "", x.sl ? `SL ${x.sl}` : ""]
      .concat((x.targets || []).map((t, j) => `T${j + 1} ${t}`)).filter(Boolean);
    return `<div class="ai-it ${esc(x.kind)}"><div class="h"><b>${esc(KIND[x.kind] || x.kind)}</b><span class="small mono">${esc(x.time)} · confidence ${esc(x.confidence)}%</span></div>` +
      `<div><b>${esc(x.title)}</b></div>` + (lv.length ? `<div class="ai-lv">${lv.map((t) => `<span>${esc(t)}</span>`).join("")}</div>` : "") +
      `<p>${esc(x.why)}</p>` + (x.invalid_if ? `<p class="small"><b>Invalid if:</b> ${esc(x.invalid_if)}</p>` : "") +
      `<p class="small">Trigger: ${esc(x.trigger)}</p></div>`;
  }).join("") : `<div class="small">No suggestions yet. The AI runs on each index or option liquidity sweep, or press ✨ Ask AI now.</div>`;
  if ($("ai-list")._h !== html) { $("ai-list")._h = html; $("ai-list").innerHTML = html; }
  const sw = (a.sweeps_today || []).map((e) => `${e.time} ${e.kind.replace("_", " ")} ${e.level.replace(/_/g, " ")} ${e.level_price}`);
  const lv = (a.open_levels || []).filter((l) => l.name.startsWith("prev_day")).map((l) => `${l.name.replace(/_/g, " ")} ${l.price}`);
  $("ai-sweeps").textContent = (sw.length ? "Today's index sweeps: " + sw.join(" · ") + ". " : "") + (lv.length ? "Untaken: " + lv.join(" · ") : "");
  renderReport(a.report);
}
function renderReport(r) {
  if (!r) return;
  const sm = r.summary || {};
  $("rep-date").textContent = "· " + r.date;
  const k = [[`${sm.net_pts > 0 ? "+" : ""}${(sm.net_pts || 0).toFixed(1)}`, "Net points", sm.net_pts >= 0 ? "up" : "dn"], [`${sm.wins || 0} / ${sm.losses || 0}`, "Wins / losses"],
    [sm.index_sweeps || 0, "Index sweeps"], [`${sm.p_rejections || 0} / ${sm.p_holds || 0}`, "P rejections / holds"], [sm.alerts || 0, "Alerts"]];
  const kh = k.map(([v, l, c]) => `<div><b class="${c || ""}">${esc(v)}</b><span>${esc(l)}</span></div>`).join("");
  if ($("rep-kpis")._h !== kh) { $("rep-kpis")._h = kh; $("rep-kpis").innerHTML = kh; }
  const oh = (r.observations || []).map((o) => `<li>${esc(o)}</li>`).join("") || `<li class="small">Nothing notable.</li>`;
  if ($("rep-obs")._h !== oh) { $("rep-obs")._h = oh; $("rep-obs").innerHTML = oh; }
  const rv = r.ai_review;
  const rh = rv ? `<div class="rep-rv"><b>AI review</b> <span class="small">${esc(rv.model || "")}</span><div>${esc(rv.summary)}</div>` +
    [["What worked", rv.worked], ["What failed", rv.failed], ["Rules to test (not switched on)", rv.rules_to_test], ["Next session", rv.next_session_watch]]
      .filter(([, xs]) => xs && xs.length).map(([h, xs]) => `<div class="small mt">${esc(h)}</div><ul>${xs.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>`).join("") + `</div>` : "";
  if ($("rep-review")._h !== rh) { $("rep-review")._h = rh; $("rep-review").innerHTML = rh; }
  const th = (r.trades || []).map((t) => `<tr><td class="l">${esc(t.time)}</td><td class="l">${esc(t.strike)} ${esc(t.type)} ${esc(t.side)}</td><td>${f2(t.entry)}</td><td>${f2(t.sl)}</td><td>${f2(t.exit)}</td>` +
    `<td class="${t.pts >= 0 ? "up" : "dn"}">${t.pts > 0 ? "+" : ""}${Number(t.pts).toFixed(1)}</td><td class="l small">${esc((t.context || []).join("; ") || "-")}</td></tr>`).join("") ||
    `<tr class="empty"><td colspan="7">No trades in this report.</td></tr>`;
  if ($("rep-body")._h !== th) { $("rep-body")._h = th; $("rep-body").innerHTML = th; }
}
$("ai-open").addEventListener("click", () => { openModal("m-ai"); if (AI) aiBadge(AI); renderHL(S); });
async function pollAI() {
  if (!document.hidden) { try { renderAI(await api("/api/ai")); } catch (e) { /* server offline: the main poll shows it */ } }
  setTimeout(pollAI, AI && AI.busy ? 2000 : 5000);
}
pollAI();
$("ai-ask").addEventListener("click", async () => { const r = await act("/api/ai/ask", {}); if (r.ok !== false) setTimeout(pollAI, 500); });
$("ai-auto").addEventListener("change", (e) => act("/api/ai/auto", {on: e.target.checked}));
$("ai-keybtn").addEventListener("click", () => { const row = $("ai-keyrow"); row.dataset.open = row.hidden ? "1" : "0"; row.hidden = !row.hidden; if (!row.hidden) $("ai-key").focus(); });
$("ai-keysave").addEventListener("click", async () => {
  const r = await act("/api/ai/key", {key: $("ai-key").value.trim()});
  if (r.ok !== false) { $("ai-key").value = ""; $("ai-keyrow").dataset.open = "0"; }
});
$("rep-build").addEventListener("click", async () => { const r = await act("/api/report/build", {ai: false}); if (r.report) renderReport(r.report); });
$("rep-copy").addEventListener("click", () => {
  const r = AI && AI.report;
  if (!r) return toast("No report yet", true);
  navigator.clipboard.writeText(JSON.stringify(r, null, 2)).then(() => toast("Report JSON copied"), () => toast("Copy was blocked", true));
});


// ── NIFTY / CRUDE OIL switch (each market is its own engine; glass_server.py starts both) ──
async function loadMarkets() {
  let r;
  try { r = await api("/api/markets"); } catch (e) { return; }
  const rows = (r && r.markets) || [];
  if (rows.length < 2) return;
  const nav = $("mkt-switch");
  nav.innerHTML = rows.map((m) => m.active
    ? `<a class="on" aria-current="page">${esc(m.label)}</a>`
    : `<a href="${esc(m.url)}" data-url="${esc(m.url)}" title="Open the ${esc(m.label)} dashboard">${esc(m.label)}</a>`).join("");
  nav.hidden = false;
  if (r.self && r.self !== "NIFTY") document.title = `Trap Reversal · ${r.self}`;
  const ping = () => nav.querySelectorAll("a[data-url]").forEach((a) => {
    fetch(a.dataset.url + "api/health", {mode: "no-cors", cache: "no-store"})
      .then(() => { a.classList.remove("down"); a.title = `Open the ${a.textContent} dashboard`; })
      .catch(() => { a.classList.add("down"); a.title = `${a.textContent} is starting…`; });
  });
  ping(); setInterval(ping, 15000);
}
// loadMarkets() is replaced by platform.js (every symbol, ALL and +)
