from __future__ import annotations

import json
import logging
import os
import shutil
import signal
import subprocess
import threading
import time
import uuid
import zipfile
from io import BytesIO
from contextvars import copy_context
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO
from urllib.parse import urlparse

from dotenv import load_dotenv

from agent.document_package import (
    DocumentPackageError,
    DocumentPublication,
    build_document_package,
    load_document_package,
    publish_document_package,
    write_document_manifest,
)
from agent.system_settings import SettingsLoadError, load_runtime_settings
from agent.logging_config import configure_logging
from agent.analysis.discovery import is_namespace_directory_name
from agent.visualization.report_postprocess import postprocess_report_file


ROOT_DIR = Path(__file__).resolve().parent
load_dotenv(ROOT_DIR / ".env")
logger = logging.getLogger("api")

DEFAULT_ASSESSMENT_DIR = Path("data/assessment")
DEFAULT_REPORTS_DIR = Path("/app/data/reports")
INVALID_NAMESPACES_MSG = (
    "Request body must include 'namespaces' with one or more namespace names."
)


@dataclass
class ExecutionStatus:
    progress: int = 0
    running: bool = False
    phase: str = "idle"
    current_file: str | None = None
    files_total: int = 0
    files_processed: int = 0
    phase_start_progress: int | None = None
    phase_end_progress: int | None = None
    phase_started_at: float | None = None
    phase_window_s: float | None = None
    active_reports_dir: Path | None = None
    active_namespace_names: tuple[str, ...] = ()
    active_run_started_at: float | None = None


_STATUS_LOCK = threading.Lock()
_STATUS = ExecutionStatus()
_STATUS_NO_VALUE = object()

_PROCESSABLE_SUFFIXES = {".json", ".log", ".txt", ".yaml", ".yml"}
_IGNORED_FILE_NAMES = {".gitkeep"}
_IGNORED_DIR_NAMES = {".git", "report_assets", "tmp", "temp"}


def _build_command(namespace_dir: Path, report_file: Path) -> list[str]:
    script_value = os.getenv("KUBEOPTIX_RUN_SCRIPT", "run-ocp.sh").strip()
    script_path = (ROOT_DIR / script_value).resolve() if not Path(script_value).is_absolute() else Path(script_value)

    if not script_path.exists():
        raise ValueError(f"Run script not found: {script_path}")

    command = [
        "bash",
        str(script_path),
        "--artifacts",
        str(namespace_dir),
        "--report",
        str(report_file),
    ]

    return command


def _resolve_namespaces(namespaces_value: object) -> list[str]:
    if isinstance(namespaces_value, str):
        items = [item.strip() for item in namespaces_value.split(",")]
    elif isinstance(namespaces_value, list):
        items = [str(item).strip() for item in namespaces_value]
    else:
        raise ValueError(INVALID_NAMESPACES_MSG)

    names = [item for item in items if item]
    if not names:
        raise ValueError(INVALID_NAMESPACES_MSG)

    invalid = [name for name in names if not is_namespace_directory_name(name)]
    if invalid:
        raise ValueError(
            f"Invalid namespace name: {', '.join(invalid)}"
        )

    # Preserve order and remove duplicates.
    return list(dict.fromkeys(names))


def _select_namespace_dirs(namespace_dirs: list[Path], namespace_names: list[str]) -> list[Path]:
    invalid = [name for name in namespace_names if not is_namespace_directory_name(name)]
    if invalid:
        raise ValueError(f"Invalid namespace name: {', '.join(invalid)}")
    by_name = {ns_dir.name: ns_dir for ns_dir in namespace_dirs}
    missing = [name for name in namespace_names if name not in by_name]
    if missing:
        available = ", ".join(sorted(by_name))
        missing_list = ", ".join(missing)
        raise ValueError(
            f"Namespaces not found: {missing_list}. Available namespaces: {available}"
        )
    return [by_name[name] for name in namespace_names]


def _resolve_assessment_dir() -> Path:
    return DEFAULT_ASSESSMENT_DIR.resolve()


def _resolve_reports_dir() -> Path:
    return DEFAULT_REPORTS_DIR.resolve()


def _configurations_base_url() -> str:
    return (
        os.getenv("KUBEOPTIX_CONFIGURATIONS_URL", "").strip()
        or os.getenv("SYSTEM_SETTINGS_URL", "").strip()
    )


