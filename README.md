## Install or update (any Mac or Windows PC)

Everything is on GitHub `main`. These lines install the whole app the first time and update it later. Your `.env`, `credentials.json`, `token.pickle`, settings (`*.json`) and trade CSVs are never replaced.

**Mac** (Terminal):
```
T=$(mktemp -d) && curl -fsSL https://codeload.github.com/RaviBhardawaj/PivotReversal/tar.gz/refs/heads/main | tar -xz -C "$T" --strip-components=1 && SRC="$T" bash "$T/mac_install/install.sh"
```
**Windows** (PowerShell):
```
irm https://raw.githubusercontent.com/RaviBhardawaj/PivotReversal/main/windows_install/install.ps1 | iex
```
If raw.githubusercontent.com is blocked on Windows:
```
$t="$env:TEMP\pivot_src"; Remove-Item -Recurse -Force $t -EA 0; irm https://codeload.github.com/RaviBhardawaj/PivotReversal/zip/refs/heads/main -OutFile "$t.zip"; Expand-Archive "$t.zip" $t -Force; $env:SRC=(Get-ChildItem $t -Directory)[0].FullName; iex (Get-Content -Raw "$env:SRC\windows_install\install.ps1")
```
**Once the repository is private** (the lines above then stop working): install the GitHub CLI and log
in once per computer (`brew install gh` or `winget install --id GitHub.cli -e`, then `gh auth login`;
the login stays in the Keychain / Credential Manager), and update with:
```
T=$(mktemp -d) && curl -fsSL -H "Authorization: Bearer $(gh auth token)" https://api.github.com/repos/RaviBhardawaj/PivotReversal/tarball/main | tar -xz -C "$T" --strip-components=1 && SRC="$T" bash "$T/mac_install/install.sh"
```
```
$t="$env:TEMP\pivot_src"; Remove-Item -Recurse -Force $t -EA 0; irm https://api.github.com/repos/RaviBhardawaj/PivotReversal/zipball/main -Headers @{Authorization="Bearer $(gh auth token)"} -OutFile "$t.zip"; Expand-Archive "$t.zip" $t -Force; $env:SRC=(Get-ChildItem $t -Directory)[0].FullName; iex (Get-Content -Raw "$env:SRC\windows_install\install.ps1")
```
The commands hold no token: `gh auth token` reads the login when they run. The app itself never contacts GitHub.

**Every day (Mac)** (on Windows: the *Trap Reversal* Desktop shortcut does the same): one command starts the app and every scanner (NIFTY and each symbol switched on, plus the futures watchlist), so today's strikes, levels and planned trades (entry, SL, targets in Upcoming trades) are mapped without pressing START on each page:
```
bash ~/Downloads/"Pivot Reversal Strategy"/start_today.command
```
**One START for every symbol**: START on any page (or *Start all* in the Scanners strip at the top) starts the live scanner of every symbol switched on; the strip shows each symbol's scanner and the futures watchlist, and why any is not running. "⏹ Stop all" stops the live scanner on every symbol the same way (the red STOP that exits positions stays per symbol).

Safe to run again at any time: a running app is kept, yesterday's app is started fresh (never while a trade is open), and orders keep their own TEST / LIVE and AUTO-TRADE setting. Before 09:00 IST it maps the levels and the scanners start by themselves at 09:00. With auto mode on (`Auto Mode On.command`) nothing needs to be run at all.

On a new machine, fill in `.env` (or copy `.env`, `credentials.json` and `token.pickle` from the other machine) into the app folder. Then open http://127.0.0.1:8780 and press START. Use the NIFTY | CRUDE OIL switch in the header for Crude.

# PivotReversal

Buy at LL, Sell at HH. A live NIFTY / BANKNIFTY / SENSEX option-chain dashboard that trades the
Fibonacci pivot reversal setup on 15-minute and 1-hour pivot strikes, with optional live order
placement through Dhan.

## Files

