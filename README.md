# Departures Board

A split-flap style departures and arrivals board for your local station, running as a Windows tray app. Click the tray icon to see the next trains the way you would on the station screen. It can also notify you when a train is delayed or cancelled, a platform changes, or a disruption notice appears.

![The board showing live departures from York](docs/board.png)

> **You'll need your own Rail Data Marketplace account.** The live train data comes from National Rail's Darwin feed through the [Rail Data Marketplace](https://raildata.org.uk). It's free, but each key belongs to the person who registered it, and the licence doesn't allow sharing keys. That's why this repo is source code only, with no installer and no key built in. Registering takes a few minutes, and approval took anything from the same day to a few days in my experience. See [Getting your data keys](#getting-your-data-keys). You can try the app straight away with invented trains (`--mock`) while you wait.

## Contents

- [Setup](#setup)
- [Getting your data keys](#getting-your-data-keys)
- [Run](#run)
- [Good to know](#good-to-know)
- [Choosing a station](#choosing-a-station)
- [The board](#the-board)
- [Alerts (optional, off by default)](#alerts-optional-off-by-default)
- [Config reference](#config-reference)
- [Uninstall / disable](#uninstall--disable)
- [Data, attribution and licence](#data-attribution-and-licence)
- [AI disclosure](#ai-disclosure)

## Setup

You need **Windows 10 or 11** and **Python 3.10 or newer** (from [python.org](https://www.python.org/downloads/); tick "Add python.exe to PATH"). Everything else is installed by pip. In PowerShell:

```powershell
git clone https://github.com/0094994/departures-board.git
cd departures-board
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
copy config.example.toml config.toml
```

Then edit `config.toml`:

- **`[home]` `lat` and `lon`:** a point near home, in decimal degrees. They're only used to pick your three nearest stations, and never leave your computer. (In Google Maps, right-click a spot and click the numbers to copy them.) Or skip them and set `home_crs` instead.
- **`home_crs`** (optional): a three-letter station code, such as `YRK` for York, to pick a station directly.
- **Your keys:** see the next section. Environment variables are the safer choice, because they keep the keys out of files altogether.

To try it before your keys arrive, run it with `--mock` (see [Run](#run)): it shows invented trains with a red **MOCK DATA** badge and needs no key.

## Getting your data keys

1. Register at **[raildata.org.uk](https://raildata.org.uk)** as "Individual not affiliated with a company".
2. Subscribe to the **Live Departure Board** product. For the Arrivals tab, also subscribe to the **Live Arrival Board** product. Each product has its **own consumer key**.
3. On each product's **Specification** tab, copy the **Consumer key**.
4. Store them as user environment variables (preferred), then close and reopen PowerShell so it sees them:

   ```powershell
   setx RDM_API_KEY "your-departures-key"
   setx RDM_ARRIVALS_API_KEY "your-arrivals-key"
   ```

   Alternatively, put them in `api_key` and `arrivals_api_key` under `[trains]` in `config.toml`, or in the Settings window. The environment variables win if both are set. `config.toml` is git-ignored: **never commit a key**, and don't share yours, because the licence ties it to your account.

If no arrivals key is set, the departures key is tried for arrivals too, and the Arrivals tab reports that it was rejected. The app refuses to start without a departures key (unless you use `--mock` or `mock = true`) and tells you where to get one.

## Run

```powershell
.\.venv\Scripts\pythonw.exe -m departures_board              # tray app + board (add --minimized to start hidden)
.\.venv\Scripts\python.exe -m departures_board --mock        # same, with invented trains (no key needed)
.\.venv\Scripts\python.exe -m departures_board --dry-run     # print departures and arrivals, no window
.\.venv\Scripts\python.exe -m departures_board --station YRK --dest KGX --dry-run
.\.venv\Scripts\python.exe -m departures_board --alerts --ignore-window   # run the alerts in this console
.\.venv\Scripts\python.exe -m pytest                         # tests (no network)
```

Flags: `--config PATH`, `--station CRS`, `--dest CRS`, `--board-only` (never run alerts), `--alerts`, `--ignore-window`, `--mock`, `--minimized`, `--dry-run`, `--no-notify`, `--verbose`. Flags apply to that run only; they are never written to `config.toml`. Config errors exit with code 2.

The tray icon (click `^` by the clock if hidden) opens the board on click. Right-click for **Open board**, **Settings...**, **Pause alerts**, **Mute notifications for 1 hour** and **Quit**. Closing the board only hides it; use **Quit** to stop the app. "Start with Windows" (in Settings) adds a per-user entry under `HKCU\...\Run` that starts the app hidden at logon; it needs no admin rights, and only one copy runs at a time. With no console, problems are logged to `departures-board.log` next to `config.toml`.

## Good to know

- **Windows only.** It uses Windows notifications and the per-user Run key for "Start with Windows". It hasn't been tried on macOS or Linux.
- **Built for one station.** I built it for my own local station and use it there every day. It's been tested against live boards for York, London Victoria, London Waterloo, Leeds and Manchester Piccadilly, but stations with unusual boards (very large termini, bus replacements, splitting trains) may show edge cases I haven't met.
- **Not an official app.** It isn't affiliated with or endorsed by National Rail Enquiries, Rail Delivery Group or Realtime Trains. The data comes with no guarantee of accuracy or availability, so check official sources before you travel.
- **Light on the feed.** The board only polls while it's visible, at most every 15 seconds; alerts only poll inside your watch window. That's well within the licence's light-automated-use guidance.

**What was confirmed against the live service (2026-11-20):**

- **Departures URL:** `https://api1.raildata.org.uk/1010-live-departure-board-dep1_2/LDBWS/api/20220120/GetDepartureBoard/{crs}`. This is the version-1.2 product and the `GetDepartureBoard` method (not `GetDepBoardWithDetails`). The wrong path gives HTTP 401 `Invalid ApiKey for given resource`, even with a valid key. The URL is shown on the product's Specification tab, so copy it from there if it ever changes.
- **Arrivals URL:** `https://api1.raildata.org.uk/1010-live-arrival-board-arr/LDBWS/api/20220120/GetArrBoardWithDetails/{crs}`. It is a separate product with its own key: the departures key is refused there with the same 401. The response mirrors departures but uses `sta`/`eta` and `origin` instead of `std`/`etd` and `destination`.
- **Auth and headers:** the key goes in an `x-apikey` header. A `User-Agent` header is required: the gateway answers 403 to requests without one.
- **Parameters** (all accepted): `numRows`, `timeWindow`, `filterCrs`, and `filterType` (`to` for departures, `from` for arrivals).
- **`etd` values seen:** `"On time"`, an `HH:MM` time, `"Delayed"` (no estimate) and `"Cancelled"`.
- **Real-feed quirks the parser handles:** notices arrive as `{"Value": "<html>"}` (capital V, with entities such as `&nbsp;`); reasons are whole sentences ("This service has been cancelled because of ...") which are trimmed to the cause; `generatedAt` is UTC with 7 fractional digits, so it is converted to local time; platforms are often absent; an invalid CRS gives HTTP 400.
- **Click-through:** clicking a row opens that station's Realtime Trains board for the 40 minutes around the train, and it lists the train.

## Choosing a station

The board finds a home station without asking for your location again:

1. It uses the home latitude and longitude in `[home]`.
2. It measures the distance to every station in the bundled dataset and takes the **three nearest**.
3. It preselects the nearest. Use the **station dropdown** in the board's top bar (or in Settings) to pick any of the three (each shown with its distance, for example `York (YRK), 1.2 km`) or type any three-letter CRS code and press Enter.
4. A manually set `home_crs` always wins, whatever the distance. Picking a station in the dropdown **saves it as your default**; choosing "Automatic (nearest to home)" saves it as empty.

It never uses IP geolocation: a VPN would report a place you chose to appear at, not where you are. If the station list can't be loaded the app logs a warning and asks for a CRS code instead of crashing. To look up a code, search `src/departures_board/data/stations.csv` (name in the first column, code in the fourth), or use the National Rail station finder.

## The board

- **Departures** and **Arrivals** tabs: scheduled time, destination (or origin), platform, status and operator.
- **Station dropdown** and **Calling at** box: switch station, or enter a CRS code to show only services that call there. Picking the station the filter is set to clears the filter.
- **Split-flap style:** amber on near-black, one tile per character. Green, amber and red are used only for the status column (on time, delayed, cancelled). On each refresh only cells whose text changed flip; unchanged cells redraw instantly. Each flip takes under half a second, with rows slightly staggered.
- **Click-through:** click a service row (double-click in the plain table) to open the live board for that station on Realtime Trains, covering 10 minutes before to 30 minutes after that train's time. It uses `board_url_template`, the same link the alert toasts open.
- **Notices:** active disruption notices scroll along the bottom.
- **Polling:** the board refreshes only while its window is visible. Closing it to the tray stops polling; reopening resumes.
- **Network trouble:** the board keeps showing the last data and the status line reads `Last updated 08:15:02, retrying`. A rejected key is reported as such.
- **Window:** resizable, with tiles scaling to fit; size and position are remembered in `board-window.json`.
- **Plain style:** `style = "plain"` shows an ordinary table with the same data.

## Alerts (optional, off by default)

Turn on **Background alerts** in Settings to be told about changes when the board isn't open. The principle: **alert on a change of state, never on state.** A train that stays 10 minutes late alerts once, when it becomes late, not on every check.

| Alert | When it fires |
| --- | --- |
| Delayed | a service becomes late by at least `delay_threshold_min`, or has grown that much later since the last alert (so a train creeping 1 minute at a time still alerts once it has crept 5) |
| Cancelled | a service becomes cancelled. The alert names the next service. |
| Reinstated | a cancelled service is running again |
| Back on time | a service you were told was late is on time again |
| Platform change | the platform changes from one to another (not when one is first announced) |
| Disruption | a new station notice, once per notice |

A service seen for the first time is not a change, unless it is already cancelled or already late by the threshold (you haven't been told yet). Engineering-works-only notices are muted by default; a notice that also mentions a disruption word such as "cancelled" or "replacement bus" still alerts.

**Daily briefing.** At `briefing_time` (default 07:00, on watch days) you also get one notification summarising the next three services, even if nothing has changed, for example `Trains to Leeds this morning` with lines like `07:42 on time P3`, `07:58 5 late P3`, `08:12 cancelled`. It goes out once per day, on the first successful check at or after that time and within two hours of it, and is remembered across restarts. Set `briefing_time = ""` to turn it off. It needs alerts enabled, because it uses the same checks.

Alerts only poll on the days and times in your **watch window**; outside it the app makes no requests, and the tray tooltip shows when it will next check (for example `Trains: next check 06:30 Mon`). Turning alerts off stops all background polling. Each alert is appended to `alerts.jsonl` as JSON with `"source": "trains"`, and clicking the toast opens the Realtime Trains board around the service's time. After a restart nothing is re-alerted: tracked services and seen notices are saved to `alert-state.json`. A service that drops off the board is forgotten after `forget_after_min` minutes; one that comes back sooner keeps its history.

**Failures** never cause spurious alerts. A failed check leaves everything as it was. Five failures in a row produce one "rail data unreachable" warning and a log line when it recovers. A rejected key (401/403) alerts once and pauses until you change the setting. Rate-limit and server errors (429/5xx) back off 2, 4, 8 minutes, capped at 15.

### Muting while gaming

Toasts are skipped (still logged to `alerts.jsonl`) when Windows reports a fullscreen game, presentation or quiet time; this is on by default (`quiet_when_gaming = true`). Borderless-windowed games aren't always detected: list their executables under "Also mute while these run" in Settings, for example `eldenring.exe`. Windows also hides toasts while Focus Assist / Do Not Disturb is on.

## Config reference

`config.example.toml` has every key with comments; Settings writes them for you (saving rewrites the file, so hand-written comments are not kept). All keys are optional.

```toml
[home]
lat = 0.0                 # used only to find your nearest stations
lon = 0.0

[trains]
home_crs = ""             # empty = nearest station; or a 3-letter CRS code
dest_crs = ""             # empty = no destination filter ("calling at")
api_key = ""              # or the RDM_API_KEY environment variable (preferred)
arrivals_api_key = ""     # arrivals is a separate product with its own key; or RDM_ARRIVALS_API_KEY
mock = false              # true = invented trains, no network

[trains.api]
departures_url = "https://api1.raildata.org.uk/1010-live-departure-board-dep1_2/LDBWS/api/20220120/GetDepartureBoard/{crs}"
arrivals_url = "https://api1.raildata.org.uk/1010-live-arrival-board-arr/LDBWS/api/20220120/GetArrBoardWithDetails/{crs}"   # empty = arrivals unavailable

[trains.board]
poll_interval_s = 30      # minimum 15 (mock data refreshes faster)
style = "split_flap"      # or "plain"

[trains.alerts]
enabled = false           # background alerts, off by default
poll_interval_s = 60      # minimum 15
lookahead_min = 90        # also the feed's time window (max 120)
delay_threshold_min = 5   # minimum 1
forget_after_min = 30
briefing_time = "07:00"   # daily summary on watch days; "" disables
alert_on_platform_change = true
mute_engineering_notices = true

[trains.window]           # used only when alerts are enabled; HH:MM, start before end
days = ["mon", "tue", "wed", "thu", "fri"]
morning = ["06:30", "09:30"]
evening = ["16:00", "19:00"]

[trains.output]
board_url_template = "https://www.realtimetrains.co.uk/search/detailed/gb-nr:{home_crs}/{date}/{time_from}-{time_to}"

[output]
desktop_notifications = true
log_file = "alerts.jsonl" # empty string disables
play_sound = false
quiet_when_gaming = true
quiet_processes = []
```

Validation: CRS codes must be exactly three letters and different from each other; both intervals at least 15; threshold at least 1; window times valid with start before end; `briefing_time` is HH:MM or empty; the URL templates must contain `{home_crs}` / `{crs}`; and a key must be present unless mock data is on.

Files created next to `config.toml`: `board-window.json` (window size and position), `alert-state.json`, `alerts.jsonl`, `departures-board.log`.

## Uninstall / disable

| Goal | How |
| --- | --- |
| Pause alerts for now | Tray menu, Pause alerts (or Mute for 1 hour) |
| Stop for this session | Tray menu, Quit |
| Don't start at logon | Settings, untick "Start with Windows", Save |
| Remove everything that auto-starts, and stop it | `powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1` |
| Remove the project | Run the script above, then delete the project folder |

## Data, attribution and licence

- **Live data: Powered by [National Rail Enquiries](https://www.nationalrail.co.uk/).** Train times come from National Rail's Darwin feed via the Rail Data Marketplace, operated by Rail Delivery Group, under the NRE data licence (based on the Open Government Licence v2.0). As its Developer Guidelines require, the board shows "Powered by National Rail Enquiries" (linking to the National Rail website) beneath the data. Each user accesses the feed under their own registration and key.
- **Test fixtures:** the six JSON files in `tests/fixtures/` are real Darwin responses captured on 2026-11-20 for public stations (London Victoria, London Waterloo, Leeds, Manchester Piccadilly), included unmodified for the parser tests. They are National Rail Enquiries data under the same NRE licence, not under this repo's MIT licence.
- **Station list:** `src/departures_board/data/stations.csv` is a snapshot of [uk-railway-stations](https://github.com/davwheat/uk-railway-stations) by **davwheat**, based on data from **Trainline EU**, under the **Open Database License (ODbL)**. To refresh it, replace the file with a newer `stations.csv` from that repository.
- **Click-through links** open [Realtime Trains](https://www.realtimetrains.co.uk) in your browser. Realtime Trains is not affiliated with this project.
- **Code licence:** the source code is released under the [MIT Licence](LICENSE).

## AI disclosure

I used Claude Code to:

- test it against the live Rail Data Marketplace feed
- check the National Rail licence and attribution requirements
- run security and secrets sweeps before pushing to GitHub

## Code layout

```text
src/departures_board/
  cli.py          command line, dry run, console alerts, starts the app
  app.py          tray icon, Settings window, wiring
  config.py       config load/save/validate, API key lookup
  provider.py     RdmLdbProvider: the only module that touches the network
  mock.py         invented, evolving boards for --mock
  parser.py       feed JSON to Board (pure; tolerant of bad data)
  models.py       Service, Status, Notice, Board
  stations.py     bundled station list, nearest three, dropdown choices
  board.py        the board window       flap.py   layout and flap logic (no UI)
  tracker.py      state and change detection (pure)    alerts.py   alert wording (pure)
  window.py       watch window and briefing timing (pure)
  service.py      background alerts: polling, backoff, error handling
  notify.py       console, desktop toast, JSONL log
  alert.py geo.py errors.py autostart.py
tests/            no network needed
```

`parser.py`, `tracker.py`, `alerts.py` and `window.py` import no network, notifier or UI code, so they are tested directly.