def _resolve_publications(
    request_payload: dict,
    namespace_names: list[str],
) -> dict[str, DocumentPublication]:
    publication_value = request_payload.get("publication")
    publications_value = request_payload.get("publications")
    if publication_value is not None and publications_value is not None:
        raise ValueError("Use either 'publication' or 'publications', not both.")

    raw = publications_value if publications_value is not None else publication_value
    if raw is None:
        return {}
    entries = raw if isinstance(raw, list) else [raw]
    if not entries:
        raise ValueError("Publication configuration cannot be empty.")

    resolved: dict[str, DocumentPublication] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Publication configuration must be a JSON object.")
        namespace = entry.get("namespace")
        if namespace is None and len(namespace_names) == 1:
            namespace = namespace_names[0]
        if not isinstance(namespace, str) or namespace not in namespace_names:
            raise ValueError(
                "Publication namespace must match one selected namespace."
            )
        if namespace in resolved:
            raise ValueError(
                f"Duplicate publication configuration for namespace: {namespace}"
            )
        try:
            resolved[namespace] = DocumentPublication.from_payload(entry)
        except DocumentPackageError as exc:
            raise ValueError(str(exc)) from exc

    missing = [name for name in namespace_names if name not in resolved]
    if missing:
        raise ValueError(
            f"Publication configuration missing for: {', '.join(missing)}"
        )
    return resolved


def _clear_reports_dir(reports_dir: Path) -> list[str]:
    reports_dir.mkdir(parents=True, exist_ok=True)

    deleted_entries: list[str] = []
    for child in sorted(reports_dir.iterdir()):
        deleted_entries.append(child.name)
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
            continue
        child.unlink()

    return deleted_entries


def _clamp_progress(value: int) -> int:
    return max(0, min(100, value))


def _snapshot_progress() -> int:
    with _STATUS_LOCK:
        return _estimated_progress_locked()


def _estimated_progress_locked() -> int:
    progress = _clamp_progress(_STATUS.progress)
    if not _STATUS.running:
        return progress
    if (
        _STATUS.phase_start_progress is None
        or _STATUS.phase_end_progress is None
        or _STATUS.phase_started_at is None
        or _STATUS.phase_window_s is None
        or _STATUS.phase_window_s <= 0
    ):
        return progress

    elapsed_s = max(0.0, time.monotonic() - _STATUS.phase_started_at)
    ratio = min(1.0, elapsed_s / _STATUS.phase_window_s)
    phase_start = _clamp_progress(_STATUS.phase_start_progress)
    phase_end = _clamp_progress(_STATUS.phase_end_progress)
    if phase_end <= phase_start:
        return progress

    estimated = int(phase_start + ((phase_end - phase_start) * ratio))
    return max(progress, min(phase_end, estimated))


def _estimated_files_processed_locked(progress: int) -> int:
    files_total = max(0, _STATUS.files_total)
    files_processed = max(0, min(files_total, _STATUS.files_processed))
    if files_total <= 0:
        return files_processed
    if progress >= 100:
        return files_total
    if not _STATUS.running:
        return files_processed

    estimated = int(progress * files_total / 99)
    return max(files_processed, min(files_total, estimated))


def _status_value() -> str:
    if _STATUS.phase == "error":
        return "error"
    if _STATUS.running:
        return "running"
    if _STATUS.phase == "done":
        return "done"
    return "idle"


def _snapshot_status() -> dict[str, object]:
    with _STATUS_LOCK:
        phase = _STATUS.phase
        progress = _estimated_progress_locked()
        files_processed = _estimated_files_processed_locked(progress)
        status = _status_value()
        current_file = _STATUS.current_file
        return {
            "progress": progress,
            "status": status,
            "phase": phase,
            "current_file": current_file,
            "running": _STATUS.running,
            "files_total": _STATUS.files_total,
            "files_processed": files_processed,
        }


def _update_status(
    *,
    progress: int | None = None,
    running: bool | None = None,
    phase: str | None = None,
    current_file: str | None | object = _STATUS_NO_VALUE,
    phase_start_progress: int | None = None,
    phase_end_progress: int | None = None,
    phase_started_at: float | None = None,
    phase_window_s: float | None = None,
) -> None:
    with _STATUS_LOCK:
        if progress is not None:
            _STATUS.progress = _clamp_progress(progress)
        if running is not None:
            _STATUS.running = running
        if phase is not None:
            _STATUS.phase = phase
            if (
                phase_start_progress is None
                and phase_end_progress is None
                and phase_started_at is None
                and phase_window_s is None
            ):
                _STATUS.phase_start_progress = None
                _STATUS.phase_end_progress = None
                _STATUS.phase_started_at = None
                _STATUS.phase_window_s = None
        if current_file is not _STATUS_NO_VALUE:
            _STATUS.current_file = current_file or None
        if phase_start_progress is not None:
            _STATUS.phase_start_progress = _clamp_progress(phase_start_progress)
        if phase_end_progress is not None:
            _STATUS.phase_end_progress = _clamp_progress(phase_end_progress)
        if phase_started_at is not None:
            _STATUS.phase_started_at = phase_started_at
        if phase_window_s is not None:
            _STATUS.phase_window_s = max(0.0, phase_window_s)


