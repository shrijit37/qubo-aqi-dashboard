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
  signed out, which is fine for this single-user app).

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
- **App-like navigation**: a fixed bottom tab bar with safe-area insets on
  phones, install/account menu, page transitions, scroll reset, offline banner,
  cached last readings, and disabled location/export actions while offline.
  Installed PWAs are detected so the install prompt is not shown again.

## Staging deployment

`stage.aqi.shrijit.tech` is a Coolify application that always tracks the most
recent commit pushed to **any** branch. `.github/workflows/staging.yml` points
the staging application at the pushed branch and triggers a deploy; the
`concurrency` group cancels an older run when a newer commit arrives, so staging
ends up on the latest push even across branches.

Configure the workflow with two repository secrets:

| Secret | Value |
|---|---|
| `COOLIFY_TOKEN` | Coolify API token with deploy access |
| `COOLIFY_APP_UUID` | UUID of the staging application in Coolify |

The workflow can also be run manually from the Actions tab. Staging uses its own
`/data` volume and database, so it never writes into the production readings.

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
| `LOG_LEVEL` | `INFO` | Logging level |

The dashboard is read-only; it never sends control commands to the purifier
other than the harmless `aqiRefresh` sampling prompt.
