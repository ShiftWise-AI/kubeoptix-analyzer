"""Status reaches 100 only after the markdown report is on disk."""

from __future__ import annotations

import tempfile
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import api
from agent.document_package import DocumentPublication, DocumentPublicationError
from agent.logging_config import configure_logging
from agent.i18n import clear_report_language, set_report_language, t


class AssessmentLanguageContextTests(unittest.TestCase):
    def tearDown(self) -> None:
        clear_report_language()
        api._update_status(progress=0, running=False, phase="idle")

    def test_worker_publishes_deterministic_bundle_without_legacy_postprocessing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assessment_dir = root / "assessment"
            namespace_dir = assessment_dir / "demo"
            (namespace_dir / "resources").mkdir(parents=True)
            reports_dir = root / "reports"
            reports_dir.mkdir()
            content = "# report\n\n![chart][fig-chart]\n\n[fig-chart]: data:image/png;base64,iVBOR\n"

            def run_command(command, **kwargs):
                report = Path(command[command.index("--report") + 1])
                report.write_text(content, encoding="utf-8")
                report.with_name("llm-demo_appendix.md").write_text("# Appendix\n", encoding="utf-8")
                (report.parent / "llm-demo_assets" / "chart.png").write_bytes(b"png")
                return subprocess.CompletedProcess(command, 0, "", "")

            with (
                patch("api._run_command_with_progress", side_effect=run_command),
                patch("api.postprocess_report_file") as postprocess,
            ):
                api._execute_assessment([namespace_dir], assessment_dir, reports_dir, 30)
            postprocess.assert_not_called()
            self.assertEqual((reports_dir / "llm-demo.md").read_text(encoding="utf-8"), content)
            self.assertTrue((reports_dir / "llm-demo_assets" / "chart.png").is_file())
            self.assertTrue((reports_dir / "llm-demo.manifest.json").is_file())
            self.assertEqual(api._snapshot_status()["status"], "done")

    def test_worker_publishes_manifest_before_local_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assessment_dir = root / "assessment"
            namespace_dir = assessment_dir / "demo"
            (namespace_dir / "resources").mkdir(parents=True)
            reports_dir = root / "reports"
            reports_dir.mkdir()
            publication = DocumentPublication(
                document_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                description="Analyzer publication",
                metadata={"title": "Demo"},
            )

            def run_command(command, **kwargs):
                report = Path(command[command.index("--report") + 1])
                report.write_text("# report\n", encoding="utf-8")
                report.with_name("llm-demo_appendix.md").write_text(
                    "# appendix\n", encoding="utf-8"
                )
                (report.parent / "llm-demo_assets").mkdir(exist_ok=True)
                return subprocess.CompletedProcess(command, 0, "", "")

            with (
                patch("api._run_command_with_progress", side_effect=run_command),
                patch(
                    "api.publish_document_package",
                    return_value={"id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"},
                ) as publish,
                patch.dict(
                    api.os.environ,
                    {"KUBEOPTIX_CONFIGURATIONS_URL": "http://configurations.test"},
                ),
            ):
                api._execute_assessment(
                    [namespace_dir],
                    assessment_dir,
                    reports_dir,
                    30,
                    {"demo": publication},
                )

            publish.assert_called_once()
            self.assertTrue((reports_dir / "llm-demo.manifest.json").is_file())
            self.assertTrue((reports_dir / "llm-demo.md").is_file())
            self.assertEqual(api._snapshot_status()["status"], "done")

    def test_worker_does_not_publish_partial_local_bundle_on_upload_failure(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assessment_dir = root / "assessment"
            namespace_dir = assessment_dir / "demo"
            (namespace_dir / "resources").mkdir(parents=True)
            reports_dir = root / "reports"
            reports_dir.mkdir()
            publication = DocumentPublication(
                document_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                description="Analyzer publication",
                metadata={"title": "Demo"},
            )

            def run_command(command, **kwargs):
                report = Path(command[command.index("--report") + 1])
                report.write_text("# report\n", encoding="utf-8")
                report.with_name("llm-demo_appendix.md").write_text(
                    "# appendix\n", encoding="utf-8"
                )
                (report.parent / "llm-demo_assets").mkdir(exist_ok=True)
                return subprocess.CompletedProcess(command, 0, "", "")

            with (
                patch("api._run_command_with_progress", side_effect=run_command),
                patch(
                    "api.publish_document_package",
                    side_effect=DocumentPublicationError(
                        503, "CONTENT_STORE_UNAVAILABLE"
                    ),
                ),
                patch.dict(
                    api.os.environ,
                    {"KUBEOPTIX_CONFIGURATIONS_URL": "http://configurations.test"},
                ),
            ):
                api._execute_assessment(
                    [namespace_dir],
                    assessment_dir,
                    reports_dir,
                    30,
                    {"demo": publication},
                )

            self.assertFalse((reports_dir / "llm-demo.md").exists())
            self.assertFalse((reports_dir / "llm-demo.manifest.json").exists())
            self.assertEqual(api._snapshot_status()["status"], "error")

    def test_worker_postprocess_uses_request_language_and_finishes(self) -> None:
        execute_assessment = api._execute_assessment
        for language in ("pt-br", "es"):
            with self.subTest(language=language), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                assessment_dir = root / "assessment"
                namespace_dir = assessment_dir / "demo"
                collected_files = namespace_dir / "resources" / "pods"
                collected_files.mkdir(parents=True)
                (collected_files / "pod.yaml").write_text(
                    "kind: Pod\n",
                    encoding="utf-8",
                )
                reports_dir = root / "reports"
                finished = threading.Event()
                translated: list[str] = []

                def execute(*args) -> None:
                    try:
                        execute_assessment(*args)
                    finally:
                        finished.set()

                def run_command(command, **kwargs):
                    (reports_dir / "demo.md").write_text("# report\n", encoding="utf-8")
                    return subprocess.CompletedProcess(command, 0, "", "")

                def generate_visualizations(artifacts_dir):
                    translated.append(t("viz.none"))
                    return None, []

                api._update_status(progress=0, running=False, phase="idle")
                handler = object.__new__(api.ApiHandler)
                handler.path = "/run"
                with (
                    patch.object(handler, "_read_json_body", return_value={"namespaces": ["demo"]}),
                    patch.object(handler, "_write_json") as response,
                    patch("api._resolve_assessment_dir", return_value=assessment_dir),
                    patch("api._resolve_reports_dir", return_value=reports_dir),
                    patch("api.load_runtime_settings", side_effect=lambda: set_report_language(language)),
                    patch("api._execute_assessment", side_effect=execute),
                    patch("api._run_command_with_progress", side_effect=run_command),
                    patch(
                        "agent.visualization.report_postprocess.generate_all_visualizations",
                        side_effect=generate_visualizations,
                    ),
                ):
                    handler.do_POST()
                    self.assertTrue(finished.wait(5), "Assessment worker did not finish")
                self.assertEqual(response.call_args.args[0], 202)
                self.assertEqual(translated, [t("viz.none")])
                self.assertEqual(api._snapshot_status()["status"], "done")
                self.assertEqual(api._snapshot_progress(), 100)
                self.assertEqual((reports_dir / "demo.md").read_text(encoding="utf-8"), "# report\n")


class DebugLoggingTests(unittest.TestCase):
    def test_default_debug_and_third_party_logging_is_not_debug(self) -> None:
        code = (
            "import logging; from agent.logging_config import configure_logging; "
            "configure_logging(); "
            "assert logging.getLogger('agent.cli').isEnabledFor(logging.DEBUG); "
            "assert logging.getLogger('api').isEnabledFor(logging.DEBUG); "
            "assert not logging.getLogger('httpx').isEnabledFor(logging.DEBUG); "
            "assert not logging.getLogger('openai').isEnabledFor(logging.DEBUG)"
        )
        env = api.os.environ.copy()
        env.pop("KUBEOPTIX_LOG_LEVEL", None)
        subprocess.run([sys.executable, "-c", code], env=env, check=True)

    def test_level_override_and_invalid_level(self) -> None:
        with patch.dict(api.os.environ, {"KUBEOPTIX_LOG_LEVEL": " info "}):
            with patch("agent.logging_config.logging.basicConfig"), patch(
                "agent.logging_config.logging.getLogger"
            ) as get_logger:
                configure_logging()
                get_logger.return_value.setLevel.assert_called_with(api.logging.INFO)
        with patch.dict(api.os.environ, {"KUBEOPTIX_LOG_LEVEL": "invalid"}):
            with self.assertRaisesRegex(ValueError, "Invalid KUBEOPTIX_LOG_LEVEL"):
                configure_logging()

    def test_subprocess_output_is_logged_before_exit_and_still_captured(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = root / "logged"
            code = (
                "import pathlib, sys, time; "
                "print('stdout ready', flush=True); "
                "print('stderr ready', file=sys.stderr, flush=True); "
                "marker = pathlib.Path(sys.argv[1]); "
                "deadline = time.monotonic() + 3\n"
                "while not marker.exists() and time.monotonic() < deadline:\n"
                "    time.sleep(0.01)\n"
                "sys.exit(0 if marker.exists() else 1)"
            )
            with patch.object(api.logger, "info", side_effect=lambda *args: marker.touch()) as log:
                completed = api._run_command_with_progress(
                    [sys.executable, "-u", "-c", code, str(marker)],
                    cwd=root,
                    env=api.os.environ.copy(),
                    timeout_s=5,
                    progress_path=root / "progress.json",
                    namespace_dir=root,
                    tracked_files=set(),
                    processed_files=set(),
                )
            self.assertEqual(completed.returncode, 0)
            self.assertEqual(completed.stdout, "stdout ready\n")
            self.assertEqual(completed.stderr, "stderr ready\n")
            self.assertEqual(log.call_count, 2)

    def test_subprocess_timeout_preserves_partial_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(subprocess.TimeoutExpired) as raised:
                api._run_command_with_progress(
                    [sys.executable, "-u", "-c", "import time; print('waiting'); time.sleep(60)"],
                    cwd=root,
                    env=api.os.environ.copy(),
                    timeout_s=1,
                    progress_path=root / "progress.json",
                    namespace_dir=root,
                    tracked_files=set(),
                    processed_files=set(),
                )
            self.assertEqual(raised.exception.stdout, "waiting\n")


class FinalizeStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        api._update_status(
            progress=40,
            running=True,
            phase="analyzing shiftwise-ai",
            phase_start_progress=12,
            phase_end_progress=95,
            phase_started_at=time.monotonic(),
            phase_window_s=18,
        )

    def test_missing_report_does_not_finish(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reports_dir = Path(tmp)
            ready = api.finalize_status_if_reports_ready(
                reports_dir,
                ["shiftwise-ai"],
                final_wrapup_start=95,
                progress_window_s=18,
            )

        self.assertFalse(ready)
        self.assertEqual(api._snapshot_progress(), 40)
        self.assertEqual(api._STATUS.phase, "error")
        self.assertFalse(api._STATUS.running)

    def test_written_report_finishes_at_100(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reports_dir = Path(tmp)
            (reports_dir / "shiftwise-ai.md").write_text("# report\n", encoding="utf-8")
            ready = api.finalize_status_if_reports_ready(
                reports_dir,
                ["shiftwise-ai"],
                final_wrapup_start=95,
                progress_window_s=18,
            )

        self.assertTrue(ready)
        self.assertEqual(api._snapshot_progress(), 100)
        self.assertEqual(api._STATUS.phase, "done")
        self.assertFalse(api._STATUS.running)

    def test_report_from_before_run_does_not_finish(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reports_dir = Path(tmp)
            report_path = reports_dir / "shiftwise-ai.md"
            report_path.write_text("# old report\n", encoding="utf-8")
            old_timestamp = time.time() - 60
            import os

            os.utime(report_path, (old_timestamp, old_timestamp))
            ready = api.finalize_status_if_reports_ready(
                reports_dir,
                ["shiftwise-ai"],
                final_wrapup_start=99,
                progress_window_s=0,
                run_started_at=time.time(),
            )

        self.assertFalse(ready)
        self.assertEqual(api._STATUS.phase, "error")

    def test_partial_reports_do_not_finish(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reports_dir = Path(tmp)
            (reports_dir / "one.md").write_text("# one\n", encoding="utf-8")
            ready = api.finalize_status_if_reports_ready(
                reports_dir,
                ["one", "two"],
                final_wrapup_start=95,
                progress_window_s=18,
            )
            self.assertEqual(
                api.missing_markdown_reports(reports_dir, ["one", "two"]),
                ["two"],
            )

        self.assertFalse(ready)
        self.assertLess(api._snapshot_progress(), 100)

    def test_polling_finishes_when_active_report_exists_on_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reports_dir = Path(tmp)
            run_started_at = time.time() - 1
            (reports_dir / "shiftwise-ai.md").write_text("# report\n", encoding="utf-8")
            api._update_status(progress=98, running=True, phase="analyzing shiftwise-ai")
            api._set_active_report_watch(
                reports_dir,
                ["shiftwise-ai"],
                run_started_at,
            )

            ready = api._finalize_active_status_if_reports_ready()

        self.assertTrue(ready)
        self.assertEqual(api._snapshot_progress(), 100)
        self.assertEqual(api._STATUS.phase, "done")
        self.assertFalse(api._STATUS.running)

    def test_polling_does_not_finish_from_old_active_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reports_dir = Path(tmp)
            report_path = reports_dir / "shiftwise-ai.md"
            report_path.write_text("# old report\n", encoding="utf-8")
            old_timestamp = time.time() - 60
            import os

            os.utime(report_path, (old_timestamp, old_timestamp))
            api._update_status(progress=98, running=True, phase="analyzing shiftwise-ai")
            api._set_active_report_watch(
                reports_dir,
                ["shiftwise-ai"],
                time.time(),
            )

            ready = api._finalize_active_status_if_reports_ready()

        self.assertFalse(ready)
        self.assertEqual(api._snapshot_progress(), 98)
        self.assertEqual(api._STATUS.phase, "analyzing shiftwise-ai")


class ProgressDetailsTests(unittest.TestCase):
    def test_file_progress_is_capped_before_report_completion(self) -> None:
        self.assertEqual(api._file_progress(0, 10), 0)
        self.assertEqual(api._file_progress(5, 10), 49)
        self.assertEqual(api._file_progress(10, 10), 99)

    def test_inventory_ignores_temporary_and_report_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            namespace_dir = Path(tmp) / "namespace"
            (namespace_dir / "resources").mkdir(parents=True)
            (namespace_dir / "resources" / "deployment.yaml").write_text("kind: Deployment")
            (namespace_dir / "resources" / "deployment.yaml.tmp").write_text("")
            (namespace_dir / "assessment-report.md").write_text("# report")
            (namespace_dir / "resources" / "result.lock").write_text("")

            files = api._list_processable_files([namespace_dir])

        self.assertEqual([path.name for path in files], ["deployment.yaml"])

    def test_snapshot_status_includes_current_file_and_phase(self) -> None:
        api._update_status(
            progress=47,
            running=True,
            phase="analyzing deployment",
            current_file="deployment-prod.yaml",
        )

        status = api._snapshot_status()
        self.assertEqual(status["progress"], 47)
        self.assertEqual(status["status"], "running")
        self.assertEqual(status["phase"], "analyzing deployment")
        self.assertEqual(status["current_file"], "deployment-prod.yaml")

    def test_snapshot_status_estimates_processed_files_from_progress(self) -> None:
        api._update_file_progress(files_processed=0, files_total=698, current_file=None)
        api._update_status(
            progress=49,
            running=True,
            phase="analyzing shiftwise-ai",
            current_file=None,
        )

        status = api._snapshot_status()
        self.assertEqual(status["files_total"], 698)
        self.assertGreater(status["files_processed"], 0)
        self.assertLess(status["files_processed"], 698)

    def test_snapshot_status_reports_all_files_when_done(self) -> None:
        api._update_file_progress(files_processed=0, files_total=698, current_file=None)
        api._update_status(progress=100, running=False, phase="done", current_file=None)

        status = api._snapshot_status()
        self.assertEqual(status["files_processed"], 698)

    def test_snapshot_progress_advances_with_phase_window(self) -> None:
        api._update_status(
            progress=14,
            running=True,
            phase="analyzing shiftwise-ai",
            current_file=None,
            phase_start_progress=14,
            phase_end_progress=94,
            phase_started_at=time.monotonic() - 10,
            phase_window_s=20,
        )

        self.assertGreaterEqual(api._snapshot_progress(), 54)

    def test_snapshot_progress_does_not_exceed_phase_end(self) -> None:
        api._update_status(
            progress=14,
            running=True,
            phase="analyzing shiftwise-ai",
            current_file=None,
            phase_start_progress=14,
            phase_end_progress=80,
            phase_started_at=time.monotonic() - 60,
            phase_window_s=20,
        )

        self.assertEqual(api._snapshot_progress(), 80)

    def test_snapshot_status_clamps_to_100_and_uses_null_current_file_when_idle(self) -> None:
        api._update_status(progress=999, running=False, phase="idle", current_file=None)

        status = api._snapshot_status()
        self.assertEqual(status["progress"], 100)
        self.assertEqual(status["status"], "idle")
        self.assertIsNone(status["current_file"])


if __name__ == "__main__":
    unittest.main()
