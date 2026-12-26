# Qubo AQ Dashboard

Live PM2.5 feed from a Qubo air purifier, persisted once per minute to SQLite and
served as a React PWA with a retro dithered background, live SSE updates, and
indoor-vs-outdoor insights.

## How it works

- Authenticates to Qubo with the tokens from `qubopy login-phone` (the refresh
  token keeps the session alive without repeated SMS codes).
- Subscribes to `/monitor/{unit}/#` with `qubopy`'s `QuboMqttListener`.
- Publishes `aqiRefresh` every 30 s so the purifier keeps reporting new samples
  (`aqiStatus` events carry `{"PM25": "205"}`).
- Stores the latest sample for each UTC minute in `/data/aqi.sqlite3`. A REST
  shadow refresh records a minute row when it returns a changed value (or an
  unchanged value inside the three-minute grace window); frozen repeats are
  skipped and never make the feed look fresh. A watchdog forces an MQTT
  reconnect after ten silent minutes (`freshness.py`).
- Fetches outdoor PM2.5 / AQI from Open-Meteo (CAMS) for a GPS- or
  search-selected location, stored as exact coordinates in SQLite.
- A single aiohttp service serves the built React app, all `/api/*` routes,
  `/insights` (client-side route), the SSE stream, and the PWA assets.
- When `AQI_USERNAME` / `AQI_PASSWORD` are set, the app shows its own login
  screen and keeps a signed, HttpOnly session cookie for 30 days
  (`AQI_SESSION_DAYS`). A network blip never signs you out; only a real 401 or
  an expired session does. Legacy HTTP Basic auth is still accepted for scripts
  and monitoring. If only one credential is present the API fails closed; if
  both are absent the API also stays closed unless `AQI_AUTH_DISABLED=1` is set
  for local development. Signing out also advances a server-side revocation
  generation, so a copied cookie stops working immediately (every device is
  signed out, which is fine for this single-user app). Every cookie-authenticated
  write (not just login/sign-out) requires an `Origin` whose host and scheme
  match the request's public scheme. A TLS-terminating proxy is supported by
  listing its CIDR in `AQI_TRUSTED_PROXIES` (with `X-Forwarded-Proto: https`) or
  by setting `AQI_ALLOWED_ORIGINS` to the canonical public origin; otherwise a
  plain-HTTP request rejects an `https://` Origin. Basic-authenticated writes
  are checked the same way, since browsers cache Basic credentials and attach
  them automatically. Login and Basic failures share a per-address, per-account
  throttle map with an additional per-address bucket, so neither brute force
  against one account nor password spraying across many usernames is unbounded.

## Frontend

- **React 19 + Vite**, routed with `react-router-dom`.
- **PM2.5 → AQI follows the US EPA breakpoint table** (`src/lib/format.js`):
  concentration in µg/m³ is converted to a 0–500 AQI index, which then drives
  the category, the official EPA colour (green / yellow / orange / red / purple
  / maroon) and the standard health guidance. The computed AQI is shown next to
  the reading on both pages, using the same scale as Open-Meteo's outdoor AQI.
