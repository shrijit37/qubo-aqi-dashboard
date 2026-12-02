# Qubo AQ Dashboard

Live PM2.5 feed from a Qubo air purifier, persisted once per minute to SQLite and
served as a small web dashboard over Server-Sent Events.

## How it works

- Authenticates to Qubo with the tokens from `qubopy login-phone` (the refresh
  token keeps the session alive without repeated SMS codes).
- Subscribes to `/monitor/{unit}/#` with `qubopy`'s `QuboMqttListener`.
- Publishes `aqiRefresh` every 30 s so the purifier keeps reporting new samples
  (`aqiStatus` events carry `{"PM25": "205"}`).
- Stores the latest sample for each UTC minute in `/data/aqi.sqlite3`. A REST
  shadow refresh guarantees one row per minute even if MQTT is quiet.
- Serves `/`, `/api/latest`, `/api/history`, `/api/stream` (SSE), and `/healthz`.

## Run locally

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
export QUBO_ACCESS_TOKEN=... QUBO_REFRESH_TOKEN=... QUBO_USER_UUID=...
export DB_PATH=./aqi.sqlite3 PORT=3000
python app.py
```

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `QUBO_ACCESS_TOKEN` | — | JWT access token |
| `QUBO_REFRESH_TOKEN` | — | Refresh token for automatic renewal |
| `QUBO_USER_UUID` | — | Qubo account UUID |
| `QUBO_DEVICE_UUID` | auto-detect | Purifier device UUID |
| `DB_PATH` | `/data/aqi.sqlite3` | SQLite database (mount a volume here) |
| `PORT` | `3000` | HTTP port |
| `REFRESH_INTERVAL` | `30` | Seconds between `aqiRefresh` commands |
| `LOG_LEVEL` | `INFO` | Logging level |

The dashboard is read-only; it never sends control commands to the purifier
other than the harmless `aqiRefresh` sampling prompt.
