# Deployment

## Goal

Production and staging are two separate application deployments with separate
data volumes and credentials. There is a single, predictable mapping from a git
event to a deployment:

- **`master` drives production only.** Direct commits and merged pull requests
  both arrive as pushes to `master` and deploy the live application at that
  exact commit. They never change staging.
- **Every other branch drives staging only.** A push to any non-`master`
  branch repoints the staging application at that branch and deploys its exact
  commit. Staging therefore tracks the most recently updated branch head.

Nothing else deploys either application. A production event cannot move staging,
and a feature-branch event cannot move production.

## What drives what

| Event | Workflow | Result |
| --- | --- | --- |
| Push / merged PR to `master` | `Deploy production` | Live application deployed at the pushed commit. Staging untouched. |
| Push to any branch except `master` | `Deploy staging` | Staging application deployed at that branch's pushed commit. Production untouched. |
| Manual `Deploy staging` run with a branch input | `Deploy staging` | Staging deployed at that branch's current HEAD. `master` is refused. |
| Manual `Deploy production` run on `master` | `Deploy production` | Live application redeployed at the current `master` HEAD. |

## Workflows

- `.github/workflows/production.yml` — triggers on pushes to `master` (plus
  manual dispatch). Uses a production-only application identifier, sets the
  branch to `master`, pins the commit, then requests a deploy.
- `.github/workflows/staging.yml` — triggers on pushes to every branch except
  `master` (plus manual dispatch with an explicit branch). Uses a staging-only
  application identifier, sets the branch to the pushed branch, pins the commit,
  then requests a deploy. `master` is rejected both by the trigger and by a
  guard inside the job.

Both workflows use the Coolify application update endpoint to set
`git_branch` **and** `git_commit_sha` before calling the deploy endpoint. That
is what makes a run deploy the exact commit that was pushed, rather than
whatever the branch happens to point at when the build starts. On manual staging
runs the workflow looks up the requested branch's HEAD through the GitHub API,
because `GITHUB_SHA` otherwise points at the ref where the dispatch started.
That resolved SHA is authoritative: the pinned `git_commit_sha` is what Coolify
builds even if the branch advances before the build starts. Both workflows pass
full 40-character SHAs, which the application-update API accepts.

Runs are serialized per target: a newer staging push cancels older **queued or
in-progress** staging runs, so the last run normally deploys the newest branch
head. A deployment that already completed cannot be cancelled, so a short
burst of commits may briefly show an older build before the final one lands.
Production deploys are not cancelled once started.

**Trust model:** staging secrets are repository secrets, and a branch can edit
its own copy of `staging.yml`, so branch write access implies staging deploy
capability by design. Production is deliberately different: `production.yml`
declares `environment: production`, and its credentials are **environment
secrets** (`COOLIFY_PROD_TOKEN`, `COOLIFY_PROD_APP_UUID`) that must exist only
on the environment. `production.yml` does not reference the staging secret
names. Environment secrets take precedence on a name collision, but GitHub
does not hide repository secrets from an environment job: any repository-level
copies of these names must be deleted or a missing environment secret could
silently fall back to them. The environment must have a
deployment branch policy limited to `master`, so editing a branch's workflow
copy cannot reach production. Reviewers may be added for a manual approval
gate, but that means each `master` push waits for approval instead of deploying
automatically. The event split alone is not a privilege boundary — the
environment configuration is. With a `master`-only deployment branch policy,
a manual dispatch from a non-master ref is rejected by the environment before
the job starts; the `Refuse non-master refs` step is a second guard for setups
without that policy.

**Important:** for push events GitHub reads the workflow definition from the
pushed branch itself. Every branch that should drive staging must therefore
contain `staging.yml`. `production.yml` only needs to exist on `master`.

## Configuration

Never commit credential values. Configure:

- **Repository secrets** (used by `staging.yml`):
  - `COOLIFY_TOKEN` — an API token with deploy access to the staging app.
  - `COOLIFY_APP_UUID` — identifier of the staging application.
- **`production` environment secrets** (used only by `production.yml`):
  - `COOLIFY_PROD_TOKEN` — a production-only API token.
  - `COOLIFY_PROD_APP_UUID` — identifier of the production application.

The production job does not reference the staging secret names. Configure a deployment
branch policy on the `production` environment that allows only `master`.
Required reviewers are optional and add an approval step to every `master`
push. A branch can edit its own workflow copy, but it
cannot bypass the environment's branch policy or its secrets. Remove any old
repository-level `COOLIFY_PROD_APP_UUID` or `COOLIFY_PROD_TOKEN`; neither is
used by the workflow, and leaving them set could mask a missing environment
secret.