| Path | What it is |
|---|---|
| `Options-angel_live-ok.py` | Main app: Dhan / Angel One feed, pivot levels, setups, forward test, Tk dashboard, order bar |
| `dhan_data.py` | Dhan market data: live WebSocket feed and index candles |
| `dhan_api_check.py`, `dhan_api_check.command` | Read-only check of every Dhan data call the app needs |
| `setup_mac.command`, `requirements.txt` | First-time setup on any Mac (packages, SSL certificates, `.env`) |
| `brokers/` | Order engine and broker adapters (`angel.py`, `dhan.py`, `xts.py`) |
| `eod_planner.py` | End-of-day planner that builds the next day's pivot plan |
| `glass_server.py`, `glass_dashboard.py`, `headless_tk.py`, `glass_web/`, `run_glass_dashboard.command` | Glass dashboard: the project's own web dashboard on http://127.0.0.1:8780, run on its own |
| `start_today.py`, `start_today.command` | The daily start: app up, every scanner started (or levels mapped before 09:00), planned trades listed |
| `app_python.py` | Lets the user scripts (`python3 prune_history.py`, ...) find the app's own Python |
| `dhan_login.py` | Stand-alone Dhan PIN + TOTP login helper |
| `futures_watch.py`, `futures_lab.py`, `glass_web/futures.js` | Futures watchlist: every future in one light TEST process on the shared feed |
| `entry_logic.md` | Strategy notes |
| `Fibonacci_Pivot_Reversal_Strategy.pdf` | Strategy spec |
| `tests/`, `run_tests.py` | Automated tests (`python3 run_tests.py`); GitHub runs them on every change |

## Run it on any Mac (from GitHub)

```bash
git clone https://github.com/RaviBhardawaj/pivotreversal.git "Pivot Reversal Strategy"
cd "Pivot Reversal Strategy"
bash setup_mac.command          # installs packages, SSL certificates, creates .env
open -e .env                    # fill in your Dhan and Angel One keys
bash setup_mac.command          # again: runs the Dhan API check with your keys
./run_glass_dashboard.command
```

To update later: `git pull`, then start the app again.

To clean the app folder (keeps the app files from GitHub and all your keys, settings, trades and
logs; moves everything else to a "Pivot Reversal old files" folder next to it, with `restore.sh`
to undo, then runs every test):
`curl -fsSL https://raw.githubusercontent.com/RaviBhardawaj/PivotReversal/main/mac_install/clean_folder.sh | bash` Secrets (`.env`, `credentials.json`,
`token.pickle`, Dhan token files) stay on the Mac; `.gitignore` keeps them out of GitHub.
For the Google Sheet log, put your own `credentials.json` (Google OAuth client) next to the app;
`token.pickle` is created on first login.

## Run it on Windows 10 / 11

