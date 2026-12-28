from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import httpx


MANIFEST_SCHEMA_VERSION = 1
_RETRYABLE_STATUS_CODES = {408, 425, 429, 500, 502, 503, 504}
_MEDIA_TYPES = {
    ".gif": "image/gif",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".json": "application/json",
    ".md": "text/markdown",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".txt": "text/plain",
    ".webp": "image/webp",
}


class DocumentPackageError(ValueError):
    pass


class DocumentPublicationError(RuntimeError):
    def __init__(self, status_code: int | None, code: str):
        self.status_code = status_code
        self.code = code
        if status_code is None:
            message = f"Document publication failed ({code})"
        else:
            message = f"Document publication failed (HTTP {status_code}, {code})"
        super().__init__(message)


@dataclass(frozen=True)
class DocumentComponent:
    component_type: str
    path: str
    ordinal: int
    media_type: str
    content: bytes
    size_bytes: int
    sha256: str

    @classmethod
    def from_file(
        cls,
        source: Path,
        bundle_root: Path,
        *,
        component_type: str,
        ordinal: int,
    ) -> DocumentComponent:
        if not source.is_file() or source.is_symlink():
            raise DocumentPackageError(f"Invalid package component: {source.name}")
        content = source.read_bytes()
        logical_path = source.relative_to(bundle_root).as_posix()
        media_type = _MEDIA_TYPES.get(source.suffix.lower())
        if media_type is None:
            raise DocumentPackageError(
                f"Unsupported package media type: {logical_path}"
            )
        return cls(
            component_type=component_type,
            path=logical_path,
            ordinal=ordinal,
            media_type=media_type,
            content=content,
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
        )

    def manifest_entry(self) -> dict[str, object]:
        return {
            "type": self.component_type,
            "path": self.path,
            "ordinal": self.ordinal,
            "mediaType": self.media_type,
            "sizeBytes": self.size_bytes,
            "sha256": self.sha256,
        }

    def publication_entry(self) -> dict[str, object]:
        entry: dict[str, object] = {
            "type": self.component_type,
            "path": self.path,
            "ordinal": self.ordinal,
            "mediaType": self.media_type,
            "sha256": self.sha256,
        }
        if self.media_type.startswith("text/") or self.media_type == "application/json":
            try:
                entry["content"] = self.content.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise DocumentPackageError(
                    f"Text package component is not valid UTF-8: {self.path}"
                ) from exc
        else:
            entry["contentBase64"] = base64.b64encode(self.content).decode("ascii")
        return entry


@dataclass(frozen=True)
class DocumentPackage:
    manifest_path: Path
    components: tuple[DocumentComponent, ...]
    manifest_sha256: str

    def manifest(self) -> dict[str, object]:
        return {
            "schemaVersion": MANIFEST_SCHEMA_VERSION,
            "producer": "kubeoptix-analyzer",
            "manifestSha256": self.manifest_sha256,
            "sizeBytes": sum(component.size_bytes for component in self.components),
            "components": [
                component.manifest_entry() for component in self.components
            ],
        }

    def publication_request(
        self,
        *,
        expected_current_version_id: str | None,
        description: str,
        metadata: dict[str, object],
    ) -> dict[str, object]:
        return {
            "expectedCurrentVersionId": expected_current_version_id,
            "description": description,
            "metadata": metadata,
            "components": [
                component.publication_entry() for component in self.components
            ],
        }


