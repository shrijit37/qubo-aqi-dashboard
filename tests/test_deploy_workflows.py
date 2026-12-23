"""Guards for the single-deployment workflow serving both public domains."""

import subprocess
import unittest
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - workflow tests are dev-only
    yaml = None

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


@unittest.skipIf(yaml is None, "PyYAML is required for workflow tests")
class DeployWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.production = cls.load("production.yml")

    @staticmethod
    def load(name):
        text = (WORKFLOWS / name).read_text()
        # BaseLoader keeps `on` as a string instead of YAML 1.1's boolean True.
        return yaml.load(text, Loader=yaml.BaseLoader)

    def test_there_is_no_separate_staging_workflow(self):
        self.assertEqual(sorted(p.name for p in WORKFLOWS.glob("*.yml")), ["production.yml"])
        self.assertFalse((WORKFLOWS / "staging.yml").exists())

    def test_production_triggers_only_on_master(self):
        push = self.production["on"]["push"]
        self.assertEqual(push["branches"], ["master"])
        self.assertNotIn("branches-ignore", push)
        self.assertIn("workflow_dispatch", self.production["on"])

    def test_production_uses_protected_environment_and_fails_on_other_refs(self):
        job = self.production["jobs"]["deploy"]
        self.assertEqual(job.get("environment"), "production")
        self.assertNotIn("if", job)  # no green skip on a non-master dispatch
        guard = self.step("Refuse non-master refs")
        self.assertIn("github.ref != 'refs/heads/master'", guard.get("if", ""))
        self.assertIn("exit 1", guard["run"])

    def test_production_guard_script_exits_nonzero(self):
        result = subprocess.run(
            ["bash", "-c", self.step("Refuse non-master refs")["run"]],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("only runs from master", result.stdout + result.stderr)

    def test_production_dispatch_resolves_master_head(self):
        script = self.step("Resolve production commit")["run"]
        self.assertIn("branches/master", script)
        self.assertIn("Could not resolve the HEAD of master", script)

    def test_production_pins_master_commit_on_the_single_app(self):
        payload = self.step("Point Coolify production at the master commit")
        self.assertIn("git_branch", payload["run"])
        self.assertIn("git_commit_sha", payload["run"])
        self.assertIn("secrets.COOLIFY_PROD_APP_UUID", payload["env"]["COOLIFY_PROD_APP_UUID"])
        self.assertIn("secrets.COOLIFY_PROD_TOKEN", payload["env"]["COOLIFY_PROD_TOKEN"])
        self.assertNotIn("secrets.COOLIFY_APP_UUID", str(payload))
        self.assertNotIn("secrets.COOLIFY_TOKEN", str(payload))

    def test_deploy_base_url_is_pinned(self):
        for step in self.production["jobs"]["deploy"]["steps"]:
            url = step.get("env", {}).get("COOLIFY_BASE_URL")
            if url is not None:
                self.assertEqual(url, "https://coolify.shrijit.tech")

    def test_deploy_trigger_does_not_echo_api_response(self):
        trigger = self.step("Trigger production deploy")
        self.assertIn(">/dev/null", trigger["run"])

    def test_deployment_guide_is_present(self):
        guide = (ROOT / "DEPLOY.md").read_text()
        for expected in (
            "COOLIFY_PROD_APP_UUID",
            "COOLIFY_PROD_TOKEN",
            "deployment branch policy",
            "AQI_ALLOWED_ORIGINS",
            "aqi.shrijit.tech",
            "stage.aqi.shrijit.tech",
            "Trust model",
            "environment secrets",
            "Debugging a failed deployment",
        ):
            self.assertIn(expected, guide)
        self.assertNotIn("COOLIFY_APP_UUID", guide)
        self.assertNotIn("APP_ENV=staging", guide)

    def test_readme_documents_both_domains_and_no_staging_deployment(self):
        readme = (ROOT / "README.md").read_text()
        self.assertIn("https://aqi.shrijit.tech", readme)
        self.assertIn("https://stage.aqi.shrijit.tech", readme)
        self.assertIn("AQI_ALLOWED_ORIGINS", readme)
        self.assertNotIn("staging.yml", readme)
        self.assertNotIn("APP_ENV=staging", readme)

    @staticmethod
    def step(name):
        return next(s for s in DeployWorkflowTests.production["jobs"]["deploy"]["steps"] if s["name"] == name)


if __name__ == "__main__":
    unittest.main()
