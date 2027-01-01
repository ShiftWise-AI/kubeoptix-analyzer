from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import httpx
import pytest

import api
from agent.document_package import (
    DocumentPackageError,
    DocumentPublication,
    DocumentPublicationError,
    build_document_package,
    load_document_package,
    publish_document_package,
    publication_idempotency_key,
    write_document_manifest,
)


def _write_bundle(root: Path) -> Path:
    report = root / "llm-demo.md"
    report.write_text("# Report\n", encoding="utf-8")
    (root / "llm-demo_appendix.md").write_text("# Appendix\n", encoding="utf-8")
    (root / "llm-demo_appendix-extra.md").write_text(
        "# Extra appendix\n", encoding="utf-8"
    )
    assets = root / "llm-demo_assets"
    (assets / "charts").mkdir(parents=True)
    (assets / "chart.png").write_bytes(b"first-chart")
    (assets / "charts" / "second.png").write_bytes(b"second-chart")
    return report


def _publication() -> DocumentPublication:
    return DocumentPublication(
        document_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        expected_current_version_id=None,
        description="Analyzer publication",
        metadata={
            "title": "Demo",
            "description": "Demo assessment",
            "projectManager": "Manager",
            "customer": {"displayName": "Customer", "referenceIds": []},
            "authors": [
                {
                    "name": "Analyzer",
                    "position": "Service",
                    "email": "analyzer@example.test",
                }
            ],
            "locale": "en-US",
            "status": "published",
        },
    )


def test_package_manifest_is_deterministic_for_all_components(tmp_path: Path) -> None:
    report = _write_bundle(tmp_path)
    package = build_document_package(report)
    manifest_path = write_document_manifest(package)
    first_manifest = manifest_path.read_bytes()

    rebuilt = build_document_package(report)
    write_document_manifest(rebuilt)

    assert manifest_path.read_bytes() == first_manifest
    assert rebuilt.manifest_sha256 == package.manifest_sha256
    assert [item.component_type for item in rebuilt.components] == [
        "report",
        "appendix",
        "appendix",
        "asset",
        "asset",
    ]
    assert [item.ordinal for item in rebuilt.components] == list(range(5))
    manifest = json.loads(first_manifest)
    expected = json.dumps(
        manifest["components"], ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    assert manifest["manifestSha256"] == hashlib.sha256(expected).hexdigest()
    assert load_document_package(report) == rebuilt


def test_publication_payload_preserves_text_and_binary_bytes(tmp_path: Path) -> None:
    report = _write_bundle(tmp_path)
    package = build_document_package(report)

    request = package.publication_request(
        expected_current_version_id=None,
        description="Analyzer publication",
        metadata=_publication().metadata,
    )

    report_component = request["components"][0]
    png_component = next(
        component
        for component in request["components"]
        if component["path"].endswith("chart.png")
    )
    assert report_component["content"] == "# Report\n"
    assert base64.b64decode(png_component["contentBase64"]) == b"first-chart"
    assert publication_idempotency_key(request) == publication_idempotency_key(request)


def test_loading_package_rejects_checksum_changes_and_ignores_unmanifested_files(
    tmp_path: Path,
) -> None:
    report = _write_bundle(tmp_path)
    package = build_document_package(report)
    write_document_manifest(package)
    (tmp_path / "llm-demo_assets" / "unmanifested.png").write_bytes(b"new")

    loaded = load_document_package(report)
    assert all(not item.path.endswith("unmanifested.png") for item in loaded.components)

    report.write_text("# Changed\n", encoding="utf-8")
    with pytest.raises(DocumentPackageError, match="checksum mismatch"):
        load_document_package(report)


def test_zip_contains_only_manifest_components(tmp_path: Path) -> None:
    report = _write_bundle(tmp_path)
    write_document_manifest(build_document_package(report))
    (tmp_path / "llm-demo_assets" / "unmanifested.png").write_bytes(b"new")

    with ZipFile(api._build_llm_reports_zip(tmp_path)) as archive:
        names = set(archive.namelist())
        assert "llm-demo.md" in names
        assert "llm-demo_appendix.md" in names
        assert "llm-demo_appendix-extra.md" in names
        assert "llm-demo_assets/chart.png" in names
        assert "llm-demo_assets/charts/second.png" in names
        assert "llm-demo.manifest.json" in names
        assert "llm-demo_assets/unmanifested.png" not in names
        assert archive.read("llm-demo.md") == b"# Report\n"
        assert archive.read("llm-demo_assets/chart.png") == b"first-chart"


def test_publication_retry_reuses_payload_and_idempotency_key(
    tmp_path: Path,
) -> None:
    report = _write_bundle(tmp_path)
    package = build_document_package(report)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            raise httpx.ConnectError("temporary failure", request=request)
        return httpx.Response(
            201,
            json={"id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"},
            request=request,
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = publish_document_package(
            package,
            _publication(),
            base_url="http://configurations.test",
            client=client,
            retries=2,
            sleep=lambda _: None,
        )

    assert result["id"] == "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    assert len(requests) == 2
    assert requests[0].content == requests[1].content
    assert requests[0].headers["Idempotency-Key"] == requests[1].headers[
        "Idempotency-Key"
    ]
    assert requests[0].headers["X-KubeOptix-Actor"] == "kubeoptix-analyzer"


def test_publication_failure_does_not_expose_content(tmp_path: Path) -> None:
    report = _write_bundle(tmp_path)
    package = build_document_package(report)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            503,
            json={"code": "CONTENT_STORE_UNAVAILABLE", "message": "# Report\n"},
            request=request,
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(DocumentPublicationError) as exc:
            publish_document_package(
                package,
                _publication(),
                base_url="http://configurations.test",
                client=client,
                retries=2,
                sleep=lambda _: None,
            )

    assert calls == 2
    assert exc.value.status_code == 503
    assert exc.value.code == "CONTENT_STORE_UNAVAILABLE"
    assert "# Report" not in str(exc.value)


def test_publication_rejects_url_credentials_without_contacting_api(
    tmp_path: Path,
) -> None:
    package = build_document_package(_write_bundle(tmp_path))

    with pytest.raises(DocumentPublicationError) as exc:
        publish_document_package(
            package,
            _publication(),
            base_url="https://user:secret@configurations.test/api?token=secret",
        )

    assert exc.value.code == "CONFIGURATION_INVALID"
    assert "secret" not in str(exc.value)


def test_resolve_publication_applies_single_namespace_configuration() -> None:
    payload = {
        "publication": {
            "documentId": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            "description": "Analyzer publication",
            "metadata": _publication().metadata,
        }
    }

    resolved = api._resolve_publications(payload, ["demo"])

    assert resolved["demo"].document_id == (
        "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    )


def test_resolve_publications_requires_every_selected_namespace() -> None:
    payload = {
        "publications": [
            {
                "namespace": "one",
                "documentId": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "description": "Analyzer publication",
                "metadata": _publication().metadata,
            }
        ]
    }

    with pytest.raises(ValueError, match="missing for: two"):
        api._resolve_publications(payload, ["one", "two"])


def test_partial_llm_bundle_cannot_fall_back_to_legacy_file(
    tmp_path: Path,
) -> None:
    (tmp_path / "demo.md").write_text("# legacy\n", encoding="utf-8")
    (tmp_path / "llm-demo.md").write_text("# report\n", encoding="utf-8")

    assert api.missing_markdown_reports(tmp_path, ["demo"]) == ["demo"]
