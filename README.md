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
  shadow refresh guarantees one row per minute even if MQTT is quiet.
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

`master` drives production only; every other branch drives staging only. See
`DEPLOY.md` for the full setup, workflow descriptions, required secrets, and a
debugging checklist.

### Production

`.github/workflows/production.yml` runs on every push to `master` — including
merges, which arrive as a push — and deploys the live application at that exact
commit. Direct commits are covered by the same trigger. Staging is never
touched by a `master` push.

### Staging

`stage.aqi.shrijit.tech` tracks the latest commit pushed to **any branch except
`master`**. `.github/workflows/staging.yml` runs on every such push (and on
manual dispatch with a branch input), repoints the staging application at that
branch, pins the exact commit SHA, and triggers a deploy. Because GitHub reads
the workflow from the pushed ref, this workflow must exist on every branch that
should drive staging. `master` is explicitly excluded by both the trigger and a
step-level guard, so production pushes and merges never move staging. The
`concurrency` group cancels older queued or in-progress runs when a newer commit
arrives.
Keep production on its own application/database and staging on its own `/data`
volume and credentials so staging experiments never write into production
readings.

The staging footer identifies the build from `APP_ENV`
(`Staging build · <commit>`). **Set the build arg `APP_ENV=staging` on the
staging application**: build-time branch auto-detection only recognizes
`pwa-hardening`, so builds from other non-`master` branches would otherwise
render as `Production build`. In Coolify enable **Advanced → Build → Source
commit availability** so `SOURCE_COMMIT` reaches the build; otherwise pass
`APP_COMMIT` as a build arg. Production builds say `Production build`.

Configure these **repository secrets** for staging:

| Secret | Value |
|---|---|
| `COOLIFY_TOKEN` | Coolify API token with deploy access to the staging app |
| `COOLIFY_APP_UUID` | UUID of the staging application in Coolify |

Production credentials belong to the protected `production` environment:
define `COOLIFY_PROD_TOKEN` and `COOLIFY_PROD_APP_UUID` there. `production.yml`
does not reference the staging secret names. Environment secrets take
precedence over same-named repository secrets, so **delete any repository-level
`COOLIFY_PROD_TOKEN` / `COOLIFY_PROD_APP_UUID`** — otherwise a missing
environment secret could silently resolve to the repository copy. Restrict the
environment to `master` with a deployment branch policy allowing only `master`.
Required reviewers are optional: if you enable them, each `master` push waits
for an approval before deploying. See `DEPLOY.md`.

The deployment API base URL is pinned to a trusted HTTPS host in the workflows;
it is not a configurable variable, so the deploy token is never sent to a host
chosen outside code review. Both workflows can also be run manually from the
Actions tab; staging requires an explicit branch and refuses `master`. Staging
uses its own `/data` volume and database, so it never writes into the
production readings. See `DEPLOY.md` for the trust model around shared secrets.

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
| `APP_ENV` (build arg) | auto | Set to `staging` in the staging app's build configuration. Auto-detection only covers the `pwa-hardening` branch (`COOLIFY_BRANCH`/`GITHUB_REF_NAME`); every other branch defaults to `production` unless this is set explicitly |
| `APP_COMMIT` (build arg) | — | Git SHA shown in the footer. In Coolify, enable **Advanced → Build → Source commit availability** so `SOURCE_COMMIT` is present during the build; Vite also accepts `GITHUB_SHA`/`APP_COMMIT` or local git metadata |
| `LOG_LEVEL` | `INFO` | Logging level |

Sign-out also closes any already-open `/api/stream` connection: the stream
revalidates the session on each loop, so expiry or server-side revocation cannot
leave a live feed running after a user signs out on another device. The client
handles the terminal `session_expired` event by ending the stream and showing
the login screen, so cached readings are never presented as live afterwards.

The dashboard is read-only; it never sends control commands to the purifier
other than the harmless `aqiRefresh` sampling prompt.
