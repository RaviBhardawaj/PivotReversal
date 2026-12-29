// Live scanners on every symbol (AJ, 28 Dec: "one live scanner run on all symbols"): one strip, in the
// cockpit bar and in the Live scanner control card, with each symbol's scanner and the futures
// watchlist: running or not, and why (hover or tap a chip). "Start all" presses START once for every
// symbol switched on (the same as START on any page). STOP is not here: it stays on each page.
"use strict";
(function () {
  const DOT = {running: "●", waiting: "◔", loading: "◌", starting: "◌", closed: "○", stopped: "■", off: "○", blocked: "⚠", error: "⚠"};
  let last = null, busy = false;

  function boxes() {
    const out = [];
    for (const [host, cls] of [["ck-sub", "scn ck"], ["sc-card", "scn card"]]) {
      const h = document.getElementById(host);
      if (!h) continue;
      let b = h.querySelector(":scope > .scn");
      if (!b) { b = document.createElement("div"); b.className = cls; host === "ck-sub" ? h.prepend(b) : h.append(b); }
      out.push(b);
    }
    return out;
  }

  function paint(d) {
    const list = (d && d.scanners) || [];
    const startable = list.some((x) => x.symbol !== "FUTURES" && !x.running && ["off", "waiting", "stopped", "closed"].includes(x.status));
    const chips = list.map((x) => `<span class="scn-c ${esc(x.status)}" title="${esc(x.label)}: ${esc(x.reason)}" tabindex="0">`
      + `<i>${DOT[x.status] || "○"}</i>${esc(x.label)}<small>${esc(x.running ? "running" : x.status)}</small></span>`).join("");
    const why = list.filter((x) => !x.running).map((x) => `${esc(x.label)}: ${esc(x.reason)}`)
      .concat(list.filter((x) => x.levels_note).map((x) => `<b class="dn">${esc(x.label)} levels:</b> ${esc(x.levels_note)}`)).join(" · ");
    const dh = (d && d.dhan) || {};
    const aside = dh.aside ? `<div class="scn-why small dn"><b>⚠ ${esc(dh.message || "Dhan login is in use on another computer.")}</b>`
      + (dh.warning ? ` <b>${esc(dh.warning)}</b>` : "") + ` <button class="btn sm scn-take" type="button">Take over Dhan here</button></div>` : "";
    const h = list.length ? `<span class="scn-h">Scanners ${d.running}/${d.total}</span>${chips}`
      + (startable ? `<button class="btn go sm scn-go" type="button"${busy ? " disabled" : ""}>▶ Start all</button>` : "")
      + (why ? `<div class="scn-why small">${why}</div>` : "") + aside : "";
    for (const b of boxes()) if (b.innerHTML !== h) b.innerHTML = h;
  }

  async function poll() {
    try {
      const r = await fetch("/api/platform/scanners");
      if (r.ok) { last = await r.json(); paint(last); }
    } catch (e) { /* engine restarting: keep the last strip */ }
  }

  document.addEventListener("click", async (e) => {
    const c = e.target.closest(".scn-c");
    if (c) { toast(c.title); return; }
    if (e.target.closest(".scn-take")) {
      const r = await api("/api/dhan/take-over", {});
      toast(r.message || r.error || "Taking over", r.ok === false); setTimeout(poll, 1500); return;
    }
    if (!e.target.closest(".scn-go") || busy) return;
    busy = true; paint(last);
    const r = await api("/api/start", {});
    toast(r.ok === false ? (r.error || "Start failed") : "Starting the live scanner on every symbol…", r.ok === false);
    setTimeout(() => { busy = false; poll(); }, 4000);
  });
  poll();
  setInterval(poll, 10000);
})();