- **Dither** background from [`@react-bits/Dither-JS-CSS`](https://reactbits.dev/backgrounds/dither)
  (installed from the react-bits shadcn registry), tuned to the dark AQ palette:
  slow, low-contrast waves with pointer reveal and click ripples. Its muted
  palette fades gently (3 s) to a tint of the current EPA category colour. It
  respects `prefers-reduced-motion` and pauses when hidden.
- **MagicBento** from [`@react-bits/MagicBento-JS-CSS`](https://reactbits.dev/components/magic-bento)
  powers all stat tiles on both pages: cursor-following spotlight, border glow,
  click ripples, staggered intro, and a live sparkline on the 24h average card.
  Its stock theme is remapped onto the AQ night palette in `StatBento.jsx`.
- **CrystalizedBall** from [`@react-bits/CrystalizedBall-JS-CSS`](https://reactbits.dev)
  is the dashboard's opening act: a live WebGL orb (`ogl`) floating directly on
  the animated dither background with no card around it. `AqiCrystalBall`
  overlays the current AQI / PM2.5 reading; tap it to switch between the
  purifier's indoor reading and the outdoor AQI. `src/lib/aqiBall.js` maps the
  reading to the orb: the EPA category colour and all shader values ease over
  ~1.6 s, the preset and dust motion follow the band, and crackle, glow, sparks,
  particle count and speed rise continuously with AQI. It respects
  reduced-motion and pauses off-screen, and keeps the reading readable even
  without WebGL.
- **PWA / app shell**: a versioned service worker precaches the complete Vite
  build (hashed JS/CSS included) and falls back to `offline.html` on a cold
  offline navigation. Hashed assets are cache-first, icons use
  stale-while-revalidate, and `/api/*`, `/healthz`, `/sw.js` and authorized
  requests are never cached. Updates wait for a "New version available —
  Reload" prompt and clean old caches on activation.
- **Navigation**: the deployed Dashboard / Insights **top navigation** is kept
  at every width, including installed PWAs on phones. There is no bottom tab bar
  or navigation redesign in this work. The account/install menu, page
  transitions, scroll reset, and safe-area insets remain.
- **Browser-interaction hardening**: ordinary app text (readings, charts,
  labels) cannot be selected, copied, or long-pressed into a context menu;
  form fields still support normal selection and editing, and scrolling,
  keyboard operation and keyboard-initiated context menus are unchanged.
  Pinch-zoom is disabled where the browser allows it (Android Chrome);
  **iOS Safari deliberately ignores `user-scalable=no`** for accessibility, so
  pinch-zoom still works there. That is an accepted trade-off — the hardening
  is for accidental app-like taps, not for blocking assistive technology.
- **Night Air Lab** (Insights): tests the post-sunset infiltration theory visually. It plots indoor/outdoor PM2.5 with outside temperature and sunset markers, then scores five timing checks: lagged indoor/outdoor correlation, the indoor/outdoor ratio jump after sunset, how many hours after sunset the rise starts, day-vs-night particle decay half-life, and outdoor cooling. Hourly outside temperature/humidity/pressure/wind come from Open-Meteo and are stored in the `weather` table. With no indoor temperature/RH/CO₂ sensor connected, the result is explicitly labelled timing evidence, not proof of a stack draught.
- **Offline freshness**: cached readings stay available, but the offline banner,
  hero badge and Insights header say `Cached · not live` with the age of the
  last real reading. Ages keep ticking without a network call. A successful
  reconnect re-fetches `/api/latest`, reopens the SSE stream and clears the
  stale markers automatically; a network failure never signs the user out.
- **Shadow forecast** (Dashboard): a damped 30-minute robust trend predicts
  PM2.5 for the next 60 minutes and converts it with the same EPA table as the
  live badge. The card hedges on purpose: "Trending down — could reach AQI 100
  or better in ~12 min" only when an AQI threshold is actually crossed, with
  "Drifting down", "Rising — air quality may worsen", "Already in the best
  band", or "Holding around …" otherwise. Predictions
  go to `forecast_log` once per minute and are scored against the later
  per-minute averages at every 5 minutes from 5 to 60 min; `/api/forecast`
  exposes the errors (including a distinct 15-minute count) and the
  improvement hit rate. It never controls the purifier.

## Mobile app (React Native / Expo)

`mobile/` is a React Native app for the same dashboard with three mobile-only
features:

- **Push notifications** — server-sent Expo push alerts when indoor AQI crosses
  configured thresholds or worsens into a new EPA band, with a local
  notification fallback.
- **Persistent live notification** — on Android, an ongoing foreground-service
  notification showing live AQI, PM2.5, EPA category/colour, outdoor AQI, fan
  speed/mode/filter life, forecast trend, location and data age (toggleable,
  30 s–5 min refresh). On iOS, a Live Activity on the Lock Screen / Dynamic
  Island, since iOS does not permit an always-on notification-bar entry.
- **Home-screen widget** — Android (Jetpack Compose) and iOS (SwiftUI) widget
  with AQI, PM2.5, outdoor AQI, fan status, trend and updated time.

The backend serves small authenticated `/api/mobile/*` routes (signed mobile
bearer tokens sharing the existing session signing key and revocation
generation), a compact `/api/mobile/snapshot`, Expo push-token registration,
and a push loop for threshold alerts and silent background-refresh pushes.
Native sign-in sends `Origin` equal to the configured dashboard URL, so
`AQI_ALLOWED_ORIGINS` must include it. Remote push tokens additionally require
an EAS project ID (`extra.easProjectId` or `EXPO_PUBLIC_EAS_PROJECT_ID`).
See `mobile/README.md` for setup and build instructions.

## Fan control and self-learning (default off)

The shipping default is **read-only**: `AQI_CONTROL_ENABLED=0` and
`AQI_CONTROL_DRY_RUN=1`. The policy loop still evaluates every minute in shadow
mode and logs its recommendation, but no device command is sent unless both
switches are explicitly enabled and the controller is switched to `auto`
through the API. Manual API commands also require the master switch, fresh
feed, connected MQTT and an online device; they are never queued while offline.

- **Freshness / stale detection** (`freshness.py`): a valid MQTT PM2.5 event or
  a *changed* REST shadow value within `AQI_STALE_AFTER_SECONDS` (default
  180 s) proves the feed is fresh. An unchanged REST value inside the grace
  window is stored as a low-quality fallback but does not extend freshness;
  after the grace window it is skipped as `rest_value_unchanged`. `/healthz`
  reports `fresh`, `stale`, `stale_reason` and `data_age_seconds`, and `ok`
  requires MQTT connected **and** a fresh reading. The collector watchdog
  restarts MQTT after `AQI_FEED_RESTART_SECONDS` (default 600 s) of silence.
- **Controller and safety shield** (`control.py`): serialises UI and policy
  commands with an `asyncio.Lock`; speeds 1–3 only; hard cap PM2.5 > 55 µg/m³
  immediately forces speed 3 even above a lower `max_fan_speed` preference and
  bypasses dwell; target default 40 with +5/−10 hysteresis; dwell ≥ 120 s;
  cooldown 60 s; max 20 commands/hour; stale/MQTT down/offline/unknown device
  state/fail-safe (3 consecutive command errors) hold instead of commanding;
  auto never powers off and manual power-off requires `confirm: true`; a
  manual fan change while `auto` is active wins for 30 min. Commands try REST
  first, verify with `refresh()`, and fall back to MQTT
  `publish_service_command` before logging an error. Each user/auto attempt
  writes `control_log`; every minute also writes an `action='policy'` row
  (shadow, dry-run, held or hold) with baseline/learned/recommended speeds and
  predicted PM2.5.
- **Online mass-balance learner** (`room_model.py`, `room-rls-v1`): pure
  standard-library RLS with slow forgetting on
  `C_{t+1} = C_t + a(C_out,t − C_t) − k_v C_t + s`, physically projected with
  monotonic `k_1 ≤ k_2 ≤ k_3` and optimistic/pessimistic uncertainty bounds.
  It learns only from valid minute transitions: `sample_count ≥ 3` on both
  rows, gaps ≤ 2 min, same speed, device on, fresh feed, outdoor PM2.5 present,
  and no command touching the starting minute. It is not ready (and the learned
  policy is not selectable) until ≥ 60 updates **and** ≥ 15 per speed by
  default. The rule baseline stays in shadow alongside it; `AQI_POLICY_VERSION`
  is `rule-v1` by default, and `learned-v1` is only for shadow/canary after
  validation. One POST switches back.
- **Bounded exploration (opt-in)**: `AQI_EXPLORATION_ENABLED=1` drops to a
  cycle speed (day default `(2, 3)`, night default `(1,)`)
  only after a clean stable window
  (default PM2.5 < 30 for 30 min) and aborts/restores the safety policy on
  PM2.5 > 35, a rapid rise, or night floor breach. Exploratory rows are tagged
  `readings.policy='exploration'` / `exploration=1`; exploration never runs in
  dry-run/disabled/manual mode.
- **Storage** (`control_store.py`): migrates existing databases in place,
  adds `control_log` metadata columns (`policy`, `exploration`,
  `recommended_speed`, `baseline_speed`, `learned_speed`, `predicted_pm25`),
  Phase 0 reading columns (`aqi_state`, `occupancy`,
  `filter_time_remaining`, `error_state`, `signal_strength`, `policy`,
  `exploration`) and `telemetry(minute, payload, fetched_at)`. Telemetry keeps
  only an allowlisted shadow subset and excludes Wi-Fi/IP/geofence
  coordinates/account keys.
- **Control API** (session or Basic auth, same-origin `Origin` required on
  POST, `Content-Type: application/json`, 10 requests/min/IP → 429 with
  `Retry-After`):

  | Method | Route | Body / notes |
  |---|---|---|
  | GET | `/api/control` | config, device state, freshness, model/exploration state, last command |
  | GET | `/api/control/log?hours=24&limit=500` | recent `control_log` rows |
  | POST | `/api/control/fan` | `{ "speed": 1..3 }` |
  | POST | `/api/control/mode` | `{ "mode": "auto" \| "manual" }` (controller mode, not device mode) |
  | POST | `/api/control/target` | `{ "target_pm25": 20..100, "max_fan_speed"?: 1..3, "policy_version"?: "rule-v1"\|"learned-v1" }` |
  | POST | `/api/control/policy` | `{ "policy_version": "rule-v1" \| "learned-v1" }` (one-command rollback) |
  | POST | `/api/control/power` | `{ "on": bool, "confirm": true }` (off requires confirm; never auto) |

  Validation errors return 400, safety/staleness/disabled rejections 409,
  cooldown/hourly-rate rejections 429, device failures 502, dry-run/ok 200.
  SSE clients receive `{ "type": "control", "data": ... }` after commands and
  policy ticks.

### Evaluation and rollout order

`python scripts/evaluate_control.py --db test.sqlite3` or
`--csv /tmp/prod_export.csv` runs a pure-stdlib day-split evaluation: it builds
clean transitions, trains on earlier days, tests one-step and 15-minute
prediction error against persistence, and replays rule vs learned
recommendations on held-out days. On the current history it reports
`insufficient_data`: valid transitions exist only at speeds 2/3 (speed 1 rows
are all low-quality single-sample REST fallbacks), so the model is not ready
and no causal policy claim is possible. Collect multi-speed exploration data
before enabling `learned-v1`.

Safe rollout: (1) deploy with control disabled/dry-run and verify
`/healthz`, `/api/control`, `control_log` and `telemetry`; (2) enable
`AQI_CONTROL_DRY_RUN=1` with `AQI_CONTROL_ENABLED=1` and watch shadow
recommendations for 2–3 days; (3) enable manual controls; (4) enable rule auto;
(5) after enough clean transitions at all speeds, opt into bounded
exploration; (6) validate `learned-v1` in shadow first, then a 6-hour canary
with rollback to `rule-v1`.

## Shadow forecast

This is instrumentation for the learning plan, not a trained controller.
`forecast.py` is pure standard library: a Theil–Sen slope over the newest
contiguous 30-minute window, clamped and damped so a sensor spike or a single
breakpoint edge cannot create a dramatic forecast. A gap over two minutes ends
the window and the forecast falls back to "collecting data" until enough fresh
minutes accumulate. Each minute's forecast is stored with its AQI band target;
`forecast_store.py` later compares those points with the minute averages that
really arrived and reports MAE per horizon plus whether a predicted band
improvement happened around the forecast minute from an above-target starting
band (two consecutive minutes required, with gaps preserved).

Two limits are deliberate and documented: the model has seen only one fan speed
(`manual`, speed 3), so it cannot attribute changes to the purifier, and the
current history covers only two calendar days. On that first 26-hour sample the
15-minute MAE was ~15 µg/m³ — no better than simple persistence — and only
about half of predicted band improvements actually occurred near the predicted
minute, so the card
shows the error alongside the headline instead of hiding it. Use the logged
errors, not the headline, as the signal for whether learning is viable. See
`plan.md`, Part 2.

Run the model tests with `python3 -m unittest discover -s tests -p 'test_forecast*.py'`.
Re-score past data (dry run by default) with
`python3 scripts/backfill_forecast.py --db test.sqlite3 --hours 48`; add
`--write` to persist the historical predictions in `forecast_log`.

## Deployment

There is a **single** Coolify application (`aqi`) serving both
`https://aqi.shrijit.tech` and `https://stage.aqi.shrijit.tech`. Both domains
always track the latest `master` HEAD; there is no separate staging deployment
or staging workflow. See `DEPLOY.md` for the full setup, workflow description,
required secrets, and a debugging checklist.

`.github/workflows/production.yml` runs on every push to `master` — including
direct commits and merged pull requests — and on manual dispatch from `master`.
It pins `git_branch=master` and `git_commit_sha`, then requests a deploy of the
single application. Pushes to other branches do not deploy anything.

In Coolify enable **Advanced → Build → Source commit availability** so
`SOURCE_COMMIT` reaches the build; otherwise pass `APP_COMMIT` as a build arg.
The footer reads `Production build · <commit>` on both domains.

Set the runtime variable `AQI_ALLOWED_ORIGINS` to
`https://aqi.shrijit.tech,https://stage.aqi.shrijit.tech` so logins work on
both domains behind the TLS-terminating proxy. `stage.aqi.shrijit.tech` is a
DNS-only record (Traefik terminates TLS there), while `aqi.shrijit.tech` stays
proxied through Cloudflare.

Production credentials belong to the protected `production` environment:
define `COOLIFY_PROD_TOKEN` and `COOLIFY_PROD_APP_UUID` there. Environment
secrets take precedence over same-named repository secrets, so **delete any
repository-level `COOLIFY_PROD_TOKEN` / `COOLIFY_PROD_APP_UUID`** — otherwise a
missing environment secret could silently resolve to the repository copy.
Restrict the environment to `master` with a deployment branch policy allowing
only `master`. Required reviewers are optional: if you enable them, each
`master` push waits for an approval before deploying.

The deployment API base URL is pinned to a trusted HTTPS host in the workflow;
it is not a configurable variable, so the deploy token is never sent to a host
chosen outside code review. `Deploy production` can also be run manually from
the Actions tab on `master`. See `DEPLOY.md` for the trust model.

## Manual verification checklist

These are device/browser checks that cannot be covered by the Python unit tests:

- **Installed Android PWA (Chrome)**: install from `stage.aqi.shrijit.tech`,
  open standalone, confirm the top Dashboard/Insights navigation is present,
  that long-pressing a reading or chart shows no selection/copy handles or
  context menu, that the login/location fields still allow select-all and
  editing, that scrolling and keyboard navigation still work, and that
  pinch-zoom does not enlarge the app.
- **Offline freshness**: with the app open, switch off the network. The banner
  must read `Offline · cached readings from HH:MM (…) — not live`, the age must
  increase over time, and the dashboard/Insights must show `Cached · not live`.
  Cached readings and the chart must still render.
- **Reconnect**: restore the network. The banner disappears, a fresh reading
  replaces the cached one, `Updated …` returns, and the session remains signed
  in. Transient failures and a mistyped password must not clear the cache.
- **Sign-out**: while offline, sign-out reports a failure instead of pretending
  to have revoked the cookie; while online, it revokes the session and clears
  cached readings.

## Run locally

```bash
# UI
npm install
npm run dev            # http://localhost:5173 (proxy /api to your backend if needed)
npm run build          # produces dist/

# API + built UI
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
export QUBO_ACCESS_TOKEN=... QUBO_REFRESH_TOKEN=... QUBO_USER_UUID=...
export DB_PATH=./aqi.sqlite3 PORT=3000 STATIC_DIR=./dist
python app.py
```

The `Dockerfile` builds the UI with Node and copies `dist/` into the Python
image, so production needs only one container.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `QUBO_ACCESS_TOKEN` | — | JWT access token |
| `QUBO_REFRESH_TOKEN` | — | Refresh token for automatic renewal |
| `QUBO_USER_UUID` | — | Qubo account UUID |
| `QUBO_DEVICE_UUID` | auto-detect | Purifier device UUID |
| `DB_PATH` | `/data/aqi.sqlite3` | SQLite database (mount a volume here) |
| `STATIC_DIR` | `./dist` | Built frontend directory (`/app/dist` in Docker) |
| `PORT` | `3000` | HTTP port |
| `REFRESH_INTERVAL` | `30` | Seconds between `aqiRefresh` commands |
| `AQI_USERNAME` | — | Dashboard login username (required in production) |
| `AQI_PASSWORD` | — | Dashboard login password (required in production) |
| `AQI_AUTH_DISABLED` | — | Set to `1` only for local development without credentials |
| `AQI_SESSION_DAYS` | `30` | How long an installed PWA stays signed in |
| `AQI_SESSION_SECRET` | generated | Cookie signing key; generated once and stored in the database when unset. Rotate it to revoke every session |
| `AQI_TRUSTED_PROXIES` | — | Comma-separated CIDRs whose `X-Forwarded-For`/`X-Forwarded-Proto` may be trusted. List **every** proxy hop in front of the app (e.g. `172.18.0.0/16,10.0.0.0/8` when an internal proxy sits behind the edge); a hop that is not listed becomes the rate-limit key for all clients behind it. Private peers are **not** trusted implicitly; set this when behind a reverse proxy, especially when it terminates TLS |
| `AQI_ALLOWED_ORIGINS` | — | Comma-separated canonical `scheme://host[:port]` origins accepted for cookie-authenticated writes when the public hostname differs from the internal `Host` header |
| `AQI_COOKIE_INSECURE_LOCAL` | — | Set to `1` for plain-HTTP local development so the session cookie omits the `Secure` flag |
| `APP_ENV` (build arg) | auto | Build-time footer label (`pwa-hardening` auto-detects `staging`; `master` builds say `Production build`). Do not force `staging` on the single application serving both domains |
| `APP_COMMIT` (build arg) | — | Git SHA shown in the footer. In Coolify, enable **Advanced → Build → Source commit availability** so `SOURCE_COMMIT` is present during the build; Vite also accepts `GITHUB_SHA`/`APP_COMMIT` or local git metadata |
| `LOG_LEVEL` | `INFO` | Logging level |
| `AQI_CONTROL_ENABLED` | `0` | Master switch for control commands and live policy actuation; `0` keeps shadow logging only |
| `AQI_CONTROL_DRY_RUN` | `1` | `1` logs recommendations/commands as `dry_run` and never calls the device |
| `AQI_TARGET_PM25` | `40` | Default target (20–100), overridable via `/api/control/target` |
| `AQI_MAX_FAN_SPEED` | `3` | Preferred ceiling 1–3 (hard cap > `AQI_HARD_CAP_PM25` still forces speed 3) |
| `AQI_MIN_DWELL_SECONDS` | `120` | Minimum time between routine speed changes |
| `AQI_COMMAND_COOLDOWN_SECONDS` | `60` | Minimum seconds between device commands |
| `AQI_MAX_COMMANDS_PER_HOUR` | `20` | Hourly device command cap |
| `AQI_MANUAL_OVERRIDE_SECONDS` | `1800` | Manual fan override duration in auto mode |
| `AQI_STALE_AFTER_SECONDS` | `180` | Feed age above which the controller holds |
| `AQI_FEED_RESTART_SECONDS` | `600` | MQTT silence that triggers a collector restart |
| `AQI_HARD_CAP_PM25` | `55` | PM2.5 above this immediately forces speed 3 |
| `AQI_SOURCE_RISE_PM25` | `15` | Indoor rise over 5 min that temporarily forces max speed |
| `AQI_MAX_CONSECUTIVE_ERRORS` | `3` | Consecutive command failures that trigger fail-safe hold |
| `AQI_EXPLORATION_ENABLED` | `0` | Opt-in bounded exploration blocks (requires live auto mode) |
| `AQI_EXPLORATION_BLOCK_SECONDS` | `1800` | Exploration block duration |
| `AQI_EXPLORATION_CLEAN_PM25` | `30` | Maximum PM2.5 to start exploration |
| `AQI_EXPLORATION_STABLE_SECONDS` | `1800` | Required clean stable window before exploration starts |
| `AQI_EXPLORATION_ABORT_PM25` | `35` | PM2.5 abort threshold for an active block |
| `AQI_EXPLORATION_RISE_PM25` | `10` | 5-minute rise abort threshold for an active block |
| `AQI_EXPLORATION_DAY_CYCLE` | `2,3` | Daytime exploration speed cycle |
| `AQI_EXPLORATION_NIGHT_CYCLE` | `1` | Night-time exploration speed cycle |
| `AQI_NIGHT_START_HOUR` / `AQI_NIGHT_END_HOUR` | `22` / `6` | Local night window for exploration and night floor |
| `AQI_TZ_OFFSET_MINUTES` | `330` | Fixed offset used for night checks (IST default) |
| `AQI_POLICY_VERSION` | `rule-v1` | `rule-v1` or `learned-v1` (learned requires ready model) |
| `AQI_LEARNED_HORIZON_MINUTES` / `AQI_LEARNED_MARGIN` | `30` / `3` | Learned policy prediction horizon and safety margin |
| `AQI_MODEL_MIN_UPDATES` / `AQI_MODEL_MIN_PER_SPEED` | `60` / `15` | Readiness thresholds for the online room model |

Sign-out also closes any already-open `/api/stream` connection: the stream
revalidates the session on each loop, so expiry or server-side revocation cannot
leave a live feed running after a user signs out on another device. The client
handles the terminal `session_expired` event by ending the stream and showing
the login screen, so cached readings are never presented as live afterwards.

The dashboard remains read-only by default (`AQI_CONTROL_ENABLED=0`); it never
sends control commands to the purifier other than the harmless `aqiRefresh`
sampling prompt until control is explicitly enabled and configured with fresh
data, connected MQTT and the dry-run switch turned off.
