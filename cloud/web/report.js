// Daily trade report: every order-engine trade the engines sent (cloud_sync.py → trades table),
// grouped by day, market and TEST / LIVE. Owner also manages who can sign in.
"use strict";
(function () {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const rs = (v) => (v < 0 ? "−₹" : "₹") + Math.abs(v).toLocaleString("en-IN", {maximumFractionDigits: 0});
  const cls = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "");
  const MK = {NIFTY: "NIFTY", CRUDEOIL: "CRUDE OIL", DEMONIFTY: "NIFTY (DEMO)", DEMOCRUDE: "CRUDE OIL (DEMO)"};
  const DEMO = /demo/.test(location.search);     // ?demo=1: only the sample trades; otherwise never them
  let rows = [], pickedDay = "";
  const sb = () => window.PIVOT_SB;

  const counted = (t) => !/reject|fail/i.test(t.state || "");
  const closed = (t) => /closed/i.test(t.state || "");

  async function load() {
    const days = Number($("f-days").value);
    const since = new Date(Date.now() - days * 864e5).toISOString().slice(0, 10);
    let q = sb().from("trades").select("*").gte("day", since).order("day", {ascending: false}).limit(5000);
    if ($("f-market").value) q = q.eq("market", (DEMO ? "DEMO" : "") + ($("f-market").value === "CRUDEOIL" && DEMO ? "CRUDE" : $("f-market").value));
    q = DEMO ? q.like("market", "DEMO%") : q.not("market", "like", "DEMO%");
    // Forward test = every signal at 1 lot (trade id FT-…); TEST / LIVE orders = the order engine
    const fm = $("f-mode").value;
    if (fm === "FWD") q = q.eq("mode", "TEST").like("trade_id", "FT-%");
    else if (fm === "TEST") q = q.eq("mode", "TEST").not("trade_id", "like", "FT-%");
    else if (fm) q = q.eq("mode", fm);
    const {data, error} = await q;
    if (error) { $("kpis").innerHTML = `<div class="glass card empty">${esc(error.message)}</div>`; return; }
    rows = (data || []).filter(counted).map((t) => Object.assign(t, {pnl: Number(t.pnl) || 0}));
    render();
  }

  function sumBy(list) {
    const c = list.filter(closed);
    return {n: list.length, pnl: list.reduce((a, t) => a + t.pnl, 0), wins: c.filter((t) => t.pnl > 0).length,
            closed: c.length, open: list.length - c.length};
  }

  function kpi(label, list) {
    const s = sumBy(list);
    const wr = s.closed ? Math.round((s.wins / s.closed) * 100) + "% wins" : "no closed trades";
    return `<div class="glass r-kpi"><div class="l">${esc(label)}</div><div class="v ${cls(s.pnl)}">${rs(s.pnl)}</div>
      <div class="s">${s.n} trades · ${wr}${s.open ? ` · ${s.open} open` : ""}</div></div>`;
  }

  const isFwd = (t) => t.mode === "TEST" && String(t.trade_id || "").startsWith("FT-");
  const kind = (t) => (isFwd(t) ? "FWD" : t.mode);
  const LBL = {FWD: "FORWARD", TEST: "TEST", LIVE: "LIVE"};

  function render() {
    const by = (f) => rows.filter(f);
    $("kpis").innerHTML = kpi("Forward test", by(isFwd)) + kpi("TEST orders", by((t) => t.mode === "TEST" && !isFwd(t))) + kpi("LIVE orders", by((t) => t.mode === "LIVE"))
      + kpi("NIFTY", by((t) => t.market.endsWith("NIFTY"))) + kpi("CRUDE OIL", by((t) => /CRUDE/.test(t.market)))
      + kpi("Today", by((t) => t.day === new Date().toLocaleDateString("en-CA", {timeZone: "Asia/Kolkata"})));

    // one row per day × market × mode
    const groups = {};
    for (const t of rows) (groups[`${t.day}|${t.market}|${kind(t)}`] ||= []).push(t);
    const keys = Object.keys(groups).sort().reverse();
    $("days").innerHTML = keys.length ? `<tr><th>Day</th><th>Market</th><th>Mode</th><th class="n">Trades</th><th class="n">Wins</th>
      <th class="n">Losses</th><th class="n">Best</th><th class="n">Worst</th><th class="n">P&amp;L</th></tr>` + keys.map((k) => {
        const [day, mk, mode] = k.split("|"), g = groups[k], s = sumBy(g);
        const best = Math.max(...g.map((t) => t.pnl)), worst = Math.min(...g.map((t) => t.pnl));
        return `<tr class="click${pickedDay === day ? " sel" : ""}" data-day="${esc(day)}"><td>${esc(day)}</td><td>${esc(MK[mk] || mk)}</td>
          <td class="tag-${esc(mode)}">${esc(LBL[mode] || mode)}</td><td class="n">${s.n}</td><td class="n">${s.wins}</td>
          <td class="n">${s.closed - s.wins}</td><td class="n ${cls(best)}">${rs(best)}</td><td class="n ${cls(worst)}">${rs(worst)}</td>
          <td class="n ${cls(s.pnl)}"><b>${rs(s.pnl)}</b></td></tr>`;
      }).join("") : `<tr><td class="empty">No trades in this period yet. They appear here as the engine takes them.</td></tr>`;
    document.querySelectorAll("#days tr.click").forEach((tr) => tr.addEventListener("click", () => {
      pickedDay = pickedDay === tr.dataset.day ? "" : tr.dataset.day; render();
    }));

    chart();
    const list = pickedDay ? rows.filter((t) => t.day === pickedDay) : rows;
    $("t-title").textContent = pickedDay ? `Trades on ${pickedDay}` : "All trades";
    $("trades").innerHTML = list.length ? `<tr><th>Day</th><th>Market</th><th>Mode</th><th>Contract</th><th>Setup</th><th>Side</th>
      <th class="n">Qty</th><th class="n">Entry</th><th class="n">Exit</th><th>Status</th><th>Exit reason</th><th class="n">P&amp;L</th></tr>`
      + list.map((t) => `<tr><td>${esc(t.day)}</td><td>${esc(MK[t.market] || t.market)}</td><td class="tag-${esc(kind(t))}">${esc(LBL[kind(t)] || kind(t))}</td>
        <td>${esc(t.contract)}</td><td>${esc(t.source)}</td><td>${esc(t.side)}</td><td class="n">${esc(t.qty ?? "")}</td>
        <td class="n">${esc(t.entry ?? "")}</td><td class="n">${esc(Number(t.exit) ? t.exit : "")}</td><td>${esc(t.state)}</td>
        <td>${esc(t.reason)}</td><td class="n ${cls(t.pnl)}">${rs(t.pnl)}</td></tr>`).join("")
      : `<tr><td class="empty">No trades.</td></tr>`;
  }

  function chart() {
    const per = {};
    for (const t of rows) per[t.day] = (per[t.day] || 0) + t.pnl;
    const days = Object.keys(per).sort();
    const el = $("chart");
    if (!days.length) { el.innerHTML = ""; el.hidden = true; return; }
    el.hidden = false;
    const W = 1000, H = 120, max = Math.max(1, ...days.map((d) => Math.abs(per[d])));
    const bw = Math.min(W / days.length, 40), mid = H / 2;
    el.innerHTML = `<svg viewBox="0 0 ${W} ${H + 16}" width="100%" height="${H + 16}" preserveAspectRatio="none">
      <line x1="0" x2="${W}" y1="${mid}" y2="${mid}" stroke="rgba(133,206,209,.3)" stroke-dasharray="3 3"/>
      ${days.map((d, i) => {
        const v = per[d], h = Math.max(1, (Math.abs(v) / max) * (mid - 4));
        const w = Math.min(bw * 0.7, 28);
        return `<rect x="${i * bw + (bw - w) / 2}" width="${w}" y="${v >= 0 ? mid - h : mid}" height="${h}" rx="2"
          fill="${v >= 0 ? "#22c55e" : "#ef4444"}"><title>${esc(d)}: ${rs(v)}</title></rect>`;
      }).join("")}</svg>`;
  }

  function csv() {
    const cols = ["day", "market", "mode", "contract", "source", "side", "qty", "entry", "exit", "state", "reason", "pnl"];
    const q = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const text = [cols.join(",")].concat(rows.map((t) => cols.map((c) => q(t[c])).join(","))).join("\n");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([text], {type: "text/csv"}));
    a.download = `trades_${new Date().toISOString().slice(0, 10)}.csv`;
    a.click();
  }

  // ── who can sign in (owner) ──
  async function loadUsers() {
    const {data, error} = await sb().from("allowed_users").select("*").order("added_at");
    if (error) { $("u-msg").textContent = error.message; return; }
    $("users").innerHTML = `<tr><th>Email</th><th>Access</th><th>Added</th><th></th></tr>` + data.map((u) => `<tr><td>${esc(u.email)}</td>
      <td>${u.role === "owner" ? "Owner" : "View only"}</td><td>${esc(new Date(u.added_at).toLocaleDateString("en-IN"))}</td>
      <td>${u.role === "owner" ? "" : `<button class="btn" data-rm="${esc(u.email)}">Remove</button>`}</td></tr>`).join("");
    document.querySelectorAll("[data-rm]").forEach((b) => b.addEventListener("click", async () => {
      if (!confirm(`Remove ${b.dataset.rm}? They can no longer sign in.`)) return;
      const {error: e} = await sb().rpc("owner_remove_user", {p_email: b.dataset.rm});
      $("u-msg").textContent = e ? e.message : `${b.dataset.rm} removed.`;
      loadUsers();
    }));
  }

  $("u-add").addEventListener("submit", async (e) => {
    e.preventDefault();
    const email = $("u-email").value.trim();
    const {data, error} = await sb().rpc("owner_add_user", {p_email: email, p_password: $("u-pass").value});
    $("u-msg").textContent = error ? error.message : `${email}: ${data}. They sign in at ${location.origin} with this password.`;
    if (!error) { $("u-pass").value = ""; loadUsers(); }
  });

  $("p-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const {error} = await sb().auth.updateUser({password: $("p-new").value});
    $("p-msg").textContent = error ? error.message : "Password changed.";
    if (!error) $("p-new").value = "";
  });

  ["f-market", "f-mode", "f-days"].forEach((id) => $(id).addEventListener("change", () => { pickedDay = ""; load(); }));
  $("f-csv").addEventListener("click", csv);

  if (DEMO) {
    const b = document.createElement("div");
    b.className = "glass banner cl-demo";
    b.textContent = "DEMO: made-up sample trades to show the report. Your real report (without ?demo) never includes them.";
    const w = document.querySelector(".wrap");
    w.insertBefore(b, w.children[1]);
    $("f-days").value = "90";
  }
  let started = false;
  document.addEventListener("pivot-signed-in", (e) => {
    if (started) return;
    started = true;
    load();
    setInterval(() => { if (!document.hidden) load(); }, 60000);
    if (e.detail.role === "owner") { $("users-card").hidden = false; loadUsers(); }
  });
})();
