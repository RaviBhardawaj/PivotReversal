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
    <div class="an-warn" id="an-warn" hidden></div>
    <section class="an-grid" id="an-grid"></section>
    <aside class="an-pane an-perf" id="an-perf"></aside>
    <section class="an-pane an-pos"><div class="an-ph"><div class="an-tabs" id="an-tabs"></div><span class="sp"></span>
      <span class="an-tf" id="an-tf" title="Chart candles"></span>
      <button class="btn" data-an="manual">+ Manual order</button></div>
      <div class="an-pb" id="an-tbl"></div></section>`;
  document.body.appendChild(root);
  // one thin top bar and a left menu, as in screen I. They sit in the cockpit shell, so their
  // LIVE / TEST / Auto / STOP / drawer buttons are the cockpit's own (same handlers, same dialogs)
  const shell = q("#ck");
  const top = document.createElement("header");
  top.id = "an-top";
  top.innerHTML = `<div class="an-brand"><i></i>Trap Reversal</div>
    <div class="an-kv"><span>Day pts</span><b id="an-k-pts">--</b></div><div class="an-kv"><span>P&amp;L</span><b id="an-k-pnl">--</b></div>
    <div class="an-kv"><span>Open</span><b id="an-k-open">--</b></div><div class="an-kv"><span>W/L</span><b id="an-k-wl">--</b></div>
    <div class="an-tick" id="an-tick"></div>
    <span class="an-clk" id="an-clk"></span><button class="an-scn" id="an-scn"></button>
    <button class="an-auto" data-ck="auto" id="an-auto"><i></i>Auto</button>
    <div class="an-seg"><button data-ck="live" id="an-live">LIVE</button><button data-ck="test" id="an-test">TEST</button></div>
    <button class="btn" data-report="1">Report</button><button class="btn" data-drawer="settings" title="Settings (S)" aria-label="Settings">⚙</button><button class="btn an-stop" data-ck="stop">STOP</button>`;
  const RAIL = [["desk", "D", "Desk"], ["upcoming", "U", "Setups"], ["futures", "F", "Fut"], ["watch", "W", "Watch"], ["orders", "O", "Orders"],
    ["zones", "Z", "Zones"], ["entry", "E", "Levels"], ["symbols", "Y", "Symbols"], ["scanner", "C", "Scan"], ["pivots", "V", "Pivots"],
    ["tools", "T", "Tools"], ["plan", "P", "Plan"], ["cmd", "K", "Search"]];
  const rail = document.createElement("nav");
  rail.id = "an-rail"; rail.setAttribute("aria-label", "Functions");
  rail.innerHTML = RAIL.map(([k, key, n]) => `<a ${k === "desk" ? 'data-an="desk"' : `data-drawer="${k}"`} data-rk="${k}" title="${n} (${key})"><b>${key}</b>${n}</a>`).join("") +
    `<span class="gap"></span><a data-an="list" title="The rows with filters and selection"><b>L</b>List</a><a data-drawer="settings" data-rk="settings" title="Settings (S)"><b>S</b>Set</a>`;
  shell.appendChild(top); shell.appendChild(rail);
  // the detail panel lives in the cockpit body, which this view hides: it moves under the shell, so
  // the cockpit's own clicks (edit, exit, entry level, zones) still reach it
  shell.appendChild(q("#ck-d"));

  // ── data ──
  // an open trade without a strike row (deleted row, another symbol) takes its price from its live candles
  const open = () => CK.infos().filter((i) => i.stage === "trade").map((i) => {
    if (!(i.ltp > 0)) { const d = cache.get(i.r.k), b = d && d.live && d.bars && d.bars[d.bars.length - 1];
      if (b && b[4] > 0) { i.ltp = b[4]; if (i.entry > 0) { i.rawMove = Math.round((i.buy ? b[4] - i.entry : i.entry - b[4]) * 100) / 100; i.move = lotMove(CK.tradeOf(i), i.rawMove); } } }
    return i;
  });
  const done = () => CK.infos().filter((i) => i.stage === "done");
  const near = () => CK.infos().filter((i) => i.stage === "near").sort((a, b) => Math.abs(a.gap ?? 1e9) - Math.abs(b.gap ?? 1e9));
  const nextOf = (i) => { const n = Math.min((i.hits || 0) + 1, 5), t = i.tg[n - 1]; return t > 0 ? {n, t, away: i.ltp > 0 ? Math.max(0, i.buy ? t - i.ltp : i.ltp - t) : null} : null; };   // 0: price is at / past it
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
  const COL = {S: "#4fc3a1", R: "#e57373", P: "#cfd6df", SL: "#ef5350", E: "#5b9cff", T: "#c9a040", N: "#ffd24a"};
  // design J (AJ, 29 Dec): the scale fits the candles, so they never flatten; a level outside it is a
  // tag on the top or bottom edge with how far it is; one label per price; at most 6 lines
  function draw(el, i, d) {
    const W = el.clientWidth, H = el.clientHeight;
    if (!W || !H) return;
    const bars = (d && d.bars) || [];
    const nx = nextOf(i), sl = slOf(i);
    const prices = bars.flatMap((b) => [b[2], b[3]]);
    if (i.ltp > 0) prices.push(i.ltp);
    if (!prices.length) { el.innerHTML = `<div class="an-wait">${d && d.ok === false ? esc(d.error || "No chart") : "Waiting for live prices…"}</div>`; return; }
    let lo = Math.min(...prices), hi = Math.max(...prices);
    const r0 = (hi - lo) || hi * 0.05 || 1;
    if (i.entry > 0 && i.entry > lo - r0 * 0.35 && i.entry < hi + r0 * 0.35) { lo = Math.min(lo, i.entry); hi = Math.max(hi, i.entry); }
    const mg = (hi - lo) * 0.08 || 1; lo -= mg; hi += mg;
    // the levels: SL, entry, targets already hit, the next target, the strike's pivots
    let L = [];
    if (sl > 0) L.push({k: "SL", p: sl, col: COL.SL, kind: "sl"});
    if (i.entry > 0) L.push({k: "E", p: i.entry, col: COL.E, kind: "e"});
    i.tg.forEach((t, j) => { if (t > 0 && nx && nx.n === j + 1) L.push({k: "T" + (j + 1), p: t, col: COL.N, kind: "next"}); });
    const piv = [];   // design K: the strip under the chart carries the targets; pivots stay off the chart
    void Object.entries((d && d.levels) || {}).filter(([, v]) => v > 0).map(([k, v]) => ({k, p: v, col: k === "P" ? COL.P : k[0] === "R" ? COL.R : COL.S, kind: "piv"}));
    // a pivot on the same price as a trade level is named with it ("T2 · P")
    const same = (a, b) => Math.abs(a - b) <= Math.max(0.06, Math.abs(b) * 0.002);
    for (const pv of piv) { const hit = L.find((l) => same(l.p, pv.p)); if (hit) hit.k += " · " + pv.k; else L.push(pv); }
    // at most 6 lines on the chart: SL, E and the next target first, then the nearest others
    const inR = (l) => l.p >= lo && l.p <= hi;
    const must = L.filter((l) => l.kind === "sl" || l.kind === "e" || l.kind === "next");
    const rest = L.filter((l) => !must.includes(l) && inR(l)).sort((a, b) => Math.abs(a.p - i.ltp) - Math.abs(b.p - i.ltp));
    L = must.concat(rest.slice(0, Math.max(0, 6 - must.filter(inR).length)));
    const above = L.filter((l) => l.p > hi && l.kind !== "piv" && l.kind !== "hit").sort((a, b) => (b.kind === "next") - (a.kind === "next") || a.p - b.p).slice(0, 2);
    const below = L.filter((l) => l.p < lo && l.kind !== "piv" && l.kind !== "hit").sort((a, b) => (b.kind === "next") - (a.kind === "next") || b.p - a.p).slice(0, 2);
    const ax = 62, pad = 8 + (above.length ? 15 * above.length : 0), bot = 4 + (below.length ? 15 * below.length : 0);
    const y = (p) => pad + (hi - p) / (hi - lo) * (H - pad - bot);
    const n = Math.max(bars.length, 30), cw = (W - ax - 8) / n, x = (j) => 4 + j * cw + cw / 2;
    const fx = (p) => (p >= 1000 ? Math.round(p) : p.toFixed(1));
    let s = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg" font-family="Roboto Mono,monospace">`;
    for (let k = 1; k < 4; k++) { const yy = pad + k * (H - pad - bot) / 4; s += `<line x1="0" x2="${W - ax}" y1="${yy}" y2="${yy}" stroke="#181c23"/>`; }
    const used = [];
    for (const l of L.filter(inR).sort((a, b) => (b.kind === "next") - (a.kind === "next") || (b.kind === "sl") - (a.kind === "sl"))) {
      const yy = y(l.p), hl = l.kind === "next";
      s += hl ? `<rect x="0" y="${yy - 1.5}" width="${W - ax}" height="3" fill="${l.col}" opacity=".18"/><line x1="0" x2="${W - ax}" y1="${yy}" y2="${yy}" stroke="${l.col}" stroke-width="1.5"/>`
        : `<line x1="0" x2="${W - ax}" y1="${yy}" y2="${yy}" stroke="${l.col}" ${l.kind === "piv" || l.kind === "hit" ? 'stroke-dasharray="2 4" opacity=".5"' : 'stroke-dasharray="5 3" opacity=".85"'}/>`;
      let ly = yy; while (used.some((u) => Math.abs(u - ly) < 13)) ly += 13;
      if (ly > H - bot - 4) continue;
      used.push(ly);
      const lk = l.kind === "hit" || l.kind === "piv" ? l.k.split(" · ")[0] : l.k;
      if (hl && nx && nx.away !== null) s += `<text x="${W - ax - 6}" y="${yy - 5}" text-anchor="end" fill="${l.col}" font-size="10" font-weight="700">NEXT ${esc(l.k)} · ${nx.away.toFixed(2)} away</text>`;
      s += `<rect x="${W - ax + 2}" y="${ly - 7}" width="${ax - 4}" height="14" rx="2" fill="${l.col}" opacity="${hl ? 0.95 : 0.16}"/><text x="${W - ax + 6}" y="${ly + 3.5}" fill="${hl ? "#1a1200" : l.col}" font-size="10" font-weight="600">${esc(lk)} ${fx(l.p)}</text>`;
    }
    // levels off the scale: a tag on the edge, nearest first, with the distance from the price
    const tagW = Math.min(W - 8, 200);
    const edge = (arr, top) => arr.forEach((l, j) => {
      const yy = top ? 3 + j * 15 : H - (j + 1) * 15, hl = l.kind === "next", dd = i.ltp > 0 ? Math.abs(l.p - i.ltp).toFixed(2) : "-";
      s += `<rect x="${W - tagW - 2}" y="${yy}" width="${tagW}" height="13" rx="2" fill="${l.col}" opacity="${hl ? 0.95 : 0.14}"/><text x="${W - tagW + 3}" y="${yy + 9.5}" fill="${hl ? "#1a1200" : l.col}" font-size="9.5" font-weight="700">${top ? "▲" : "▼"} ${hl ? "NEXT " : ""}${esc(l.k)} ${px(l.p)} · ${dd} away</text>`;
    });
    edge(above, true); edge(below, false);
    bars.forEach((b, j) => {
      const up = b[4] >= b[1], col = up ? "#26c281" : "#ef5350", bw = Math.max(1.2, cw * 0.62);
      s += `<line x1="${x(j)}" x2="${x(j)}" y1="${y(b[2])}" y2="${y(b[3])}" stroke="${col}"/><rect x="${x(j) - bw / 2}" y="${y(Math.max(b[1], b[4]))}" width="${bw}" height="${Math.max(1, Math.abs(y(b[1]) - y(b[4])))}" fill="${col}"/>`;
    });
    const tt = CK.tradeOf(i);
    if (tt && tt.entry_time && bars.length && i.entry > lo && i.entry < hi) {
      // the candle the entry fell in: the last one that started at or before the entry time (a bar's
      // time is its start, so the first bar at / after the entry was the next candle: AJ, 1 Jan)
      const es = String(tt.entry_time).slice(0, 8), hm = (b) => { const t = new Date(b[0] * 1000); return [t.getHours(), t.getMinutes(), t.getSeconds()].map((x) => String(x).padStart(2, "0")).join(":"); };
      let j = -1; bars.forEach((b, k) => { if (hm(b) <= es) j = k; });
      if (j >= 0) { const xx = x(j), yy = y(i.entry), dn = i.buy ? 9 : -9; s += `<path d="M${xx - 5} ${yy + dn} L${xx} ${yy} L${xx + 5} ${yy + dn}Z" fill="${i.buy ? "#26c281" : "#b388ff"}"/>`; }
    }
    if (d && /^history|pending/.test(String(d.history || "")) && bars.length < 12)
      s += `<text x="8" y="${pad + 6}" fill="#5d6570" font-size="10" font-family="Inter Tight,sans-serif">${d.history === "pending" ? "morning candles loading…" : "morning candles not loaded yet: asked again in a minute"}</text>` +
        // the reason on the chart itself, not only in the chip's tooltip (AJ, 1 Jan: all Crude charts blank)
        (d.history === "pending" ? "" : `<text x="8" y="${pad + 20}" fill="#8a6d3b" font-size="9.5" font-family="Inter Tight,sans-serif">${esc(String(d.history).replace(/^history:\s*/, "").slice(0, 90))}</text>`);
    const last = i.ltp > 0 ? i.ltp : (bars.length ? bars[bars.length - 1][4] : 0);
    if (last > 0) { const ly = y(last);
      s += `<line x1="0" x2="${W - ax}" y1="${ly}" y2="${ly}" stroke="#e9edf2" stroke-dasharray="1 3" opacity=".5"/><rect x="${W - ax + 2}" y="${ly - 8}" width="${ax - 4}" height="16" rx="2" fill="#e9edf2"/><text x="${W - ax + 6}" y="${ly + 4}" fill="#0b0d10" font-size="10.5" font-weight="700">${last >= 1000 ? last.toFixed(1) : last.toFixed(2)}</text>`; }
    el.innerHTML = s + "</svg>";
  }

  // ── paint ──
  const symOf = (i) => i.sym || (CK.allOn() ? "" : ((S || {}).controls || {}).symbol || "");
  const tag = (i) => `<span class="tag ${i.buy ? "buy" : "sell"}">${i.buy ? "BUY" : "SELL"}</span>`;
  const tfs = (i) => `${i.is15 ? '<span class="tag tf">15M</span>' : ""}${i.is1h ? '<span class="tag tf">1H</span>' : ""}`;
  let selK = "";
  function chartCard(i) {
    const nx = nextOf(i), sa = slAway(i), d = cache.get(i.r.k) || {};
    const off = d.ok && !d.live ? `<span class="an-off" title="No live price now: the chart waits for the feed">feed off</span>`
      : d.ok && /^history/.test(String(d.history || "")) ? `<span class="an-off" title="${esc(d.history)}">no morning candles</span>` : "";
    return `<section class="an-pane an-ch${i.r.k === selK ? " sel" : ""}" data-k="${esc(i.r.k)}">
      <div class="an-ph" data-sel="${esc(i.r.k)}"><b>${esc(CK.nameOf(i))}</b><span class="mu">${esc(symOf(i))}</span>${tag(i)}${tfs(i)}${off}<span class="sp"></span><b class="mono ${cls(i.move)}">${i.move === null ? "-" : sg(i.move)}</b></div>
      <div class="an-chips"><small>LTP <b class="mono">${px(i.ltp)}</b></small>
        ${nx ? `<span class="an-nt">Next T${nx.n} <b class="mono pv">${px(nx.t)} ·</b> <b class="mono">${nx.away === null ? "-" : nx.away.toFixed(2)}</b><span class="aw"> away</span></span>` : `<span class="an-nt">All targets hit</span>`}
        <span class="an-sl">SL <b class="mono">${px(slOf(i))}</b><b class="mono sd"> · ${sa === null ? "-" : sa.toFixed(2)}</b></span></div>
      <div class="an-cv"></div>${strip(i)}</section>`;
  }
  // SL → E → T1…T5 with the price dot: where the trade stands, targets hit in green, the next in yellow
  function strip(i) {
    const sl = slOf(i), tg = i.tg.filter((t) => t > 0), nx = nextOf(i);
    const pts = [sl, i.entry, ...tg].filter((p) => p > 0);
    if (pts.length < 3 || !(i.entry > 0)) return `<div class="an-strip"></div>`;
    const lo = Math.min(...pts), hi = Math.max(...pts), w = (hi - lo) || 1;
    const pc = (p) => Math.max(0, Math.min(100, (i.buy ? p - lo : hi - p) / w * 100));
    const at = i.ltp > 0 ? pc(i.ltp) : pc(i.entry), e = pc(i.entry), a = Math.min(e, at), z = Math.max(e, at);
    const mk = [["SL", sl, "sl"], ["E", i.entry, "e"], ...i.tg.map((t, j) => ["T" + (j + 1), t, j < i.hits ? "h" : nx && nx.n === j + 1 ? "n" : ""])].filter(([, p]) => p > 0);
    return `<div class="an-strip" title="SL ${px(sl)} · entry ${px(i.entry)} · ${i.tg.map((t, j) => `T${j + 1} ${px(t)}`).join(" · ")}"><i class="ln"></i><i class="fill ${(i.move || 0) >= 0 ? "up" : "dn"}" style="left:${a.toFixed(1)}%;width:${(z - a).toFixed(1)}%"></i>` +
      mk.map(([k, p, c]) => `<i class="mk ${c}" style="left:${pc(p).toFixed(1)}%"></i><span class="lb ${c}" style="left:${pc(p).toFixed(1)}%">${k}</span>`).join("") +
      `<i class="dot" style="left:${at.toFixed(1)}%"></i></div>`;
  }
  // the chips row never spills: the prices drop out first, then the word "away"
  function fitChips(c) {
    for (const ch of c.querySelectorAll(".an-chips, .an-ph")) {
      ch.classList.remove("t1", "t2", "t3");
      for (const k of ["t1", "t2", "t3"]) { if (ch.scrollWidth <= ch.clientWidth + 1) break; ch.classList.add(k); }
    }
  }
  // next setups: every symbol's setups that have not triggered (the Upcoming list), closest first
  function setupRows() {
    const up = typeof UP !== "undefined" && UP.data ? upRows() : [];
    if (up.length) return up.filter((r) => r.entry > 0).sort((a, b) => Math.abs(a.dist_pct ?? 1e9) - Math.abs(b.dist_pct ?? 1e9)).slice(0, 14).map((r) => ({
      name: `${r.strike} ${r.type}`, sym: r.label || r.symbol, buy: r.side !== "SELL", at: r.level || "-", entry: r.entry, ltp: r.ltp,
      dist: r.dist_pct, st: (typeof UP_STAGE !== "undefined" && UP_STAGE[r.stage] ? UP_STAGE[r.stage][0] : r.stage || ""), k: ""}));
    return near().slice(0, 14).map((i) => ({name: CK.nameOf(i), sym: symOf(i), buy: i.buy, at: "-", entry: i.entry, ltp: i.ltp, dist: i.gap, st: i.v["5M State"] || "", k: i.r.k}));
  }
  function setupsCard() {
    const ns = setupRows();
    return `<section class="an-pane an-su"><div class="an-ph"><b>Next setups</b><span class="mu">closest first</span><span class="sp"></span><button class="btn" data-drawer="upcoming" title="Every setup (U)">All</button></div>
      <div class="an-pb">${ns.length ? `<table class="an-t"><tr><th>Contract</th><th class="c2">Side</th><th>At</th><th class="n c5">Entry</th><th class="n">LTP</th><th class="n">Dist</th><th class="c4">Stage</th></tr>${ns.map((r) => `<tr ${r.k ? `data-sel="${esc(r.k)}"` : 'data-drawer="upcoming"'}><td><b>${esc(r.name)}</b> <span class="mu">${esc(r.sym)}</span></td><td class="c2"><span class="tag ${r.buy ? "buy" : "sell"}">${r.buy ? "BUY" : "SELL"}</span></td><td>${esc(r.at)}</td><td class="n c5">${px(r.entry)}</td><td class="n">${px(r.ltp)}</td><td class="n">${r.dist === null || r.dist === undefined ? "-" : Math.abs(r.dist).toFixed(1) + "%"}</td><td class="mu c4">${esc(String(r.st).replace(/^[^\w]+/u, ""))}</td></tr>`).join("")}</table>`
        : `<div class="an-empty">No setup waiting right now.</div>`}</div></section>`;
  }
  function paintGrid() {
    const os = open().sort((a, b) => (b.move || 0) - (a.move || 0)).slice(0, 11);
    const cells = os.length + 1, cols = cells <= 6 ? 3 : 4, rows = Math.ceil(cells / cols);
    const g = q("#an-grid");
    const sig = os.map((i) => i.r.k).join(",") + "|" + tf;
    if (g._sig !== sig) {
      g._sig = sig;
      g.style.setProperty("--rows", rows); g.style.setProperty("--cols", cols);
      g.style.setProperty("--su", cols * rows - cells + 1);     // the setups pane takes the rest of its row
      g.innerHTML = (os.length ? os.map(chartCard).join("") : `<section class="an-pane an-none"><div class="an-empty"><b>No open trade</b><span>Charts show here when a trade opens. ${(S || {}).feed_running ? "The live scanner is running." : `<button class="btn go" data-ck="startall">▶ Start live scanner</button>`}</span></div></section>`) + setupsCard();
      g.querySelectorAll(".an-cv").forEach((el) => { const ro = new ResizeObserver(() => { const i = open().find((x) => x.r.k === el.parentNode.dataset.k); if (i) { draw(el, i, cache.get(i.r.k)); fitChips(el.parentNode); } }); ro.observe(el); });
    } else {
      // refresh numbers and the setups list in place
      for (const i of os) {
        const c = g.querySelector(`.an-ch[data-k="${CSS.escape(i.r.k)}"]`); if (!c) continue;
        c.classList.toggle("sel", i.r.k === selK);
        const tmp = document.createElement("div"); tmp.innerHTML = chartCard(i);
        const ph = tmp.querySelector(".an-ph"), ch = tmp.querySelector(".an-chips"), st = tmp.querySelector(".an-strip"), st0 = c.querySelector(".an-strip");
        if (st && st0 && st0.innerHTML !== st.innerHTML) st0.outerHTML = st.outerHTML;
        let ch2 = false;
        if (c.querySelector(".an-ph").innerHTML !== ph.innerHTML) { c.querySelector(".an-ph").innerHTML = ph.innerHTML; ch2 = true; }
        if (c.querySelector(".an-chips").innerHTML !== ch.innerHTML) { c.querySelector(".an-chips").innerHTML = ch.innerHTML; ch2 = true; }
        if (ch2) fitChips(c);
      }
      const su = g.querySelector(".an-su"), t2 = document.createElement("div"); t2.innerHTML = setupsCard();
      if (su && su.innerHTML !== t2.firstElementChild.innerHTML) su.innerHTML = t2.firstElementChild.innerHTML;
    }
    for (const i of os) { const c = g.querySelector(`.an-ch[data-k="${CSS.escape(i.r.k)}"]`); if (c) draw(c.querySelector(".an-cv"), i, cache.get(i.r.k)); }
    return os;
  }
  // lots booked: "2 of 5 lots booked" in the signal, else one lot per target hit
  // (the trade record's own count first: lots - lots open, AJ 1 Jan: 0/5 shown with T1 booked)
  const lotsOf = (i) => { const t = CK.tradeOf(i); if (t && t.status === "OPEN" && Number(t.lots) > 1) return [Number(t.lots) - (Number(t.lots_open) || 0), Number(t.lots)];
    const m = /(\d+)\s*of\s*(\d+)\s*lots/i.exec(String(i.v.Signal || "")); return m ? [+m[1], +m[2]] : [Math.min(i.hits || 0, 5), 5]; };
  const lotsBar = ([a, n]) => `<span class="an-lots">${Array.from({length: n}, (_, j) => `<i class="${j < a ? "on" : ""}"></i>`).join("")}</span> <span class="mu mono">${a}/${n}</span>`;
  function paintTable() {
    const nOrd = (((S || {}).orders || {}).positions || []).length, F = (typeof PLAT !== "undefined" && PLAT.data && PLAT.data.futures) || null;
    const tabs = [["pos", "Positions", open().length], ["closed", "Closed", day().closed.length], ["orders", "Orders", nOrd], ["futures", "Futures", F ? (F.rows || []).filter((r) => r.stage === "trade" || r.open).length : ""]];
    const th = tabs.map(([k, n, c]) => `<a class="${tab === k ? "a" : ""}" data-antab="${k}">${n}${c !== "" ? `<em>${c}</em>` : ""}</a>`).join("");
    if (q("#an-tabs").innerHTML !== th) q("#an-tabs").innerHTML = th;
    const tfh = TF.map((m) => `<button class="${tf === m ? "a" : ""}" data-tf="${m}">${m}m</button>`).join("");
    if (q("#an-tf").innerHTML !== tfh) q("#an-tf").innerHTML = tfh;
    let h;
    if (tab === "closed") {
      // every closed trade of the day from the trade files (a strike can close more than once)
      const cs = day().closed.sort((a, b) => String(b.t.exit_time || "").localeCompare(String(a.t.exit_time || "")));
      h = cs.length ? `<table class="an-t"><tr><th>Contract</th><th>Side</th><th class="n">Entry</th><th class="n">Exit</th><th class="n">Time</th><th>Result</th><th class="n">Points</th></tr>${cs.map(({t, p}) => {
        const buy = t.side !== "SELL";
        return `<tr><td><b>${esc(t.inst === "FUT" ? `${t.strike} FUT` : `${parseFloat(t.strike)} ${t.type}`)}</b> <span class="mu">${esc(t.sym || "")}</span></td><td><span class="tag ${buy ? "buy" : "sell"}">${buy ? "BUY" : "SELL"}</span> <span class="tag tf">${esc(t.tf || "15M")}</span></td><td class="n">${px(t.entry)}</td><td class="n">${px(t.exit)}</td><td class="n mu">${esc(String(t.entry_time || "").slice(0, 5))} → ${esc(String(t.exit_time || "").slice(0, 5))}</td><td>${esc(t.reason || t.kind || "Closed")}</td><td class="n ${cls(p)}"><b>${sg(p)}</b></td></tr>`; }).join("")}</table>`
        : `<div class="an-empty">No closed trade today.</div>`;
    } else if (false) {
      const ds = done();
      h = ds.length ? `<table class="an-t"><tr><th>Contract</th><th>Side</th><th class="n">Entry</th><th class="n">Exit</th><th class="n">Time</th><th>Result</th><th class="n">Points</th></tr>${ds.map((i) => { const t = CK.tradeOf(i) || {}, p = ptsOf(i);
        return `<tr data-sel="${esc(i.r.k)}"><td><b>${esc(CK.nameOf(i))}</b> <span class="mu">${esc(symOf(i))}</span></td><td>${tag(i)} ${tfs(i)}</td><td class="n">${px(t.entry || i.entry)}</td><td class="n">${px(t.exit || i.ltp)}</td><td class="n mu">${esc(String(t.entry_time || "").slice(0, 5))} → ${esc(String(t.exit_time || "").slice(0, 5))}</td><td>${esc(t.reason || String(i.status).replace(/^[^\w]+/u, "") || "Closed")}</td><td class="n ${cls(p)}"><b>${sg(p)}</b></td></tr>`; }).join("")}</table>`
        : `<div class="an-empty">No closed trade today.</div>`;
    } else {
      const os = open();
      h = os.length ? `<table class="an-t"><tr><th>Contract</th><th>Side</th><th class="n c2">Entry time</th><th class="n">Entry</th><th class="n">LTP</th><th class="n c6">SL</th><th class="n">To SL</th><th class="n">Next target · away</th><th class="c3">Lots</th><th class="n">Points</th><th></th></tr>${os.map((i) => {
        const t = CK.tradeOf(i) || {}, nx = nextOf(i), sa = slAway(i), pos = CK.posOf(i);
        return `<tr data-sel="${esc(i.r.k)}" class="${i.r.k === selK ? "sel" : ""}"><td><b>${esc(CK.nameOf(i))}</b> <span class="mu">${esc(symOf(i))}</span></td><td>${tag(i)} ${tfs(i)}</td>
          <td class="n mu c2">${esc(String(t.entry_time || "").slice(0, 8)) || "-"}</td><td class="n">${px(i.entry)}</td><td class="n"><b>${px(i.ltp)}</b></td><td class="n dn c6">${px(slOf(i))}</td><td class="n">${sa === null ? "-" : sa.toFixed(2)}</td>
          <td class="n an-y">${nx ? `<b>T${nx.n} ${px(nx.t)}</b> <span class="mu">·</span> ${nx.away === null ? "-" : nx.away.toFixed(2)} away` : "all hit"}</td>
          <td class="c3">${lotsBar(lotsOf(i))}</td><td class="n ${cls(i.move)}"><b>${i.move === null ? "-" : sg(i.move)}</b></td>
          <td class="an-act">${pos ? `<button class="btn" data-ck="edit" data-id="${esc(pos.id)}">Edit</button><button class="btn an-dz" data-ck="exit" data-id="${esc(pos.id)}">Exit</button>`
            : `<button class="btn" data-sel="${esc(i.r.k)}" title="Levels, manual order and delete">Edit</button><button class="btn an-dz" disabled title="No broker order for this trade: the engine closes it at SL, target or square-off">Exit</button>`}</td></tr>`; }).join("")}</table>`
        : `<div class="an-empty">No open trade.</div>`;
    }
    const el = q("#an-tbl"); if (el._h !== h) { el._h = h; el.innerHTML = h; }
  }
  function curveSVG(pts, W, H) {
    if (pts.length < 2) return "";
    const lo = Math.min(0, ...pts), hi = Math.max(0, ...pts), r = (hi - lo) || 1;
    const p = pts.map((v, j) => `${(j / (pts.length - 1) * W).toFixed(1)},${(H - 4 - (v - lo) / r * (H - 8)).toFixed(1)}`).join(" ");
    const last = pts[pts.length - 1], col = last >= 0 ? "#26c281" : "#ef5350";
    return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><polygon points="0,${H} ${p} ${W},${H}" fill="${col}" opacity=".08"/><polyline points="${p}" fill="none" stroke="${col}" stroke-width="1.6" vector-effect="non-scaling-stroke"/></svg>`;
  }
  // Today: from the live rows. 7D / 30D: from the trade report (every symbol's trade files)
  let per = CK.store.get("an_per", "today");
  const rep = {};          // days -> {at, r}
  async function pullRep(days) {
    const c = rep[days]; if (c && Date.now() - c.at < 60000) return;
    rep[days] = {at: Date.now(), r: (c || {}).r};
    try { const r = await fetch(`/api/report?days=${days}`, {cache: "no-store"}).then((x) => x.json()); if (r && r.ok) { rep[days] = {at: Date.now(), r}; paintPerf(); } } catch (e) { /* next round */ }
  }
  // today's figures, one source everywhere: each engine's trade file (today_trades, the same
  // trades its Day points add up: every closed trade and every open one at its live price), every
  // shown symbol in ALL plus the futures watchlist's trades. The rows are not added up: a strike
  // that trades again after an exit has one row but several trades.
  function recs() {
    const out = [], push = (ts, sym, mkt) => { for (const t of ts || []) out.push(Object.assign({}, t, {sym, mkt})); };
    if (CK.allOn() && typeof PLAT !== "undefined" && PLAT.data) {
      for (const m of PLAT.data.markets || []) if (m.up !== false) push(m.today_trades, m.label || m.symbol, m);
      for (const f of ((PLAT.data.futures || {}).rows || [])) push((f.trades || []).map((t) => Object.assign({inst: "FUT", type: "FUT", strike: f.symbol, tf: "FUT"}, t)), "FUTURES", null);
    } else push((S || {}).today_trades, ((S || {}).controls || {}).symbol || "", null);
    return out;
  }
  function day() {
    const os = open(), ds = done(), rs0 = recs();
    const closed = rs0.filter((t) => t.status === "CLOSED").map((t) => ({t, p: Number(t.pts) || 0}));
    const opened = rs0.filter((t) => t.status === "OPEN");
    const openPts = opened.reduce((a, t) => a + (Number(t.pts) || 0), 0);
    const total = Math.round((closed.reduce((a, c) => a + c.p, 0) + openPts) * 100) / 100;
    return {os, ds, rs: rs0, closed, opened, openPts, total, wins: closed.filter((c) => c.p > 0), losses: closed.filter((c) => c.p < 0)};
  }
  const sumM = (f) => (CK.allOn() && PLAT.data ? (PLAT.data.markets || []).reduce((a, m) => a + (Number(f(m)) || 0), 0) : Number(f(S)) || 0);
  function paintPerf() {
    const bars = (rows) => { const mx = Math.max(1, ...rows.map(([, v]) => Math.abs(v)));
      return rows.map(([n, v]) => `<div class="an-hb"><span>${esc(n)}</span><span class="bar"><i style="width:${Math.max(1, Math.abs(v) / mx * 100).toFixed(1)}%" class="${v < 0 ? "dn" : "up"}"></i></span><b class="mono ${cls(v)}">${sg(v, 1)}</b></div>`).join("") || `<div class="an-empty sm">No trades yet</div>`; };
    const seg = `<div class="an-seg">${[["today", "Today"], ["7", "7D"], ["30", "30D"]].map(([k, n]) => `<button class="${per === k ? "a" : ""}" data-per="${k}">${n}</button>`).join("")}</div>`;
    let kp, curve, bySym, bySet, closed, nClosed;
    if (per === "today") {
      const D = day(), os = D.os;
      const wins = D.wins.map((c) => c.p), losses = D.losses.map((c) => c.p), n = D.closed.length;
      const pnl = sumM((x) => ((x || {}).orders || {}).pnl_rs);
      // TEST with no simulated order: "trades" counts the forward-test trades, which no daily
      // limit stops (max trades per day is for broker orders), so they leave nothing to count down
      const testOnly = ((S || {}).orders || {}).source === "TEST_TRADES";
      const made = sumM((x) => ((x || {}).orders || {}).trades), mx = sumM((x) => ((x || {}).orders || {}).max_trades);
      const risk = os.reduce((a, i) => { const sl = slOf(i); return sl > 0 && i.ltp > 0 ? a + (i.buy ? sl - i.ltp : i.ltp - sl) : a; }, 0);
      kp = [["Points", sg(D.total), cls(D.total)], ["P&L", rs(pnl), cls(pnl)], ["Win rate", n ? Math.round(wins.length / n * 100) + "%" : "-", ""],
        ["Avg win / loss", `${wins.length ? sg(wins.reduce((a, b) => a + b, 0) / wins.length, 1) : "-"} / ${losses.length ? sg(losses.reduce((a, b) => a + b, 0) / losses.length, 1) : "-"}`, ""],
        ["Open risk to SL", os.length ? sg(risk, 1) : "-", risk < 0 ? "dn" : ""], ["Trades left", CK.allOn() ? "-" : testOnly ? "no limit (TEST)" : mx ? `${Math.max(0, mx - made)} / ${mx}` : "no limit", ""]];
      // points curve: closed trades in exit order, then the open trades' running points
      // points curve: the day in time order, each closed trade at its exit, then the open trades now
      const seq = D.closed.map((c) => [String(c.t.exit_time || c.t.entry_time || ""), c.p]).sort((a, b) => a[0].localeCompare(b[0]));
      curve = [0]; for (const [, p] of seq) curve.push(curve[curve.length - 1] + p); curve.push(curve[curve.length - 1] + D.openPts);
      const by = (f) => { const m = new Map(); for (const t of D.rs) { const k = f(t); m.set(k, (m.get(k) || 0) + (Number(t.pts) || 0)); } return [...m].sort((a, b) => b[1] - a[1]); };
      bySym = by((t) => t.sym || "-");
      bySet = by((t) => `${t.side === "SELL" ? "SELL" : "BUY"} ${t.tf || "15M"}`);
      nClosed = n;
      closed = D.closed.map((c) => ({k: "", name: c.t.inst === "FUT" ? `${c.t.strike} FUT` : `${parseFloat(c.t.strike)} ${c.t.type}`, buy: c.t.side !== "SELL", sym: c.t.sym, et: c.t.entry_time, xt: c.t.exit_time, why: c.t.kind || "", p: c.p}))
        .sort((a, b) => String(b.xt || "").localeCompare(String(a.xt || "")));
    } else {
      pullRep(per);
      const r = (rep[per] || {}).r;
      if (!r) { const el = q("#an-perf"), h = `<div class="an-ph"><b>Performance</b><span class="sp"></span>${seg}</div><div class="an-empty">Loading the ${per}-day report…</div>`; if (el._h !== h) { el._h = h; el.innerHTML = h; } return; }
      const k = r.kpis || {};
      kp = [["Points", sg(k.total_pts), cls(k.total_pts)], ["Profit factor", k.profit_factor ? Number(k.profit_factor).toFixed(2) : "-", ""], ["Win rate", k.closed ? Math.round(k.win_rate) + "%" : "-", ""],
        ["Avg win / loss", `${k.avg_win ? sg(k.avg_win, 1) : "-"} / ${k.avg_loss ? sg(k.avg_loss, 1) : "-"}`, ""], ["Max drawdown", k.closed ? sg(k.max_drawdown, 1) : "-", k.max_drawdown < 0 ? "dn" : ""], ["Green days", `${k.green_days || 0} / ${k.days || 0}`, ""]];
      curve = [0, ...(r.equity || []).map((e) => e.pts)];
      bySym = (r.by_symbol || []).map((x) => [x.symbol, x.total_pts]).sort((a, b) => b[1] - a[1]);
      bySet = (r.by_setup || []).map((x) => [`${x.side} ${x.tf}`, x.total_pts]).sort((a, b) => b[1] - a[1]);
      const ts = (r.trades || []).filter((t) => t.status === "CLOSED");
      nClosed = k.closed || ts.length;
      closed = ts.slice(0, 40).map((t) => ({k: "", name: t.inst === "FUT" ? `${t.symbol} FUT` : `${t.strike} ${t.type}`, buy: t.side !== "SELL", sym: `${t.symbol} · ${String(t.date || "").slice(5)}`, et: t.entry_time, xt: t.exit_time, why: t.kind || "", p: t.pts}));
    }
    const h = `<div class="an-ph"><b>Performance</b><span class="sp"></span>${seg}</div>
      <div class="an-pb">
      <div class="an-kp">${kp.map(([n, v, c]) => `<div><span>${n}</span><b class="${c}">${esc(v)}</b></div>`).join("")}</div>
      <div class="an-sh">Points curve</div><div class="an-curve">${curveSVG(curve, 300, 90)}</div>
      <div class="an-sh">By symbol</div>${bars(bySym)}
      <div class="an-sh" title="Side and timeframe of each trade">By setup</div>${bars(bySet)}
      <div class="an-sh">Closed <span class="mu">${nClosed}</span></div>${closed.map((c) =>
        `<div class="an-cl" ${c.k ? `data-sel="${esc(c.k)}"` : ""}><div><b>${esc(c.name)}</b> <span class="tag ${c.buy ? "buy" : "sell"}">${c.buy ? "BUY" : "SELL"}</span><small>${esc(c.sym)}${c.sym ? " · " : ""}${esc(String(c.et || "").slice(0, 5))}→${esc(String(c.xt || "").slice(0, 5))}${c.why ? " · " + esc(c.why.replace(/^Target /, "T")) : ""}</small></div><b class="mono ${cls(c.p)}">${sg(c.p)}</b></div>`).join("") || `<div class="an-empty sm">No closed trade</div>`}
      </div>`;
    const el = q("#an-perf"); if (el._h !== h) { el._h = h; el.innerHTML = h; }
  }
  const rs = (x) => (x < 0 ? "−₹" : "₹") + Math.abs(Math.round(Number(x) || 0)).toLocaleString("en-IN");
  // the top bar: day figures, every symbol's index price (click to switch), feed, scanners, mode
  function paintTop() {
    const set = (id, v, c) => { const e = q("#" + id); if (e.textContent !== v) e.textContent = v; if (c !== undefined) e.className = c; };
    const D = day(), pts = D.total, pnl = sumM((x) => ((x || {}).orders || {}).pnl_rs);
    set("an-k-pts", sg(pts), "mono " + cls(pts)); set("an-k-pnl", rs(pnl), "mono " + cls(pnl));
    set("an-k-open", String(open().length), "mono");
    set("an-k-wl", `${D.wins.length}/${D.losses.length}`, "mono");
    const ms = (typeof PLAT !== "undefined" && PLAT.data && PLAT.data.markets) || [];
    const all = CK.allOn();
    const items = (ms.length ? ms.filter((m) => m.enabled !== false) : [{self: true, label: ((S || {}).controls || {}).symbol || "NIFTY", spot: S.spot || {}}])
      .map((m) => `<a class="${m.self && !all ? "on" : ""}${m.up === false ? " down" : ""}" data-mk="${esc(m.self ? "self" : m.url || "")}" title="${m.self ? `Only ${esc(m.label || m.symbol)}` : `Open ${esc(m.label || m.symbol)}`}"><b>${esc(m.label || m.symbol)}</b><em>${(m.spot || {}).price > 0 ? Number(m.spot.price).toLocaleString("en-IN", {minimumFractionDigits: 2, maximumFractionDigits: 2}) : "-"}</em></a>`).join("") +
      (ms.length > 1 ? `<a class="${all ? "on" : ""}" data-mk="all" title="Every symbol together"><b>ALL</b></a>` : "") + `<a data-drawer="symbols" title="Add or switch off symbols"><b>＋</b></a>`;
    const tk = q("#an-tick"); if (tk._h !== items) { tk._h = items; tk.innerHTML = items; }
    // an index that does not fit is left out whole, never cut in half
    tk.querySelectorAll("a").forEach((a) => (a.style.display = ""));
    const lim = tk.getBoundingClientRect().right, as = [...tk.querySelectorAll("a[data-mk]:not([data-mk=all])")];
    for (let j = as.length - 1; j > 0 && tk.scrollWidth > tk.clientWidth + 1; j--) if (!as[j].classList.contains("on")) as[j].style.display = "none";
    void lim;
    const live = S.feed_running && S.market_open;
    set("an-clk", `${live ? "LIVE" : S.feed_running ? "CLOSED" : "OFF"} ${S.now || ""}`, "an-clk " + (live ? "on" : "off"));
    const en = ms.length ? ms.filter((m) => m.enabled !== false) : [{feed_running: S.feed_running}];
    const run = en.filter((m) => m.feed_running).length, sc = q("#an-scn");
    const h = `<i class="${run === en.length ? "on" : run ? "part" : ""}"></i>Scanner ${run}/${en.length}${run < en.length ? " · Start" : ""}`;
    if (sc.innerHTML !== h) sc.innerHTML = h;
    if (run < en.length) { sc.dataset.ck = "startall"; delete sc.dataset.drawer; sc.title = "Start the live scanner on every symbol"; } else { sc.dataset.drawer = "scanner"; delete sc.dataset.ck; sc.title = "Scanner (C)"; }
    const o = S.orders || {};
    q("#an-auto").classList.toggle("on", !!o.auto); q("#an-auto").setAttribute("aria-pressed", o.auto ? "true" : "false");
    q("#an-live").className = o.test_mode ? "" : "a"; q("#an-test").className = o.test_mode ? "t" : "";
    // the left menu marks the open drawer
    const dk = (q("#ck-drw") && !q("#ck-drw").hidden && q("#ck-keys .a")) ? q("#ck-keys .a").dataset.drawer : "desk";
    rail.querySelectorAll("a[data-rk]").forEach((a) => a.classList.toggle("a", a.dataset.rk === dk));
    // the cockpit's watch warning (open trades with the scanner off, data missing from a symbol)
    const w = q("#ck-warn"), aw = q("#an-warn");
    const wh = w ? w.innerHTML : "";
    if (aw._h !== wh) { aw._h = wh; aw.innerHTML = wh; aw.hidden = !wh.trim(); root.classList.toggle("warn", !!wh.trim()); }
  }

  let shown = [];
  function paint() {
    if (!S) return;
    paintTop(); shown = paintGrid(); paintTable(); paintPerf();
  }
  const prev = window.cockpitRender;
  window.cockpitRender = function (s) { prev(s); paint(); };
  setInterval(() => { if (shown.length) pull(shown.map(keyOf)).then(() => { for (const i of shown) { const el = q(`.an-ch[data-k="${CSS.escape(i.r.k)}"] .an-cv`); if (el) draw(el, i, cache.get(i.r.k)); } }); }, 2000);
  // the setups and the symbols' prices stay current while the desk is open
  setInterval(() => { if (typeof upPoll === "function") upPoll(); }, 5000);
  setInterval(() => { if (typeof platPoll === "function") platPoll(); }, 4000);
  setTimeout(() => { if (typeof upPoll === "function") upPoll(); }, 600);

  // ── clicks ──
  const pick = (k) => { selK = k; CK.select(k); };
  function onClick(e) {
    const c = (s) => e.target.closest(s);
    let b;
    if ((b = c("[data-an]"))) {
      const k = b.dataset.an;
      if (k === "list") { CK.store.set("desk", "list"); location.reload(); }
      if (k === "desk") { CK.closeDrawer(); CK.closeDetail(); }
      if (k === "manual") { CK.openDrawer("orders"); setTimeout(() => { const m = document.getElementById("mo-contract"); if (m) m.focus(); }, 50); }
      return true;
    }
    if ((b = c("[data-mk]"))) {
      const k = b.dataset.mk, sw = document.getElementById("mkt-switch");
      const a = sw && (k === "all" ? sw.querySelector("a[data-all]") : k === "self" ? sw.querySelector("a[data-self]") : sw.querySelector(`a[data-url="${CSS.escape(k)}"]`));
      if (a) a.click(); else if (k && k !== "self" && k !== "all") location.href = k;
      return true;
    }
    if ((b = c("[data-per]"))) { per = b.dataset.per; CK.store.set("an_per", per); paintPerf(); return true; }
    return false;
  }
  rail.addEventListener("click", (e) => { onClick(e); });
  top.addEventListener("click", (e) => { onClick(e); });
  root.addEventListener("click", (e) => {
    const c = (s) => e.target.closest(s);
    let b;
    if (onClick(e)) return;
    if ((b = c("[data-ck]")) || c("[data-drawer]") || c("[data-report]")) {
      // the cockpit's own handlers live on its shell: hand the click over
      const x = c("[data-ck]") || c("[data-drawer]");
      if (x && x.dataset.ck && (x.dataset.ck === "edit" || x.dataset.ck === "exit")) { const y = document.querySelector(`#po-body [data-${x.dataset.ck}="${CSS.escape(x.dataset.id)}"]`); if (y) y.click(); return; }
      if (x && x.dataset.ck === "startall") { act("/api/start", {}, "Starting the live scanner on every symbol…"); return; }
      if (x && x.dataset.drawer) { CK.openDrawer(x.dataset.drawer); return; }
      if (c("[data-report]")) return;          // report.js opens it from any [data-report]
    }
    if ((b = c("[data-antab]"))) { const k = b.dataset.antab; if (k === "orders" || k === "futures") { CK.openDrawer(k); return; } tab = k; paint(); return; }
    if ((b = c("[data-tf]"))) { tf = +b.dataset.tf; CK.store.set("an_tf", tf); cache.clear(); paint(); pull(shown.map(keyOf)).then(paint); return; }
    if ((b = c("[data-sel]"))) { pick(b.dataset.sel); paint(); return; }
  });
  // the detail panel closes on Esc (its own handler) or a click on the desk outside it
  document.addEventListener("click", (e) => {
    const d = q("#ck-d");
    if (d && d.classList.contains("open") && !e.target.closest("#ck-d") && !e.target.closest("[data-sel]") && !e.target.closest(".modal") && !e.target.closest(".ck-drw") && e.target.closest("#an")) { CK.closeDetail(); selK = ""; paint(); }
  });
})();
