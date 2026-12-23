# Deployment

## Goal

There is **one** Coolify application (`aqi`) and **one** `/data` volume. Both
`https://aqi.shrijit.tech` and `https://stage.aqi.shrijit.tech` are domains of
that application, so both always serve the latest `master` HEAD. There is no
separate staging deployment, staging database, or staging workflow.

- **`master` drives the only deployment.** Direct commits and merged pull
  requests both arrive as pushes to `master` and deploy the live application at
  that exact commit, on both domains.
- **Pushes to other branches do not deploy anything.** Feature branches are
  built and tested in CI/PWA workflows, not on the live host.

## What drives what

| Event | Workflow | Result |
| --- | --- | --- |
| Push / merged PR to `master` | `Deploy production` | Single application deployed at the pushed commit; both domains serve it. |
| Push to any branch except `master` | — | No deployment. |
| Manual `Deploy production` run on `master` | `Deploy production` | Both domains redeployed at the current `master` HEAD. |

## Workflow

- `.github/workflows/production.yml` — triggers on pushes to `master` (plus
  manual dispatch). Declares `environment: production`, refuses non-`master`
  refs, resolves `master`'s actual HEAD on manual dispatch, sets `git_branch`
  to `master` and `git_commit_sha` to the full 40-character SHA on the Coolify
  application, then requests a deploy.

Using the Coolify application update endpoint to pin `git_commit_sha` ensures
the build uses the exact pushed commit rather than whatever `master` happens to
point at when the build starts. Runs are serialized in the `aqi-production`
concurrency group with `cancel-in-progress: false`.

**Trust model:** `production.yml` declares `environment: production` and reads
only `COOLIFY_PROD_TOKEN` and `COOLIFY_PROD_APP_UUID` from **environment
secrets**. It never references repository-level secret names. The environment
must have a deployment branch policy limited to `master`, so editing a branch's
workflow copy cannot reach the live application. Required reviewers are
optional; enabling them adds a manual approval gate to every `master` push.
Because GitHub does not hide repository secrets from an environment job, delete
any stale repository-level copies of `COOLIFY_PROD_TOKEN` /
`COOLIFY_PROD_APP_UUID`; otherwise a missing environment secret could silently
fall back to them. The deployment API base URL is pinned to
`https://coolify.shrijit.tech` in the workflow so an authenticated `Bearer`
token is never sent to a host chosen outside code review.

## Configuration

Never commit credential values. Configure:

- **`production` environment secrets** (used only by `production.yml`):
  - `COOLIFY_PROD_TOKEN` — a Coolify API token with deploy access to `aqi`.
  - `COOLIFY_PROD_APP_UUID` — UUID of the `aqi` application.

Restrict the `production` environment to a deployment branch policy allowing
only `master`. Remove any old repository-level `COOLIFY_PROD_APP_UUID` or
`COOLIFY_PROD_TOKEN`.

In Coolify, the `aqi` application must have **both** domains configured:

```
https://aqi.shrijit.tech,https://stage.aqi.shrijit.tech
```

DNS `A` records for both hostnames must point at the Coolify server. Because a
Cloudflare Free Universal certificate only covers `shrijit.tech` and
`*.shrijit.tech`, `stage.aqi.shrijit.tech` (two levels below the zone apex) is
configured as **DNS-only** (not proxied through Cloudflare) so Traefik's
Let's Encrypt certificate terminates TLS for it. `aqi.shrijit.tech` remains
proxied through Cloudflare. If Coolify re-enables the proxy on the `stage`
record, either keep that record DNS-only or cover `stage.aqi.shrijit.tech`
with a Cloudflare edge certificate before proxying it.

Set the **runtime** environment variable `AQI_ALLOWED_ORIGINS` on the `aqi`
application to:

```
https://aqi.shrijit.tech,https://stage.aqi.shrijit.tech
```

The service runs behind a TLS-terminating proxy and otherwise sees only the
plain-HTTP internal request; without the canonical public origins listed, the
same-origin guard rejects every browser login with `403 invalid_origin` on one
or both domains. `AQI_TRUSTED_PROXIES` (the proxy CIDR) is an alternative that
also restores accurate client-IP rate limiting; never set either from an
untrusted source. Environment variable changes require a restart or redeploy.

The frontend's build-time branch auto-detection only recognizes
`pwa-hardening`; since `master` builds run from `master`, the footer reads
`Production build` on both domains. Do not force a staging build arg on the
single application, as there is no longer a staging build.

Services reading from `/data/aqi.sqlite3` are shared by both domains by design;
do not point development or untrusted experiments at this volume.

## Debugging a failed deployment

1. Open the repository's **Actions** tab and select `Deploy production`.
   Confirm a run exists for the expected `master` push and check its ref.
2. Read the failing step. The workflow fails early with an explicit message
   when required environment secrets are absent, when a non-`master` ref is
   dispatched, or when the commit SHA cannot be resolved.
3. Common causes:
   - Missing or misnamed `production` environment secrets, or a token without
     deploy access.
   - `COOLIFY_PROD_APP_UUID` pointing at a deleted or wrong application.
   - A missing domain or stale Cloudflare proxy/certificate for
     `stage.aqi.shrijit.tech` (symptom: TLS handshake failure).
   - Missing `AQI_ALLOWED_ORIGINS` (symptom: `403 invalid_origin` on login).
   - An application build error. Inspect the deployment logs on Coolify.
4. If the workflow succeeded but a domain is stale, verify that both domains
   are attached to the `aqi` application, that its `git_branch` is `master` and
   `git_commit_sha` is the pushed commit, and that the deploy completed rather
   than only being queued.

Pushes to non-`master` branches deliberately produce no deployment.