**Already have the folder** (git clone, or GitHub's *Code > Download ZIP* and then *Extract All*)?
Double-click `Setup Windows.bat` in it once, then `Start Glass Dashboard.bat`. The `.command` and `.sh`
files are Mac-only and do not open on Windows. If Windows shows "Windows protected your PC", click
*More info > Run anyway*.

Or, without downloading anything first, open PowerShell (Start menu, type `PowerShell`, Enter) and paste one line:

```powershell
irm https://raw.githubusercontent.com/RaviBhardawaj/PivotReversal/main/windows_install/install.ps1 | iex
```

It installs Python 3.12 with winget if needed, downloads the app into
`%USERPROFILE%\Downloads\Pivot Reversal Strategy`, installs the packages, creates `.env` (opens it in
Notepad) and puts a **Trap Reversal** shortcut on the Desktop. Copy `.env`, `credentials.json` and
`token.pickle` from the Mac into that folder (they are not in GitHub), then double-click the shortcut.
Run the same line again to update; replaced files are backed up and your `.json` settings are kept.

| Windows launcher | Mac equivalent |
|---|---|
| `Start Glass Dashboard.bat` (Desktop: Trap Reversal) | `run_glass_dashboard.command` |
| `Dhan API Check.bat` | `dhan_api_check.command` |
| `Test Connections.bat` | `test_connections.command` |
| `Diagnose Strikes.bat` (why strikes do not map: clock, logins, instrument list, candles) | `python3 diagnose_strikes.py` |

They keep the PC awake and restart the app after a crash, like the Mac scripts. Alerts beep instead of
showing a macOS banner.

## Crude Oil (MCX) options

Crude Oil options trade with exactly the NIFTY strategy (15M / 1H pivot strikes from the CRUDEOIL
near-month future, option levels from the previous session's candle, S1/S2 fast-reclaim BUY, SL = LL,
the same targets, entry levels, strike zones and order settings), on MCX's own clock:

| | NIFTY | Crude Oil |
|---|---|---|
| Session | 09:15-15:30 | 09:00-23:55 (23:30 while the US is on summer time) |
| Square-off / no new entries | 15:00 | 30 min before the close (23:25 now) |
| Next session's levels and orders | 15:45 | 3 min after the close (23:58 now) |

It is in the **same dashboard**: start Trap Reversal as usual (`run_glass_dashboard.command` /
`Start Glass Dashboard.bat`) and switch with the **NIFTY | CRUDE OIL** buttons in the header. Each market has
its own engine (the Crude one runs next to NIFTY's on http://127.0.0.1:8781 and starts and stops with it), so
Crude keeps its own trades, orders, levels and plans in `instances/CRUDEOIL/` and its own Google Sheet tabs
(`Forward Test CRUDE`, `Orders Log CRUDE`, ...). On the CRUDE OIL page press START, then turn AUTO-TRADE on
when you want live orders. `GLASS_WITH_CRUDE=0` starts NIFTY only.

- Order quantity for MCX is sent as a number of **lots** (1 = one 100-barrel lot). If your broker rejects
  it as "not a multiple of the lot size", set `MCX_QTY_IN_UNITS=1` in `.env`. Crude option prices use the 0.10 tick.
- Your Dhan / Angel account needs the MCX (commodity) segment enabled.
- MCX holidays go in `trading_calendar.py` (`HOLIDAYS["MCX"]`) or `market_holidays.json`.

## Futures watchlist (TEST only)

The **Futures watchlist** card on the NIFTY dashboard: type a future (NIFTY, BANKNIFTY, SENSEX, CRUDEOIL, GOLD,
a stock such as RELIANCE) and press Add; ✕ removes it (its trade history is kept). Each future trades the same
strategy on its own price, as paper trades only (nothing is sent to Dhan):

- Levels: the future's daily Fibonacci pivots from its previous session's official daily candle (Dhan first, Angel
  backup, rebuilt from 1-minute candles until the daily candle is out), as an option strike's levels.
- BUY at S1 (or S2, S1 → S2, Off): sweep, LL, reclaim, fast reclaim, retest, no chase; SL = LL; targets P, R1, R2, R3, R3+.
  SELL at R1 (or R2, R1 → R2, Off): sweep, HH, rejection, red 5M close, retest, break of its low; SL = HH; targets P, S1, S2, S3, S3-.
- The option rule's near-touch percentages (sweep within 1%, retest 1.5%, entry 1%) are taken as a share of
  yesterday's range instead of the price, because 1% of a future's price is most of its day (`bands` in
  `futures_lab/watchlist.json`: `RANGE` default, `PRICE` = the percentages as they are).
- Exits as the options' paper trades (SL, T1-T5, one re-entry after an SL). From 29 Dec the 5-lot exit: one lot at each of
  T1-T4, the last lot's SL moves to T1 after T4, anything open closes 5 minutes before the future's own close (NSE 15:25,
  MCX 5 minutes before its close). BUY (S1) and SELL (R1) are both on for a new future. Near month; from its expiry day the next month.
- NSE index options square off at 3:00 PM (29 Dec): NIFTY, BANKNIFTY, FINNIFTY and MIDCPNIFTY CE / PE, BUY and SELL,
  test (paper, 5-lot exit) and live trades alike, and no new entries for them from 3:00 PM. SENSEX / BANKEX, stock options,
  futures and MCX keep their own square-off times. The list is `INDEX_3PM_SYMBOLS` in `.env`
  (for example `INDEX_3PM_SYMBOLS=NIFTY,BANKNIFTY,SENSEX`).
- Levels on the tick: every level (options and futures) is the exact pivot rounded to the contract's own price tick
  from the instrument list (Angel `tick_size`; Dhan `SEM_TICK_SIZE` for Dhan orders), so the screen, the entry / SL /
  target checks, the trade record and the order use the same tradable price. A level moves by at most half a tick;
  the exact pivots are kept under `raw` in the level files.
- Generate orders (Futures watchlist): fetches every future's levels again and lists its planned BUY / SELL orders
  (entry at the level, planned SL at the next level, T1-T5) for the session; TEST only, no trade is opened.
- Entry levels are kept per symbol. The Entry levels card shows each running symbol's SELL setting, and
  "Use these levels on every symbol" saves this page's levels on all of them.
- SELL "R1 → R2" (options and futures), the mirror of BUY "S1 → S2": R1 first; once price reaches R2 the R1 setup
  is dropped and R2 is the level for the rest of the day (the one re-entry after an R1 SL comes from R2).
- All futures run in one light process (`futures_lab.py`, started by the dashboard while the list has a future) on the
  shared Dhan socket and login. Trades: `futures_lab/<SYMBOL>/forward_test_trades.csv`, in 📊 Report (Trades: Futures).
- Try it without the market: `PIVOT_FUTURES_DIR=/tmp/fut_demo python3 tests/run_futures_demo.py` next to
  `PIVOT_FUTURES_DIR=/tmp/fut_demo python3 tests/run_glass_demo.py`. Test: `python3 tests/test_futures_watchlist.py`.

## Market data: Dhan first, Angel One as backup (nothing else)

| Data | Dhan (first) | Angel One (backup) |
|---|---|---|
| Live prices | Dhan WebSocket (full packets: LTP, OHLC, OI, 5-level depth) | Angel WebSocket, takes over when Dhan fails 3 times or has no data plan |
| 15M / 1H index pivots | Dhan 15- and 60-minute index candles | Angel 15-minute / 1-hour candles |
| Option strike levels | Dhan daily candle (1-minute rebuild when it is late) | Angel daily / 1-minute candles |
| Instrument list | — | Angel ScripMaster (tokens are the exchange tokens Dhan uses too) |

NSE's website and Yahoo Finance are no longer used. Which broker goes first is set in the dashboard
(Levels: Dhan / Angel; Live prices: Dhan WebSocket / Angel WebSocket).

**Dhan needs its Data APIs plan.** On the Free Plan every Dhan data call answers DH-902 / 806
"Data APIs not Subscribed"; the app then uses Angel One for everything and says so in the log.
After subscribing in Dhan web (DhanHQ Trading APIs → Data APIs), double-click `dhan_api_check.command`:
all checks should pass (on a weekend the WebSocket connects but sends no prices).

## Strikes traded

- **Strike zones card** (glass dashboard): for 15M and 1H, CALL and PUT separately, tick which index
  zones (S3, S2, S1, P, R1, R2, R3) give the strikes you BUY. Every zone's strike is shown; only the
  ticked ones are subscribed and traded, and the running scanner switches within seconds.
  Default: 15M CALL at S2 / PUT at R2, 1H CALL at S1 / PUT at R1 (4 strikes). Saved in `strike_zones.json`.
- **SELL is Off** and every SELL strike is hidden until you switch SELL on (R2 or R1) in the
  **Entry levels** card. Switching it Off hides them again.

## Live orders

Orders go to **Dhan only** (Angel One is used for market data backup, never for orders).
Strategy orders are sent only when **AUTO-TRADE** is switched ON in the dashboard's order bar.
The glass dashboard's **Dhan orders** card places manual orders (LIMIT at your price, or MARKET,
with a broker SL and an optional target that exits on the first tick that reaches it) whether
AUTO-TRADE is on or off, and lists today's positions with an **Exit** button for each (strategy
or manual). An exit cancels the Dhan SL and waits for Dhan to confirm before selling, so a position
is never sold twice; one closed in the Dhan app is picked up within about 20 seconds.
**Edit** on a position changes its SL order at Dhan (a strategy trade's new SL is used by the
strategy too), a manual position's target, or the price of a manual LIMIT entry that has not
filled. **T5 runner** (on by default, ⚙ Settings → Orders): when a strategy trade reaches T5, half
its lots are sold and the rest keeps running with its Dhan SL moved up to T4 (a 1-lot trade keeps
running with the SL at T4); the SL quantity is cut before the half is sold.
**LIVE / TEST button** (next to AUTO-TRADE): TEST runs every order exactly like live (mid
price, steps, cap, SL order, trailing, exits, T5 runner, manual orders, Edit) but fills them on the
live prices inside the app; nothing goes to Dhan. A yellow banner shows while TEST is on, test
trades are kept in `order_state_test.json` apart from live ones, and the order log marks them
TEST-DHAN. Switching turns auto-trade off and is refused while a position is open.
**Entry price (Smart limit):** a strategy entry starts at the average of bid and ask, so the
spread is not paid. If it has not filled after 1 second it moves half way to the ask, then to the
ask, and finally to the cap: never more than 2% above the price when the order went out (⚙ Settings
→ Orders, "Max pay above order-time price %"; 0 = old behaviour, MARKET at the end). If the price
runs past the cap the entry is cancelled and the trade shows "Not filled (price cap)"; a part fill
stays open with its SL. Dhan's live order-update feed tells the app about a fill at once (polling
every 0.5 s stays as a backup), the contract list loads at connect, and the Dhan connection is
kept warm. Each position shows its speed under the entry price: signal → sent + sent → fill in ms,
and the price paid against the signal. Use ⚙ Settings to
pick the broker, test the connection and set lots, order type and daily limits (default: max 6 trades,
max ₹5,000 loss per day, SELL setups off, SL placed at the broker). The Strikes tab picks which
strategy strikes get real orders: pivot levels (R1, R2, S1, S2, P, next to P), CE/PE, 15M/1H match,
symbols and an optional strike list, with a preview of today's strikes. ■ STOP exits every open position.

