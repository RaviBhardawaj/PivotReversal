// Cockpit view (AJ, 28 Dec): one screen built around "what do I do now?".
// Left: every strike as a row, grouped Act on (open trades) / Get ready (near entry or a setup
// forming) / Watching / Done today. Right: the picked row's levels, ticket, entry level and strike
// zones. Bottom: keys that open every other part of the dashboard in a drawer (the same sections
// and buttons as before, moved, so every function keeps working). Looks and layout only: it reads
// /api/state through glass.js and acts through the same buttons and endpoints.
"use strict";
(function () {
  const store = {
    get(k, d) { try { const v = localStorage.getItem("ck_" + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem("ck_" + k, JSON.stringify(v)); } catch (e) { /* storage off: this visit only */ } },
  };
  const q = (sel, root = document) => root.querySelector(sel);

  // Classic view stays one click away
  if (store.get("view", "cockpit") === "classic") {
    const b = document.createElement("button");
    b.className = "btn ck-back"; b.textContent = "◧ Cockpit view";
    b.addEventListener("click", () => { store.set("view", "cockpit"); location.reload(); });
    document.body.appendChild(b);
    return;
  }
  document.body.classList.add("ck");

  const wrap = q(".wrap");
  const holder = document.createElement("div"); holder.id = "ck-hold"; holder.hidden = true;
  const sg = (x, d = 2) => { x = Number(x) || 0; return (x > 0 ? "+" : x < 0 ? "−" : "") + Math.abs(x).toLocaleString("en-IN", {minimumFractionDigits: d, maximumFractionDigits: d}); };
  const cls = (x) => (x > 0 ? "up" : x < 0 ? "dn" : "");
  const rs = (x) => (x < 0 ? "−₹" : "₹") + Math.abs(Math.round(Number(x) || 0)).toLocaleString("en-IN");
  const px = (v) => (v > 0 ? Number(v).toLocaleString("en-IN", {minimumFractionDigits: 2, maximumFractionDigits: 2}) : "-");

  // ── shell ──
  const shell = document.createElement("div");
  shell.id = "ck";
  shell.innerHTML = `
  <div class="ck-head" id="ck-head">
  <header class="ck-top">
    <div class="ck-brand"><i class="mk"></i><span>Trap Reversal</span></div>
    <div class="ck-k main"><span>Day points</span><b id="ck-pts">--</b><svg id="ck-spark" viewBox="0 0 100 26" preserveAspectRatio="none" aria-hidden="true"></svg></div>
    <div class="ck-k"><span>Day P&amp;L</span><b id="ck-pnl">--</b></div>
    <div class="ck-k"><span>Open</span><b id="ck-open">--</b></div>
    <div class="ck-k"><span id="ck-trades-l">Trades today</span><b id="ck-trades">--</b></div>
    <div class="ck-k"><span>Loss left</span><b id="ck-loss">--</b></div>
    <div class="ck-k"><span id="ck-sym">Spot</span><b id="ck-spot">--</b></div>
    <div class="ck-ctl">
      <span class="ck-pills" id="ck-pills"></span>
      <div class="ck-seg" role="group" aria-label="Broker"><button data-ck="live">LIVE</button><button data-ck="test">TEST</button></div>
      <button class="ck-auto" data-ck="auto" aria-pressed="false"><i></i><span>Auto-trade</span></button>
      <button class="btn ck-rpb" data-report="1">Report</button>
      <button class="btn kill ck-stop" data-ck="stop">STOP</button>
    </div>
  </header>
  <div class="ck-sub" id="ck-sub"><button class="btn sm ck-addsym" data-ck="addsym">＋ Add symbol</button><button class="btn sm" data-drawer="futures">Futures watchlist</button></div>
  </div>
  <div class="ck-body">
    <main class="ck-list">
      <div class="ck-notes" id="ck-notes"></div>
      <div class="ck-tiles" id="ck-tiles">
        <button class="ck-tile" data-drawer="upcoming"><span>Upcoming trades</span><b id="ck-t-up">--</b><small id="ck-t-up2">setups waiting to trigger, every symbol</small></button>
        <button class="ck-tile" data-drawer="futures"><span>Futures watchlist <i class="tag test">TEST</i></span><b id="ck-t-fu">--</b><small id="ck-t-fu2">add a future to test it</small></button>
        <button class="ck-tile add" data-ck="addsym"><span>Symbols</span><b>＋ Add symbol</b><small>index, stock or MCX: same strategy</small></button>
      </div>
      <div class="ck-f">
        <div class="ck-chips" id="ck-filt" role="group" aria-label="Filter: pick several"></div>
        <button class="ck-kbtn" data-drawer="cmd"><span>Search functions</span><kbd>K</kbd></button>
      </div>
      <div class="ck-sel" id="ck-sel"></div>
      <div id="ck-rows"></div>
    </main>
    <aside class="ck-d" id="ck-d" aria-live="polite"></aside>
  </div>
  <nav class="ck-keys" id="ck-keys" aria-label="Functions"></nav>
  <div class="ck-drw" id="ck-drw" hidden role="dialog" aria-modal="false">
    <div class="ck-drw-h"><h3 id="ck-drw-t"></h3><span class="small">Esc to close</span><button class="btn icon" data-ck="drwclose" aria-label="Close">✕</button></div>
    <div class="ck-drw-b" id="ck-drw-b"></div>
  </div>`;
  document.body.insertBefore(shell, wrap);
  wrap.parentNode.insertBefore(holder, wrap);
  holder.appendChild(wrap);
  // live status pills and the market switch move into the top strip (glass.js keeps updating them by id)
  for (const id of ["pill-market", "pill-feed", "o-conn", "pill-clock"]) { const e = document.getElementById(id); if (e) q("#ck-pills").appendChild(e); }
  // the symbol switch (NIFTY · CRUDE OIL · … · ALL · ＋) gets its own row under the strip, so it never pushes the strip off the page
  const mk = document.getElementById("mkt-switch"); if (mk) q("#ck-sub").prepend(mk);
  // the switch's own "＋" opens the Symbols drawer here (on the classic page it scrolls to the card)
  document.addEventListener("click", (e) => { if (e.target.closest("#mkt-switch [data-plus]")) openDrawer("symbols"); }, true);
  // the header's real height (one or two rows, any zoom) places the detail panel, drawers and the report below it
  const head = q("#ck-head");
  const setH = () => document.documentElement.style.setProperty("--ckh", head.offsetHeight + "px");
  new ResizeObserver(setH).observe(head); setH();
  for (const id of ["launcher-banner", "test-banner", "statusbar"]) { const e = document.getElementById(id); if (e) q("#ck-notes").appendChild(e); }

  // ── drawers: the existing sections, moved in and back out ──
  const DRAW = {
    upcoming: ["U", "Upcoming", ["up-card"]],
    futures: ["F", "Futures", ["fu-card"]],
    watch: ["W", "Watchlist", ["wl-card"]],
    orders: ["O", "Orders", ["live-card", "ord-card"]],
    zones: ["Z", "Strike zones", ["sz-card"]],
    entry: ["E", "Entry levels", ["el-card"]],
    symbols: ["Y", "Symbols", ["pl-card"]],
    scanner: ["C", "Scanner", ["sc-card"]],
    pivots: ["V", "Pivots", ["ms-card", "mtf-card"]],
    tools: ["T", "Tools", [".card.tools"]],
  };
  const ACTS = {plan: ["P", "Plan", () => document.getElementById("b-plan").click()],
    report: ["R", "Report", () => document.querySelector("[data-report]").click()],
    settings: ["S", "Settings", () => document.getElementById("b-settings").click()]};
  const home = new Map();      // element -> [parent, next sibling]
  let drawer = "";
  const node = (s) => (s.startsWith(".") ? wrap.querySelector(s) || document.querySelector(s) : document.getElementById(s));
  function closeDrawer() {
    for (const [el, [p, nx]] of home) p.insertBefore(el, nx && nx.parentNode === p ? nx : null);
    home.clear(); drawer = ""; q("#ck-drw").hidden = true; paintKeys();
  }
  function openDrawer(k) {
    if (k === "cmd") { closeDrawer(); openCmd(); return; }
    if (ACTS[k]) { ACTS[k][2](); return; }
    const d = DRAW[k]; if (!d) return;
    closeDrawer();
    const body = q("#ck-drw-b");
    for (const s of d[2]) {
      const el = node(s); if (!el) continue;
      home.set(el, [el.parentNode, el.nextSibling]);
      body.appendChild(el);
      el.classList.remove("folded");
      if (el.tagName === "DETAILS") el.open = true;
    }
    q("#ck-drw-t").textContent = d[1];
    q("#ck-drw").hidden = false; drawer = k; paintKeys();
  }
  function paintKeys() {
    q("#ck-keys").innerHTML = [["cmd", "K", "Search"], ...Object.entries(DRAW).map(([k, [key, n]]) => [k, key, n]),
      ...Object.entries(ACTS).map(([k, [key, n]]) => [k, key, n])]
      .map(([k, key, n]) => `<button data-drawer="${k}" class="${drawer === k ? "a" : ""}"><kbd>${key}</kbd>${n}${BADGE[k] ? `<em class="bd" id="ck-bd-${k}"></em>` : ""}</button>`).join("");
    paintBadges();
  }
  // live counts on the Upcoming and Futures keys, read from their cards
  const BADGE = {upcoming: "up-count", futures: "fu-count"};
  function paintBadges() {
    for (const [k, id] of Object.entries(BADGE)) {
      const src = document.getElementById(id), b = document.getElementById("ck-bd-" + k);
      if (!src || !b) continue;
      const t = src.textContent.trim(); if (b.textContent !== t) b.textContent = t; b.hidden = !t || t === "0";
    }
  }
  paintKeys();

  // ── search palette: every function by name ──
  const CMDS = () => [
    ...Object.entries(DRAW).map(([k, [, n]]) => [n, () => openDrawer(k)]),
    ...Object.entries(ACTS).map(([, [, n, f]]) => [n, f]),
    ["Generate for ALL", () => document.getElementById("b-genall").click()],
    ["Map strike levels (TV exact)", () => document.getElementById("b-map").click()],
    ["Mapped strikes & radar", () => document.getElementById("b-mapped").click()],
    ["Gap check (09:16)", () => document.getElementById("b-gap").click()],
    ["Google Sheet", () => document.getElementById("b-sheet").click()],
    ["Start live scanner", () => document.getElementById("b-start").click()],
    ["Stop live scanner (all symbols)", () => document.getElementById("b-stop").click()],
    ["Place a manual order", () => { openDrawer("orders"); setTimeout(() => document.getElementById("mo-contract").focus(), 50); }],
    ["Add a symbol", () => shell.querySelector("[data-ck=addsym]").click()],
    ["Add a future (futures watchlist)", () => { openDrawer("futures"); setTimeout(() => { const e = document.getElementById("fu-add"); if (e) e.focus(); }, 50); }],
    ["Chart desk (live charts)", () => { store.set("desk", "charts"); location.reload(); }],
    ["List view (rows, filters)", () => { store.set("desk", "list"); location.reload(); }],
    ["Classic view (the old page)", () => { store.set("view", "classic"); location.reload(); }],
    ["STOP everything", () => document.getElementById("b-kill").click()],
  ];
  function openCmd() {
    let box = q("#ck-cmd");
    if (!box) {
      box = document.createElement("div"); box.id = "ck-cmd"; box.className = "ck-cmd"; box.setAttribute("role", "dialog");
      box.innerHTML = `<div class="ck-cmd-in"><input id="ck-cmdq" placeholder="Type a function: plan, zones, orders, settings…" autocomplete="off" aria-label="Search functions"><div id="ck-cmdl" role="listbox"></div></div>`;
      document.body.appendChild(box);
      box.addEventListener("click", (e) => { if (e.target === box) box.hidden = true; const b = e.target.closest("[data-cmd]"); if (b) { box.hidden = true; CMDS()[+b.dataset.cmd][1](); } });
      box.addEventListener("input", () => listCmd());
      box.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { const b = q("#ck-cmdl [data-cmd]"); if (b) b.click(); }
        if (e.key === "Escape") box.hidden = true;
      });
    }
    box.hidden = false; q("#ck-cmdq").value = ""; listCmd(); q("#ck-cmdq").focus();
  }
  function listCmd() {
    const t = q("#ck-cmdq").value.trim().toLowerCase();
    q("#ck-cmdl").innerHTML = CMDS().map(([n], i) => [n, i]).filter(([n]) => !t || n.toLowerCase().includes(t))
      .map(([n, i]) => `<button data-cmd="${i}">${esc(n)}</button>`).join("") || `<div class="small">Nothing matches</div>`;
  }

  // ── list state: filters (several at once), selection, picked row ──
  const FILT = [["type", "CE"], ["type", "PE"], ["side", "BUY"], ["side", "SELL"], ["tf", "15M"], ["tf", "1H"], ["stage", "trade", "Open trades"], ["stage", "near", "Near entry"]];
  let filt = new Set(store.get("filt", []));
  const picked = new Set();
  let sel = store.get("sel", "");
  let infos = [], last = "";
  const dayHist = [];

  // today's recorded trades (the trade file): a closed row shows its booked points, not the live price
  const keyOf = (t) => `${parseFloat(t.strike)}|${t.type}|${t.side}`;
  function booked(i) {
    const ts = (i.tr || (i.mkt || S || {}).today_trades || []).filter((t) => t.status === "CLOSED" && keyOf(t) === `${parseFloat(strikeNum(i.v.Strike))}|${i.v.Type}|${i.buy ? "BUY" : "SELL"}`);
    return ts.length ? {pts: ts.reduce((a, t) => a + (Number(t.pts) || 0), 0), n: ts.length, kind: ts[0].kind} : null;
  }
  // the row's trade in the record: the open one for an open row, the last closed one for a done row
  function tradeOf(i) {
    if (i.r.trade) return i.r.trade;
    const k = `${parseFloat(strikeNum(i.v.Strike))}|${i.v.Type}|${i.buy ? "BUY" : "SELL"}`;
    const ts = (i.tr || (i.mkt || S || {}).today_trades || []).filter((t) => (i.fut ? true : keyOf(t) === k));
    if (i.stage === "trade") return ts.find((t) => t.status === "OPEN") || null;
    return ts.filter((t) => t.status === "CLOSED").sort((a, b) => String(a.exit_time).localeCompare(String(b.exit_time))).pop() || null;
  }
  const secs = (t) => { const m = /^(\d{1,2}):(\d{2})(?::(\d{2}))?/.exec(String(t || "")); return m ? +m[1] * 3600 + +m[2] * 60 + +(m[3] || 0) : null; };
  const span = (a, b) => { if (a === null || b === null || b < a) return ""; const m = Math.round((b - a) / 60); return m >= 60 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${m}m`; };
  const nowSecs = () => { const d = new Date(); return d.getHours() * 3600 + d.getMinutes() * 60 + d.getSeconds(); };
  // entry time @ price (and exit, and how long it ran) for a trade row
  function timeChips(i) {
    if (i.stage !== "trade" && i.stage !== "done") return "";
    const t = tradeOf(i);
    if (!t || !t.entry_time) return "";
    const e = `<span><i>Entry</i>${esc(String(t.entry_time).slice(0, 8))} @ ${px(t.entry)}</span>`;
    if (i.stage === "trade") return `<span class="tm">${e}${i.tr && allDay === "last" ? "" : (span(secs(t.entry_time), nowSecs()) ? `<span class="d">open ${span(secs(t.entry_time), nowSecs())}</span>` : "")}</span>`;
    return `<span class="tm">${e}${t.exit_time ? `<span><i>Exit</i>${esc(String(t.exit_time).slice(0, 8))} @ ${px(t.exit)}</span>` : ""}<span class="d">${span(secs(t.entry_time), secs(t.exit_time))}</span></span>`;
  }
  function stageOf(i) {
    if (i.trade && !i.closed) return "trade";
    if (i.trade && i.closed) return "done";
    if (i.setup || GlassSort.isNear(i)) return "near";
    return "wait";
  }
  const tfOf = (i) => (i.is1h && !i.is15 ? "1H" : "15M");
  const hasOf = (i) => ({type: [i.v.Type], side: [i.buy ? "BUY" : "SELL"], tf: [i.is15 ? "15M" : "", i.is1h ? "1H" : "", i.fut ? "FUT" : ""],
    stage: [i.stage], sym: [i.symKey || ""], inst: [i.fut ? "FUT" : "OPT"]});
  // every chosen group must match (one of its values); skip: leave that group out (the chip counts)
  function passes(i, skip) {
    const want = {};
    for (const f of filt) { const [g, v] = f.split("|"); if (g !== skip && (allOn() || (g !== "sym" && g !== "inst"))) (want[g] = want[g] || []).push(v); }
    const has = hasOf(i);
    return Object.entries(want).every(([g, vs]) => vs.some((v) => has[g].includes(v)));
  }
  const FILT_ALL = () => {
    const ms = ((PLAT.data || {}).markets || []).filter((m) => m.enabled).map((m) => ["sym", m.symbol, m.label || m.symbol]);
    for (const f of (((PLAT.data || {}).futures || {}).rows || [])) if (!ms.some(([, v]) => v === f.symbol)) ms.push(["sym", f.symbol, `${f.symbol} FUT`]);
    const fs = (((PLAT.data || {}).futures || {}).rows || []).length ? [["inst", "OPT", "Options"], ["inst", "FUT", "Futures"]] : [];
    return [...ms, ...fs, ["stage", "wait", "Waiting"], ...FILT.filter(([g]) => g !== "tf"), ["stage", "done", "Closed"], ["tf", "15M"], ["tf", "1H"]];
  };
  const posOf = (i) => !i.self ? null : (((S || {}).orders || {}).positions || []).find((p) => p.can_exit && String(p.strike) === strikeNum(i.v.Strike) && p.type === i.v.Type);

  function line(i) {
    // SL · Entry · T1..T5 evenly spaced; the dot is the LTP, placed between its two neighbours
    // BUY: SL, E, T1..T5; SELL mirrored: T5..T1, E, SL (both read low price left, high price right)
    let lv = [["SL", i.sl || fnum(i.v.LL)], ["E", i.entry], ...i.tg.map((t, j) => [`T${j + 1}`, t])].filter(([, v]) => v > 0);
    if (!i.buy) lv = lv.reverse();
    if (lv.length < 2 || !(i.ltp > 0)) return "";
    const n = lv.length - 1, at = (j) => (j / n) * 100;
    const vals = lv.map(([, v]) => v), up = vals[vals.length - 1] >= vals[0];
    let pos = 0;
    for (let j = 0; j < n; j++) {
      const a = vals[j], b = vals[j + 1];
      if ((up && i.ltp >= a && i.ltp <= b) || (!up && i.ltp <= a && i.ltp >= b)) { pos = at(j) + (at(j + 1) - at(j)) * ((i.ltp - a) / ((b - a) || 1)); break; }
      if (j === n - 1) pos = (up ? i.ltp > b : i.ltp < b) ? 100 : 0;
    }
    const ePos = at(lv.findIndex(([k]) => k === "E"));
    const fillA = Math.min(ePos, pos), fillB = Math.max(ePos, pos), good = i.buy ? pos >= ePos : pos <= ePos;
    const slPos = at(lv.findIndex(([k]) => k === "SL")), rz = i.buy ? `0,${ePos.toFixed(1)}` : `${ePos.toFixed(1)},100`;
    return `<span class="ck-ln${i.buy ? "" : " s"}" style="--p:${pos.toFixed(1)}%;--e:${ePos.toFixed(1)}%">
      <i class="rail"></i><i class="fill ${good ? "g" : "r"}" style="left:${fillA.toFixed(1)}%;width:${(fillB - fillA).toFixed(1)}%"></i>
      ${lv.map(([k, v], j) => `<i class="tk${k === "E" ? " e" : ""}${/^T/.test(k) && +k.slice(1) <= i.hits ? " hit" : ""}" style="left:${at(j)}%"><em>${k}</em></i>`).join("")}
      <b class="dot ${i.stage}"><span>${i.stage === "done" && i.r.rec ? "exit " : ""}${px(i.ltp)}</span></b></span>${i.stage === "trade"
        ? `<span class="dirn">${i.buy ? "<span>◂ loss</span><b>profit ▸</b>" : "<b>◂ profit</b><span>loss ▸</span>"}</span>` : ""}`;
  }

  function rowHTML(i) {
    const k = i.r.k, pos = posOf(i);
    const bk = i.stage === "done" ? booked(i) : null;
    const right = i.stage === "done"
      ? (bk ? `<b class="big ${cls(bk.pts)}">${sg(bk.pts)}</b><small>booked${bk.n > 1 ? ` · ${bk.n} trades` : ""}</small>` : `<b class="big">-</b><small>closed</small>`)
      : i.stage === "trade"
      ? `<b class="big ${cls(i.move)}">${i.move === null ? "-" : sg(i.move)}</b><small>${pos && pos.entry ? `<span class="${cls(pos.pnl)}">${rs(pos.pnl)}</span>` : "pts"}</small>`
      : `<b class="big">${i.gap === null ? "-" : Math.abs(i.gap).toFixed(1)}<i>%</i></b><small>to entry</small>`;
    const att = i.stage === "trade" ? (tradeOf(i) || {}).attention : "";
    const st = att ? "Check broker · market closed" : i.stage === "trade" ? (i.hits ? `T${i.hits} hit` : (i.move || 0) >= 0 ? "In profit" : "In loss") : i.stage === "done" ? (String(i.status).replace(/^[^\w]+/u, "").replace(/\s*Closed$/, "") || "Closed") + " · closed"
      : i.setup ? (i.v["5M State"] || "Setup forming") : i.stage === "near" ? "Near entry" : "Waiting";
    return `<div class="ck-r ${i.stage}${i.buy ? "" : " s"}${i.stage === "trade" && (i.move || 0) < 0 ? " loss" : ""}${k === sel ? " sel" : ""}" data-row="${esc(k)}" role="button" tabindex="0">
      <span class="pk${picked.has(k) ? " on" : ""}" data-pick="${esc(k)}" role="checkbox" aria-checked="${picked.has(k)}" aria-label="Select ${esc(nameOf(i))}"></span>
      <span class="who">${i.sym ? `<span class="sym">${esc(i.sym)}</span>` : ""}<b>${esc(nameOf(i))}</b><small><span class="tag ${i.buy ? "buy" : "sell"}">${i.buy ? "BUY" : "SELL"}</span>${i.is15 ? '<span class="tag tf">15M</span>' : ""}${i.is1h ? '<span class="tag tf">1H</span>' : ""}${i.isP ? '<span class="tag p">P</span>' : ""}<span class="exp">${esc(i.v.Expiry || "")}</span></small></span>
      <span class="what"><span class="stg"><i></i>${esc(st)}</span><small title="${esc(i.v.Signal || "")}">${esc(i.v.Signal || "-")}</small>
        ${timeChips(i) || `<small class="nt">${i.stage === "trade" ? nextT(i) : i.stage === "done" ? `Entry ${px(i.entry)} · ${i.r.rec ? "exit" : "now"} ${px(i.ltp)}` : `Entry ${px(i.entry)} · SL ${px(i.sl || fnum(i.v.LL))}`}</small>`}</span>
      <span class="ln">${line(i)}</span>
      <span class="rt">${right}</span></div>`;
  }
  function nextT(i) {
    const n = Math.min(i.hits + 1, 5), t = i.tg[n - 1];
    return t > 0 && i.ltp > 0 ? `Next T${n} ${px(t)} · ${Math.max(0, i.buy ? t - i.ltp : i.ltp - t).toFixed(2)} away` : `Entry ${px(i.entry)}`;
  }

  const GROUPS = [["trade", "Act on", "open trades"], ["near", "Get ready", "close to entry or a setup forming"], ["wait", "Watching", "waiting for a setup"], ["done", "Done today", "closed trades"]];
  function paintList(s) {
    const list = infos.filter(passes);
    const ord = {trade: 0, near: 1, wait: 2, done: 3};
    list.sort((a, b) => ord[a.stage] - ord[b.stage] || (a.stage === "near" || a.stage === "wait" ? Math.abs(a.gap ?? 1e9) - Math.abs(b.gap ?? 1e9) : 0));
    let h = "";
    for (const [g, n, sub] of GROUPS) {
      const rows = list.filter((i) => i.stage === g);
      if (!rows.length) continue;
      const nn = g === "done" && allOn() && allDay === "last" ? `Last trading day · ${lastDate() || "-"}` : n;
      h += `<div class="ck-gh ${g}"><b>${nn}</b><span>${sub}</span><em>${rows.length}</em></div>` + rows.map(rowHTML).join("");
    }
    if (!h && allOn()) h = `<div class="ck-empty">${infos.length ? "No rows match these filters." : "No setups or trades from any running symbol yet."}</div>`;
    if (!h) h = `<div class="ck-empty">${!s.feed_running ? `The live scanner is stopped. <button class="btn go" data-ck="startall">▶ Start live scanner (all symbols)</button>` : infos.length ? "No rows match these filters." : "No strikes yet."}</div>`;
    const el = q("#ck-rows");
    if (el._h !== h) { el._h = h; el.innerHTML = h; }
    for (const k of [...picked]) if (!infos.some((i) => i.r.k === k)) picked.delete(k);
    paintSel(list);
  }
  function paintFilt() {
    const all = allOn(), list = all ? FILT_ALL() : FILT, mine = [...filt].filter((f) => all || !/^(sym|inst)\|/.test(f));
    // in ALL each chip shows how many rows it would show with the other filters as they are
    const cnt = (g, v) => infos.filter((i) => passes(i, g) && hasOf(i)[g].includes(v)).length;
    let prev = "";
    const h = `<button class="ch${mine.length ? "" : " a"}" data-filt="">All${all ? ` <i>${infos.length}</i>` : ""}</button>` +
      list.map(([g, v, n]) => { const sep = all && prev && prev !== g && (g === "sym" || prev === "sym" || g === "inst" || prev === "inst") ? '<span class="ck-fsep"></span>' : ""; prev = g;
        return `${sep}<button class="ch${filt.has(g + "|" + v) ? " a" : ""}" data-filt="${g}|${v}" aria-pressed="${filt.has(g + "|" + v)}">${esc(n || v)}${all ? ` <i>${cnt(g, v)}</i>` : ""}</button>`; }).join("") +
      (all ? dayPick() : "");
    if (q("#ck-filt")._h !== h) { q("#ck-filt")._h = h; q("#ck-filt").innerHTML = h; }
  }
  function paintSel(list) {
    const n = picked.size, all = list.length && list.every((i) => picked.has(i.r.k));
    const open = infos.filter((i) => picked.has(i.r.k) && posOf(i)).length;
    const h = `<span class="pk${all ? " on" : n ? " some" : ""}" data-pickall role="checkbox" aria-checked="${all ? "true" : n ? "mixed" : "false"}" aria-label="Select all shown"></span>
      <b>${n ? `${n} selected` : "Tick rows to act on several at once"}</b>
      ${n ? `${open ? `<button class="btn sm kill" data-bulk="exit">Exit ${open} open</button>` : ""}<button class="btn sm" data-bulk="delete">🗑 Delete ${n} strike${n > 1 ? "s" : ""}</button><button class="btn sm" data-bulk="clear">Clear</button>` : ""}`;
    const el = q("#ck-sel");
    el.classList.toggle("on", n > 0);
    if (el._h !== h) { el._h = h; el.innerHTML = h; }
  }

  // ── detail: levels, ticket, entry level (one per side), strike zones (several) ──
  function paintDetail(s) {
    const i = infos.find((x) => x.r.k === sel) || null;
    const d = q("#ck-d");
    if (!i) {
      const h = `<div class="ck-d-empty"><b>Pick a row</b><span>Its levels, order ticket, entry level and strike zones show here.</span></div>`;
      if (d._h !== h) { d._h = h; d.innerHTML = h; }
      return;
    }
    const v = i.v, pos = posOf(i), side = i.buy ? (v.Type === "PE" ? "PE" : "CE") : "SELL";
    const sl = i.sl || fnum(v.LL), risk = i.entry && sl ? Math.abs(i.entry - sl) : 0, t1 = i.tg[0];
    const rr = risk && t1 ? Math.abs(t1 - i.entry) / risk : 0;
    let lv = [["SL", sl, "sl"], ["Entry", i.entry, "e"], ...i.tg.map((t, j) => [`T${j + 1}`, t, j < i.hits ? "hit" : ""])];
    if (!i.buy) lv = lv.reverse();
    const tt = (i.stage === "trade" || i.stage === "done") ? tradeOf(i) : null;
    const tline = tt && tt.entry_time ? `<div class="ck-tl"><div><span>Entry time</span><b>${esc(String(tt.entry_time).slice(0, 8))}</b></div><div><span>Entry price</span><b>${px(tt.entry)}</b></div>
      <div><span>${i.stage === "done" ? "Exit" : "Open for"}</span><b>${i.stage === "done" ? `${esc(String(tt.exit_time || "-").slice(0, 8))} @ ${px(tt.exit)}` : span(secs(tt.entry_time), nowSecs()) || "-"}</b></div></div>` : "";
    const curEL = (PEND.el || s.entry_levels || {})[side] || "";
    const elOpts = (EL[side] || {opts: []}).opts;
    const tf = tfOf(i), zSide = v.Type === "PE" ? "PE" : "CE";
    const zones = ((PEND.sz || (s.strike_zones || {}).zones || {})[tf] || {})[zSide] || [];
    const zStrikes = ((s.strike_zones || {}).strikes || {})[tf] || {};
    const bk = i.stage === "done" ? booked(i) : null;
    const hero = i.stage === "done"
      ? `<div class="r"><span class="stg"><i></i>Closed · ${esc(String(i.status).replace(/^[^\w]+/u, "").replace(/\s*Closed$/, ""))}</span><b class="${cls(bk ? bk.pts : 0)}">${bk ? sg(bk.pts) + " pts" : "-"}</b><small>booked, from today's trade record</small></div>`
      : i.stage === "trade"
      ? `<div class="r"><span class="stg ${cls(i.move)}"><i></i>${(i.move || 0) >= 0 ? "In profit" : "In loss"}</span><b class="${cls(i.move)}">${i.move === null ? "-" : sg(i.move) + " pts"}</b>${pos && pos.entry ? `<small class="${cls(pos.pnl)}">${rs(pos.pnl)}</small>` : ""}</div>`
      : `<div class="r"><span class="stg"><i></i>${i.stage === "near" ? "Near entry" : "Waiting"}</span><b>${i.gap === null ? "-" : Math.abs(i.gap).toFixed(1) + "%"}</b><small>to entry ${px(i.entry)}</small></div>`;
    const h = `
      <div class="ck-dh"><div><span class="sym">${esc(i.sym || (s.controls || {}).symbol || "")} · ${esc(v.Expiry || "")}</span><h2>${esc(nameOf(i))} <span class="tag ${i.buy ? "buy" : "sell"}">${i.buy ? "BUY" : "SELL"}</span>${i.is15 ? '<span class="tag tf">15M</span>' : ""}${i.is1h ? '<span class="tag tf">1H</span>' : ""}</h2></div>
        <button class="btn icon ck-dx" data-ck="dclose" aria-label="Close">✕</button></div>
      <div class="ck-hero"><div class="l"><span>Last price</span><b>${px(i.ltp)}</b></div>${hero}</div>
      ${tline}<div class="ck-big">${line(i)}</div>
      <div class="ck-lv">${lv.map(([n, x, c]) => `<div class="${c}${x > 0 ? "" : " none"}"><span>${n}</span><b>${px(x)}</b></div>`).join("")}
        <div class="rr"><span>Risk : reward to T1</span><b>${rr ? "1 : " + rr.toFixed(1) : "-"}</b></div></div>
      <div class="ck-why"><div><span>Signal</span><b>${esc(v.Signal || "-")}</b></div><div><span>5M state</span><b>${esc(v["5M State"] || "-")}</b></div>
        <div><span>Zone</span><b>${esc(String(v["Trading Zone"] || "-").replace(/\[[^\]]*\]\s*/g, ""))}</b></div><div><span>LL / HH</span><b>${esc(v.LL || "-")} / ${esc(v.HH || "-")}</b></div>
        <div><span>OI · Vol</span><b>${esc(v.OI || "-")} · ${esc(v.Vol || "-")}</b></div><div><span>Order</span><b>${esc(v.Order || (pos ? pos.state : "-"))}</b></div></div>
      ${i.fut ? `<div class="ck-other">This future runs on the Futures watchlist (TEST). Its BUY / SELL levels and trades are there.
        <button class="btn" data-drawer="futures">Open Futures watchlist (F) →</button></div>`
      : !i.self ? `<div class="ck-other">This row runs on the ${esc(i.sym)} engine. Edit, exit, entry level and strike zones are on its own page.
        <a class="btn" href="${esc(i.mkt.url || "#")}" target="_self">Open ${esc(i.sym)} →</a></div>` : `
      <div class="ck-tk">${pos ? `<button class="btn" data-ck="edit" data-id="${esc(pos.id)}">Edit SL / target</button><button class="btn kill" data-ck="exit" data-id="${esc(pos.id)}">Exit at market</button>`
        : `<button class="btn" data-ck="manual">Manual order…</button>${i.r.rec ? `<span class="small">From today's trade record: this strike is no longer on the watchlist.</span>` : `<button class="btn" data-ck="del">🗑 Delete strike</button>`}`}</div>
      <div class="ck-card"><div class="lbl">Entry level · ${side === "SELL" ? "SELL (CE & PE)" : side + " BUY"} <span class="note">one per side, as the engine trades</span></div>
        <div class="ck-seg2">${elOpts.map(([k, l]) => `<button class="${curEL === k ? "a" : ""}" data-elv="${side}|${k}" aria-pressed="${curEL === k}">${esc(l)}</button>`).join("")}</div>
        <div class="note">${esc(EL_RULE[curEL] || "")}</div>
        <div class="lbl mt">Strike zones · ${tf} ${zSide === "CE" ? "call" : "put"} buy <span class="note">pick one or more</span></div>
        <div class="ck-seg2 z">${((s.strike_zones || {}).choices || []).map((z) => `<button class="${zones.includes(z) ? "a" : ""}" data-zn="${tf}|${zSide}|${z}" aria-pressed="${zones.includes(z)}">${esc(z)}<small>${esc(zStrikes[z] || "--")}</small></button>`).join("")}</div>
        <div class="links"><button data-drawer="zones">All strike zones →</button><button data-drawer="entry">All entry levels →</button><button data-drawer="watch">Watchlist →</button></div></div>`}`;
    if (d._h !== h) { d._h = h; d.innerHTML = h; }
    if (d._sel !== sel) { d._sel = sel; d.scrollTop = 0; }
  }

  // ── top strip ──
  function spark() {
    const v = dayHist.slice(-60); if (v.length < 2) return "";
    const lo = Math.min(...v), hi = Math.max(...v), r = (hi - lo) || 1;
    return `<polyline fill="none" stroke="currentColor" stroke-width="1.6" vector-effect="non-scaling-stroke" points="${v.map((x, j) => `${(j / (v.length - 1) * 100).toFixed(1)},${(24 - (x - lo) / r * 22).toFixed(1)}`).join(" ")}"/>`;
  }
  function paintTop(s) {
    let o = s.orders || {}, dp = s.day_points || {};
    if (allOn()) {
      // the points and trade count of the rows the filters show (open: live points; closed: booked)
      const shown = infos.filter((i) => passes(i)), tr = shown.filter((i) => i.stage === "trade" || i.stage === "done");
      const ptsOf = (i) => i.stage === "done" ? ((booked(i) || {}).pts || 0) : (i.move || 0);
      const syms = new Set(shown.map((i) => i.symKey)), ms = (PLAT.data.markets || []).filter((m) => m.up && syms.has(m.symbol));
      const n = tr.reduce((a, i) => a + (i.stage === "done" ? ((booked(i) || {}).n || 1) : 1), 0);
      dp = {total_pts: Math.round(tr.reduce((a, i) => a + ptsOf(i), 0) * 100) / 100};
      o = Object.assign({}, o, {pnl_rs: allDay === "last" ? undefined : ms.reduce((a, m) => a + (Number((m.orders || {}).pnl_rs) || 0), 0),
        trades: n, max_trades: 0, max_loss_rs: 0});
      // today with no filter: the engines' own trade files, every trade counted (as the chart desk and
      // each symbol's page): the rows miss a strike's earlier trades once it trades again
      if (!filt.size && allDay !== "last") {
        const ms2 = (PLAT.data.markets || []).filter((m) => m.up), fs = (PLAT.data.futures || {}).rows || [];
        const recs = ms2.flatMap((m) => m.today_trades || []);
        const futPts = fs.reduce((a, f) => a + (Number((f.today || {}).total_pts) || 0), 0), futN = fs.reduce((a, f) => a + (Number((f.today || {}).trades) || 0), 0);
        dp = {total_pts: Math.round((recs.reduce((a, t) => a + (Number(t.pts) || 0), 0) + futPts) * 100) / 100};
        o = Object.assign({}, o, {trades: recs.length + futN});
      }
    }
    const set = (id, t, c) => { const e = document.getElementById(id); if (e.textContent !== t) e.textContent = t; if (c !== undefined) e.className = c; };
    const pts = Number(dp.total_pts) || 0;
    if (dayHist[dayHist.length - 1] !== pts || dayHist.length < 2) dayHist.push(pts);
    if (dayHist.length > 240) dayHist.shift();
    set("ck-pts", sg(pts), cls(pts));
    const sp = q("#ck-spark"); const sh = spark(); if (sp._h !== sh) { sp._h = sh; sp.innerHTML = sh; sp.setAttribute("class", cls(pts)); }
    set("ck-pnl", o.pnl_rs === undefined ? "--" : rs(o.pnl_rs), cls(o.pnl_rs));
    set("ck-open", String(infos.filter((i) => i.stage === "trade" && (!allOn() || passes(i))).length));
    // trades today; the daily limit is the broker-order limit (max trades per day in Settings)
    set("ck-trades", String(o.trades ?? 0));
    if (allOn()) { const l = q("#ck-pts").parentElement.querySelector("span"); const t = allDay === "last" ? "Points · last trading day" : filt.size ? "Points · shown rows" : "Day points"; if (l && l.textContent !== t) l.textContent = t; }
    { const l = q("#ck-trades-l"), h = allOn() ? (allDay === "last" ? "Trades · last day" : filt.size ? "Trades · shown" : "Trades today")
        : o.max_trades ? `Trades today<span class="lim"> · limit ${o.max_trades}</span>` : "Trades today"; if (l && l.innerHTML !== h) l.innerHTML = h; }
    const tk = document.getElementById("ck-trades").parentElement;
    tk.title = o.source === "TEST_TRADES" ? "Forward-test trades recorded today (no daily limit)." : o.max_trades ? `Orders today, of the ${o.max_trades} allowed per day (Settings).` : "Orders today (no daily limit; Settings: max trades per day).";
    set("ck-loss", o.max_loss_rs ? rs(Math.max(0, o.max_loss_rs + Math.min(0, o.pnl_rs || 0))) : "no limit");
    const sp2 = s.spot || {};
    if (allOn()) { const ms = (PLAT.data.markets || []).filter((m) => m.enabled); set("ck-sym", "All symbols"); set("ck-spot", `${ms.filter((m) => m.up).length} of ${ms.length} running`); }
    else { set("ck-sym", sp2.symbol || "Spot"); set("ck-spot", sp2.price ? Number(sp2.price).toLocaleString("en-IN", {minimumFractionDigits: 2}) : "--"); }
    const test = !!o.test_mode;
    shell.querySelectorAll(".ck-seg button").forEach((b) => b.classList.toggle("a", (b.dataset.ck === "test") === test));
    shell.querySelector(".ck-seg").classList.toggle("t", test);
    const au = shell.querySelector(".ck-auto");
    au.classList.toggle("on", !!o.auto); au.setAttribute("aria-pressed", !!o.auto);
    au.lastElementChild.textContent = o.auto ? "Auto-trade on" : "Auto-trade off"; au.title = au.lastElementChild.textContent;
  }

  function paintTiles(s) {
    const set = (id, t) => { const e = document.getElementById(id); if (e && e.textContent !== t) e.textContent = t; };
    const up = document.getElementById("up-count"), fu = document.getElementById("fu-count");
    set("ck-t-up", up ? `${up.textContent.trim() || 0} setups` : "--");
    set("ck-t-fu", fu ? `${fu.textContent.trim() || 0} watched` : "--");
    const fs = document.getElementById("fu-summary"); if (fs) set("ck-t-fu2", (fs.textContent.match(/today[^·]*·[^·]*/) || ["add a future to test it"])[0].trim());
    paintBadges();
  }
  // ALL (the symbol switch): every running symbol's open and closed trades in one list
  const allOn = () => typeof PLAT !== "undefined" && PLAT.all && PLAT.data;
  // Today's trades from the saved trade record that have no row on screen (the engine restarted, the
  // strike left the watchlist, or the market is closed) get a row of their own, so no trade goes missing.
  const rowKey = (r) => `${parseFloat(strikeNum((r.v || {}).Strike))}|${(r.v || {}).Type}|${/BUY/.test((r.v || {}).Side || "") ? "BUY" : "SELL"}`;
  // A strike's screen row can still show its earlier closed trade while the engine follows a newer open
  // one (restored after a restart): the open trade from the record then takes that row's place.
  const openNow = (r) => { const i = rowInfo(r); return i.trade && !i.closed; };
  // A screen row still shown open whose trade the record has closed (square-off, restart): the
  // record's closed trade takes its place, so it moves from "Act on" to "Done today".
  const staleOpen = (r, openKeys, closedKeys) => openNow(r) && !openKeys.has(rowKey(r)) && closedKeys.has(rowKey(r));
  function recordRows(rows, trades) {
    const openKeys = new Set((trades || []).filter((t) => t.status === "OPEN").map(keyOf));
    const closedKeys = new Set((trades || []).filter((t) => t.status === "CLOSED").map(keyOf));
    const have = new Set((rows || []).filter((r) => (!openKeys.has(rowKey(r)) || openNow(r)) && !staleOpen(r, openKeys, closedKeys)).map(rowKey)), groups = new Map();
    for (const t of trades || []) {
      if (t.inst === "FUT" || !t.strike) continue;                 // futures have their own watchlist (F)
      const k = keyOf(t); if (have.has(k)) continue;
      const g = groups.get(k) || []; g.push(t); groups.set(k, g);
    }
    const out = [];
    for (const [k, ts] of groups) {
      const open = ts.find((t) => t.status === "OPEN"), t = open || ts[ts.length - 1], buy = t.side === "BUY";
      const status = open ? "Active (from the trade record)"
        : /SL/.test(t.kind || "") && !/Trailing/.test(t.kind || "") ? "SL Hit" : (t.kind || "Exit");   // recInfo marks it closed
      out.push({k: `rec|${k}`, rec: true, trade: t, tag: open ? (buy ? "active_buy" : "active_sell") : "",
        v: {Strike: t.strike, Type: t.type, Side: buy ? "🟢 BUY" : "🔴 SELL", Status: status, Entry: t.entry, SL: t.sl,
          LTP: t.exit, Expiry: t.expiry || "", "Trading Zone": t.tf === "1H" ? "1H" : "15M", Signal: t.reason || "",
          ...Object.fromEntries((t.targets || []).map((x, j) => [`T${j + 1}`, x || ""]))}});
    }
    return out;
  }
  function withRecords(rows, trades) {
    const openKeys = new Set((trades || []).filter((t) => t.status === "OPEN").map(keyOf));
    const closedKeys = new Set((trades || []).filter((t) => t.status === "CLOSED").map(keyOf));
    const rec = recordRows(rows, trades), replaced = new Set(rec.filter((r) => r.tag).map((r) => r.k.slice(4)));
    (rows || []).forEach((r) => { if (staleOpen(r, openKeys, closedKeys)) replaced.add(rowKey(r)); });
    return (rows || []).filter((r) => !replaced.has(rowKey(r))).concat(rec);
  }
  // an open 5-lot TEST trade shows its points per lot (booked lots included), the same as its record
  const recInfo = (i) => { if (i.r.rec) { i.trade = true; i.closed = !/Active/.test(i.status); } i.stage = stageOf(i);
    if (i.stage === "trade") { const t = tradeOf(i); withRecHits(i, t); i.move = lotMove(t, i.rawMove); } return i; };
  let allDay = store.get("allday", "today");
  // each symbol's own last trading day (an MCX day can differ from an NSE one)
  const niceDay = (d) => d ? new Date(d + "T00:00").toLocaleDateString("en-IN", {day: "numeric", month: "short"}) : "";
  const lastDays = () => [...new Set(((PLAT.data || {}).markets || []).filter((m) => m.up).map((m) => (m.last_day || {}).date || "").filter(Boolean))].sort().reverse();
  const lastDate = () => lastDays().map(niceDay).join(", ");
  const todayCount = () => ((PLAT.data || {}).markets || []).reduce((a, m) => a + ((m.today_trades || []).length)
    + (m.rows || []).filter((r) => { const i = rowInfo(r); return i.trade; }).length, 0);
  function dayPick() {
    if (!lastDays().length) return "";
    return `<span class="ck-day" role="group" aria-label="Trades of"><button class="${allDay === "today" ? "a" : ""}" data-allday="today">Today${todayCount() ? "" : " · none yet"}</button><button class="${allDay === "last" ? "a" : ""}" data-allday="last">Last trading day · ${esc(lastDate())}</button></span>`;
  }
  function allInfos() {
    const out = [], last = allDay === "last" && lastDays().length > 0;
    for (const m of PLAT.data.markets || []) {
      if (!m.up) continue;
      // the last trading day: today's setups as they are, and that day's closed trades from the record
      const trades = last ? ((m.last_day || {}).trades || []) : m.today_trades;
      const rows = last ? (m.rows || []).filter((r) => !openNow(r) && !rowInfo(r).closed).concat(recordRows([], trades)) : withRecords(m.rows, trades);
      for (const r of rows) {
        const rr = Object.assign({}, r, {k: `${m.symbol}|${r.k || ((r.v || {}).Strike + (r.v || {}).Type + (r.v || {}).Side)}`});
        out.push(recInfo(Object.assign(rowInfo(rr), {r: rr, sym: m.label || m.symbol, symKey: m.symbol, mkt: m, self: !!m.self, tr: trades})));
      }
    }
    return out.concat(futInfos(!!last));
  }
  // the Futures watchlist (TEST): each future's planned BUY / SELL with its levels, its open trade and
  // today's closed ones, as rows of the same list
  function futInfos(lastDay) {
    const F = (PLAT.data || {}).futures || {}, out = [];
    const mkt = {label: "Futures", symbol: "FUT", url: "", self: false, fut: true, feed_running: !!F.up};
    for (const f of F.rows || []) {
      const sides = new Map();
      for (const o of f.orders || []) if (!sides.has(o.side)) sides.set(o.side, o);
      if (f.open && !sides.has(f.open.side)) sides.set(f.open.side, null);
      const mk = (k, v, tag, extra) => out.push(Object.assign(rowInfo({k, tag, v}), {r: {k, tag, v, rec: !!(extra || {}).rec}, fut: true, label: f.symbol,
        sym: `${f.symbol} · futures`, symKey: f.symbol, mkt, self: false, tr: f.trades || []}, extra || {}));
      const tgs = (a) => Object.fromEntries((a || []).map((t, j) => [`T${j + 1}`, t || ""]));
      for (const [side, o] of sides) {
        if (lastDay) continue;
        const st = (side === "BUY" ? f.buy : f.sell) || {}, op = f.open && f.open.side === side ? f.open : null, buy = side === "BUY";
        const v = Object.assign({Strike: f.symbol, Type: "FUT", Side: buy ? "🟢 BUY" : "🔴 SELL", Expiry: f.expiry || "", LTP: f.ltp,
          "Trading Zone": "FUT", Signal: st.signal || (o ? `Plan ${side} @ ${o.level}` : ""),
          Status: op ? (op.hit ? `Target ${op.hit} Hit` : "Active") : "Waiting",
          Entry: op ? op.entry : o && o.entry, SL: op ? op.sl : o && o.sl}, tgs(op ? op.targets : o && o.targets));
        const tag = op ? (buy ? "active_buy" : "active_sell") : /CONFIRMED|RECLAIM|SWEEP/.test(st.state || "") ? (buy ? "ready_buy" : "ready_sell") : "";
        const i = mk(`FUT|${f.symbol}|${side}`, v, tag);
      }
      if (lastDay) continue;
      for (const t of (f.trades || []).filter((t) => t.status === "CLOSED")) {
        const buy = t.side === "BUY";
        mk(`FUT|${f.symbol}|${t.id}`, {Strike: f.symbol, Type: "FUT", Side: buy ? "🟢 BUY" : "🔴 SELL", Expiry: f.expiry || "", LTP: t.exit,
          "Trading Zone": "FUT", Signal: t.reason || "", Status: /SL/.test(t.kind || "") && !/Trailing/.test(t.kind || "") ? "SL Hit" : (t.kind || "Exit"),
          Entry: t.entry, SL: t.sl}, "", {rec: true, tr: [t]});
      }
    }
    for (const i of out) { if (i.r.rec) { i.trade = true; i.closed = true; } i.stage = stageOf(i); }
    return out;
  }
  const nameOf = (i) => i.fut ? `${i.label} FUT` : `${strikeNum(i.v.Strike)} ${i.v.Type}`;
  // Open trades on an engine whose live scanner is stopped: listed from the record, but nobody watches
  // their SL, targets or square-off until the scanner runs again. Say so plainly, above the list.
  function paintWatchWarn(s) {
    let box = q("#ck-warn");
    if (!box) { box = document.createElement("div"); box.id = "ck-warn"; q("#ck-notes").prepend(box); }
    const off = [];
    for (const i of infos) {
      if (i.stage !== "trade") continue;
      if (i.fut) continue;                                   // the futures watchlist says its own state (F)
      const running = i.mkt ? i.mkt.feed_running : s.feed_running;
      if (running) continue;
      const name = i.sym || (s.controls || {}).symbol || "This symbol", g = off.find((x) => x.name === name);
      g ? g.n++ : off.push({name, n: 1, self: i.mkt ? !!i.mkt.self : true, url: (i.mkt || {}).url});
    }
    let miss = "";
    if (allOn()) {
      const ms = (PLAT.data.markets || []).filter((m) => m.enabled && !m.up);
      if (ms.length) miss = `<div class="ck-warn miss"><b>Data missing from ${ms.map((m) => esc(m.label || m.symbol)).join(", ")}.</b> ${ms.map((m) => `${esc(m.label || m.symbol)}: ${esc(m.error || "not answering")}`).join(" · ")}. Their setups and trades are not in this list until they answer.</div>`;
      const F = PLAT.data.futures;
      if (F && !F.up && (F.rows || []).length === 0 && F.note && !/Add a future/.test(F.note)) miss += `<div class="ck-warn miss"><b>Futures data missing.</b> ${esc(F.note)}</div>`;
    }
    const nOff = off.reduce((a, g) => a + g.n, 0);
    const h = miss + (off.length ? `<div class="ck-warn"><b>Live scanner is off on ${off.map((g) => esc(g.name)).join(", ")}.</b> ${nOff} open trade${nOff > 1 ? "s are" : " is"} not being watched: no SL, target or square-off until the scanner runs.
      <button class="btn sm go" data-ck="startall">▶ Start live scanner (all symbols)</button></div>` : "");
    if (box.innerHTML !== h) box.innerHTML = h;
  }
  window.cockpitRender = function (s) {
    infos = allOn() ? allInfos()
      : withRecords(s.rows, s.today_trades).map((r) => recInfo(Object.assign(rowInfo(r), {r, self: true})));
    document.body.classList.toggle("ck-all", !!allOn());
    paintWatchWarn(s);
    if (!sel && infos.length && innerWidth >= 900) sel = (infos.find((i) => i.stage === "trade") || infos[0]).r.k;
    paintFilt(); paintList(s); paintDetail(s); paintTop(s); paintTiles(s);
  };
  window.addEventListener("pending-change", () => { if (S) paintDetail(S); });
  // the chart desk (analyst.js) reads the same rows and opens the same detail panel and drawers
  window.CK = {infos: () => infos, tradeOf, nameOf, posOf, booked, allOn, allDay: () => allDay, openDrawer, closeDrawer,
    select(k) { sel = k; store.set("sel", sel); q("#ck-d").classList.add("open"); if (S) cockpitRender(S); },
    closeDetail() { q("#ck-d").classList.remove("open"); }, store};

  // ── clicks ──
  async function exitMany(ids) {
    const ps = (((S || {}).orders || {}).positions || []).filter((p) => ids.includes(p.id));
    if (!ps.length) return;
    if (!(await confirmBox(`Exit ${ps.length} position${ps.length > 1 ? "s" : ""} now?`,
      ps.map((p) => `${p.strike} ${p.type} (${p.source}), ${p.filled}/${p.qty} filled`).join("\n") + "\n\nPending entries are cancelled, Dhan SLs cancelled, then the filled quantity is sold.", "Exit all"))) return;
    for (const p of ps) { const r = await api("/api/orders/exit", {id: p.id}); toast(r.ok === false ? (r.error || "Not sent") : (r.message || "Exit sent"), r.ok === false); }
    poll();
  }
  shell.addEventListener("click", async (e) => {
    const t = e.target, c = (s) => t.closest(s);
    let b;
    if ((b = c("[data-pick]"))) { const k = b.dataset.pick; picked.has(k) ? picked.delete(k) : picked.add(k); if (S) cockpitRender(S); return; }
    if (c("[data-pickall]")) { const list = infos.filter(passes); const all = list.every((i) => picked.has(i.r.k)); list.forEach((i) => (all ? picked.delete(i.r.k) : picked.add(i.r.k))); if (S) cockpitRender(S); return; }
    if ((b = c("[data-bulk]"))) {
      const k = b.dataset.bulk, rows = infos.filter((i) => picked.has(i.r.k));
      if (k === "clear") picked.clear();
      if (k === "delete") {
        const items = [...new Map(rows.map((i) => rowItem(i.r.k)).filter(Boolean).map((it) => [`${it.strike}|${it.type}|${it.expiry}`, it])).values()];
        if (await deleteItems(items, `${items.length} selected strike${items.length > 1 ? "s" : ""}`)) picked.clear();
      }
      if (k === "exit") await exitMany(rows.map(posOf).filter(Boolean).map((p) => p.id));
      if (S) cockpitRender(S); return;
    }
    if ((b = c("[data-allday]"))) { allDay = b.dataset.allday; store.set("allday", allDay); if (S) cockpitRender(S); return; }
    if ((b = c("[data-filt]"))) {
      const v = b.dataset.filt;
      if (!v) filt.clear(); else filt.has(v) ? filt.delete(v) : filt.add(v);
      store.set("filt", [...filt]); if (S) cockpitRender(S); return;
    }
    if ((b = c("[data-elv]"))) { const [side, v] = b.dataset.elv.split("|"); pickEntryLevel(side, v); return; }
    if ((b = c("[data-zn]"))) { const [tf, side, z] = b.dataset.zn.split("|"); toggleStrikeZone(tf, side, z); return; }
    if ((b = c("[data-drawer]"))) { const k = b.dataset.drawer; if (drawer === k) closeDrawer(); else openDrawer(k); return; }
    if ((b = c("[data-ck]"))) {
      const k = b.dataset.ck, o = (S || {}).orders || {};
      if (k === "live" && o.test_mode) document.getElementById("b-mode").click();
      if (k === "test" && !o.test_mode) document.getElementById("b-mode").click();
      if (k === "auto") document.getElementById("b-auto").click();
      if (k === "stop") document.getElementById("b-kill").click();
      if (k === "start") document.getElementById("b-start").click();
      if (k === "startall") act("/api/start", {}, "Starting the live scanner on every symbol…");   // works while this one already runs
      if (k === "drwclose") closeDrawer();
      if (k === "addsym") {
        openDrawer("symbols");
        const inp = document.getElementById("pl-add");
        if (inp && !document.getElementById("pl-add-row").hidden) setTimeout(() => inp.focus(), 50);
        else toast("Symbols are added on the NIFTY dashboard (127.0.0.1:8780)");
      }
      if (k === "dclose") { q("#ck-d").classList.remove("open"); }
      if (k === "edit" || k === "exit") { const x = document.querySelector(`#po-body [data-${k}="${CSS.escape(b.dataset.id)}"]`); if (x) x.click(); }
      if (k === "del") { const it = rowItem(sel); if (it) deleteItems([it], `${it.strike} ${it.type} ${it.expiry}`); }
      if (k === "manual") {
        const it = rowItem(sel); openDrawer("orders");
        const m = document.getElementById("mo-contract");
        if (it && m) { m.value = `${it.expiry}|${it.type}|${it.strike}`; m.dispatchEvent(new Event("change")); }
      }
      return;
    }
    if ((b = c("[data-row]"))) {
      sel = b.dataset.row; store.set("sel", sel);
      q("#ck-d").classList.add("open");
      if (S) cockpitRender(S);
    }
  });
  shell.addEventListener("keydown", (e) => { if ((e.key === "Enter" || e.key === " ") && e.target.matches("[data-row]")) { e.preventDefault(); e.target.click(); } });
  document.addEventListener("keydown", (e) => {
    // Esc closes the drawer even while typing in it (the open dialogs close themselves first)
    if (e.key === "Escape" && drawer && !document.querySelector(".modal:not([hidden])") && !(q("#ck-cmd") && !q("#ck-cmd").hidden)) { closeDrawer(); e.target.blur && e.target.blur(); return; }
    if (/INPUT|SELECT|TEXTAREA/.test(e.target.tagName) || e.metaKey || e.ctrlKey || e.altKey) return;
    if (document.querySelector(".modal:not([hidden])") || (q("#ck-cmd") && !q("#ck-cmd").hidden)) return;
    if (e.key === "Escape") { if (drawer) closeDrawer(); else q("#ck-d").classList.remove("open"); return; }
    const key = e.key.toUpperCase();
    const hit = [["cmd", "K"], ...Object.entries(DRAW).map(([k, [x]]) => [k, x]), ...Object.entries(ACTS).map(([k, [x]]) => [k, x])].find(([, x]) => x === key);
    if (hit) { e.preventDefault(); if (drawer === hit[0]) closeDrawer(); else openDrawer(hit[0]); }
  });
})();
