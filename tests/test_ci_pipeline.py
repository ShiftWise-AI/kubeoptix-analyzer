import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml


spec = importlib.util.spec_from_file_location(
    "ci_pipeline", Path(__file__).resolve().parents[1] / "scripts/ci_pipeline.py"
)
pipeline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pipeline)


class PipelineTests(unittest.TestCase):
    def test_operator_checkout_fetches_full_history_for_shared_branch_diff(self):
        workflow_path = Path(__file__).resolve().parents[1] / ".github/workflows/ci-release.yml"
        workflow = yaml.safe_load(workflow_path.read_text())
        checkouts = [
            step["with"]
            for step in workflow["jobs"]["release"]["steps"]
            if step.get("with", {}).get("repository") == pipeline.OPERATOR
        ]
        self.assertEqual(len(checkouts), 1)
        self.assertEqual(checkouts[0]["ref"], "develop")
        self.assertEqual(checkouts[0]["path"], "operator")
        self.assertEqual(checkouts[0]["fetch-depth"], 0)

    def test_operator_update_uses_shared_updater_and_propagates_failures(self):
        root = Path("operator").resolve()
        digest = "sha256:" + "a" * 64
        with patch.object(pipeline, "run") as run:
            pipeline.update_operator("1.0.6", digest, root)
            run.assert_called_once_with(
                "python3", "hack/update-components.py", "--component", "analyzer",
                "--version", "1.0.6", "--digest", digest, cwd=root,
            )
        with patch.object(pipeline, "run", side_effect=subprocess.CalledProcessError(1, ["python3"])):
            with self.assertRaises(subprocess.CalledProcessError):
                pipeline.update_operator("1.0.6", digest, root)
        with patch.object(pipeline, "run") as run:
            with self.assertRaises(ValueError):
                pipeline.update_operator("1.0.6", "latest", root)
            run.assert_not_called()

    def test_validation_builds_are_pr_only_but_release_is_scanned(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/ci-release.yml").read_text()
        validation, release_job = workflow.split("\n  release:", 1)
        for name in ("Build validation image", "Require non-root runtime", "Scan validation image"):
            self.assertIn(
                f"- name: {name}\n        if: github.event_name == 'pull_request' || github.event_name == 'merge_group'",
                validation,
            )
        self.assertIn("Scan exact release image", release_job)
        self.assertIn("steps.published.outputs.current == 'true'", release_job)

    def test_next_version_uses_highest_patch_release(self):
        self.assertEqual(pipeline.next_version("1.0.0", ["1.0.2", "1.0.5"]), "1.0.6")
        self.assertEqual(pipeline.next_version("1.2.4", []), "1.2.5")
        with self.assertRaises(ValueError):
            pipeline.next_version("1.0.0", ["2.0.0"])

    def test_chart_version_updates_only_four_version_fields(self):
        root = Path(__file__).resolve().parents[1]
        chart_text = (root / "helm/kubeoptix-analyzer/Chart.yaml").read_text()
        values_text = (root / "helm/kubeoptix-analyzer/values.yaml").read_text()
        updated_chart, updated_values = pipeline.replace_chart_version(
            chart_text, values_text, "1.0.6"
        )
        chart = yaml.safe_load(updated_chart)
        values = yaml.safe_load(updated_values)
        self.assertEqual(chart["version"], "1.0.6")
        self.assertEqual(chart["appVersion"], "1.0.6")
        self.assertEqual(values["image"]["tag"], "1.0.6")
        self.assertEqual(values["build"]["outputTag"], "1.0.6")
        self.assertEqual(values["image"]["repository"], pipeline.IMAGE)
        self.assertIn("pullPolicy: Always", updated_values)

    def test_chart_version_refuses_drift(self):
        root = Path(__file__).resolve().parents[1]
        chart_text = (root / "helm/kubeoptix-analyzer/Chart.yaml").read_text()
        values_text = (root / "helm/kubeoptix-analyzer/values.yaml").read_text()
        current_tag = yaml.safe_load(values_text)["image"]["tag"]
        drifted_tag = "0.9.0" if current_tag != "0.9.0" else "0.9.1"
        drifted_values = values_text.replace(
            f"tag: {current_tag}", f"tag: {drifted_tag}", 1
        )
        self.assertNotEqual(drifted_values, values_text)
        with self.assertRaises(ValueError):
            pipeline.replace_chart_version(chart_text, drifted_values, "1.0.6")

    def test_operator_image_update_is_scoped_and_idempotent(self):
        original = (
            "AnalyzerImage: registryImage(constants.AnalyzerName),\n"
            "CoreAIImage: registryImage(constants.CoreAIName),\n"
        )
        reference = pipeline.IMAGE + ":1.0.6@sha256:" + "a" * 64
        updated = pipeline.operator_image(original, reference)
        self.assertIn(f'AnalyzerImage: "{reference}",', updated)
        self.assertIn("CoreAIImage: registryImage(constants.CoreAIName),", updated)
        self.assertEqual(pipeline.operator_image(updated, reference), updated)
        with self.assertRaises(ValueError):
            pipeline.operator_image("unexpected contract", reference)

    def test_release_reservation_survives_fresh_checkout(self):
        previous = Path.cwd()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            remote = root / "remote.git"
            first = root / "first"
            second = root / "second"
            subprocess.check_call(["git", "init", "--bare", str(remote)], stdout=subprocess.DEVNULL)
            subprocess.check_call(["git", "clone", str(remote), str(first)], stdout=subprocess.DEVNULL)
            try:
                os.chdir(first)
                pipeline.run("git", "config", "user.name", "CI Test")
                pipeline.run("git", "config", "user.email", "ci@example.invalid")
                chart_path = Path(pipeline.CHART_PATH)
                values_path = Path(pipeline.VALUES_PATH)
                chart_path.parent.mkdir(parents=True)
                values_path.write_text(
                    "image:\n  repository: quay.io/parraes/kubeoptix-analyzer\n"
                    "  tag: 1.0.0\nbuild:\n  outputTag: 1.0.0\n"
                )
                chart_path.write_text(
                    "apiVersion: v2\nname: kubeoptix-analyzer\nversion: 1.0.0\n"
                    'appVersion: "1.0.0"\n'
                )
                pipeline.run("git", "add", pipeline.CHART_PATH, pipeline.VALUES_PATH)
                pipeline.run("git", "commit", "-m", "Initial source")
                pipeline.run("git", "branch", "-M", "main")
                pipeline.run("git", "tag", "v1.0.5")
                pipeline.run("git", "push", "origin", "HEAD:refs/heads/main", "--tags")
                source = pipeline.run("git", "rev-parse", "HEAD")
                with patch.object(pipeline, "verify_source"), patch.object(pipeline, "output") as first_output:
                    pipeline.reserve(source)
                self.assertEqual(first_output.call_args.kwargs["version"], "1.0.6")
                subprocess.check_call(
                    ["git", "clone", "--branch", "main", str(remote), str(second)],
                    stdout=subprocess.DEVNULL,
                )
                os.chdir(second)
                with patch.object(pipeline, "verify_source"), patch.object(pipeline, "output") as second_output:
                    pipeline.reserve(source)
                self.assertEqual(first_output.call_args, second_output.call_args)
                self.assertIn("v1.0.6", pipeline.run("git", "tag", "--list"))
                self.assertEqual(yaml.safe_load(Path(pipeline.CHART_PATH).read_text())["version"], "1.0.6")
            finally:
                os.chdir(previous)


if __name__ == "__main__":
    unittest.main()