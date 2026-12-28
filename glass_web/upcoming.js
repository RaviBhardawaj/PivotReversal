// Upcoming trades (AJ, 28 Dec): every symbol's setups that have not triggered yet, with the entry level,
// the provisional SL and T1 to T5. Read from each engine's /api/upcoming through this page's
// /api/platform/upcoming. Nothing here changes a trade; the strategy still decides every entry.
"use strict";
const UP = {data: null, busy: false, sym: pref("up_sym", ""), side: pref("up_side", ""), near: pref("up_near", "0") === "1"};
const UP_STAGE = {
  confirmed: ["Confirmed", "go"], break: ["Break next", "go"], retest: ["Retest", "hot"], reclaim: ["Reclaim", "hot"],
  sweep: ["Swept", "hot"], near: ["At level", "warm"], reentry: ["Re-entry", "warm"], waiting: ["Waiting", ""], levels: ["Planned", ""],
};
const upNum = (v) => (Number(v) > 0 ? Number(v).toFixed(2) : "-");
const upDay = (d) => { const t = new Date(`${d}T00:00:00`); return isNaN(t) ? d : t.toLocaleDateString(undefined, {weekday: "short", day: "numeric", month: "short"}); };

async function upPoll() {
  if (UP.busy || document.hidden) return;
  UP.busy = true;
  try {
    const r = await api("/api/platform/upcoming");
    if (r && r.ok) { UP.data = r; upRender(); }
  } catch (e) { /* the next round tries again */ }
  UP.busy = false;
}
setInterval(() => { if (!$("up-card").classList.contains("folded")) upPoll(); }, 5000);
setInterval(upPoll, 30000);                    // the folded summary stays current too
setTimeout(upPoll, 400);

function upRows() {
  const all = [];
  for (const m of (UP.data || {}).markets || []) for (const r of m.rows || []) all.push(r);
  return all;
}
const upClose = (r) => ["confirmed", "break", "retest", "reclaim", "sweep", "near"].includes(r.stage);

