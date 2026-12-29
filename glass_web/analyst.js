// Chart desk (AJ, 29 Dec: screen I). One live candle chart per open trade with the strike's own
// pivots, entry, SL and targets, the next target marked; the next setups; the points of the day;
// the positions table. It reads the cockpit's rows (window.CK) and /api/candles, and opens the same
// detail panel, drawers and dialogs, so every control keeps working. Looks only: no trading logic.
"use strict";
(function () {
  const CK = window.CK;
  if (!CK || !document.body.classList.contains("ck")) return;
  if (CK.store.get("desk", innerWidth < 900 ? "list" : "charts") !== "charts") return;   // phones keep the list unless chosen
  document.body.classList.add("an");

  const q = (s, r = document) => r.querySelector(s);
  const sg = (x, d = 2) => { x = Number(x) || 0; return (x > 0 ? "+" : x < 0 ? "−" : "") + Math.abs(x).toLocaleString("en-IN", {minimumFractionDigits: d, maximumFractionDigits: d}); };
  const cls = (x) => (x > 0 ? "up" : x < 0 ? "dn" : "");
  const px = (v) => (v > 0 ? Number(v).toLocaleString("en-IN", {minimumFractionDigits: 2, maximumFractionDigits: 2}) : "-");
  const TF = [1, 3, 5, 15];
  let tf = CK.store.get("an_tf", 5), tab = "pos";

  const root = document.createElement("div");
  root.id = "an";
  root.innerHTML = `
    <section class="an-grid" id="an-grid"></section>
    <aside class="an-pane an-perf" id="an-perf"></aside>
    <section class="an-pane an-pos"><div class="an-ph"><div class="an-tabs" id="an-tabs"></div><span class="sp"></span>
      <span class="an-tf" id="an-tf"></span>
      <button class="btn sm" data-an="manual">＋ Manual order</button><button class="btn sm" data-an="list" title="The rows with filters and selection">List view</button></div>
      <div class="an-pb" id="an-tbl"></div></section>`;
  document.body.appendChild(root);
  // the detail panel lives in the cockpit body, which this view hides: it moves under the desk, so
  // the cockpit's own clicks (edit, exit, entry level, zones) still reach it through its shell
  q("#ck").appendChild(q("#ck-d"));
  // sit right under the header, whatever its height (one or two rows, any zoom)
  const head = q("#ck-head");
  const place = () => { root.style.top = head.getBoundingClientRect().bottom + "px"; q("#ck-d").style.top = root.style.top; };
  new ResizeObserver(place).observe(head); addEventListener("resize", place); place();

  // ── data ──
  const open = () => CK.infos().filter((i) => i.stage === "trade");
  const done = () => CK.infos().filter((i) => i.stage === "done");
  const near = () => CK.infos().filter((i) => i.stage === "near").sort((a, b) => Math.abs(a.gap ?? 1e9) - Math.abs(b.gap ?? 1e9));
  const nextOf = (i) => { const n = Math.min((i.hits || 0) + 1, 5), t = i.tg[n - 1]; return t > 0 ? {n, t, away: i.ltp > 0 ? Math.abs(t - i.ltp) : null} : null; };
  const slOf = (i) => i.sl || fnum(i.v.LL);
  const slAway = (i) => (slOf(i) > 0 && i.ltp > 0 ? Math.abs(i.ltp - slOf(i)) : null);
  const ptsOf = (i) => (i.stage === "done" ? ((CK.booked(i) || {}).pts || 0) : (i.move || 0));
  const keyOf = (i) => {
    const v = i.v, peer = i.mkt && !i.self ? (i.symKey || "") : "";
    const sym = i.symKey || ((S || {}).controls || {}).symbol || "NIFTY";
    return {k: i.r.k, url: `/api/candles?symbol=${encodeURIComponent(sym)}&type=${encodeURIComponent(v.Type)}&strike=${encodeURIComponent(strikeNum(v.Strike))}` +
      `&expiry=${encodeURIComponent(v.Expiry || "")}&tf=${tf}${peer ? `&peer=${encodeURIComponent(peer)}` : ""}`};
  };

  // ── candles: each chart asks its own contract every 2 s while it is on screen ──
  const cache = new Map();     // row key -> {bars, levels, live, history, at}
  let busy = false;
  async function pull(list) {
    if (busy || document.hidden) return;
    busy = true;
    try {
      await Promise.all(list.map(async (c) => {
        try {
          const r = await fetch(c.url, {cache: "no-store"}).then((x) => x.json());
          cache.set(c.k, Object.assign({at: Date.now()}, r));
        } catch (e) { cache.set(c.k, {ok: false, error: "no answer", at: Date.now()}); }
      }));
    } finally { busy = false; }
  }

  // ── chart: candles, the strike's pivots, entry, SL, T1..T5; the next target bold ──
  const COL = {S: "#4fc3a1", R: "#e57373", P: "#cfd6df", SL: "#fb6b6f", E: "#6aa4ff", T: "#c9a040", N: "#ffd24a"};
  function draw(el, i, d) {
    const W = el.clientWidth, H = el.clientHeight;
    if (!W || !H) return;
    const bars = (d && d.bars) || [];
    const nx = nextOf(i), sl = slOf(i);
    const lv = [];
    for (const [k, v] of Object.entries((d && d.levels) || {})) lv.push([k, v, k === "P" ? COL.P : k[0] === "R" ? COL.R : COL.S, 1, 0, 0]);
    if (sl > 0) lv.push(["SL", sl, COL.SL, 0, 1, 0]);
    if (i.entry > 0) lv.push(["E", i.entry, COL.E, 0, 1, 0]);
    i.tg.forEach((t, j) => { if (t > 0) { const isN = nx && nx.n === j + 1; lv.push([(j < i.hits ? "✓" : "") + "T" + (j + 1), t, isN ? COL.N : COL.T, 1, isN ? 1 : 0, isN ? 1 : 0]); } });
    const ax = 64, pad = 8, bot = 16;
    const prices = bars.flatMap((b) => [b[2], b[3]]);
    if (i.ltp > 0) prices.push(i.ltp);
    if (!prices.length) { el.innerHTML = `<div class="an-wait">${d && d.ok === false ? esc(d.error || "No chart") : "Waiting for live prices…"}</div>`; return; }
    let lo = Math.min(...prices), hi = Math.max(...prices);
    const rng0 = (hi - lo) || hi * 0.02 || 1;
    for (const l of lv) if (l[4] || (l[1] > lo - rng0 * 0.6 && l[1] < hi + rng0 * 0.6)) { lo = Math.min(lo, l[1]); hi = Math.max(hi, l[1]); }
    const m = (hi - lo) * 0.06 || 1; lo -= m; hi += m;
    const y = (p) => pad + (hi - p) / (hi - lo) * (H - pad - bot);
    const n = Math.max(bars.length, 30), cw = (W - ax - 6) / n, x = (j) => 4 + j * cw + cw / 2;
    let s = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg" font-family="var(--mono)">`;
    for (let k = 1; k < 4; k++) { const yy = pad + k * (H - pad - bot) / 4; s += `<line x1="0" x2="${W - ax}" y1="${yy}" y2="${yy}" stroke="#171b21"/>`; }
    const step = Math.max(1, Math.round(bars.length / Math.max(2, Math.floor((W - ax) / 90))));
    bars.forEach((b, j) => { if (j % step) return; const t = new Date(b[0] * 1000); s += `<text x="${x(j) - 12}" y="${H - 4}" fill="#5d636e" font-size="10">${String(t.getHours()).padStart(2, "0")}:${String(t.getMinutes()).padStart(2, "0")}</text>`; });
    const used = [];
    [...lv].sort((a, b) => (b[5] * 2 + b[4]) - (a[5] * 2 + a[4])).forEach(([lb, p, col, dash, , hl]) => {
      if (p < lo || p > hi) return;
      const yy = y(p);
      s += hl ? `<rect x="0" y="${yy - 1.5}" width="${W - ax}" height="3" fill="${col}" opacity=".2"/><line x1="0" x2="${W - ax}" y1="${yy}" y2="${yy}" stroke="${col}" stroke-width="1.6"/>`
        : `<line x1="0" x2="${W - ax}" y1="${yy}" y2="${yy}" stroke="${col}" ${dash ? 'stroke-dasharray="4 3"' : ""} opacity=".85"/>`;
      let ly = yy; while (used.some((u) => Math.abs(u - ly) < 13)) ly += 13;
      if (ly > H - bot) return;
      used.push(ly);
      if (hl && nx && nx.away !== null) s += `<text x="${W - ax - 6}" y="${yy - 5}" text-anchor="end" fill="${col}" font-size="10.5" font-weight="700">NEXT ${lb} · ${nx.away.toFixed(2)} away</text>`;
      s += `<rect x="${W - ax + 2}" y="${ly - 7}" width="${ax - 4}" height="14" rx="2" fill="${col}" opacity="${hl ? 0.9 : 0.18}"/><text x="${W - ax + 5}" y="${ly + 3.5}" fill="${hl ? "#1a1200" : col}" font-size="10" font-weight="600">${esc(lb)} ${p >= 1000 ? Math.round(p) : p.toFixed(1)}</text>`;
    });
    bars.forEach((b, j) => {
      const up = b[4] >= b[1], col = up ? "#3ee0a1" : "#fb6b6f", bw = Math.max(1, cw * 0.62);
      s += `<line x1="${x(j)}" x2="${x(j)}" y1="${y(b[2])}" y2="${y(b[3])}" stroke="${col}"/><rect x="${x(j) - bw / 2}" y="${y(Math.max(b[1], b[4]))}" width="${bw}" height="${Math.max(1, Math.abs(y(b[1]) - y(b[4])))}" fill="${col}"/>`;
    });
    const tt = CK.tradeOf(i);
    if (tt && tt.entry_time && bars.length) {
      const es = String(tt.entry_time).slice(0, 5), j = bars.findIndex((b) => { const t = new Date(b[0] * 1000); return `${String(t.getHours()).padStart(2, "0")}:${String(t.getMinutes()).padStart(2, "0")}` >= es; });
      if (j >= 0 && i.entry > 0) { const xx = x(j), yy = y(i.entry), dn = i.buy ? 9 : -9;
        s += `<path d="M${xx - 5} ${yy + dn} L${xx} ${yy} L${xx + 5} ${yy + dn}Z" fill="${i.buy ? "#3ee0a1" : "#c38bff"}"/><text x="${xx + 7}" y="${yy + (i.buy ? 14 : -8)}" fill="#cfd6df" font-size="10">${i.buy ? "BUY" : "SELL"} ${esc(es)}</text>`; }
    }
    const last = i.ltp > 0 ? i.ltp : (bars.length ? bars[bars.length - 1][4] : 0);
    if (last > 0) { const ly = y(last);
      s += `<line x1="0" x2="${W - ax}" y1="${ly}" y2="${ly}" stroke="#f1f3f6" stroke-dasharray="1 3" opacity=".6"/><rect x="${W - ax + 2}" y="${ly - 8}" width="${ax - 4}" height="16" rx="2" fill="#f1f3f6"/><text x="${W - ax + 5}" y="${ly + 4}" fill="#07080a" font-size="10.5" font-weight="700">${last >= 1000 ? last.toFixed(1) : last.toFixed(2)}</text>`; }
    el.innerHTML = s + "</svg>";
  }

  // ── paint ──
  function chartCard(i) {
    const nx = nextOf(i), sa = slAway(i), d = cache.get(i.r.k) || {};
    const live = d.ok ? (d.live ? `<span class="an-live">LIVE</span>` : `<span class="an-off" title="No live price: the chart waits">feed off</span>`) : "";
    return `<section class="an-pane an-ch" data-k="${esc(i.r.k)}">
      <div class="an-ph" data-sel="${esc(i.r.k)}"><b>${esc(CK.nameOf(i))}</b>${i.sym ? `<span class="mu">${esc(i.sym)}</span>` : ""}<span class="tag ${i.buy ? "buy" : "sell"}">${i.buy ? "BUY" : "SELL"}</span>${i.is15 ? '<span class="tag tf">15M</span>' : ""}${i.is1h ? '<span class="tag tf">1H</span>' : ""}${live}<span class="sp"></span><b class="mono ${cls(i.move)}" data-f="pts">${i.move === null ? "-" : sg(i.move)}</b></div>
      <div class="an-chips"><span class="mu">LTP <b class="mono" data-f="ltp">${px(i.ltp)}</b></span>
        ${nx ? `<span class="an-nt">Next T${nx.n} <b class="mono pv">${px(nx.t)} ·</b> <b class="mono" data-f="nt">${nx.away === null ? "-" : nx.away.toFixed(2)}</b> away</span>` : `<span class="an-nt">All targets hit</span>`}
        <span class="an-sl">SL <b class="mono pv">${px(slOf(i))} ·</b> <b class="mono" data-f="sl">${sa === null ? "-" : sa.toFixed(2)}</b></span></div>
      <div class="an-cv"></div></section>`;
  }
  function setupsCard() {
    const ns = near().slice(0, 12);
    return `<section class="an-pane an-su"><div class="an-ph"><b>Next setups</b><span class="mu">closest to entry</span><span class="sp"></span><button class="btn sm" data-drawer="upcoming">All (U)</button></div>
      <div class="an-pb">${ns.length ? `<table class="an-t"><tr><th>Contract</th><th class="c2">Side</th><th class="n c5">Entry</th><th class="n">LTP</th><th class="n">Dist</th></tr>${ns.map((i) => `<tr data-sel="${esc(i.r.k)}"><td><b>${esc(CK.nameOf(i))}</b> <span class="mu">${esc(i.sym || "")}</span></td><td class="c2"><span class="tag ${i.buy ? "buy" : "sell"}">${i.buy ? "BUY" : "SELL"}</span></td><td class="n c5">${px(i.entry)}</td><td class="n">${px(i.ltp)}</td><td class="n">${i.gap === null ? "-" : Math.abs(i.gap).toFixed(1) + "%"}</td></tr>`).join("")}</table>`
        : `<div class="an-empty">No setup near entry right now.</div>`}</div></section>`;
  }
  function paintGrid() {
    const os = open().sort((a, b) => (b.move || 0) - (a.move || 0)).slice(0, 8);
    const cells = os.length + 1, cols = cells <= 3 ? Math.max(2, cells) : cells === 4 ? 2 : 3;
    const g = q("#an-grid");
    const sig = os.map((i) => i.r.k).join(",") + "|" + cols + "|" + tf;
    if (g._sig !== sig) {
      g._sig = sig;
      g.style.setProperty("--cols", cols);
      g.style.setProperty("--rows", Math.ceil(cells / cols));
      const spare = cols * Math.ceil(cells / cols) - cells;    // the setups pane takes the rest of its row
      g.style.setProperty("--su", spare + 1);
      g.innerHTML = (os.length ? os.map(chartCard).join("") : `<section class="an-pane an-none"><div class="an-empty"><b>No open trade</b><span>Charts show here when a trade opens. ${(S || {}).feed_running ? "The live scanner is running." : `<button class="btn sm go" data-ck="startall">▶ Start live scanner</button>`}</span></div></section>`) + setupsCard();
      g.querySelectorAll(".an-cv").forEach((el) => { const ro = new ResizeObserver(() => { const i = open().find((x) => x.r.k === el.parentNode.dataset.k); if (i) draw(el, i, cache.get(i.r.k)); }); ro.observe(el); });
    } else {
      // refresh numbers and the setups list in place
      for (const i of os) {
        const c = g.querySelector(`.an-ch[data-k="${CSS.escape(i.r.k)}"]`); if (!c) continue;
        const h = chartCard(i), tmp = document.createElement("div"); tmp.innerHTML = h;
        const ph = tmp.querySelector(".an-ph"), ch = tmp.querySelector(".an-chips");
        if (c.querySelector(".an-ph").innerHTML !== ph.innerHTML) c.querySelector(".an-ph").innerHTML = ph.innerHTML;
        if (c.querySelector(".an-chips").innerHTML !== ch.innerHTML) c.querySelector(".an-chips").innerHTML = ch.innerHTML;
      }
      const su = g.querySelector(".an-su"), t2 = document.createElement("div"); t2.innerHTML = setupsCard();
      if (su && su.innerHTML !== t2.firstElementChild.innerHTML) su.innerHTML = t2.firstElementChild.innerHTML;
    }
    for (const i of os) { const el = g.querySelector(`.an-ch[data-k="${CSS.escape(i.r.k)}"] .an-cv`); if (el) draw(el, i, cache.get(i.r.k)); }
    return os;
  }
  function paintTable() {
    const tabs = [["pos", "Positions", open().length], ["closed", "Closed", done().length], ["orders", "Orders", ""], ["futures", "Futures", ""]];
    const th = tabs.map(([k, n, c]) => `<a class="${tab === k ? "a" : ""}" data-antab="${k}">${n}${c !== "" ? `<em>${c}</em>` : ""}</a>`).join("");
    if (q("#an-tabs").innerHTML !== th) q("#an-tabs").innerHTML = th;
    const tfh = TF.map((m) => `<button class="${tf === m ? "a" : ""}" data-tf="${m}">${m}m</button>`).join("");
    if (q("#an-tf").innerHTML !== tfh) q("#an-tf").innerHTML = tfh;
    let h;
    if (tab === "closed") {
      const ds = done();
      h = ds.length ? `<table class="an-t"><tr><th>Contract</th><th>Side</th><th class="n">Entry</th><th class="n">Exit</th><th>Time</th><th>Result</th><th class="n">Points</th></tr>${ds.map((i) => { const t = CK.tradeOf(i) || {}, p = ptsOf(i);
        return `<tr data-sel="${esc(i.r.k)}"><td><b>${esc(CK.nameOf(i))}</b> <span class="mu">${esc(i.sym || "")}</span></td><td><span class="tag ${i.buy ? "buy" : "sell"}">${i.buy ? "BUY" : "SELL"}</span></td><td class="n">${px(t.entry || i.entry)}</td><td class="n">${px(t.exit || i.ltp)}</td><td class="mono mu">${esc(String(t.entry_time || "").slice(0, 5))} → ${esc(String(t.exit_time || "").slice(0, 5))}</td><td>${esc(String(i.status).replace(/^[^\w]+/u, "").replace(/\s*Closed$/, "") || "Closed")}</td><td class="n ${cls(p)}"><b>${sg(p)}</b></td></tr>`; }).join("")}</table>`
        : `<div class="an-empty">No closed trade today.</div>`;
    } else {
      const os = open();
      h = os.length ? `<table class="an-t"><tr><th>Contract</th><th>Side</th><th class="n c2">Entry time</th><th class="n">Entry</th><th class="n">LTP</th><th class="n c6">SL</th><th class="n">To SL</th><th class="n">Next target · away</th><th class="c3">Hit</th><th class="n">Points</th><th></th></tr>${os.map((i) => {
        const t = CK.tradeOf(i) || {}, nx = nextOf(i), sa = slAway(i), pos = CK.posOf(i);
        return `<tr data-sel="${esc(i.r.k)}"><td><b>${esc(CK.nameOf(i))}</b> <span class="mu">${esc(i.sym || "")}</span></td><td><span class="tag ${i.buy ? "buy" : "sell"}">${i.buy ? "BUY" : "SELL"}</span>${i.is15 ? ' <span class="tag tf">15M</span>' : ""}${i.is1h ? ' <span class="tag tf">1H</span>' : ""}</td>
          <td class="n mu c2">${esc(String(t.entry_time || "").slice(0, 8))}</td><td class="n">${px(i.entry)}</td><td class="n"><b>${px(i.ltp)}</b></td><td class="n dn c6">${px(slOf(i))}</td><td class="n">${sa === null ? "-" : sa.toFixed(2)}</td>
          <td class="n an-y">${nx ? `<b>T${nx.n} ${px(nx.t)}</b> <span class="mu">·</span> ${nx.away === null ? "-" : nx.away.toFixed(2)} away` : "all hit"}</td>
          <td class="c3 mono mu">${i.hits ? `T${i.hits} hit` : "-"}</td><td class="n ${cls(i.move)}"><b>${i.move === null ? "-" : sg(i.move)}</b></td>
          <td class="an-act">${pos ? `<button class="btn sm" data-ck="edit" data-id="${esc(pos.id)}">Edit</button><button class="btn sm kill" data-ck="exit" data-id="${esc(pos.id)}">Exit</button>` : `<button class="btn sm" data-sel="${esc(i.r.k)}">Open</button>`}</td></tr>`; }).join("")}</table>`
        : `<div class="an-empty">No open trade.</div>`;
    }
    const el = q("#an-tbl"); if (el._h !== h) { el._h = h; el.innerHTML = h; }
  }
  function curveSVG(pts, W, H) {
    if (pts.length < 2) return "";
    const lo = Math.min(0, ...pts), hi = Math.max(0, ...pts), r = (hi - lo) || 1;
    const p = pts.map((v, j) => `${(j / (pts.length - 1) * W).toFixed(1)},${(H - 4 - (v - lo) / r * (H - 8)).toFixed(1)}`).join(" ");
    const z = (H - 4 - (0 - lo) / r * (H - 8)).toFixed(1), last = pts[pts.length - 1];
    return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><line x1="0" x2="${W}" y1="${z}" y2="${z}" stroke="#2a2f38" stroke-dasharray="3 3"/><polyline points="${p}" fill="none" stroke="${last >= 0 ? "#3ee0a1" : "#fb6b6f"}" stroke-width="1.6" vector-effect="non-scaling-stroke"/></svg>`;
  }
  function paintPerf() {
    const ds = done(), os = open();
    const closedPts = ds.map(ptsOf), wins = closedPts.filter((p) => p > 0), losses = closedPts.filter((p) => p < 0);
    const openPts = os.reduce((a, i) => a + (i.move || 0), 0), dp = ((S || {}).day_points || {}).total_pts;
    const total = !CK.allOn() && dp !== undefined && dp !== null ? Number(dp) || 0 : closedPts.reduce((a, b) => a + b, 0) + openPts;
    const risk = os.reduce((a, i) => { const sl = slOf(i); return sl > 0 && i.ltp > 0 ? a + (i.buy ? sl - i.ltp : i.ltp - sl) : a; }, 0);
    // points curve: closed trades in exit order, then the open trades' running points
    const seq = ds.map((i) => [String((CK.tradeOf(i) || {}).exit_time || ""), ptsOf(i)]).sort((a, b) => a[0].localeCompare(b[0]));
    const curve = [0]; for (const [, p] of seq) curve.push(curve[curve.length - 1] + p); curve.push(curve[curve.length - 1] + openPts);
    const by = (f) => { const m = new Map(); for (const i of [...ds, ...os]) { const k = f(i); m.set(k, (m.get(k) || 0) + ptsOf(i)); } return [...m].sort((a, b) => b[1] - a[1]); };
    const bars = (rows) => { const mx = Math.max(1, ...rows.map(([, v]) => Math.abs(v)));
      return rows.map(([n, v]) => `<div class="an-hb"><span>${esc(n)}</span><span class="bar"><i style="width:${Math.max(1, Math.abs(v) / mx * 100).toFixed(1)}%" class="${v < 0 ? "dn" : "up"}"></i></span><b class="mono ${cls(v)}">${sg(v, 1)}</b></div>`).join("") || `<div class="an-empty sm">No trades yet</div>`; };
    const sym0 = ((S || {}).controls || {}).symbol || "";
    const h = `<div class="an-ph"><b>Today</b><span class="mu">${CK.allOn() ? "all symbols" : esc(sym0)}</span><span class="sp"></span><button class="btn sm" data-report="1">Report</button></div>
      <div class="an-pb">
      <div class="an-kp"><div><span>Points</span><b class="${cls(total)}">${sg(total)}</b></div><div><span>Open now</span><b class="${cls(openPts)}">${os.length} · ${sg(openPts, 1)}</b></div>
        <div><span>Win rate</span><b>${closedPts.length ? Math.round(wins.length / closedPts.length * 100) + "%" : "-"}</b></div><div><span>Avg win / loss</span><b>${wins.length ? sg(wins.reduce((a, b) => a + b, 0) / wins.length, 1) : "-"} / ${losses.length ? sg(losses.reduce((a, b) => a + b, 0) / losses.length, 1) : "-"}</b></div>
        <div><span>Open risk to SL</span><b class="${risk < 0 ? "dn" : ""}">${os.length ? sg(risk, 1) : "-"}</b></div><div><span>Closed</span><b>${ds.length} · ${wins.length}W ${losses.length}L</b></div></div>
      <div class="an-sh">Points curve</div><div class="an-curve">${curveSVG(curve, 300, 80)}</div>
      ${CK.allOn() ? `<div class="an-sh">By symbol</div>${bars(by((i) => i.sym || i.symKey || "-"))}` : ""}
      <div class="an-sh">By setup</div>${bars(by((i) => `${i.buy ? "BUY" : "SELL"} ${i.is1h && !i.is15 ? "1H" : "15M"}`))}
      <div class="an-sh">Closed</div>${ds.slice().reverse().slice(0, 30).map((i) => { const t = CK.tradeOf(i) || {}, p = ptsOf(i);
        return `<div class="an-cl" data-sel="${esc(i.r.k)}"><div><b>${esc(CK.nameOf(i))}</b> <span class="tag ${i.buy ? "buy" : "sell"}">${i.buy ? "BUY" : "SELL"}</span><small>${esc(i.sym || "")} ${esc(String(t.entry_time || "").slice(0, 5))}→${esc(String(t.exit_time || "").slice(0, 5))}</small></div><b class="mono ${cls(p)}">${sg(p)}</b></div>`; }).join("") || `<div class="an-empty sm">No closed trade today</div>`}
      </div>`;
    const el = q("#an-perf"); if (el._h !== h) { el._h = h; el.innerHTML = h; }
  }

  let shown = [];
  function paint() {
    if (!S) return;
    shown = paintGrid(); paintTable(); paintPerf();
  }
  const prev = window.cockpitRender;
  window.cockpitRender = function (s) { prev(s); paint(); };
  setInterval(() => { if (shown.length) pull(shown.map(keyOf)).then(() => { for (const i of shown) { const el = q(`.an-ch[data-k="${CSS.escape(i.r.k)}"] .an-cv`); if (el) draw(el, i, cache.get(i.r.k)); } }); }, 2000);

  // ── clicks: rows and chart heads open the detail panel; tabs; timeframe ──
  root.addEventListener("click", (e) => {
    const c = (s) => e.target.closest(s);
    let b;
    if ((b = c("[data-ck]")) || c("[data-drawer]") || c("[data-report]")) {
      // the cockpit's own handlers live on its shell: hand the click over
      const x = c("[data-ck]") || c("[data-drawer]");
      if (x && x.dataset.ck && (x.dataset.ck === "edit" || x.dataset.ck === "exit")) { const y = document.querySelector(`#po-body [data-${x.dataset.ck}="${CSS.escape(x.dataset.id)}"]`); if (y) y.click(); return; }
      if (x && x.dataset.ck === "startall") { act("/api/start", {}, "Starting the live scanner on every symbol…"); return; }
      if (x && x.dataset.drawer) { CK.openDrawer(x.dataset.drawer); return; }
      if (c("[data-report]")) { const r = document.querySelector("#ck [data-report]"); if (r) r.click(); return; }
    }
    if ((b = c("[data-antab]"))) { const k = b.dataset.antab; if (k === "orders" || k === "futures") { CK.openDrawer(k); return; } tab = k; paint(); return; }
    if ((b = c("[data-tf]"))) { tf = +b.dataset.tf; CK.store.set("an_tf", tf); cache.clear(); paint(); pull(shown.map(keyOf)).then(paint); return; }
    if ((b = c("[data-an]"))) {
      if (b.dataset.an === "list") { CK.store.set("desk", "list"); location.reload(); }
      if (b.dataset.an === "manual") { CK.openDrawer("orders"); setTimeout(() => { const m = document.getElementById("mo-contract"); if (m) m.focus(); }, 50); }
      return;
    }
    if ((b = c("[data-sel]"))) { CK.select(b.dataset.sel); return; }
  });
  // the detail panel gets a close button and closes on Esc (its own handler) or a click outside
  document.addEventListener("click", (e) => {
    const d = q("#ck-d");
    if (d && d.classList.contains("open") && !e.target.closest("#ck-d") && !e.target.closest("[data-sel]") && !e.target.closest(".modal") && !e.target.closest(".ck-drw") && e.target.closest("#an")) CK.closeDetail();
  });
})();
