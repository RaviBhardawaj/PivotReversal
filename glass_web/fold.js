// Shorter page (AJ, 28 Dec): every main section opens and closes like Strike zones and Entry levels,
// with a one-line summary while it is closed. Click the section's title (or Show / Hide) to switch.
// Live trades starts open, the others closed; what you open or close is remembered on this Mac.
// A closed section still shows anything urgent in red in its summary: an open Dhan order, an
// order note or error, a strike on entry.
"use strict";
const FOLD = [
  {id: "live-card", open: true, sum: () => {
    const n = +$("lt-count").textContent || 0;
    const day = ($("lt-summary").textContent || "").match(/Day total[^·]*/);
    return {t: `${n} live${day ? " · " + day[0].trim() : ""}`, urgent: false};
  }},
  {id: "up-card", open: true, sum: () => ({t: ($("up-summary").textContent || "").trim(), urgent: false})},
  {id: "ord-card", open: false, sum: () => {
    const p = (((typeof S !== "undefined" && S) || {}).orders || {}).positions || [];
    const open = p.filter((x) => x.can_exit).length, notes = p.filter((x) => x.note).length;
    if (!p.length) return {t: "No Dhan orders today · open to place one", urgent: false};
    return {t: `${open} open · ${p.length - open} closed${notes ? ` · ${notes} need a look` : ""}`, urgent: open > 0 || notes > 0};
  }},
  {id: "wl-card", open: false, sum: () => {
    const rows = [...$("d-body").querySelectorAll("tr")].filter((r) => !r.classList.contains("empty"));
    const on = rows.filter((r) => /Entry on|ENTRY|Active/i.test(r.textContent)).length;
    return {t: `${rows.length} strikes${on ? ` · ${on} on entry` : ""}`, urgent: false};
  }},
  {id: "sc-card", open: false, sum: () => {
    const run = !$("b-stop").disabled;
    return {t: `${$("c-symbol").value || ""} ${$("c-expiry").value || ""} · ${run ? "running" : "stopped"}`, urgent: false};
  }},
  {id: "ms-card", open: false, sum: () => ({t: `${$("u-zone").textContent} · ${$("u-direction").textContent}`, urgent: false})},
  {id: "mtf-card", open: false, sum: () => {
    const r = $("mtf-body").querySelector("tr");
    return {t: r ? [...r.cells].slice(0, 2).map((c) => c.textContent).join(" ") : "--", urgent: false};
  }},
];

function foldSet(card, open, save) {
  card.classList.toggle("folded", !open);
  const h = card.querySelector(".fold-hint");
  if (h) h.textContent = open ? "Hide ▴" : "Show ▾";
  if (save) setPref("fold_" + card.id, open ? "1" : "0");
  foldSummaries();
}
for (const f of FOLD) {
  const card = $(f.id); if (!card) continue;
  let head = card.querySelector(":scope > .card-h");
  if (!head) {                                  // a plain title: give it a header row like the others
    const t = card.querySelector(":scope > h3");
    head = document.createElement("div"); head.className = "card-h";
    t.before(head); head.appendChild(t);
  }
  const h3 = head.querySelector("h3");
  head.classList.add("fold-head");
  const now = document.createElement("span"); now.className = "mono el-now fold-now";
  const hint = document.createElement("button"); hint.type = "button"; hint.className = "btn sm fold-hint";
  h3.after(now); head.appendChild(hint);
  h3.classList.add("fold-title"); h3.title = "Show or hide this section";
  const toggle = () => foldSet(card, card.classList.contains("folded"), true);
  h3.addEventListener("click", toggle); hint.addEventListener("click", toggle);
  foldSet(card, pref("fold_" + f.id, f.open ? "1" : "0") === "1", false);
}
function foldSummaries() {
  for (const f of FOLD) {
    const card = $(f.id); if (!card || !card.classList.contains("folded")) continue;
    let s; try { s = f.sum(); } catch (e) { s = {t: "", urgent: false}; }
    const el = card.querySelector(".fold-now");
    el.textContent = s.t; el.classList.toggle("dn", !!s.urgent); card.classList.toggle("urgent", !!s.urgent);
  }
}
setInterval(foldSummaries, 1000);
