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

Runs are serialized per target: a newer staging push cancels older **queued or
in-progress** staging runs so the newest branch head wins; production deploys
are not cancelled once started.

**Trust model:** staging secrets are repository secrets, and a branch can edit
its own copy of `staging.yml`, so branch write access implies staging deploy
capability by design. Production is deliberately different: `production.yml`
declares `environment: production`, and its credentials must be defined as
**environment secrets on that environment** (ideally a separate, production-only
API token plus `COOLIFY_PROD_APP_UUID`), with required reviewers enabled. A
branch workflow cannot read another environment's secrets without that
environment's approval. Remove any repository-level `COOLIFY_PROD_APP_UUID`
after the environment secrets are in place; otherwise a branch could still
reach the production application. The event split alone is not a privilege
boundary — the environment is.

**Important:** for push events GitHub reads the workflow definition from the
pushed branch itself. Every branch that should drive staging must therefore
contain `staging.yml`. `production.yml` only needs to exist on `master`.

## Configuration

Never commit credential values. Configure:

- **Repository secrets** (used by `staging.yml`):
  - `COOLIFY_TOKEN` — an API token with deploy access to the staging app.
  - `COOLIFY_APP_UUID` — identifier of the staging application.
- **`production` environment secrets** (used by `production.yml`):
  - `COOLIFY_PROD_APP_UUID` — identifier of the production application.
  - `COOLIFY_TOKEN` — preferably a separate production-only token; environment
    secrets override repository secrets of the same name in that job.

Enable required reviewers on the `production` environment so a branch writer
cannot deploy production without approval, and remove any repository-level
`COOLIFY_PROD_APP_UUID`.

The deployment API base URL is pinned to the trusted HTTPS host in both
workflows. It is deliberately not configurable through a repository variable:
an authenticated `Bearer` token must never be sent to a host chosen outside
code review.

The staging application must also set the **build arg** `APP_ENV=staging`. The
frontend's build-time branch auto-detection only recognizes `pwa-hardening`, so
staging builds driven from any other non-`master` branch would otherwise be
labeled `Production build` in the footer. The production application should
not set this arg.

Keep production and staging on distinct applications, databases, and storage
volumes so staging experiments cannot write into production readings.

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