def _list_namespace_dirs(assessment_dir: Path) -> list[Path]:
    if not assessment_dir.is_dir():
        raise ValueError(f"Assessment directory not found: {assessment_dir}")

    namespaces: list[Path] = []
    for child in sorted(assessment_dir.iterdir()):
        if not child.is_dir() or not is_namespace_directory_name(child.name):
            continue
        if not _has_collected_artifacts(child):
            continue
        namespaces.append(child)

    if not namespaces:
        raise ValueError(
            f"No namespace directories found under {assessment_dir}"
        )

    return namespaces


def _is_processable_file(path: Path) -> bool:
    return (
        path.is_file()
        and path.name not in _IGNORED_FILE_NAMES
        and not path.name.startswith((".", "~"))
        and not path.name.endswith((".tmp", ".partial", ".lock"))
        and path.suffix.lower() in _PROCESSABLE_SUFFIXES
    )


def _list_processable_files(namespace_dirs: list[Path]) -> list[Path]:
    files: list[Path] = []
    for namespace_dir in namespace_dirs:
        if not namespace_dir.is_dir():
            continue
        for path in sorted(namespace_dir.rglob("*")):
            relative_parts = path.relative_to(namespace_dir).parts
            if any(part in _IGNORED_DIR_NAMES for part in relative_parts[:-1]):
                continue
            if _is_processable_file(path):
                files.append(path.resolve())
    return files


def _has_collected_artifacts(namespace_dir: Path) -> bool:
    return bool(_list_processable_files([namespace_dir]))


def _file_progress(processed: int, total: int) -> int:
    if total <= 0:
        return 0
    return min(99, max(0, int(processed * 99 / total)))


def _update_file_progress(
    *,
    files_processed: int,
    files_total: int,
    current_file: str | None | object = _STATUS_NO_VALUE,
) -> None:
    with _STATUS_LOCK:
        _STATUS.files_processed = max(0, files_processed)
        _STATUS.files_total = max(0, files_total)
        _STATUS.progress = max(
            _STATUS.progress,
            _file_progress(files_processed, files_total),
        )
    _update_status(current_file=current_file)


