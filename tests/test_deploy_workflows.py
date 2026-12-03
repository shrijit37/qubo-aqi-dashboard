"""Guards for the production/staging workflow split."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - workflow tests are dev-only
    yaml = None

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipIf(yaml is None, "PyYAML is required for workflow tests")
class DeployWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.staging = cls.load("staging.yml")
        cls.production = cls.load("production.yml")

    @staticmethod
    def load(name):
        text = (ROOT / ".github" / "workflows" / name).read_text()
        # BaseLoader keeps `on` as a string instead of YAML 1.1's boolean True.
        return yaml.load(text, Loader=yaml.BaseLoader)

    def test_staging_token_has_permissions_for_branch_lookup(self):
        permissions = self.staging["jobs"]["deploy"].get("permissions", self.staging.get("permissions", {}))
        self.assertEqual(permissions.get("contents"), "read")
        self.assertNotIn("actions", permissions)

    def test_staging_triggers_on_every_non_master_push(self):
        push = self.staging["on"]["push"]
        self.assertEqual(push["branches-ignore"], ["master"])
        self.assertNotIn("branches", push)

    def test_staging_rejects_master_on_manual_dispatch(self):
        self.assertIn("branch", self.staging["on"]["workflow_dispatch"]["inputs"])
        resolve = self.step(self.staging, "Resolve target branch and commit")
        self.assertIn("[ \"$branch\" = master ]", resolve["run"])
        self.assertIn("No branch specified for staging deploy", resolve["run"])
        self.assertIn("exit 1", resolve["run"])

    def test_staging_validates_branch_before_any_api_lookup(self):
        script = self.step(self.staging, "Resolve target branch and commit")["run"]
        self.assertLess(script.index('[ "$branch" = master ]'), script.index("api.github.com"))
        self.assertLess(script.index("Invalid branch name"), script.index("api.github.com"))
        self.assertIn("Could not resolve the HEAD of branch", script)

    def test_deletion_runs_cannot_cancel_real_staging_deploys(self):
        self.assertEqual(
            self.staging["concurrency"]["group"],
            "${{ github.event.deleted && format('aqi-staging-noop-{0}', github.run_id) || 'aqi-staging' }}",
        )

    def test_production_dispatch_resolves_master_head(self):
        script = self.step(self.production, "Resolve production commit")["run"]
        self.assertIn("branches/master", script)
        self.assertIn("Could not resolve the HEAD of master", script)

    def test_deleted_branch_skips_deploy_steps(self):
        script = self.step(self.staging, "Resolve target branch and commit")["run"]
        with tempfile.NamedTemporaryFile(mode="w+", delete=False) as out:
            output = out.name
        try:
            env = dict(os.environ, EVENT="push", DELETED="true", PUSHED_BRANCH="gone",
                       DISPATCH_BRANCH="", GITHUB_SHA="a" * 40, GITHUB_OUTPUT=output)
            result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Branch deleted", result.stdout)
            self.assertIn("skip=true", Path(output).read_text())
        finally:
            os.unlink(output)
        for name in ("Point Coolify staging at the pushed commit", "Trigger staging deploy"):
            step = self.step(self.staging, name)
            self.assertEqual(step.get("if"), "steps.target.outputs.skip != 'true'")

    def test_deploy_base_urls_are_pinned(self):
        for workflow in (self.staging, self.production):
            for step in workflow["jobs"]["deploy"]["steps"]:
                url = step.get("env", {}).get("COOLIFY_BASE_URL")
                if url is not None:
                    self.assertEqual(url, "https://coolify.shrijit.tech")

    def test_branch_guard_script_is_executed(self):
        script = self.step(self.staging, "Resolve target branch and commit")["run"]
        for branch, expected_rc in (
            ("feature/ok", 0), ("feature/ok+fix@1", 0), ("release/1.0-rc#2", 0),
            ("master", 1), ("bad branch!", 1), ("feature/../oops", 1), ("", 1),
        ):
            with self.subTest(branch=branch):
                with tempfile.NamedTemporaryFile(mode="w+", delete=False) as out:
                    output = out.name
                try:
                    env = dict(
                        os.environ,
                        EVENT="push",
                        PUSHED_BRANCH=branch,
                        DISPATCH_BRANCH="",
                        GITHUB_SHA="a" * 40,
                        GITHUB_OUTPUT=output,
                    )
                    result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
                    self.assertEqual(result.returncode, expected_rc, result.stderr)
                finally:
                    os.unlink(output)

    @staticmethod
    def step(workflow, name):
        return next(s for s in workflow["jobs"]["deploy"]["steps"] if s["name"] == name)

    def test_staging_pins_the_pushed_commit_on_its_own_app(self):
        steps = self.staging["jobs"]["deploy"]["steps"]
        payload = next(s for s in steps if s["name"] == "Point Coolify staging at the pushed commit")
        self.assertIn("git_commit_sha", payload["run"])
        self.assertIn("secrets.COOLIFY_APP_UUID", payload["env"]["COOLIFY_APP_UUID"])
        self.assertNotIn("COOLIFY_PROD_APP_UUID", str(payload))

    def test_production_triggers_only_on_master(self):
        push = self.production["on"]["push"]
        self.assertEqual(push["branches"], ["master"])
        self.assertNotIn("branches-ignore", push)

    def test_production_uses_protected_environment_and_fails_on_other_refs(self):
        job = self.production["jobs"]["deploy"]
        self.assertEqual(job.get("environment"), "production")
        self.assertNotIn("if", job)  # no green skip on a non-master dispatch
        guard = self.step(self.production, "Refuse non-master refs")
        self.assertIn("github.ref != 'refs/heads/master'", guard.get("if", ""))
        self.assertIn("exit 1", guard["run"])

    def test_deploy_requests_do_not_echo_api_responses(self):
        for workflow in (self.staging, self.production):
            with self.subTest(workflow=workflow["name"] if "name" in workflow else ""):
                trigger = next(
                    s for s in workflow["jobs"]["deploy"]["steps"]
                    if s["name"].endswith("deploy")
                )
                self.assertIn(">/dev/null", trigger["run"])

    def test_production_pins_master_commit_on_a_separate_app(self):
        steps = self.production["jobs"]["deploy"]["steps"]
        payload = next(s for s in steps if s["name"] == "Point Coolify production at the master commit")
        self.assertIn("git_commit_sha", payload["run"])
        self.assertIn("secrets.COOLIFY_PROD_APP_UUID", payload["env"]["COOLIFY_PROD_APP_UUID"])
        self.assertIn("secrets.COOLIFY_PROD_TOKEN", payload["env"]["COOLIFY_PROD_TOKEN"])
        self.assertNotIn("secrets.COOLIFY_APP_UUID", str(payload))

    def test_production_never_falls_back_to_repository_token(self):
        for step in self.production["jobs"]["deploy"]["steps"]:
            self.assertNotIn("secrets.COOLIFY_TOKEN", str(step))
            self.assertNotIn("${COOLIFY_TOKEN", str(step))

    def test_production_guard_script_exits_nonzero(self):
        guard = self.step(self.production, "Refuse non-master refs")["run"]
        result = subprocess.run(["bash", "-c", guard], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("only runs from master", result.stdout + result.stderr)

    def test_deployment_guide_is_present(self):
        guide = (ROOT / "DEPLOY.md").read_text()
        for expected in (
            "COOLIFY_TOKEN",
            "COOLIFY_APP_UUID",
            "COOLIFY_PROD_APP_UUID",
            "COOLIFY_PROD_TOKEN",
            "deployment branch policy",
            "APP_ENV=staging",
            "merged pull requests",
            "Trust model",
            "environment secrets",
            "Debugging a failed deployment",
        ):
            self.assertIn(expected, guide)

    def test_staging_build_env_is_documented(self):
        readme = (ROOT / "README.md").read_text()
        self.assertIn("APP_ENV=staging", readme)
        self.assertIn("pwa-hardening", readme)


if __name__ == "__main__":
    unittest.main()