Before the first live day, double-click `test_connections.command` (logins only), then
`live_order_check.command` during market hours. It reads funds, the contract, order book and positions,
and can send one 1-lot NIFTY BUY LIMIT 20% below LTP that it modifies and cancels at once.

Secrets (`.env`, `credentials.json`, `token.pickle`, `config.json`, Dhan files) are listed in
`.gitignore` and must never be committed.

## Option strike levels (match TradingView)

Each focus strike's Fibonacci pivots (P, R1–R3, S1–S3) come only from that contract's official
daily candle from Dhan's historical API (Angel One as the backup), the same H/L/C TradingView uses for
**Pivot Points Standard → Type: Fibonacci, Pivots Timeframe: Daily**.

- During a session (and all evening after it) the app shows that session's levels, built from the
  previous day's candle, which is what TradingView draws on the chart. At the weekend it shows
  Friday's.
- After 15:30 the next session's levels are built separately into `strike_pivot_cache_next.json`
  (Next-Day Plan window, `eod_planner.py`); they never replace today's levels.
- Every contract keeps its own levels per expiry. A strike with no candle data gets no levels
  (nothing is estimated) and is retried every minute; an expired Angel session is renewed
  automatically.
- On TradingView, compare on a chart of the same contract and expiry, with the timeframe set to
  Daily (on a 1H chart "Auto" switches to weekly pivots). S levels below 0.05 show as 0.05.