@dataclass(frozen=True)
class DocumentPublication:
    document_id: str
    description: str
    metadata: dict[str, object]
    expected_current_version_id: str | None = None
    actor: str = "kubeoptix-analyzer"

    @classmethod
    def from_payload(cls, payload: object) -> DocumentPublication:
        if not isinstance(payload, dict):
            raise DocumentPackageError("Publication configuration must be an object")
        document_id = _uuid_value(payload.get("documentId"), "documentId")
        description = payload.get("description")
        metadata = payload.get("metadata")
        if not isinstance(description, str) or not description.strip():
            raise DocumentPackageError("Publication description is required")
        if not isinstance(metadata, dict):
            raise DocumentPackageError("Publication metadata is required")
        expected = payload.get("expectedCurrentVersionId")
        expected_current_version_id = (
            _uuid_value(expected, "expectedCurrentVersionId")
            if expected is not None
            else None
        )
        actor_value = payload.get("actor", "kubeoptix-analyzer")
        if not isinstance(actor_value, str):
            raise DocumentPackageError("Publication actor must be text")
        actor = actor_value.strip()
        if not actor:
            raise DocumentPackageError("Publication actor cannot be empty")
        if len(actor) > 255 or any(
            ord(character) < 32 or ord(character) == 127 for character in actor
        ):
            raise DocumentPackageError("Publication actor contains invalid characters")
        try:
            json.dumps(metadata, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise DocumentPackageError("Publication metadata must be valid JSON") from exc
        _validate_publication_metadata(metadata)
        return cls(
            document_id=document_id,
            description=description.strip(),
            metadata=metadata,
            expected_current_version_id=expected_current_version_id,
            actor=actor,
        )


def _uuid_value(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise DocumentPackageError(f"Publication {field_name} must be a UUID")
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise DocumentPackageError(f"Publication {field_name} must be a UUID") from exc


def _validate_publication_metadata(metadata: dict[str, object]) -> None:
    required_text = ("title", "description", "projectManager")
    if any(
        not isinstance(metadata.get(field), str) or not metadata[field].strip()
        for field in required_text
    ):
        raise DocumentPackageError(
            "Publication metadata requires title, description, and projectManager"
        )
    customer = metadata.get("customer")
    if (
        not isinstance(customer, dict)
        or not isinstance(customer.get("displayName"), str)
        or not customer["displayName"].strip()
    ):
        raise DocumentPackageError(
            "Publication metadata requires customer.displayName"
        )
    authors = metadata.get("authors")
    if not isinstance(authors, list) or not authors:
        raise DocumentPackageError(
            "Publication metadata requires at least one author"
        )


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


def build_document_package(report_path: Path) -> DocumentPackage:
    if report_path.is_symlink():
        raise DocumentPackageError(f"Report component cannot be a symlink: {report_path.name}")
    report_path = report_path.resolve()
    if not report_path.is_file():
        raise DocumentPackageError(f"Report component not found: {report_path.name}")

    bundle_root = report_path.parent
    appendix_pattern = f"{report_path.stem}_appendix*.md"
    appendices = sorted(
        path
        for path in bundle_root.glob(appendix_pattern)
        if path.is_file() and not path.is_symlink()
    )
    assets_dir = bundle_root / f"{report_path.stem}_assets"
    assets: list[Path] = []
    if assets_dir.exists():
        if not assets_dir.is_dir() or assets_dir.is_symlink():
            raise DocumentPackageError(
                f"Invalid package assets directory: {assets_dir.name}"
            )
        for path in sorted(assets_dir.rglob("*")):
            if path.is_symlink():
                raise DocumentPackageError(
                    f"Package assets cannot contain symlinks: {path.name}"
                )
            if path.is_file():
                assets.append(path)

    sources = (
        [(report_path, "report")]
        + [(path, "appendix") for path in appendices]
        + [(path, "asset") for path in assets]
    )
    components = tuple(
        DocumentComponent.from_file(
            source,
            bundle_root,
            component_type=component_type,
            ordinal=ordinal,
        )
        for ordinal, (source, component_type) in enumerate(sources)
    )
    if not components or not components[0].content:
        raise DocumentPackageError("Report component cannot be empty")
    manifest_entries = [component.manifest_entry() for component in components]
    manifest_sha256 = hashlib.sha256(_canonical_json(manifest_entries)).hexdigest()
    return DocumentPackage(
        manifest_path=bundle_root / f"{report_path.stem}.manifest.json",
        components=components,
        manifest_sha256=manifest_sha256,
    )


def write_document_manifest(package: DocumentPackage) -> Path:
    encoded = (json.dumps(
        package.manifest(),
        ensure_ascii=False,
        indent=2,
    ) + "\n").encode("utf-8")
    temporary = package.manifest_path.with_name(
        f".{package.manifest_path.name}.{uuid.uuid4().hex}.tmp"
    )
    temporary.write_bytes(encoded)
    temporary.replace(package.manifest_path)
    return package.manifest_path


def load_document_package(report_path: Path) -> DocumentPackage:
    if report_path.is_symlink():
        raise DocumentPackageError(f"Report component cannot be a symlink: {report_path.name}")
    report_path = report_path.resolve()
    manifest_path = report_path.parent / f"{report_path.stem}.manifest.json"
    if manifest_path.is_symlink():
        raise DocumentPackageError(
            f"Document manifest cannot be a symlink: {manifest_path.name}"
        )
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise DocumentPackageError(
            f"Document manifest not found: {manifest_path.name}"
        ) from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DocumentPackageError(
            f"Invalid document manifest: {manifest_path.name}"
        ) from exc
    if not isinstance(manifest, dict):
        raise DocumentPackageError("Document manifest must be a JSON object")
    entries = manifest.get("components")
    if (
        manifest.get("schemaVersion") != MANIFEST_SCHEMA_VERSION
        or manifest.get("producer") != "kubeoptix-analyzer"
        or not isinstance(entries, list)
        or not entries
    ):
        raise DocumentPackageError("Document manifest is incomplete")

    components: list[DocumentComponent] = []
    seen_paths: set[str] = set()
    seen_ordinals: set[int] = set()
    report_count = 0
    for entry in entries:
        if not isinstance(entry, dict):
            raise DocumentPackageError("Invalid manifest component")
        component_type = entry.get("type")
        logical_path = entry.get("path")
        ordinal = entry.get("ordinal")
        media_type = entry.get("mediaType")
        size_bytes = entry.get("sizeBytes")
        checksum = entry.get("sha256")
        if (
            component_type not in {"report", "appendix", "asset"}
            or not isinstance(logical_path, str)
            or logical_path in seen_paths
            or not _is_int_value(ordinal)
            or ordinal < 0
            or ordinal in seen_ordinals
            or not isinstance(media_type, str)
            or not _is_int_value(size_bytes)
            or size_bytes < 0
            or not isinstance(checksum, str)
            or len(checksum) != 64
        ):
            raise DocumentPackageError("Invalid manifest component")
        seen_paths.add(logical_path)
        seen_ordinals.add(ordinal)
        source = _resolve_logical_component(report_path.parent, logical_path)
        component = DocumentComponent.from_file(
            source,
            report_path.parent,
            component_type=component_type,
            ordinal=ordinal,
        )
        if (
            component.path != logical_path
            or component.media_type != media_type
            or component.size_bytes != size_bytes
            or component.sha256.lower() != checksum.lower()
        ):
            raise DocumentPackageError(
                f"Manifest checksum mismatch: {logical_path}"
            )
        report_count += component_type == "report"
        if component_type == "report" and logical_path != report_path.name:
            raise DocumentPackageError(
                "Document manifest report does not match the requested bundle"
            )
        if component_type == "report" and not component.content:
            raise DocumentPackageError("Report component cannot be empty")
        components.append(component)

    components.sort(key=lambda item: (item.ordinal, item.component_type, item.path))
    if report_count != 1:
        raise DocumentPackageError("Document manifest requires exactly one report")
    expected_entries = [component.manifest_entry() for component in components]
    expected_sha256 = hashlib.sha256(_canonical_json(expected_entries)).hexdigest()
    if manifest.get("manifestSha256") != expected_sha256:
        raise DocumentPackageError("Document manifest checksum mismatch")
    if manifest.get("sizeBytes") != sum(
        component.size_bytes for component in components
    ):
        raise DocumentPackageError("Document manifest size mismatch")
    return DocumentPackage(
        manifest_path=manifest_path,
        components=tuple(components),
        manifest_sha256=expected_sha256,
    )


def _resolve_logical_component(bundle_root: Path, logical_path: str) -> Path:
    candidate = Path(logical_path)
    if candidate.is_absolute() or not logical_path or "\\" in logical_path:
        raise DocumentPackageError("Manifest component path must be relative")
    resolved = (bundle_root / candidate).resolve()
    try:
        resolved.relative_to(bundle_root.resolve())
    except ValueError as exc:
        raise DocumentPackageError("Manifest component path escapes the bundle") from exc
    return resolved


def _is_int_value(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def publication_idempotency_key(request: dict[str, object]) -> str:
    return f"analyzer-{hashlib.sha256(_canonical_json(request)).hexdigest()}"


def publish_document_package(
    package: DocumentPackage,
    publication: DocumentPublication,
    *,
    base_url: str,
    client: httpx.Client | None = None,
    retries: int | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    request_payload = package.publication_request(
        expected_current_version_id=publication.expected_current_version_id,
        description=publication.description,
        metadata=publication.metadata,
    )
    idempotency_key = publication_idempotency_key(request_payload)
    normalized_url = base_url.strip().rstrip("/")
    if not normalized_url:
        raise DocumentPublicationError(None, "CONFIGURATION_UNAVAILABLE")
    parsed_url = urlsplit(normalized_url)
    if (
        parsed_url.scheme not in {"http", "https"}
        or not parsed_url.netloc
        or parsed_url.username is not None
        or parsed_url.password is not None
        or parsed_url.query
        or parsed_url.fragment
    ):
        raise DocumentPublicationError(None, "CONFIGURATION_INVALID")
    url = (
        f"{normalized_url}/documents/{publication.document_id}/versions"
    )
    attempt_count = max(
        1,
        retries
        if retries is not None
        else int(os.getenv("KUBEOPTIX_PUBLICATION_RETRIES", "3")),
    )
    timeout_s = float(os.getenv("KUBEOPTIX_PUBLICATION_TIMEOUT_S", "30"))
    headers = {
        "Accept": "application/json",
        "Idempotency-Key": idempotency_key,
        "X-KubeOptix-Actor": publication.actor,
    }
    token = os.getenv("KUBEOPTIX_INTERNAL_RUNTIME_TOKEN", "").strip()
    if token:
        headers["X-Kubeoptix-Internal-Token"] = token

    owns_client = client is None
    http_client = client or httpx.Client(
        timeout=timeout_s,
        follow_redirects=False,
    )
    try:
        for attempt in range(attempt_count):
            try:
                response = http_client.post(
                    url,
                    headers=headers,
                    json=request_payload,
                )
            except httpx.RequestError as exc:
                if attempt + 1 == attempt_count:
                    raise DocumentPublicationError(
                        None, exc.__class__.__name__.upper()
                    ) from exc
                sleep(min(0.25 * (2 ** attempt), 2.0))
                continue

            if 200 <= response.status_code < 300:
                try:
                    payload = response.json()
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    raise DocumentPublicationError(
                        response.status_code, "INVALID_RESPONSE"
                    ) from exc
                if not isinstance(payload, dict):
                    raise DocumentPublicationError(
                        response.status_code, "INVALID_RESPONSE"
                    )
                return payload

            code = _error_code(response)
            if (
                response.status_code in _RETRYABLE_STATUS_CODES
                and attempt + 1 < attempt_count
            ):
                sleep(min(0.25 * (2 ** attempt), 2.0))
                continue
            raise DocumentPublicationError(response.status_code, code)
    finally:
        if owns_client:
            http_client.close()
    raise AssertionError("unreachable")


def _error_code(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return "PUBLICATION_REJECTED"
    if isinstance(payload, dict):
        code = payload.get("code")
        if isinstance(code, str) and code:
            return code
    return "PUBLICATION_REJECTED"
