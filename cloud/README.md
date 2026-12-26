# Web dashboard (free): pivotreversal.pages.dev + Supabase

```
your computer (or a server)                     Supabase (free)              pivotreversal.pages.dev (free)
auto_runner.py → glass_server.py  ── data ──▶   snapshots, trades     ◀───   sign-in, dashboard, report
  NIFTY engine + CRUDE OIL engine  ◀─ buttons ─  commands (owner only)
```

* **Web page**: `cloud/web/` plus the glass dashboard page (`glass_web/`), built by `cloud/build_web.py`
  into `cloud/dist`. Cloudflare Pages builds it from GitHub on every push.
* **Sign-in**: email + password. Only emails in `allowed_users` can sign in. The owner adds
  view-only people on the Report page. No emails are sent.
* **Database**: `cloud/supabase/schema.sql` (tables, row level security, engine functions).
* **Engine**: `cloud_sync.py`, started by `glass_server.py` when `.env` has `PIVOT_ENGINE_TOKEN`.
  It sends the dashboard data and the trades, and runs the owner's button presses.
  From the web the orders stay in TEST: LIVE mode, keys and settings only work on the computer.

## Turn it on (one time, on the computer that stays on)

1. Install or update the app (README, top). Copy `.env`, `credentials.json` and `token.pickle` into it.
2. Add this line to `.env` (the engine's password for the database; the thread gives you the value):
   `PIVOT_ENGINE_TOKEN=pv_...`
3. Double-click **Auto Mode On** (`Auto Mode On.bat` on Windows, `Auto Mode On.command` on a Mac).
   On a Linux server: `bash cloud/linux/install.sh`.

From then on, every trading day: the app starts at 08:45 IST, presses START at 09:00 for NIFTY and
Crude (WebSocket on, strikes mapped), squares off by itself (NIFTY 15:00, Crude 30 minutes before
the MCX close), stops at 23:30 and starts fresh the next trading day. A crash or freeze restarts it.
Orders stay in TEST. The computer must stay on, awake and online.

Turn it off with **Auto Mode Off**.