The deployment API base URL is pinned to the trusted HTTPS host in both
workflows. It is deliberately not configurable through a repository variable:
an authenticated `Bearer` token must never be sent to a host chosen outside
code review.

The staging application must also set the **build arg** `APP_ENV=staging`. The
frontend's build-time branch auto-detection only recognizes `pwa-hardening`, so
staging builds driven from any other non-`master` branch would otherwise be
labeled `Production build` in the footer. The production application should
not set this arg.

Both applications run behind Coolify's TLS-terminating proxy, so each also
needs a **runtime** environment variable `AQI_ALLOWED_ORIGINS` set to its exact
public origin (`https://stage.aqi.shrijit.tech` for staging,
`https://aqi.shrijit.tech` for production). Without it the service sees only
the plain-HTTP internal request and rejects the browser's `https://` Origin as
cross-site, so every login fails with `403 invalid_origin` even with valid
credentials. `AQI_TRUSTED_PROXIES` (the proxy CIDR) is an alternative that also
restores accurate client-IP rate limiting; never set either from an untrusted
source. Changing these requires a restart or redeploy to take effect.

Keep production and staging on distinct applications, databases, and storage
volumes so staging experiments cannot write into production readings.

### Fan control and learning settings

The control/learning feature ships **off** and read-only when these runtime
variables are unset:

- `AQI_CONTROL_ENABLED=0` (master switch; `0` means the policy only logs shadow
  recommendations and manual control POSTs are rejected).
- `AQI_CONTROL_DRY_RUN=1` (logs `dry_run` and never calls the device even when
  enabled).
- `AQI_EXPLORATION_ENABLED=0` (keeps bounded exploration off until the rule
  policy has collected clean multi-speed transitions).
- `AQI_POLICY_VERSION=rule-v1` (rollback from `learned-v1` is one POST to
  `/api/control/policy` or one runtime variable change plus restart).

Leave production at the defaults while deploying. Database migration is
automatic and idempotent on startup: `readings` gains the Phase 0 columns,
`control_log` gains policy/learning columns, and `telemetry`/`control_log` are
created if missing (existing `/data` volumes are preserved). Freshness defaults
are `AQI_STALE_AFTER_SECONDS=180` and `AQI_FEED_RESTART_SECONDS=600`; monitor
`/healthz` field `ok`/`fresh` (not just HTTP auth) because a frozen REST shadow
can keep `/healthz` reachable while `fresh=false`. See `README.md` for every
control environment variable, API route, status code and safety limit.

Recommended rollout for staging first, then production on `master`:

1. Deploy with `AQI_CONTROL_ENABLED=0`, `AQI_CONTROL_DRY_RUN=1`. Verify
   `/healthz` shows `fresh=true`, `/api/control` returns device/freshness/policy
   state, and `control_log`/`telemetry` rows accumulate each minute.
2. Set `AQI_CONTROL_ENABLED=1`, keep `AQI_CONTROL_DRY_RUN=1`; inspect shadow
   recommendations and `control_log` for 2–3 days.
3. Set `AQI_CONTROL_DRY_RUN=0` only for manual control tests; switch controller
   mode to `auto` explicitly with `POST /api/control/mode`.
4. Enable rule auto; add `AQI_EXPLORATION_ENABLED=1` only after the dashboard
   has logged enough clean data at all speeds (run
   `python scripts/evaluate_control.py --db /data/aqi.sqlite3` to check model
   readiness and held-out error honestly).
5. Only after shadow/canary validation, switch `AQI_POLICY_VERSION=learned-v1`;
   keep `/api/control/policy` rule-v1 rollback ready and auto-revert canary on
   constraint or command-error breaches.

## Debugging a failed deployment

1. Open the repository's **Actions** tab and select the workflow named in the
   table above. Confirm a run exists for the event you expected and check
   which ref triggered it.
2. Read the failing step. Both workflows fail early with an explicit message
   when required secrets are absent, when `master` is sent to staging, when a
   branch name is invalid, or when a commit SHA cannot be resolved.
3. Common causes:
   - Missing or misnamed repository secrets, or a token without deploy access.
   - An application identifier that points at the wrong application (check
     that staging and production use different ones).
   - `staging.yml` missing or outdated on the pushed branch — the push then
     runs that branch's copy of the workflow instead of the current one.
   - A manual staging run for a branch that no longer exists, so its HEAD
     cannot be resolved.
   - An application build error (for example a missing module imported at
     startup). Inspect the deployment logs on the deployment platform.
4. If the workflow succeeded but the site is stale, verify which branch and
   commit the target application is configured to build, and that the deploy
   request completed rather than only being queued.

Expected non-events are not failures: a push to `master` deliberately produces
no staging run, and a feature-branch push deliberately produces no production
run.