function upRender() {
  const ms = (UP.data || {}).markets || [];
  const all = upRows();
  if (UP.sym && !ms.some((m) => m.symbol === UP.sym)) UP.sym = "";
  // symbol chips: All, then every symbol with its count
  const chips = [`<button class="chip${UP.sym ? "" : " a"}" data-sym="">All <b>${all.length}</b></button>`].concat(ms.map((m) =>
    `<button class="chip${UP.sym === m.symbol ? " a" : ""}" data-sym="${esc(m.symbol)}" title="${esc(m.note || "")}">${esc(m.label || m.symbol)} <b>${(m.rows || []).length}</b></button>`));
  const ch = chips.join("");
  if ($("up-syms")._h !== ch) { $("up-syms")._h = ch; $("up-syms").innerHTML = ch; }
  $("up-side").querySelectorAll(".chip").forEach((b) => b.classList.toggle("a", (b.dataset.side || "") === UP.side));
  $("up-near").checked = UP.near;

  const rows = all.filter((r) => (!UP.sym || r.symbol === UP.sym) && (!UP.side || r.side === UP.side) && (!UP.near || upClose(r)));
  const close = all.filter(upClose).length;
  $("up-count").textContent = all.length;
  $("up-summary").textContent = `${all.length} setup${all.length === 1 ? "" : "s"} waiting` + (close ? ` · ${close} close to entry` : "") +
    ` · ${ms.filter((m) => (m.rows || []).length).length} of ${ms.length} symbol${ms.length === 1 ? "" : "s"}` + (UP.data.at ? ` · ${UP.data.at}` : "");

  // what each symbol's list is built from, and why one has none
  const notes = ms.filter((m) => !UP.sym || m.symbol === UP.sym).map((m) => {
    const n = (m.rows || []).length;
    const src = !m.up ? "" : m.phase === "next" ? `next session ${upDay(m.session)} (stored plan)` :
      m.source === "live" ? "today · live" : m.source === "levels" ? "today · levels (feed off)" : m.source === "plan" ? "today · stored plan (feed off)" : "today";
    const load = m.up && m.phase === "today" && !n ? ` <button class="btn sm" data-load="${esc(m.symbol)}">Load levels</button>` : "";
    const open = m.url ? ` <a href="${esc(m.url)}" class="small">open ↗</a>` : "";
    return `<span class="up-note${m.note && !n ? " warn" : ""}"><b>${esc(m.label || m.symbol)}</b> ${n} · ${esc(src)}` +
      (m.note ? ` <i>${esc(m.note.replace(/^[^:]+:\s*/, ""))}</i>` : "") + load + open + `</span>`;
  }).join("");
  if ($("up-notes")._h !== notes) { $("up-notes")._h = notes; $("up-notes").innerHTML = notes; }

  const html = rows.map((r) => {
    const st = UP_STAGE[r.stage] || [r.stage, ""];
    const sl = r.sl || {};
    const slCell = sl.value > 0 ? `<b>${esc(sl.text)}</b> <span class="tag prov">prov.</span>`
      : `<span class="muted">${esc(sl.text || "-")}</span>${sl.ref > 0 ? `<br><span class="small">plan ≈ ${upNum(sl.ref)}</span>` : ""}`;
    const t = r.targets || [];
    const dist = r.dist_pct === null || r.dist_pct === undefined ? "-" : `${r.dist_pct > 0 ? "+" : ""}${Number(r.dist_pct).toFixed(1)}%`;
    const nearCls = r.dist_pct !== null && Math.abs(r.dist_pct) <= 1 ? "neu" : "";
    const side = r.side === "SELL" ? "sell" : "buy";
    return `<tr class="up-row st-${esc(r.stage)}" title="${esc(r.condition || "")}">
      <td class="l" data-l="Symbol"><span class="tag sym">${esc(r.label || r.symbol)}</span></td>
      <td class="l" data-l="Contract"><b>${esc(r.strike)}</b> <span class="tag ${r.type === "PE" ? "pe" : "ce"}">${esc(r.type)}</span><br><span class="small">${esc(r.expiry || "")}${r.timeframe ? " · " + esc(r.timeframe) : ""}</span></td>
      <td class="l" data-l="Setup"><span class="tag ${side}">${esc(r.side)}</span> at <b>${esc(r.level)}</b>${r.phase === "next" ? `<br><span class="small">${esc(upDay(r.session))}</span>` : ""}</td>
      <td class="big" data-l="Entry">${upNum(r.entry)}</td>
      <td data-l="SL (provisional)" title="${esc(sl.note || "")}">${slCell}</td>
      <td class="up" data-l="T1">${upNum(t[0])}</td><td data-l="T2">${upNum(t[1])}</td><td data-l="T3">${upNum(t[2])}</td><td data-l="T4">${upNum(t[3])}</td><td data-l="T5">${upNum(t[4])}</td>
      <td data-l="LTP"${r.ltp_kind === "close" ? ' title="Feed off: the last close"' : ""}>${upNum(r.ltp)}${r.ltp_kind === "close" && r.ltp > 0 ? '<br><span class="small">close</span>' : ""}</td><td class="${nearCls}" data-l="To entry">${esc(dist)}</td>
      <td class="l up-stage" data-l="Stage"><span class="up-st ${st[1]}">${esc(st[0])}</span><br><span class="small">${esc(r.stage_text || "")}</span></td></tr>`;
  }).join("");
  const empty = all.length ? "No setup matches the filters." : ms.length ? "No upcoming setups yet: see each symbol's note above." : "Loading every symbol's setups…";
  const body = html || `<tr class="empty"><td colspan="13">${esc(empty)}</td></tr>`;
  if ($("up-body")._h !== body) { $("up-body")._h = body; $("up-body").innerHTML = body; }
}

$("up-syms").addEventListener("click", (e) => {
  const b = e.target.closest("[data-sym]"); if (!b) return;
  UP.sym = b.dataset.sym || ""; setPref("up_sym", UP.sym); upRender();
});
$("up-side").addEventListener("click", (e) => {
  const b = e.target.closest("[data-side]"); if (!b) return;
  UP.side = b.dataset.side || ""; setPref("up_side", UP.side); upRender();
});
$("up-near").addEventListener("change", () => { UP.near = $("up-near").checked; setPref("up_near", UP.near ? "1" : "0"); upRender(); });
$("up-notes").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-load]"); if (!b) return;
  b.disabled = true;
  const r = await api("/api/platform/map-levels", {symbol: b.dataset.load});
  toast(r.message || r.error || "Mapping levels", !r.ok);
  setTimeout(upPoll, 8000); setTimeout(upPoll, 25000);
});
