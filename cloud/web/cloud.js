// Web dashboard (pages.dev) bridge. Loaded before glass.js: the same glass dashboard page runs here,
// and its /api/... calls are answered from Supabase instead of the local app:
//   GET  → the latest data the engine sent (cloud_sync.py), per market
//   POST → a button press, stored in "commands" and run by the engine on the computer (owner only)
// It also adds the sign-in screen and the top bar (Report, Sign out).
"use strict";
(function () {
  const C = window.PIVOT_CLOUD;
  const sb = window.supabase.createClient(C.url, C.key, {auth: {persistSession: true, autoRefreshToken: true}});
  window.PIVOT_SB = sb;
  const realFetch = window.fetch.bind(window);
  const m = location.pathname.match(/\/m\/([A-Za-z0-9_-]+)/);
  const MARKET = (m ? m[1] : "NIFTY").toUpperCase();
  const LABELS = {NIFTY: "NIFTY", CRUDEOIL: "CRUDE OIL", DEMONIFTY: "NIFTY (DEMO)", DEMOCRUDE: "CRUDE OIL (DEMO)"};
  // DEMO markets: sample data made by the demo engine (tests/run_glass_demo.py), never real trades
  const DEMO = MARKET.startsWith("DEMO");
  const MARKETS = DEMO ? [{key: "DEMONIFTY", url: "/m/DEMONIFTY/"}, {key: "DEMOCRUDE", url: "/m/DEMOCRUDE/"}]
                       : [{key: "NIFTY", url: "/"}, {key: "CRUDEOIL", url: "/m/CRUDEOIL/"}];
  const KINDS = {"/api/state": "state", "/api/next-day-plan": "next_day_plan", "/api/orders/recent": "orders_recent",
                 "/api/ai": "ai", "/api/mapped-strikes": "mapped_strikes"};
  let me = {email: "", role: ""};
  const cache = {};

  const json = (obj, status = 200) => new Response(JSON.stringify(obj), {status, headers: {"Content-Type": "application/json"}});

  async function unpack(b64) {
    const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
    const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
    return JSON.parse(await new Response(stream).text());
  }

  // latest data of one kind for one market, read at most every pollS seconds
  async function snapshot(market, kind) {
    const k = market + "|" + kind, c = cache[k], now = Date.now();
    if (c && now - c.at < C.pollS * 1000) return c.val;
    if (c && c.busy) return c.busy;
    const job = (async () => {
      const {data, error} = await sb.from("snapshots").select("data,updated_at").eq("market", market).eq("kind", kind).maybeSingle();
      if (error) throw new Error(error.message);
      const val = data ? Object.assign(await unpack(data.data), {updated_at: data.updated_at}) : null;
      cache[k] = {at: Date.now(), val};
      return val;
    })();
    cache[k] = Object.assign(c || {at: 0}, {busy: job});
    try { return await job; } finally { if (cache[k]) delete cache[k].busy; }
  }

  const fresh = (snap) => snap && Date.now() / 1000 - (snap.pushed_at || 0) < C.offlineAfterS;
  if (DEMO) document.addEventListener("DOMContentLoaded", () => {
    const b = document.createElement("div");
    b.className = "glass banner cl-demo";
    b.textContent = "DEMO: sample data to show how the dashboard works. Not real prices or trades. Buttons are off here.";
    const w = document.querySelector(".wrap");
    if (w) w.insertBefore(b, w.children[1] || null);
  });
  const ago = (t) => new Date(t * 1000).toLocaleString("en-IN", {hour: "2-digit", minute: "2-digit", day: "numeric", month: "short"});

  // The cloud runner's heartbeat (every 2 minutes, also nights and weekends)
  async function runnerAlive() {
    const h = await snapshot("RUNNER", "heartbeat").catch(() => null);
    return !!h && Date.now() / 1000 - (h.pushed_at || 0) < 300;
  }
  const SLEEP_TEXT = "The cloud engine is on and waiting for the next market day: it starts by itself at 09:00. "
    + "To map strikes or see the next-day plan now, press ▶ Start now at the bottom (owner).";

  async function getState() {
    const s = await snapshot(MARKET, "state");
    const alive = !DEMO && (s ? !fresh(s) : true) && await runnerAlive();
    window.PIVOT_WAIT_TEXT = alive ? SLEEP_TEXT
      : `No data from the ${LABELS[MARKET] || MARKET} engine yet. It appears once the cloud engine or your computer runs the app.`;
    if (!s) return {ready: false};
    const st = s.data || {};
    if (!fresh(s)) {
      st.feed_running = false;
      st.start_enabled = false; st.stop_enabled = false;
      st.status = alive ? {text: SLEEP_TEXT + ` Last data: ${ago(s.pushed_at)}.`, color: "#fbbf24"}
        : {text: `Engine offline since ${ago(s.pushed_at)}: the cloud engine and your computer are both off. Showing its last data.`, color: "#f87171"};
    }
    return st;
  }

  async function wakeEngine() {
    const ok = confirm("The engine is sleeping because the market is closed.\n\nStart it now? It takes about 3 minutes to log in. "
      + "It then maps strikes and shows the next-day plan, and stays on for 30 minutes. No trades are taken while the market is closed.");
    if (!ok) return {ok: false, error: "Not started."};
    const {error} = await sb.rpc("owner_wake");
    if (error) return {ok: false, error: "Could not start it: " + error.message};
    return {ok: true, message: "Starting the engine. Wait about 3 minutes, then press the button again."};
  }

  async function sendCommand(path, body) {
    if (DEMO) return {ok: false, error: "Demo: buttons are off on sample data."};
    if (me.role !== "owner") return {ok: false, error: "View-only login: only the owner can press buttons."};
    const s = await snapshot(MARKET, "state");
    if (!fresh(s)) {
      if (await runnerAlive()) return wakeEngine();
      return {ok: false, error: "The engine is offline (the cloud engine and your computer are both off), so the button can't run now."};
    }
    const {data, error} = await sb.from("commands").insert({market: MARKET, path, body: body || {}}).select("id").single();
    if (error) return {ok: false, error: /row-level security/i.test(error.message) ? "Not allowed from the web page (LIVE mode and keys stay on the computer)." : error.message};
    const until = Date.now() + 45000;
    while (Date.now() < until) {
      await new Promise((r) => setTimeout(r, 1000));
      const {data: row} = await sb.from("commands").select("status,result").eq("id", data.id).maybeSingle();
      if (row && row.status === "done") { for (const k in cache) cache[k].at = 0; return row.result || {ok: true}; }
      if (row && row.status === "expired") return {ok: false, error: "The engine did not pick it up in time."};
    }
    return {ok: false, error: "No answer from the engine yet; check again in a moment."};
  }

  async function answer(url, opt) {
    const path = url.pathname.replace(/^\/m\/[^/]+/, "");
    const method = ((opt && opt.method) || "GET").toUpperCase();
    if (path === "/api/markets") {
      return json({ok: true, self: LABELS[MARKET] || MARKET,
                   markets: MARKETS.map((x) => ({label: LABELS[x.key], url: x.url, active: x.key === MARKET}))});
    }
    if (!me.role) return json({ready: false, ok: false, error: "Not signed in"});
    if (path.endsWith("/api/health")) {
      const mk = (url.pathname.match(/\/m\/([^/]+)/) || [0, "NIFTY"])[1].toUpperCase();
      const s = await snapshot(mk, "state").catch(() => null);
      if (!fresh(s)) throw new TypeError("offline");
      return json({ok: true});
    }
    if (method === "POST") {
      let body = {};
      try { body = JSON.parse((opt && opt.body) || "{}"); } catch (e) { /* empty */ }
      return json(await sendCommand(path, body));
    }
    if (path === "/api/state") return json(await getState());
    if (path === "/api/settings") return json({ok: false, error: "Settings and keys are only on the computer running the app."});
    const kind = KINDS[path];
    if (kind) {
      const s = await snapshot(MARKET, kind);
      return json(s ? s.data : {ok: false, error: "Not sent by the engine yet"});
    }
    return json({ok: false, error: "Not available on the web dashboard"}, 404);
  }

  window.fetch = function (input, opt) {
    const url = new URL(typeof input === "string" ? input : input.url, location.href);
    if (url.origin === location.origin && /\/api\//.test(url.pathname)) return answer(url, opt);
    return realFetch(input, opt);
  };

  // ── sign in ──
  function loginBox() {
    let el = document.getElementById("cl-login");
    if (el) return el;
    el = document.createElement("div");
    el.id = "cl-login";
    el.innerHTML = `<form class="glass cl-card" autocomplete="on">
      <div class="logo">◆</div><h2>Trap Reversal</h2><p class="small">Private dashboard. Sign in with your email and password.</p>
      <input id="cl-email" type="email" placeholder="Email" autocomplete="username" required>
      <input id="cl-pass" type="password" placeholder="Password" autocomplete="current-password" required>
      <button class="btn" id="cl-go" type="submit">Sign in</button>
      <p class="small" id="cl-msg"></p></form>`;
    document.body.appendChild(el);
    el.querySelector("form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const msg = document.getElementById("cl-msg");
      msg.textContent = "Signing in…";
      const {error} = await sb.auth.signInWithPassword({email: document.getElementById("cl-email").value.trim(),
                                                       password: document.getElementById("cl-pass").value});
      msg.textContent = error ? "Wrong email or password." : "";
    });
    return el;
  }

  function topBar() {
    if (document.getElementById("cl-bar")) return;
    const bar = document.createElement("div");
    bar.id = "cl-bar";
    const page = location.pathname.startsWith("/report") ? "report" : "dash";
    const demoQ = DEMO || /demo/.test(location.search) ? "?demo=1" : "";
    bar.innerHTML = `${page === "report" ? `<a href="${demoQ ? "/m/DEMONIFTY/" : "/"}">Dashboard</a>` : `<a href="/report${demoQ}">Report</a>`}
      <a href="#" id="cl-auto" class="cl-auto" title="Autopilot: the cloud engine's daily run (orders always TEST)">Autopilot …</a>
      <span class="cl-who"></span><a href="#" id="cl-out">Sign out</a>`;
    bar.querySelector(".cl-who").textContent = `${me.email}${me.role === "owner" ? " · owner" : " · view only"}`;
    document.body.appendChild(bar);
    // Autopilot sits in the page header (top right), where it is easy to find; the bar keeps it on other pages
    const auto = bar.querySelector("#cl-auto"), pills = document.querySelector("header .pills");
    if (pills) { auto.classList.add("pill", "cl-auto-top"); pills.insertBefore(auto, pills.firstChild); }
    else {
      const head = document.querySelector("header");
      if (head) { auto.classList.add("cl-auto-top"); auto.style.marginLeft = "auto"; head.appendChild(auto); }
    }
    autopilotButton(auto);
    if (me.role === "owner" && !DEMO) {
      // "Start now": only while the engine sleeps (market closed) and the cloud runner is on
      const w = document.createElement("a");
      w.href = "#"; w.id = "cl-wake"; w.textContent = "▶ Start now"; w.hidden = true;
      w.title = "Start the sleeping engine to map strikes and see the next-day plan (no trades while the market is closed)";
      bar.insertBefore(w, bar.querySelector(".cl-who"));
      w.addEventListener("click", async (e) => { e.preventDefault(); const r = await wakeEngine(); alert(r.message || r.error); });
      const check = async () => {
        const s = await snapshot(MARKET, "state").catch(() => null);
        w.hidden = fresh(s) || !(await runnerAlive());
      };
      check(); setInterval(check, 30000);
    }
    document.getElementById("cl-out").addEventListener("click", async (e) => { e.preventDefault(); await sb.auth.signOut(); location.reload(); });
  }

  // Autopilot: ON = the cloud engine runs every trading day by itself; OFF = no new trades (open
  // ones run to their exit) and no start until it is ON again. Orders stay TEST either way.
  async function autopilotButton(btn) {
    let on = null;
    const show = () => {
      btn.textContent = on === null ? "Autopilot ?" : `Autopilot ${on ? "ON" : "OFF"}`;
      btn.classList.toggle("on", on === true);
      btn.classList.toggle("off", on === false);
    };
    const {data} = await sb.from("app_settings").select("value").eq("key", "autopilot").maybeSingle();
    on = data && data.value ? !!data.value.on : null;
    show();
    btn.addEventListener("click", async (e) => {
      e.preventDefault();
      if (me.role !== "owner") return alert("Only the owner can change Autopilot.");
      if (DEMO) return alert("Demo page: Autopilot is changed on the real dashboard.");
      const next = !on;
      const ask = next
        ? "Turn Autopilot ON?\n\nThe cloud engine starts by itself every trading day (09:00 START for NIFTY and Crude Oil, stop 23:30). Orders stay TEST: nothing is sent to Dhan."
        : "Turn Autopilot OFF?\n\nNo new trades from now. Trades already open still run to their exit, then the engine stops and does not start again until you turn Autopilot ON.";
      if (!confirm(ask)) return;
      const {data: v, error} = await sb.rpc("owner_set_autopilot", {p_on: next});
      if (error) return alert("Not changed: " + error.message);
      on = !!(v && v.on);
      show();
    });
  }

  async function onSession(session) {
    if (!session) {
      me = {email: "", role: ""};
      document.documentElement.classList.add("cl-locked");
      loginBox().hidden = false;
      return;
    }
    const {data: role} = await sb.rpc("my_role");
    if (!role) {
      await sb.auth.signOut();
      loginBox().hidden = false;
      document.getElementById("cl-msg").textContent = "This email is not allowed. Ask the owner to add it.";
      return;
    }
    me = {email: session.user.email, role};
    window.PIVOT_ME = me;
    document.documentElement.classList.remove("cl-locked");
    document.documentElement.classList.toggle("cl-viewer", role !== "owner");
    const box = document.getElementById("cl-login");
    if (box) box.hidden = true;
    topBar();
    // a browser autofill must never leave the login email in the Symbol box
    setTimeout(() => { const sy = document.getElementById("c-symbol");
      if (sy && sy.value.includes("@")) sy.value = MARKET.replace(/^DEMO/, "").replace("CRUDE", "CRUDEOIL").replace("CRUDEOILOIL", "CRUDEOIL"); }, 1500);
    document.dispatchEvent(new CustomEvent("pivot-signed-in", {detail: me}));
  }

  document.documentElement.classList.add("cl-locked");
  const ready = () => sb.auth.getSession().then(({data}) => onSession(data.session));
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", ready); else ready();
  sb.auth.onAuthStateChange((ev, session) => { if (ev === "SIGNED_IN" || ev === "SIGNED_OUT") onSession(session); });
})();