def _read_progress_event(progress_path: Path) -> dict[str, object]:
    try:
        payload = json.loads(progress_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _run_command_with_progress(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout_s: int,
    progress_path: Path,
    namespace_dir: Path,
    tracked_files: set[Path],
    processed_files: set[Path],
) -> subprocess.CompletedProcess[str]:
    result: list[subprocess.CompletedProcess[str]] = []
    error: list[BaseException] = []

    def run() -> None:
        try:
            with subprocess.Popen(
                command,
                cwd=str(cwd),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                start_new_session=(os.name == "posix"),
            ) as process:
                stdout: list[str] = []
                stderr: list[str] = []

                def relay(stream: TextIO, output: list[str], label: str) -> None:
                    for line in stream:
                        output.append(line)
                        logger.info("[%s %s] %s", namespace_dir.name, label, line.rstrip())

                assert process.stdout is not None
                assert process.stderr is not None
                readers = [
                    threading.Thread(
                        target=relay, args=(process.stdout, stdout, "stdout"), daemon=True,
                    ),
                    threading.Thread(
                        target=relay, args=(process.stderr, stderr, "stderr"), daemon=True,
                    ),
                ]
                for reader in readers:
                    reader.start()
                try:
                    process.wait(timeout=timeout_s)
                except subprocess.TimeoutExpired:
                    if os.name == "posix":
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                    process.wait()
                    for reader in readers:
                        reader.join()
                    raise subprocess.TimeoutExpired(
                        command, timeout_s, output="".join(stdout), stderr="".join(stderr)
                    )
                for reader in readers:
                    reader.join()
                result.append(subprocess.CompletedProcess(
                    command, process.returncode, "".join(stdout), "".join(stderr)
                ))
        except BaseException as exc:  # noqa: BLE001
            error.append(exc)

    worker = threading.Thread(target=run, daemon=True)
    started_at = time.monotonic()
    next_heartbeat = started_at + 30
    logger.debug("Starting namespace=%s command=%s timeout_s=%s", namespace_dir.name, command, timeout_s)
    worker.start()
    while worker.is_alive():
        event = _read_progress_event(progress_path)
        current_file = event.get("current_file")
        event_files = event.get("processed_files")
        if isinstance(event_files, list):
            for relative_path in event_files:
                if not isinstance(relative_path, str):
                    continue
                candidate_path = Path(relative_path)
                candidate = (
                    candidate_path if candidate_path.is_absolute()
                    else namespace_dir / candidate_path
                ).resolve()
                if candidate in tracked_files:
                    processed_files.add(candidate)
        _update_file_progress(
            files_processed=len(processed_files),
            files_total=len(tracked_files),
            current_file=current_file if isinstance(current_file, str) else None,
        )
        now = time.monotonic()
        if now >= next_heartbeat:
            logger.debug(
                "Still running namespace=%s elapsed_s=%.1f processed_files=%s/%s current_file=%s",
                namespace_dir.name, now - started_at, len(processed_files),
                len(tracked_files), current_file,
            )
            next_heartbeat = now + 30
        threading.Event().wait(0.25)
    worker.join()
    if error:
        raise error[0]
    logger.debug("Process finished namespace=%s exit_code=%s elapsed_s=%.1f",
                 namespace_dir.name, result[0].returncode, time.monotonic() - started_at)
    return result[0]


def _list_assessment_folder_names(assessment_dir: Path) -> list[str]:
    if not assessment_dir.is_dir():
        raise ValueError(f"Assessment directory not found: {assessment_dir}")

    folder_names: list[str] = []
    for child in sorted(assessment_dir.iterdir()):
        if not child.is_dir() or not is_namespace_directory_name(child.name):
            continue
        if not _has_collected_artifacts(child):
            continue
        folder_names.append(child.name)

    return folder_names


def _resolve_file_created_at(path: Path) -> datetime:
    stat_result = path.stat()
    created_ts = getattr(stat_result, "st_birthtime", None)
    if created_ts is None:
        # Linux usually does not expose birth time; ctime is the best available fallback.
        created_ts = stat_result.st_ctime
    return datetime.fromtimestamp(created_ts).astimezone()


def missing_markdown_reports(
    reports_dir: Path,
    namespace_names: list[str],
    *,
    run_started_at: float | None = None,
) -> list[str]:
    """Namespaces without a complete LLM bundle created during this execution."""
    missing: list[str] = []
    for name in namespace_names:
        report_path = reports_dir / f"llm-{name}.md"
        appendix_path = reports_dir / f"llm-{name}_appendix.md"
        assets_dir = reports_dir / f"llm-{name}_assets"
        manifest_path = reports_dir / f"llm-{name}.manifest.json"
        has_llm_artifacts = any(
            path.exists() or path.is_symlink()
            for path in (report_path, appendix_path, assets_dir, manifest_path)
        )
        llm_incomplete = (
            not report_path.is_file()
            or report_path.stat().st_size == 0
            or not appendix_path.is_file()
            or appendix_path.stat().st_size == 0
            or not assets_dir.is_dir()
            or assets_dir.is_symlink()
            or not manifest_path.is_file()
            or manifest_path.is_symlink()
        )
        if llm_incomplete:
            if not has_llm_artifacts:
                legacy_path = reports_dir / f"{name}.md"
                legacy_complete = (
                    legacy_path.is_file()
                    and legacy_path.stat().st_size > 0
                    and (
                        run_started_at is None
                        or legacy_path.stat().st_mtime > run_started_at
                    )
                )
                if legacy_complete:
                    continue
            missing.append(name)
            continue
        if run_started_at is not None and (
            report_path.stat().st_mtime <= run_started_at
            or appendix_path.stat().st_mtime <= run_started_at
            or manifest_path.stat().st_mtime <= run_started_at
        ):
            missing.append(name)
            continue
        try:
            load_document_package(report_path)
        except (DocumentPackageError, OSError):
            missing.append(name)
    return missing


def finalize_status_if_reports_ready(
    reports_dir: Path,
    namespace_names: list[str],
    *,
    final_wrapup_start: int,
    progress_window_s: float,
    run_started_at: float | None = None,
) -> bool:
    """Reach 100 / done only after every namespace markdown file exists.

    A finished subprocess is not enough: the status stays below 100 when the
    report was not written, so clients do not treat a missing file as ready.
    """
    missing = missing_markdown_reports(
        reports_dir,
        namespace_names,
        run_started_at=run_started_at,
    )
    if missing:
        print(f"[api] Markdown report not written for: {', '.join(missing)}")
        _update_status(phase="error", running=False, current_file=None)
        return False

    _update_status(progress=100, phase="done", running=False, current_file=None)
    return True


def _set_active_report_watch(
    reports_dir: Path,
    namespace_names: list[str],
    run_started_at: float,
) -> None:
    with _STATUS_LOCK:
        _STATUS.active_reports_dir = reports_dir
        _STATUS.active_namespace_names = tuple(namespace_names)
        _STATUS.active_run_started_at = run_started_at


def _finalize_active_status_if_reports_ready() -> bool:
    with _STATUS_LOCK:
        if not _STATUS.running or _STATUS.phase in {"done", "error"}:
            return False
        reports_dir = _STATUS.active_reports_dir
        namespace_names = list(_STATUS.active_namespace_names)
        run_started_at = _STATUS.active_run_started_at

    if reports_dir is None or not namespace_names:
        return False

    if missing_markdown_reports(
        reports_dir,
        namespace_names,
        run_started_at=run_started_at,
    ):
        return False

    _update_status(progress=100, phase="done", running=False, current_file=None)
    return True


def _list_report_files_with_dates(reports_dir: Path) -> list[dict[str, str]]:
    reports_dir.mkdir(parents=True, exist_ok=True)

    files: list[dict[str, str]] = []
    for child in sorted(reports_dir.iterdir()):
        if not child.is_file() or child.name.startswith("."):
            continue
        created_at = _resolve_file_created_at(child)
        files.append(
            {
                "name": child.name,
                "created_at": created_at.strftime("%Y-%m-%d %H:%M:%S %z"),
                "created_at_iso": created_at.isoformat(),
            }
        )

    return files


def _publish_llm_bundle(reports_dir: Path, namespace: str, staging_dir: Path) -> None:
    """Atomically replace one namespace bundle while preserving previous files on failure."""
    if not is_namespace_directory_name(namespace):
        raise ValueError(f"Invalid namespace name: {namespace}")

    report_name = f"llm-{namespace}.md"
    appendix_name = f"llm-{namespace}_appendix.md"
    assets_name = f"llm-{namespace}_assets"
    manifest_name = f"llm-{namespace}.manifest.json"
    staged_report = staging_dir / report_name
    staged_appendix = staging_dir / appendix_name
    staged_assets = staging_dir / assets_name
    staged_manifest = staging_dir / manifest_name

    if (
        not staged_report.is_file()
        or staged_report.stat().st_size == 0
        or not staged_appendix.is_file()
        or staged_appendix.stat().st_size == 0
        or not staged_assets.is_dir()
        or staged_assets.is_symlink()
        or not staged_manifest.is_file()
        or staged_manifest.is_symlink()
    ):
        raise RuntimeError(f"Incomplete LLM report bundle for namespace: {namespace}")
    load_document_package(staged_report)

    reports_dir.mkdir(parents=True, exist_ok=True)
    backup_dir = reports_dir / f".{namespace}.bundle-backup-{uuid.uuid4().hex}"
    backup_dir.mkdir()

    destinations = (
        (staged_report, reports_dir / report_name),
        (staged_appendix, reports_dir / appendix_name),
        (staged_assets, reports_dir / assets_name),
        (staged_manifest, reports_dir / manifest_name),
    )
    moved_old: list[tuple[Path, Path]] = []
    published: list[tuple[Path, Path]] = []

    try:
        for _, destination in destinations:
            if destination.exists() or destination.is_symlink():
                backup = backup_dir / destination.name
                if destination.is_dir() and not destination.is_symlink():
                    shutil.move(str(destination), str(backup))
                else:
                    destination.replace(backup)
                moved_old.append((backup, destination))

        for staged, destination in destinations:
            shutil.move(str(staged), str(destination))
            published.append((staged, destination))
    except Exception:
        for _, destination in reversed(published):
            if destination.is_dir() and not destination.is_symlink():
                shutil.rmtree(destination)
            elif destination.exists() or destination.is_symlink():
                destination.unlink()
        for backup, destination in reversed(moved_old):
            if backup.is_dir() and not backup.is_symlink():
                shutil.move(str(backup), str(destination))
            else:
                backup.replace(destination)
        raise
    finally:
        shutil.rmtree(backup_dir, ignore_errors=True)


def _llm_report_bundles(reports_dir: Path) -> list[dict[str, str]]:
    reports_dir = reports_dir.resolve()
    bundles: list[dict[str, str]] = []
    if not reports_dir.is_dir():
        return bundles

    for report_path in sorted(reports_dir.glob("llm-*.md")):
        if report_path.name.endswith("_appendix.md") or report_path.is_symlink():
            continue
        namespace = report_path.name[len("llm-"):-3]
        if not is_namespace_directory_name(namespace):
            continue
        appendix = reports_dir / f"llm-{namespace}_appendix.md"
        assets = reports_dir / f"llm-{namespace}_assets"
        manifest = reports_dir / f"llm-{namespace}.manifest.json"
        if (
            appendix.is_file()
            and not appendix.is_symlink()
            and assets.is_dir()
            and not assets.is_symlink()
            and manifest.is_file()
            and not manifest.is_symlink()
        ):
            try:
                load_document_package(report_path)
            except (DocumentPackageError, OSError):
                logger.warning("Ignoring invalid LLM report bundle namespace=%s", namespace)
                continue
            bundles.append({
                "namespace": namespace,
                "report": report_path.name,
                "appendix": appendix.name,
                "assets_dir": assets.name,
                "manifest": manifest.name,
            })
    return bundles


def _build_llm_reports_zip(reports_dir: Path) -> BytesIO:
    reports_dir = reports_dir.resolve()
    archive = BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output:
        for bundle in _llm_report_bundles(reports_dir):
            package = load_document_package(reports_dir / bundle["report"])
            for component in package.components:
                output.writestr(component.path, component.content)
            manifest_content = (json.dumps(
                package.manifest(),
                ensure_ascii=False,
                indent=2,
            ) + "\n").encode("utf-8")
            output.writestr(bundle["manifest"], manifest_content)
    archive.seek(0)
    return archive


def _execute_assessment(
    namespace_dirs: list[Path],
    assessment_dir: Path,
    reports_dir: Path,
    timeout_s: int,
    publications: dict[str, DocumentPublication] | None = None,
) -> None:
    run_results: list[dict] = []
    has_error = False
    run_started_at = time.time()

    try:
        namespace_count = len(namespace_dirs)
        if namespace_count == 0:
            raise ValueError(f"No namespace directories found under {assessment_dir}")

        _set_active_report_watch(
            reports_dir,
            [namespace_dir.name for namespace_dir in namespace_dirs],
            run_started_at,
        )

        tracked_files = set(_list_processable_files(namespace_dirs))
        processed_files: set[Path] = set()
        _update_file_progress(files_processed=0, files_total=len(tracked_files), current_file=None)

        progress_window_s = float(os.getenv("KUBEOPTIX_PROGRESS_WINDOW_S", "18"))
        for namespace_index, namespace_dir in enumerate(namespace_dirs):
            staging_dir = reports_dir / f".{namespace_dir.name}.llm-staging-{uuid.uuid4().hex}"
            staging_dir.mkdir(parents=True, exist_ok=True)
            report_file = staging_dir / f"llm-{namespace_dir.name}.md"
            appendix_file = staging_dir / f"llm-{namespace_dir.name}_appendix.md"
            assets_dir = staging_dir / f"llm-{namespace_dir.name}_assets"
            assets_dir.mkdir(parents=True, exist_ok=True)
            progress_file = reports_dir / f".{namespace_dir.name}.progress.json"
            progress_file.unlink(missing_ok=True)
            phase_start = _snapshot_progress()
            phase_end = min(98, max(phase_start, int((namespace_index + 1) * 98 / namespace_count)))
            _update_status(
                phase=f"analyzing {namespace_dir.name}",
                current_file=None,
                phase_start_progress=phase_start,
                phase_end_progress=phase_end,
                phase_started_at=time.monotonic(),
                phase_window_s=progress_window_s,
            )

            command = _build_command(namespace_dir, report_file)
            command_env = os.environ.copy()
            command_env["KUBEOPTIX_PROGRESS_FILE"] = str(progress_file)
            command_env["PYTHONUNBUFFERED"] = "1"
            try:
                completed = _run_command_with_progress(
                    command,
                    cwd=ROOT_DIR,
                    env=command_env,
                    timeout_s=timeout_s,
                    progress_path=progress_file,
                    namespace_dir=namespace_dir,
                    tracked_files=tracked_files,
                    processed_files=processed_files,
                )
            except subprocess.TimeoutExpired as exc:
                logger.exception("Assessment timed out namespace=%s timeout_s=%s", namespace_dir.name, timeout_s)
                has_error = True
                run_results.append({"namespace": namespace_dir.name, "report": str(report_file), "command": command, "exit_code": None, "error": "execution timeout", "timeout_s": timeout_s, "stdout": exc.stdout or "", "stderr": exc.stderr or ""})
                shutil.rmtree(staging_dir, ignore_errors=True)
                continue
            except OSError as exc:
                logger.exception("Failed to execute assessment namespace=%s", namespace_dir.name)
                has_error = True
                run_results.append({"namespace": namespace_dir.name, "report": str(report_file), "command": command, "exit_code": None, "error": f"failed to execute script: {exc}", "stdout": "", "stderr": ""})
                shutil.rmtree(staging_dir, ignore_errors=True)
                continue

            if completed.returncode != 0:
                logger.error("Assessment exited unsuccessfully namespace=%s exit_code=%s", namespace_dir.name, completed.returncode)
                has_error = True
            result = {"namespace": namespace_dir.name, "report": str(report_file), "command": command, "exit_code": completed.returncode, "stdout": completed.stdout, "stderr": completed.stderr}
            legacy_generated = False
            if not report_file.is_file():
                legacy_report = reports_dir / f"{namespace_dir.name}.md"
                if legacy_report.is_file() and legacy_report.stat().st_mtime >= run_started_at:
                    shutil.copy2(legacy_report, report_file)
                    legacy_generated = True
                    appendix_file.write_text(
                        f"# Appendix\n\n[Return](./{report_file.name})\n",
                        encoding="utf-8",
                    )
            if report_file.is_file() and report_file.stat().st_size > 0:
                logger.debug("Post-processing report=%s bytes=%s", report_file, report_file.stat().st_size)
                if legacy_generated:
                    postprocess = postprocess_report_file(report_file, namespace_dir)
                    print(f"[api] Post-processed {report_file.name}: {postprocess['embedded']} PNG(s) embedded, removed scripts={postprocess['removed_scripts']}")
                try:
                    package = build_document_package(report_file)
                    write_document_manifest(package)
                    publication = (publications or {}).get(namespace_dir.name)
                    if publication is not None:
                        response = publish_document_package(
                            package,
                            publication,
                            base_url=_configurations_base_url(),
                        )
                        logger.info(
                            "Published document version namespace=%s version_id=%s",
                            namespace_dir.name,
                            response.get("id", "unknown"),
                        )
                    _publish_llm_bundle(reports_dir, namespace_dir.name, staging_dir)
                except Exception as exc:
                    logger.exception("Failed to publish LLM bundle namespace=%s", namespace_dir.name)
                    has_error = True
                    result["error"] = f"failed to publish LLM bundle: {exc}"
                tracked_files.update(path for path in _list_processable_files(namespace_dirs) if path not in tracked_files)
                processed_files.update(path for path in tracked_files if namespace_dir in path.parents)
                _update_file_progress(files_processed=len(processed_files), files_total=len(tracked_files), current_file=None)
            else:
                has_error = True
                result["error"] = "markdown report was not written"
                print(f"[api] Markdown report was not written: {report_file}")
            run_results.append(result)

        if not finalize_status_if_reports_ready(reports_dir, [namespace_dir.name for namespace_dir in namespace_dirs], final_wrapup_start=99, progress_window_s=0, run_started_at=run_started_at):
            has_error = True
        print(f"[api] Assessment finished: status={'error' if has_error else 'done'}, reports={len(run_results)}")
    except Exception:  # noqa: BLE001
        _update_status(progress=_snapshot_progress(), phase="error", running=False, current_file=None)
        logger.exception("Assessment failed")
    finally:
        for staging_dir in reports_dir.glob(".*.llm-staging-*"):
            if staging_dir.is_dir() and not staging_dir.is_symlink():
                shutil.rmtree(staging_dir, ignore_errors=True)
        with _STATUS_LOCK:
            _STATUS.running = False


class ApiHandler(BaseHTTPRequestHandler):
    def _read_json_body(self) -> dict:
        content_length = int(self.headers.get("Content-Length", "0") or "0")
        if content_length <= 0:
            return {}

        raw_body = self.rfile.read(content_length)
        if not raw_body:
            return {}

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Request body must be valid JSON.") from exc

        if not isinstance(payload, dict):
            raise ValueError("Request body must be a JSON object.")

        return payload

    def _write_json(self, status_code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        try:
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            print("[api] client disconnected before JSON response was sent")

    def _write_text(self, status_code: int, payload: str) -> None:
        body = payload.encode("utf-8")
        try:
            self.send_response(status_code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            print("[api] client disconnected before text response was sent")

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        # Silence noisy health probes while keeping logs for other endpoints.
        path = urlparse(self.path).path
        if path == "/health":
            return
        super().log_request(code, size)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self._write_json(200, {"status": "ok"})
            return
        if parsed.path in {"/llm-reports.zip", "/reports/llm-reports.zip"}:
            reports_dir = _resolve_reports_dir()
            with _STATUS_LOCK:
                running = _STATUS.running
            if running:
                self.send_response(409)
                self.send_header("Content-Type", "application/json")
                body = json.dumps({"error": "report generation in progress"}).encode("utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            bundles = _llm_report_bundles(reports_dir)
            if not bundles:
                self._write_json(404, {"error": "LLM report not found"})
                return
            archive = _build_llm_reports_zip(reports_dir)
            payload = archive.getvalue()
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", 'attachment; filename="llm-reports.zip"')
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if parsed.path == "/status":
            _finalize_active_status_if_reports_ready()
            self._write_text(200, f"{_snapshot_progress()}\n")
            return
        if parsed.path == "/analysis/status":
            _finalize_active_status_if_reports_ready()
            self._write_json(200, _snapshot_status())
            return
        if parsed.path in {"/reports", "/reports/files"}:
            reports_dir = _resolve_reports_dir()
            files = _list_report_files_with_dates(reports_dir)
            self._write_json(
                200,
                {
                    "reports_dir": str(reports_dir),
                    "count": len(files),
                    "files": files,
                    "bundles": _llm_report_bundles(reports_dir),
                },
            )
            return
        if parsed.path in {"/assessment/folders", "/assessment/namespaces"}:
            try:
                assessment_dir = _resolve_assessment_dir()
                folder_names = _list_assessment_folder_names(assessment_dir)
            except ValueError as exc:
                self._write_json(500, {"error": str(exc)})
                return

            self._write_json(
                200,
                {
                    "assessment_dir": str(assessment_dir),
                    "count": len(folder_names),
                    "folders": folder_names,
                },
            )
            return
        self._write_json(404, {"error": "not found"})

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/reports":
            self._write_json(404, {"error": "not found"})
            return

        reports_dir = _resolve_reports_dir()
        deleted_entries = _clear_reports_dir(reports_dir)
        self._write_json(
            200,
            {
                "status": "ok",
                "reports_dir": str(reports_dir),
                "deleted_count": len(deleted_entries),
                "deleted_entries": deleted_entries,
            },
        )

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/run":
            self._write_json(404, {"error": "not found"})
            return

        try:
            request_payload = self._read_json_body()
            namespaces_value = request_payload.get(
                "namespaces",
                request_payload.get("--namespaces"),
            )

            namespace_names = _resolve_namespaces(namespaces_value)

            assessment_dir = _resolve_assessment_dir()
            reports_dir = _resolve_reports_dir()
            all_namespace_dirs = _list_namespace_dirs(assessment_dir)
            namespace_dirs = _select_namespace_dirs(all_namespace_dirs, namespace_names)
            publications = _resolve_publications(request_payload, namespace_names)
            if publications and not _configurations_base_url():
                raise ValueError(
                    "Publication requires KUBEOPTIX_CONFIGURATIONS_URL or "
                    "SYSTEM_SETTINGS_URL."
                )
        except ValueError as exc:
            self._write_json(
                500,
                {"error": str(exc)},
            )
            return

        timeout_s = int(os.getenv("KUBEOPTIX_API_TIMEOUT_S", "7200"))
        with _STATUS_LOCK:
            if _STATUS.running:
                self._write_json(
                    409,
                    {
                        "error": "analysis already running",
                        "progress": _STATUS.progress,
                    },
                )
                return

        reports_dir.mkdir(parents=True, exist_ok=True)

        try:
            load_runtime_settings()
        except SettingsLoadError as exc:
            self._write_json(500, {"error": str(exc)})
            return

        _update_status(
            progress=0,
            running=True,
            phase="preparing",
            current_file=None,
        )
        worker = threading.Thread(
            target=copy_context().run,
            args=(
                _execute_assessment,
                namespace_dirs,
                assessment_dir,
                reports_dir,
                timeout_s,
                publications,
            ),
            daemon=True,
        )
        worker.start()
        self._write_json(
            202,
            {
                "status": "started",
                "namespaces": [ns.name for ns in namespace_dirs],
                "status_url": "/analysis/status",
            },
        )


def main() -> None:
    configure_logging()
    host = os.getenv("KUBEOPTIX_API_HOST", "0.0.0.0")
    port = int(os.getenv("KUBEOPTIX_API_PORT", "8000"))
    server = ThreadingHTTPServer((host, port), ApiHandler)
    print(f"[api] listening on http://{host}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()