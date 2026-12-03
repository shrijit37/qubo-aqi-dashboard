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
- **Offline freshness**: cached readings stay available, but the offline banner,
  hero badge and Insights header say `Cached · not live` with the age of the
  last real reading. Ages keep ticking without a network call. A successful
  reconnect re-fetches `/api/latest`, reopens the SSE stream and clears the
  stale markers automatically; a network failure never signs the user out.

## Staging deployment

`stage.aqi.shrijit.tech` is a Coolify application that tracks the latest commit
pushed to **any branch except `master`**. `.github/workflows/staging.yml` runs on
every such push (and on manual dispatch with a branch input), repoints the
staging application at that branch and triggers a deploy. Because GitHub reads
the workflow from the pushed ref, this workflow must exist on every branch that
should drive staging. `master` is explicitly excluded, so production pushes and
merges never move staging. The `concurrency` group cancels an older run when a
newer commit arrives. Keep production on its own application/database and
staging on its own `/data` volume and credentials so staging experiments never
write into production readings.

The staging footer identifies the build automatically from the tracked branch
(`Staging build · <commit>`). In Coolify enable **Advanced → Build → Source
commit availability** so `SOURCE_COMMIT` reaches the build; otherwise pass
`APP_COMMIT` as a build arg. Production builds say `Production build`.

Configure the workflow with two repository secrets:

| Secret | Value |
|---|---|
| `COOLIFY_TOKEN` | Coolify API token with deploy access |
| `COOLIFY_APP_UUID` | UUID of the staging application in Coolify |

The workflow can also be run manually from the Actions tab. Staging uses its own
`/data` volume and database, so it never writes into the production readings.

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
| `APP_ENV` (build arg) | auto | `staging` when built from the `pwa-hardening` branch (`COOLIFY_BRANCH`/`GITHUB_REF_NAME`) or when explicitly set; otherwise `production`, so production never claims to be staging |
| `APP_COMMIT` (build arg) | — | Git SHA shown in the footer. In Coolify, enable **Advanced → Build → Source commit availability** so `SOURCE_COMMIT` is present during the build; Vite also accepts `GITHUB_SHA`/`APP_COMMIT` or local git metadata |
| `LOG_LEVEL` | `INFO` | Logging level |

Sign-out also closes any already-open `/api/stream` connection: the stream
revalidates the session on each loop, so expiry or server-side revocation cannot
leave a live feed running after a user signs out on another device. The client
handles the terminal `session_expired` event by ending the stream and showing
the login screen, so cached readings are never presented as live afterwards.

The dashboard is read-only; it never sends control commands to the purifier
other than the harmless `aqiRefresh` sampling prompt.
