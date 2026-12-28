// Futures watchlist (AJ, 28 Dec): add / remove futures; each one's levels, setups and TEST trades from
// the futures engine (futures_lab.py, one light process on the shared Dhan feed). GET /api/futures,
// POST /api/futures/change. Loaded after glass.js and uses its helpers ($, esc, api, toast).
"use strict";
(function () {
  const FU = {busy: false, data: null};
  const n2 = (v) => (v || v === 0) && isFinite(v) && Number(v) !== 0 ? Number(v).toLocaleString("en-IN", {minimumFractionDigits: 2, maximumFractionDigits: 2}) : "-";
  const sg = (x) => { x = Number(x) || 0; return (x > 0 ? "+" : "") + x.toFixed(2); };
  const cl = (x) => (Number(x) > 0 ? "up" : Number(x) < 0 ? "dn" : "");
  const rs = (x) => { x = Number(x) || 0; return (x < 0 ? "-₹" : x > 0 ? "+₹" : "₹") + Math.abs(x).toLocaleString("en-IN", {maximumFractionDigits: 0}); };
  const NAMES = {CRUDEOIL: "CRUDE OIL", NATURALGAS: "NATURAL GAS", BANKNIFTY: "BANK NIFTY"};
  const lvTxt = (v) => (!v || v === "OFF") ? "Off" : String(v).replace("S1S2", "S1 → S2").replace("R1R2", "R1 → R2");

  // A setup in a few words; the engine's full signal text is the tooltip
  function setupTxt(x, side, r, set) {
    if (r.flat) return `<span class="small" title="${esc(r.flat)}">Not traded: flat levels</span>`;
    const st = String(x.state || ""), status = String(x.status || "");
    const cfg = side === "BUY" ? (set === "S2" ? "S2" : "S1") : (set === "R2" ? "R2" : "R1");
    // "S1 → S2" / "R1 → R2": while waiting, the level the setup is on now (R2 once price reached it)
    const combo = (side === "BUY" ? set === "S1S2" : set === "R1R2") && /^[SR][12]$/.test(String(x.level || ""));
    const lv = st === "WAITING" || !x.level ? (combo ? x.level : cfg) : x.level;
    const lvl = r.levels ? r.levels[lv] : 0;
    if (/Closed/.test(status)) return `<span class="${/SL/.test(status) ? "dn" : "up"}">${esc(status.replace(" Closed", ""))}</span> · waits for a new sweep`;
    if (st.startsWith("CONFIRMED")) return `<b class="${side === "BUY" ? "up" : "dn"}">In trade</b>`;
    if (st.startsWith("SWEEP")) return `Sweep ${esc(lv)} · ${side === "BUY" ? "LL" : "HH"} <b>${n2(side === "BUY" ? x.ll : x.hh)}</b>`;
    if (st.startsWith("RECLAIM")) return `${side === "BUY" ? "Back above" : "Back below"} ${esc(lv)} · waits for the 5M close`;
    if (st.startsWith("RETEST")) return `Retest of ${esc(lv)}`;
    if (st.startsWith("TRADING_IN_FAVOR")) return `Watching the ${side === "BUY" ? "break up" : "break down"}`;
    if (/off/i.test(x.signal || "")) return `<span class="small">Off</span>`;
    return `Waiting at ${esc(lv)} <b>${n2(lvl)}</b>`;
  }

  function tradeTxt(o) {
    if (!o) return `<span class="small">-</span>`;
    const tg = o.next ? `next T${o.hit + 1} <b>${n2(o.next)}</b>` : "past T5";
    return `<span class="tag ${o.side === "SELL" ? "sell" : "buy"}">${esc(o.side)}</span> <b>${n2(o.entry)}</b> · SL ${n2(o.sl)}` +
      `<br>${tg} · <b class="${cl(o.pts)}">${sg(o.pts)}</b>${o.lots > 1 ? ` <span class="small">${o.lots_open}/${o.lots} lots</span>` : ""}`;
  }

  function lvCell(r, k) {
    const v = r.levels ? r.levels[k] : 0;
    const near = v && r.ltp && Math.abs(r.ltp - v) / v < 0.002;
    return `<td><span class="lv${near ? " near" : ""}">${n2(v)}</span></td>`;
  }

  function render() {
    const d = FU.data; if (!d) return;
    const w = d.watchlist || {symbols: []};
    const on = (w.symbols || []).filter((s) => s.enabled);
    $("fu-count").textContent = on.length;
    if (document.activeElement !== $("fu-buy")) $("fu-buy").value = d.buy || "S1";
    if (document.activeElement !== $("fu-sell")) $("fu-sell").value = d.sell || "R1";
    const rows = d.rows || [], miss = d.missing || {};
    let pts = 0, money = 0, trades = 0, open = 0;
    for (const r of rows) { pts += Number(r.today.total_pts) || 0; money += Number(r.today.rs) || 0; trades += r.today.trades || 0; open += r.open ? 1 : 0; }
    $("fu-summary").innerHTML = `BUY at <b>${esc(lvTxt(d.buy))}</b> · SELL at <b>${esc(lvTxt(d.sell))}</b> · today ${trades} trade(s), ${open} open · ` +
      `<b class="${cl(pts)}">${sg(pts)} pts</b> · <b class="${cl(money)}">${rs(money)}</b>`;
    const feed = !d.up ? (d.note || "Futures engine not running") : d.feed === "connected" ? "● live prices (shared Dhan socket)"
      : `${esc(d.feed || "")}${d.feed_note ? `: ${esc(d.feed_note)}` : ""}`;
    $("fu-feed").innerHTML = `<span class="${d.up && d.feed === "connected" ? "up" : "small"}">${feed}</span>`;

    const byS = Object.fromEntries(rows.map((r) => [r.symbol, r]));
    const html = on.map((s) => {
      const r = byS[s.symbol];
      const del = `<button class="btn sm stop" data-fu="remove" data-sym="${esc(s.symbol)}" title="Remove from the watchlist (its trade history is kept)">✕</button>`;
      const name = `<b>${esc(NAMES[s.symbol] || s.symbol)}</b> <span class="tag tf">FUT</span>`;
      if (!r) {
        const why = miss[s.symbol] || (d.up ? "loading the contract…" : (d.note || "starting…"));
        return `<tr><td class="l">${name}</td><td colspan="11" class="l small">${esc(why)}</td><td class="r">${del}</td></tr>`;
      }
      const lvNote = r.flat ? r.flat : r.levels ? `${esc(r.levels_src)} candle of ${esc(r.levels_day)}` : (r.levels_err || "loading levels…");
      return `<tr class="${r.fresh || !r.market_open ? "" : "stale"}" title="${esc(r.tsym)} · lot ${r.lot} · tick ${r.tick} · levels: ${esc(lvNote)}${r.levels ? ` · S3 ${n2(r.levels.S3)} · S2 ${n2(r.levels.S2)} · R2 ${n2(r.levels.R2)} · R3 ${n2(r.levels.R3)}` : ""}">
        <td class="l">${name}<span class="sub">${esc(r.expiry)} · ${esc(r.exchange === "BFO" ? "BSE" : r.exchange === "MCX" ? "MCX" : "NSE")}</span></td>
        <td><b>${n2(r.ltp)}</b></td><td class="${cl(r.chg_pct)}">${r.ltp && r.prev_close ? sg(r.chg_pct) + "%" : "-"}</td>
        ${r.levels && !r.flat ? ["S1", "P", "R1"].map((k) => lvCell(r, k)).join("") : `<td colspan="3" class="l small">${esc(lvNote)}</td>`}
        <td class="l small">${esc(r.zone || "-")}</td>
        <td class="l setup" title="${esc(r.buy.signal)}">${d.buy === "OFF" ? '<span class="small">Off</span>' : setupTxt(r.buy, "BUY", r, d.buy)}</td>
        <td class="l setup" title="${esc(r.sell.signal)}">${d.sell === "OFF" ? '<span class="small">Off</span>' : setupTxt(r.sell, "SELL", r, d.sell)}</td>
        <td class="l setup trade">${tradeTxt(r.open)}</td>
        <td class="${cl(r.today.total_pts)}">${r.today.trades ? sg(r.today.total_pts) : "-"}</td>
        <td class="${cl(r.today.rs)}">${r.today.trades ? rs(r.today.rs) : "-"}</td>
        <td class="r">${del}</td></tr>`;
    }).join("") || `<tr class="empty"><td colspan="13">No future yet: type a symbol above and press Add. Each one starts in TEST.</td></tr>`;
    if ($("fu-body")._h !== html) { $("fu-body")._h = html; $("fu-body").innerHTML = html; }

    const plan = [];
    for (const r of rows) for (const o of r.orders || []) plan.push(Object.assign({r}, o));
    $("fu-plan-n").textContent = plan.length;
    $("fu-plan-at").textContent = d.generated_at ? `· generated ${d.generated_at}` : "";
    const ph = plan.map((o) => `<tr><td class="l"><b>${esc(NAMES[o.r.symbol] || o.r.symbol)}</b> <span class="sub">${esc(o.r.expiry)}</span></td>
      <td class="l small">${esc(o.r.session || "")}</td>
      <td class="l"><span class="tag ${o.side === "SELL" ? "sell" : "buy"}">${esc(o.side)}</span></td><td class="l">${esc(o.level)}</td>
      <td><b>${n2(o.entry)}</b></td><td>${n2(o.sl)}</td>${o.targets.map((t) => `<td>${t ? n2(t) : "-"}</td>`).join("")}</tr>`).join("")
      || `<tr class="empty"><td colspan="11">${rows.length ? "No orders: BUY and SELL are Off, or the levels are not in yet. Press Generate orders." : "Add a future above."}</td></tr>`;
    if ($("fu-plan")._h !== ph) { $("fu-plan")._h = ph; $("fu-plan").innerHTML = ph; }

    const all = [];
    for (const r of rows) for (const t of r.trades || []) all.push(Object.assign({lot: r.lot}, t));
    all.sort((a, b) => String(b.entry_time).localeCompare(String(a.entry_time)));
    $("fu-tr-n").textContent = all.length;
    const th = all.map((t) => `<tr><td class="l">${esc(t.entry_time)}${t.exit_time ? `–${esc(t.exit_time)}` : ""}</td>
      <td class="l"><b>${esc(NAMES[t.symbol.replace(" FUT", "")] || t.symbol.replace(" FUT", ""))}</b> <span class="sub">${esc(t.expiry)}</span></td>
      <td class="l"><span class="tag ${t.side === "SELL" ? "sell" : "buy"}">${esc(t.side)}</span></td>
      <td>${n2(t.entry)}</td><td>${n2(t.sl)}</td><td>${n2(t.exit)}</td>
      <td class="l small">${t.status === "OPEN" ? "<b>open</b>" : esc(t.kind)}</td><td>${sg(t.max_pts)}</td>
      <td class="${cl(t.pts)}"><b>${sg(t.pts)}</b></td><td class="${cl(t.pts)}">${rs(t.pts * t.lot * (t.lots || 1))}</td></tr>`).join("")
      || `<tr class="empty"><td colspan="10">No futures test trade today.</td></tr>`;
    if ($("fu-tr")._h !== th) { $("fu-tr")._h = th; $("fu-tr").innerHTML = th; }
  }

  async function poll() {
    if (FU.busy || document.hidden) return;
    FU.busy = true;
    try {
      const r = await api("/api/futures");
      if (r && r.ok !== false) { FU.data = r; render(); }
    } catch (e) { /* next round */ }
    FU.busy = false;
  }
  async function change(body) {
    const r = await api("/api/futures/change", body);
    toast(r.message || r.error || "Done", !r.ok);
    setTimeout(poll, 400); setTimeout(poll, 4000);
    return r;
  }
  async function add() {
    const v = $("fu-add").value.trim(); if (!v) return;
    const r = await change({action: "add", symbol: v});
    if (r.ok) $("fu-add").value = "";
  }
  $("fu-addb").addEventListener("click", add);
  $("fu-gen").addEventListener("click", async () => {
    const b = $("fu-gen"); b.disabled = true;
    try {
      const r = await api("/api/futures/generate", {});
      toast(r.message || r.error || "Done", !r.ok);
      for (const ms of [800, 3000, 8000]) setTimeout(poll, ms);
    } finally { setTimeout(() => { b.disabled = false; }, 3000); }
  });
  $("fu-add").addEventListener("keydown", (e) => { if (e.key === "Enter") add(); });
  $("fu-buy").addEventListener("change", () => change({action: "levels", buy: $("fu-buy").value}));
  $("fu-sell").addEventListener("change", () => change({action: "levels", sell: $("fu-sell").value}));
  $("fu-body").addEventListener("click", (e) => {
    const b = e.target.closest("[data-fu]"); if (!b) return;
    change({action: b.dataset.fu, symbol: b.dataset.sym});
  });
  setInterval(poll, 2000);
  setTimeout(poll, 200);
})();
