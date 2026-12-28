// Premium look (AJ, 28 Dec): the section bar, the spot sparkline, the moving background,
// the entrance animation and back-to-top. Looks only: it reads what glass.js already shows and
// never calls the API, changes a setting or touches an order. Loaded last, after fold.js.
"use strict";
(() => {
  const q = (s, r = document) => r.querySelector(s);
  const qa = (s, r = document) => [...r.querySelectorAll(s)];
  const wrap = q(".wrap");
  if (!wrap) return;

  // background layers, drawn once
  for (const c of ["pm-sky", "pm-grid"]) { const d = document.createElement("div"); d.className = c; d.setAttribute("aria-hidden", "true"); document.body.prepend(d); }

  // ── section bar ──
  // Known sections get a short name and icon; any other section with an id and a title
  // (for example one added later) joins the bar under its own title.
  const KNOWN = {
    "live-card": ["Live", "●"], "up-card": ["Upcoming", "◎"], "ord-card": ["Orders", "⇄"],
    "sz-card": ["Zones", "◇"], "el-card": ["Entry", "⌖"], "pl-card": ["Symbols", "▦"],
    "wl-card": ["Watchlist", "☰"], "sc-card": ["Scanner", "▶"], "ms-card": ["Structure", "△"],
    "mtf-card": ["Pivots", "≡"],
  };
  const sections = () => qa(".wrap > section.card[id], .wrap > details.card[id], .wrap > .grid > section.card[id]")
    .filter((s) => !s.closest(".modal"));
  const hdr = q("header.hdr");
  const nav = document.createElement("nav");
  nav.className = "pm-nav"; nav.setAttribute("aria-label", "Sections");
  hdr.appendChild(nav);

  function title(s) {
    if (KNOWN[s.id]) return KNOWN[s.id];
    const h = q("h3", s);
    const t = h ? (h.firstChild && h.firstChild.nodeType === 3 ? h.firstChild.textContent : h.textContent) : s.id;
    return [t.replace(/[·:].*$/, "").trim() || s.id, "•"];
  }
  let built = "";
  function buildNav() {
    const list = sections();
    const key = list.map((s) => s.id).join(",");
    if (key === built) return;
    built = key;
    nav.innerHTML = "";
    for (const s of list) {
      const [name, ic] = title(s);
      const b = document.createElement("button");
      b.type = "button"; b.dataset.go = s.id;
      const i = document.createElement("span"); i.className = "ic"; i.textContent = ic;
      const t = document.createElement("span"); t.textContent = name;
      const n = document.createElement("span"); n.className = "n mono";
      b.append(i, t, n);
      nav.appendChild(b);
    }
    watch();
  }
  nav.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-go]"); if (!b) return;
    const s = document.getElementById(b.dataset.go); if (!s) return;
    if (s.classList.contains("folded")) { const h = q(".fold-hint", s); if (h) h.click(); }
    if (s.tagName === "DETAILS" && !s.open) s.open = true;
    s.scrollIntoView({block: "start"});
  });

  // which section is on screen
  let io;
  function watch() {
    if (io) io.disconnect();
    io = new IntersectionObserver((ents) => {
      for (const en of ents) if (en.isIntersecting) {
        for (const b of nav.children) {
          const on = b.dataset.go === en.target.id;
          b.classList.toggle("a", on);
          if (on && nav.scrollWidth > nav.clientWidth) nav.scrollLeft = Math.max(0, b.offsetLeft - nav.clientWidth / 2 + b.offsetWidth / 2);
        }
      }
    }, {rootMargin: "-35% 0px -60% 0px"});
    sections().forEach((s) => io.observe(s));
  }

  // counts on the bar: live trades, open Dhan orders, and red when a closed section has something urgent
  function badges() {
    for (const b of nav.children) {
      const s = document.getElementById(b.dataset.go), n = q(".n", b);
      if (!s || !n) continue;
      let v = "";
      if (s.id === "live-card") v = (q("#lt-count") || {}).textContent || "";
      else if (s.id === "ord-card") v = (q("#po-count") || {}).textContent || "";
      else { const c = q(".count", s); if (c) v = c.textContent; }
      if (v === "0") v = "";
      if (n.textContent !== v) n.textContent = v;
      n.classList.toggle("r", s.classList.contains("urgent"));
    }
  }

  // ── spot sparkline: the last few minutes of the price shown in the first box ──
  const spot = q(".kpi.spotk");
  const NS = "http://www.w3.org/2000/svg";
  let svg, line, fill, dot, pts = [], who = "";
  if (spot) {
    svg = document.createElementNS(NS, "svg");
    svg.setAttribute("class", "pm-spark"); svg.setAttribute("viewBox", "0 0 200 42"); svg.setAttribute("preserveAspectRatio", "none");
    svg.setAttribute("aria-hidden", "true");
    svg.innerHTML = '<defs><linearGradient id="pmSg" x1="0" x2="1"><stop offset="0" stop-color="#5fc8d0" stop-opacity=".2"/><stop offset="1" stop-color="#9ef0ec"/></linearGradient>' +
      '<linearGradient id="pmSf" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="#5fc8d0" stop-opacity=".28"/><stop offset="1" stop-color="#5fc8d0" stop-opacity="0"/></linearGradient></defs>' +
      '<path class="f"/><path class="l"/><circle r="2.2"/>';
    spot.appendChild(svg);
    [fill, line, dot] = [q("path.f", svg), q("path.l", svg), q("circle", svg)];
  }
  function spark() {
    if (!svg) return;
    const t = (q("#u-title") || {}).textContent || "";
    if (t !== who) { who = t; pts = []; }
    const v = parseFloat(((q("#u-price") || {}).textContent || "").replace(/[^0-9.\-]/g, ""));
    if (!isFinite(v) || v <= 0) { svg.style.display = "none"; return; }
    pts.push(v); if (pts.length > 240) pts.shift();
    if (document.hidden || pts.length < 3) { svg.style.display = pts.length < 3 ? "none" : ""; return; }
    svg.style.display = "";
    let lo = Math.min(...pts), hi = Math.max(...pts);
    if (hi - lo < 1e-9) { svg.style.display = "none"; return; }
    const W = 200, H = 42, dx = W / (pts.length - 1);
    let d = "";
    pts.forEach((p, i) => { d += (i ? "L" : "M") + (i * dx).toFixed(1) + " " + (H - 3 - (p - lo) / (hi - lo) * (H - 8)).toFixed(1); });
    line.setAttribute("d", d);
    fill.setAttribute("d", d + `L${W} ${H}L0 ${H}Z`);
    const y = H - 3 - (pts[pts.length - 1] - lo) / (hi - lo) * (H - 8);
    dot.setAttribute("cx", W); dot.setAttribute("cy", y.toFixed(1));
  }

  // ── market pulse: the price on the daily pivot ladder (values read from the pivots table) ──
  const kp = q(".wrap > .kpis");
  const pulse = document.createElement("section");
  pulse.className = "glass pm-pulse"; pulse.hidden = true; pulse.setAttribute("aria-label", "Price on the daily pivots");
  pulse.innerHTML = '<div class="lbl">Daily pivots<b class="pm-px">--</b></div><div class="pm-lad"><div class="bar"></div></div><div class="zone pm-zone"></div>';
  if (kp) kp.after(pulse);
  const lad = q(".pm-lad", pulse);
  let ladKey = "";
  function ladder() {
    const row = qa("#mtf-body tr").find((r) => /daily/i.test((r.cells[0] || {}).textContent || ""));
    const px = parseFloat(((q("#u-price") || {}).textContent || "").replace(/[^0-9.\-]/g, ""));
    if (!row || row.cells.length < 9 || !isFinite(px)) { pulse.hidden = true; return; }
    const names = ["S3", "S2", "S1", "P", "R1", "R2", "R3"];
    const lv = [...row.cells].slice(2, 9).map((c) => parseFloat(c.textContent.replace(/[^0-9.\-]/g, "")));
    if (lv.some((v) => !isFinite(v))) { pulse.hidden = true; return; }
    pulse.hidden = false;
    const lo = lv[0] - (lv[6] - lv[0]) * .04, hi = lv[6] + (lv[6] - lv[0]) * .04;
    const at = (v) => Math.max(0, Math.min(100, (v - lo) / (hi - lo) * 100));
    const key = lv.join(",");
    if (key !== ladKey) {
      ladKey = key;
      qa(".tk", lad).forEach((t) => t.remove());
      names.forEach((n, i) => {
        const t = document.createElement("div");
        t.className = "tk " + (n === "P" ? "p" : n[0] === "S" ? "s" : "r");
        t.style.left = at(lv[i]) + "%";
        t.textContent = n;
        const v = document.createElement("i"); v.textContent = lv[i].toLocaleString("en-IN", {maximumFractionDigits: 0});
        t.appendChild(v); lad.appendChild(t);
      });
    }
    let me = q(".me", lad);
    if (!me) { me = document.createElement("div"); me.className = "me"; lad.appendChild(me); }
    me.style.left = at(px) + "%";
    q(".pm-px", pulse).textContent = (q("#u-price") || {}).textContent;
    const z = (q("#u-zone") || {}).textContent || "";
    const ze = q(".pm-zone", pulse);
    if (ze.textContent !== z) ze.textContent = z;
  }

  // ── entrance, once ──
  const blocks = [hdr, ...qa(".wrap > .kpis > .kpi"), ...qa(".wrap > section, .wrap > details, .wrap > .grid > section")];
  blocks.forEach((b, i) => { if (b) { b.style.setProperty("--i", Math.min(i, 14)); b.classList.add("pm-in"); } });
  setTimeout(() => blocks.forEach((b) => b && b.classList.remove("pm-in")), 1600);

  // ── back to top ──
  const top = document.createElement("button");
  top.className = "pm-top"; top.type = "button"; top.title = "Back to top"; top.setAttribute("aria-label", "Back to top"); top.textContent = "↑";
  top.addEventListener("click", () => window.scrollTo({top: 0}));
  document.body.appendChild(top);
  let ticking = false;
  window.addEventListener("scroll", () => {
    if (ticking) return; ticking = true;
    requestAnimationFrame(() => { top.classList.toggle("show", scrollY > 600); ticking = false; });
  }, {passive: true});

  buildNav(); ladder();
  setInterval(() => { buildNav(); badges(); spark(); ladder(); }, 1000);
})();
