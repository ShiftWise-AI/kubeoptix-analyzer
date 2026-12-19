"""Tests for filtering the Analyzer namespace list."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import api


def _assessment_tree(root: Path) -> Path:
    assessment_dir = root / "assessment"
    collected_files = assessment_dir / "collected-ns" / "resources" / "pods"
    collected_files.mkdir(parents=True)
    (collected_files / "pod.yaml").write_text("kind: Pod\n", encoding="utf-8")

    (assessment_dir / "empty-ns").mkdir()
    placeholder = assessment_dir / "placeholder-ns"
    placeholder.mkdir()
    (placeholder / ".gitkeep").touch()
    (assessment_dir / "notes-only-ns").mkdir()
    (assessment_dir / "notes-only-ns" / "notes.md").write_text(
        "not a collected artifact\n",
        encoding="utf-8",
    )

    worknodes = assessment_dir / "worknodes"
    worknodes.mkdir()
    (worknodes / "node.yaml").write_text("kind: Node\n", encoding="utf-8")
    return assessment_dir


def test_assessment_namespace_endpoints_return_only_collected_namespaces(
    tmp_path: Path,
) -> None:
    assessment_dir = _assessment_tree(tmp_path)

    for endpoint in ("/assessment/namespaces", "/assessment/folders"):
        handler = object.__new__(api.ApiHandler)
        handler.path = endpoint
        with (
            patch("api._resolve_assessment_dir", return_value=assessment_dir),
            patch.object(handler, "_write_json") as write_json,
        ):
            handler.do_GET()

        status_code, payload = write_json.call_args.args
        assert status_code == 200
        assert payload["folders"] == ["collected-ns"]
        assert payload["count"] == 1


def test_run_namespace_discovery_excludes_directories_without_artifacts(
    tmp_path: Path,
) -> None:
    assessment_dir = _assessment_tree(tmp_path)

    namespace_dirs = api._list_namespace_dirs(assessment_dir)

    assert [namespace_dir.name for namespace_dir in namespace_dirs] == [
        "collected-ns"
    ]