- Test: `python3 tests/test_strike_pivots.py`

## Glass dashboard (its own app)

A glass-style web dashboard for the whole project, run **on its own** with
`run_glass_dashboard.command` (or `python3 glass_server.py`). It opens **http://127.0.0.1:8780/**
and does not open or need the Tk launcher window.

- It loads the same strategy engine (`Options-angel_live-ok.py`) and logs in to Dhan and Angel One itself.
  The launcher's control logic runs without a window (`headless_tk.py`), so the scanner, the
  reversal rows and their colours, the filters, the next-day plan, Map Strike Levels, Gap Check,
  AUTO-TRADE, ■ STOP and ⚙ Settings (Broker, Orders, Strikes, Today's orders) work exactly as in the
  launcher. No strategy code is copied or changed.
- Use it **instead of** the launcher, not at the same time: both would stream the same feed and
  write the same sheet and orders. While the launcher is running, the page shows a warning and
  START and AUTO-TRADE are refused.
- Only reachable from this Mac (bound to 127.0.0.1). Standard library only, no new packages.
  Anything on port 8765 is not affected.
- `GLASS_DASHBOARD_PORT=8790` picks another port; `GLASS_NO_BROWSER=1` stops it opening the browser.
- Top boxes (Today's P&L, Trades today, Open orders): with the broker OFF (TEST) and no simulated order yet
  they show today's forward-test trades (P&L = points × lot size × lots); once TEST orders run, or with the
  broker ON (LIVE), they show the order engine's own orders. In ALL they add up every running symbol.
- Try it without the market: `python3 tests/run_glass_demo.py` (made-up NIFTY data, no login, no orders).

### Setup insights: highlights and daily report

`setup_insights.py` and `insights_runner.py` run inside the glass dashboard. They only
read the feed; they never place, block or change orders.

- **Strike highlights** (ATM and 1–2 strikes in the money only), shown as badges on the Strike cell and a
  coloured row edge; tick **▲▼ Highlights only** to list just those rows.
  - **▲ Rising**: LTP up 3% or more in 5 minutes and the last three 1-minute lows each higher.
  - **▼ Rej P**: a 5-minute candle traded within 1% of the option's P (or through it), closed at least 1%
    back below it with an upper wick over half the candle. Kept 15 minutes, or until price crosses P.
  - **▲ Held P**: the mirror, P holding as support.
- **Index liquidity sweeps**: prior-day high/low and 5-minute swing highs/lows. Price trading through a
  level and closing back inside within two 5-minute candles is a sweep (LL_SWEEP / HH_SWEEP); two closes
  beyond is a break.
- **Daily report** at 15:35: `reports/daily_YYYY-MM-DD.json` and `.md`
  (to read): trades with their context, index sweeps, P reactions, win rate with vs without an index sweep,
  and untaken prior-day highs/lows.
