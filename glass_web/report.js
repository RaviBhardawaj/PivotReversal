// Points report (GET /api/report, trade_report.py): every symbol's forward-test trades from the
// trade files on this Mac. Opens from the 📊 Report buttons; refreshes every 5 s while open.
"use strict";
(function () {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const sg = (x) => { x = Number(x) || 0; return (x > 0 ? "+" : "") + x.toFixed(2); };
  const cl = (x) => (Number(x) > 0 ? "up" : Number(x) < 0 ? "dn" : "");
  const P = (x) => `<span class="${cl(x)}">${sg(x)}</span>`;
  const NAMES = {CRUDEOIL: "CRUDE OIL", BANKNIFTY: "BANK NIFTY", FINNIFTY: "FIN NIFTY", NATURALGAS: "NATURAL GAS"};
  const nm = (s) => NAMES[s] || s;
  // Filters combine; each menu takes several values. "Save view" keeps them for next time.
  const MENUS = [["symbol", "Symbol"], ["inst", "Instrument"], ["type", "Type"], ["side", "Side"], ["tf", "Timeframe"],
    ["kind", "Result"], ["status", "Status"], ["mode", "Mode"]];
  const VIEW_KEY = "glass_report_view";
  const blank = () => ({days: 1, from: "", to: "", ...Object.fromEntries(MENUS.map(([k]) => [k, []]))});
  let f = blank();
  try { const v = JSON.parse(localStorage.getItem(VIEW_KEY) || "null"); if (v) f = {...blank(), ...v}; } catch (e) { /* no saved view */ }
  let R = null, pickedDay = "", timer = null, menu = "", sort = {k: "", desc: true};

  async function load() {
    const q = new URLSearchParams({days: f.days === "custom" ? 0 : f.days});
    if (f.days === "custom") { if (f.from) q.set("from", f.from); if (f.to) q.set("to", f.to); }
    for (const [k] of MENUS) if (f[k].length) q.set(k, f[k].join(","));
    try {
      const r = await fetch("/api/report?" + q);
      R = await r.json();
    } catch (e) { R = {ok: false, error: String(e)}; }
    render();
  }

  function open() {
    $("m-report").hidden = false;
    load();
    clearInterval(timer);
    timer = setInterval(() => { if ($("m-report").hidden) { clearInterval(timer); return; } if (!document.hidden) load(); }, 5000);
  }
  document.addEventListener("click", (e) => { if (e.target.closest("[data-report]")) open(); });

  function chips(id, key, val) {
    $(id).querySelectorAll(".chip").forEach((b) => b.classList.toggle("a", String(b.dataset[key]) === String(val)));
  }
  const label = (k, v) => (k === "symbol" ? nm(v) : k === "inst" ? ({OPT: "Options", FUT: "Futures"}[v] || v) : v);
  function menus() {
    const o = (R && R.options) || {};
    $("rp-menus").innerHTML = MENUS.map(([k, n]) => {
      const opts = o[k] || [], on = f[k];
      const list = menu === k ? `<div class="rp-pop" role="listbox" aria-multiselectable="true" aria-label="${esc(n)}">` +
        (opts.length ? opts.map((v) => `<label class="rp-opt"><input type="checkbox" data-mk="${k}" value="${esc(v)}"${on.includes(v) ? " checked" : ""}> ${esc(label(k, v))}</label>`).join("")
          : `<div class="small">No values yet</div>`) +
        `<div class="rp-pop-f"><button class="btn sm" data-mall="${k}">All</button><button class="btn sm" data-mnone="${k}">None</button></div></div>` : "";
      return `<span class="rp-menu"><button class="chip${on.length ? " a" : ""}" data-menu="${k}" aria-expanded="${menu === k}">${esc(n)}${on.length ? ` <em>${on.length}</em>` : ""} ▾</button>${list}</span>`;
    }).join("");
    tags();
  }
  function tags() {
    const tags = MENUS.flatMap(([k, n]) => f[k].map((v) => `<button class="rp-tag" data-untag="${k}|${esc(v)}">${esc(n)}: ${esc(label(k, v))} ✕</button>`));
    $("rp-active").innerHTML = tags.length ? tags.join("") + `<button class="btn sm" data-clearall>Clear all</button>`
      : `<span class="small">No filters: every trade in the period. Filters combine, and every number below follows them.</span>`;
    $("rp-dates").hidden = f.days !== "custom";
    $("rp-from").value = f.from; $("rp-to").value = f.to;
  }
  $("m-report").addEventListener("click", (e) => {
    const t = e.target;
    const m = t.closest("[data-menu]");
    if (m) { menu = menu === m.dataset.menu ? "" : m.dataset.menu; menus(); return; }
    const all = t.closest("[data-mall]"), none = t.closest("[data-mnone]");
    if (all) { f[all.dataset.mall] = ((R.options || {})[all.dataset.mall] || []).slice(); menus(); load(); return; }
    if (none) { f[none.dataset.mnone] = []; menus(); load(); return; }
    const un = t.closest("[data-untag]");
    if (un) { const [k, v] = un.dataset.untag.split("|"); f[k] = f[k].filter((x) => x !== v); menus(); load(); return; }
    if (t.closest("[data-clearall]")) { for (const [k] of MENUS) f[k] = []; menus(); load(); return; }
    const th = t.closest("th[data-sort]");
    if (th) { const k = th.dataset.sort; sort = {k, desc: sort.k === k ? !sort.desc : true}; render(); return; }
    if (menu && !t.closest(".rp-menu")) { menu = ""; menus(); }
    const b = t.closest(".chip, tr[data-day]");
    if (!b) return;
    if (b.dataset.days !== undefined) { f.days = b.dataset.days === "custom" ? "custom" : Number(b.dataset.days); pickedDay = ""; menus(); if (f.days === "custom" && !f.from) return; }
    else if (b.dataset.day) { pickedDay = pickedDay === b.dataset.day ? "" : b.dataset.day; render(); return; }
    else return;
    load();
  });
  $("m-report").addEventListener("change", (e) => {
    const c = e.target;
    if (c.dataset.mk) {
      const k = c.dataset.mk, v = c.value;
      f[k] = c.checked ? [...new Set([...f[k], v])] : f[k].filter((x) => x !== v);
      load(); return;
    }
    if (c.id === "rp-from" || c.id === "rp-to") { f[c.id === "rp-from" ? "from" : "to"] = c.value; load(); }
  });
  $("rp-save").addEventListener("click", () => {
    try { localStorage.setItem(VIEW_KEY, JSON.stringify(f)); } catch (e) { /* storage off: still works for this visit */ }
    if (typeof toast === "function") toast("Report view saved: it opens with these filters next time");
  });

  function kpi(label, big, sub, c = "") {
    return `<div class="kpi"><span>${esc(label)}</span><b class="mono ${c}">${big}</b><i>${sub}</i></div>`;
  }

  function render() {
    if (!R || R.ok === false) { $("rp-kpis").innerHTML = `<div class="small">${esc((R && R.error) || "Loading…")}</div>`; return; }
    chips("rp-days", "days", f.days);
    if (!$("rp-menus").contains(document.activeElement)) menus(); else tags();
    $("rp-gen").textContent = `updated ${String(R.generated || "").slice(11)}`;
    const k = R.kpis || {};
    const pf = k.profit_factor === null || k.profit_factor === undefined ? (k.plus_pts > 0 ? "∞" : "-") : k.profit_factor.toFixed(2);
    const period = f.days === "custom" ? `${f.from || "start"} to ${f.to || "today"}` : f.days === 1 ? "Today" : f.days ? `Last ${f.days} days` : "All days";
    $("rp-kpis").innerHTML =
      kpi(`${period} · total points`, sg(k.total_pts), `closed ${P(k.closed_pts)} · running ${P(k.running_pts)} (${k.open} open)`, cl(k.total_pts)) +
      kpi("Trades", `${k.trades || 0}`, `<b class="up">${k.wins || 0} W</b> · <b class="dn">${k.losses || 0} L</b>${k.flat ? ` · ${k.flat} flat` : ""}`) +
      kpi("Win rate", `${(k.win_rate || 0).toFixed(1)}%`, `profit factor <b>${pf}</b>`) +
      kpi("Avg win / loss", `<span class="up">${sg(k.avg_win)}</span> <span class="dn">${sg(k.avg_loss)}</span>`, `avg trade ${P(k.avg_pts)}`) +
      kpi("Best / worst", `<span class="up">${sg(k.best)}</span> <span class="dn">${sg(k.worst)}</span>`, `max drawdown <b class="dn">${sg(k.max_drawdown)}</b>`) +
      kpi("Days", `${k.days || 0}`, `<b class="up">${k.green_days || 0}</b> green · <b class="dn">${(k.days || 0) - (k.green_days || 0)}</b> red or flat`);

    curve(R.equity || [], k.running_pts || 0);
    const ex = R.by_exit || [], mx = Math.max(1, ...ex.map((x) => Math.abs(x.pts)));
    $("rp-exit").innerHTML = ex.length ? ex.map((x) => `<div class="rp-ex"><span class="l">${esc(x.kind)}</span><span class="n">${x.n}</span>
      <span class="bar"><i class="${x.pts >= 0 ? "pos" : "neg"}" style="width:${(Math.abs(x.pts) / mx * 100).toFixed(1)}%"></i></span><span class="mono ${cl(x.pts)}">${sg(x.pts)}</span></div>`).join("")
      : `<div class="small">No trades.</div>`;

    $("rp-sym").innerHTML = (R.by_symbol || []).map((s) => `<tr><td class="l"><b>${esc(nm(s.symbol))}</b></td><td class="l small">${esc(s.exchange)}</td>
      <td>${s.trades}</td><td class="up">${s.wins}</td><td class="dn">${s.losses}</td><td>${s.win_rate.toFixed(1)}</td>
      <td>${P(s.avg_win)}</td><td>${P(s.avg_loss)}</td><td>${P(s.closed_pts)}</td><td>${P(s.running_pts)}</td><td><b>${P(s.total_pts)}</b></td><td>${P(s.today_pts)}</td></tr>`).join("")
      || `<tr class="empty"><td colspan="12">No trades in this period.</td></tr>`;

    $("rp-day").innerHTML = (R.by_day || []).map((d) => `<tr class="click${pickedDay === d.date ? " sel" : ""}" data-day="${esc(d.date)}"><td class="l">${esc(d.date)}${d.date === R.today ? ' <span class="tag p">today</span>' : ""}</td>
      <td class="l small">${Object.entries(d.symbols).map(([s, v]) => `${esc(nm(s))} ${P(v)}`).join(" · ")}</td>
      <td>${d.trades}${d.open ? `<span class="sub">${d.open} open</span>` : ""}</td><td><span class="up">${d.wins}</span> / <span class="dn">${d.losses}</span></td>
      <td><b>${P(d.total_pts)}</b></td><td>${P(d.cum_pts)}</td></tr>`).join("") || `<tr class="empty"><td colspan="6">No trades.</td></tr>`;

    $("rp-setup").innerHTML = (R.by_setup || []).map((s) => `<tr><td class="l"><span class="tag ${s.side === "SELL" ? "sell" : "buy"}">${esc(s.side)}</span></td><td class="l">${esc(s.tf)}</td>
      <td>${s.trades}</td><td>${s.win_rate.toFixed(1)}</td><td>${P(s.closed_pts)}</td><td>${P(s.running_pts)}</td><td><b>${P(s.total_pts)}</b></td></tr>`).join("")
      || `<tr class="empty"><td colspan="7">No trades.</td></tr>`;

    let list = (R.trades || []).filter((t) => !pickedDay || t.date === pickedDay);
    if (sort.k) {
      const k = sort.k, d = sort.desc ? -1 : 1;
      list = list.slice().sort((a, b) => (typeof a[k] === "number" ? a[k] - b[k] : String(a[k]).localeCompare(String(b[k]))) * d);
    }
    $("rp-thead").querySelectorAll("th[data-sort]").forEach((th) => { th.dataset.dir = th.dataset.sort === sort.k ? (sort.desc ? "↓" : "↑") : ""; });
    $("rp-t-title").textContent = pickedDay ? `Trades on ${pickedDay}` : "Trades";
    $("rp-t-note").textContent = `${list.length} shown, newest first${R.more ? ` · ${R.more} older not listed: pick a shorter period or one symbol` : ""}`;
    $("rp-trades").innerHTML = list.map((t) => `<tr class="${t.status === "OPEN" ? "rp-open-row" : ""}"><td class="l">${esc(t.date.slice(5))}</td><td class="l">${esc(t.entry_time.slice(0, 5))}${t.exit_time ? `<span class="sub">→ ${esc(t.exit_time.slice(0, 5))}</span>` : ""}</td>
      <td class="l"><b>${esc(nm(t.symbol))}</b> <span class="stk">${esc(t.strike)}</span>${t.inst === "FUT" ? "" : `<span class="tag ${t.type === "PE" ? "pe" : "ce"}">${esc(t.type)}</span> `}<span class="tag ${t.side === "SELL" ? "sell" : "buy"}">${esc(t.side)}</span>${t.mode === "LIVE" ? ' <span class="tag buy" title="Real broker order">LIVE</span>' : ""}${t.source === "LAB" ? ' <span class="tag tf" title="Paper Lab symbol (paper only)">LAB</span>' : ""}${t.source === "FUT" ? ' <span class="tag tf" title="Futures watchlist: test trade on the future\'s own price, nothing sent to Dhan">TEST</span>' : ""}${t.caught_up ? ' <span class="tag tf" title="Entry before START, from the 1-min candles (paper)">CAUGHT UP</span>' : ""}<span class="sub">${esc(t.expiry)}${t.lots > 1 ? ` · ${t.lots} lots${t.status === "OPEN" ? `, ${t.lots_open} open` : ""}${t.booked_lot_pts ? `, booked ${sg(t.booked_lot_pts)} lot-pts` : ""}` : ""}</span></td>
      <td class="l">${esc(t.tf)}</td><td>${t.entry.toFixed(2)}</td><td>${t.sl ? t.sl.toFixed(2) : "-"}</td><td>${t.exit ? t.exit.toFixed(2) : "-"}</td>
      <td class="l small">${t.status === "OPEN" ? '<span class="st live">● RUNNING</span>' : esc(t.reason)}</td><td>${t.max_pts ? `<span class="up">${sg(t.max_pts)}</span>` : "-"}</td><td><b>${P(t.pts)}</b></td></tr>`).join("")
      || `<tr class="empty"><td colspan="10">No trades in this period.</td></tr>`;
  }

  function curve(eq, running) {
    const el = $("rp-curve");
    if (!eq.length && !running) { el.innerHTML = `<div class="small">No closed trades yet.</div>`; return; }
    const pts = [0].concat(eq.map((e) => e.pts));
    const last = pts[pts.length - 1], end = last + running;
    const W = 900, H = 190, pad = 8, n = pts.length;
    const lo = Math.min(0, ...pts, end), hi = Math.max(0, ...pts, end), span = (hi - lo) || 1;
    const x = (i) => pad + (i / Math.max(1, n)) * (W - 2 * pad), y = (v) => pad + (hi - v) / span * (H - 2 * pad);
    const line = pts.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("");
    const area = `${line}L${x(n - 1).toFixed(1)},${y(0).toFixed(1)}L${x(0).toFixed(1)},${y(0).toFixed(1)}Z`;
    const col = end >= 0 ? "#4ade80" : "#f87171";
    const dots = eq.map((e, i) => `<circle cx="${x(i + 1).toFixed(1)}" cy="${y(e.pts).toFixed(1)}" r="2.2" fill="${col}"><title>${esc(e.at)} · ${esc(e.label)} · total ${sg(e.pts)}</title></circle>`).join("");
    el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" preserveAspectRatio="none" role="img" aria-label="Cumulative points">
      <line x1="0" x2="${W}" y1="${y(0).toFixed(1)}" y2="${y(0).toFixed(1)}" stroke="rgba(133,206,209,.35)" stroke-dasharray="3 3"/>
      <path d="${area}" fill="${col}" opacity=".10"/><path d="${line}" fill="none" stroke="${col}" stroke-width="2" vector-effect="non-scaling-stroke"/>${dots}
      ${running ? `<line x1="${x(n - 1).toFixed(1)}" x2="${x(n).toFixed(1)}" y1="${y(last).toFixed(1)}" y2="${y(end).toFixed(1)}" stroke="${col}" stroke-dasharray="4 3" vector-effect="non-scaling-stroke"/>
      <circle cx="${x(n).toFixed(1)}" cy="${y(end).toFixed(1)}" r="4" fill="none" stroke="${col}" stroke-width="2"><title>with running points ${sg(end)}</title></circle>` : ""}</svg>
      <div class="rp-cap mono"><span>closed <b class="${cl(last)}">${sg(last)}</b></span><span>with running <b class="${cl(end)}">${sg(end)}</b></span></div>`;
  }

  $("rp-csv").addEventListener("click", () => {
    if (!R || !R.trades) return;
    const cols = ["date", "symbol", "exchange", "inst", "mode", "type", "strike", "expiry", "side", "tf", "entry_time", "entry", "sl", "exit_time", "exit", "reason", "max_pts", "pts", "status", "caught_up", "source", "lots", "lots_open", "booked_lot_pts"];
    const q = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const rows = R.trades.filter((t) => !pickedDay || t.date === pickedDay);
    const text = [cols.join(",")].concat(rows.map((t) => cols.map((c) => q(t[c])).join(","))).join("\n");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([text], {type: "text/csv"}));
    a.download = `points_report_${R.today}.csv`;
    a.click();
  });
})();
