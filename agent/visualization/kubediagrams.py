"""Renderização de diagramas de arquitetura via KubeDiagrams + Graphviz."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from agent.visualization.png.export_config import (
    REPORT_ARCHITECTURE_DPI,
    REPORT_ARCHITECTURE_PAGE_HEIGHT_IN,
    REPORT_ARCHITECTURE_PAGE_WIDTH_IN,
    REPORT_DIAGRAM_FONTSIZE,
    REPORT_DIAGRAM_LABELFONTSIZE,
    REPORT_DIAGRAM_NODESEP,
    REPORT_DIAGRAM_PAGE_HEIGHT_IN,
    REPORT_DIAGRAM_PAGE_WIDTH_IN,
    REPORT_DIAGRAM_RANKSEP,
    REPORT_DIAGRAM_SPLINES,
    REPORT_IMAGE_DPI,
    LayoutProfile,
    layout_profile_for_output,
)
from agent.visualization.png.postprocess import finalize_report_png

logger = logging.getLogger(__name__)

KUBEDIAGRAMS_IMAGE = "docker.io/philippemerle/kubediagrams:latest"
_DEFAULT_TIMEOUT_SECONDS = 180
_DOT_NODE_ID_RE = re.compile(
    r'(?m)^\s+((?:"[0-9a-fA-F]{32}")|(?:[0-9a-fA-F]{32}))\s*\['
)
_DOT_EDGE_RE = re.compile(
    r'(?m)^(\t(?:\"[0-9a-fA-F]{32}\"|[0-9a-fA-F]{32}) -> '
    r'(?:\"[0-9a-fA-F]{32}\"|[0-9a-fA-F]{32}) \[)([^\]]*)(\])'
)
_LEFT_COLUMN_CLUSTERS = ("Workloads", "Configuration", "Storage")
_HORIZONTAL_CLUSTER_ORDER = (*_LEFT_COLUMN_CLUSTERS, "Networking", "Nodes")
_CATEGORY_CLUSTER_NAMES = _HORIZONTAL_CLUSTER_ORDER
_MAX_NODES_PER_ROW = 8


def bundled_config_path() -> Path:
    return Path(__file__).resolve().parent / "data" / "kube-diagrams.yml"


def find_container_runtime() -> str | None:
    for runtime in ("podman", "docker"):
        if shutil.which(runtime) is not None:
            return runtime
    return None


def is_kubediagrams_available() -> bool:
    if shutil.which("kube-diagrams") is not None and shutil.which("dot") is not None:
        return True
    return find_container_runtime() is not None


def _png_output_ok(output_path: Path) -> bool:
    return output_path.is_file() and output_path.stat().st_size > 0


def _finalize_png(output_path: Path) -> None:
    finalize_report_png(output_path, profile=layout_profile_for_output(output_path))


def _read_generated_dot(requested: Path) -> str | None:
    candidates = (requested, requested.with_suffix(""), requested.with_suffix(".dot"))
    seen: set[Path] = set()
    for path in candidates:
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "digraph" in text:
            return text
    return None


def _extract_dot_subgraph(source: str, marker: str) -> tuple[str, int, int] | None:
    start = source.find(marker)
    if start < 0:
        return None
    brace = source.find("{", start)
    if brace < 0:
        return None
    depth = 0
    for index in range(brace, len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[start : index + 1], start, index + 1
    return None


def _dot_node_ids(cluster_src: str) -> list[str]:
    return _DOT_NODE_ID_RE.findall(cluster_src)


def _dot_quote(node_id: str) -> str:
    text = node_id.strip()
    return text if text.startswith('"') and text.endswith('"') else f'"{text}"'


def _upsert_graph_attr(body: str, key: str, value: str) -> str:
    pattern = re.compile(rf'\b{re.escape(key)}=(?:"[^"]*"|\S+)')
    if pattern.search(body):
        return pattern.sub(f"{key}={value}", body, count=1)
    return f"{body} {key}={value}"


def _force_horizontal_rankdir(dot_source: str) -> str:
    tuned = dot_source.replace("rankdir=TB", "rankdir=LR")
    if "rankdir=LR" not in tuned.split("subgraph", 1)[0]:
        tuned = re.sub(
            r"(?m)^(\tgraph \[)([^\]]*)(\])",
            lambda match: (
                match.group(1)
                + match.group(2)
                + (" rankdir=LR" if "rankdir=" not in match.group(2) else "")
                + match.group(3)
            ),
            tuned,
            count=1,
        )
    return re.sub(
        r'(subgraph "cluster_Namespace:[^"]*" \{\s*graph \[[^\]]*?)rankdir=[A-Z]{2}',
        r"\1rankdir=LR",
        tuned,
        count=1,
        flags=re.DOTALL,
    )


def _force_landscape_rows(dot_source: str) -> str:
    tuned = re.sub(r"rankdir=[A-Z]{2}", "rankdir=TB", dot_source)
    if "rankdir=" not in tuned.split("subgraph", 1)[0]:
        tuned = re.sub(
            r"(?m)^(\tgraph \[)([^\]]*)(\])",
            lambda match: match.group(1) + match.group(2) + " rankdir=TB" + match.group(3),
            tuned,
            count=1,
        )
    return tuned


def _ensure_root_layout_attrs(
    dot_source: str,
    *,
    layout_profile: LayoutProfile = "diagram",
) -> str:
    match = re.search(r"(?m)^(\tgraph \[)([^\]]*)(\])", dot_source)
    if match is None:
        return dot_source
    body = match.group(2)
    is_architecture = layout_profile == "architecture"
    page_width = (
        REPORT_ARCHITECTURE_PAGE_WIDTH_IN
        if is_architecture
        else REPORT_DIAGRAM_PAGE_WIDTH_IN
    )
    page_height = (
        REPORT_ARCHITECTURE_PAGE_HEIGHT_IN
        if is_architecture
        else REPORT_DIAGRAM_PAGE_HEIGHT_IN
    )
    replacements = {
        "compound": "true",
        "newrank": "true",
        "rankdir": "TB" if is_architecture else "LR",
        "margin": "0",
        "pad": "0.12" if is_architecture else "0.08",
        "dpi": str(REPORT_ARCHITECTURE_DPI if is_architecture else REPORT_IMAGE_DPI),
        "splines": REPORT_DIAGRAM_SPLINES,
        "nodesep": REPORT_DIAGRAM_NODESEP,
        "ranksep": REPORT_DIAGRAM_RANKSEP,
        "forcelabels": "true",
        "fontsize": REPORT_DIAGRAM_FONTSIZE,
        "labelfontsize": REPORT_DIAGRAM_LABELFONTSIZE,
        "fontname": "Helvetica",
        "overlap": "false",
        "ratio": "compress",
        "size": f'"{page_width},{page_height}"',
    }
    for key, value in replacements.items():
        body = _upsert_graph_attr(body, key, value)
    return dot_source[: match.start(2)] + body + dot_source[match.end(2) :]


def _relax_inter_cluster_edges(dot_source: str, membership: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        edge_ids = re.findall(r'"[0-9a-fA-F]{32}"|[0-9a-fA-F]{32}', match.group(1))
        if len(edge_ids) < 2:
            return match.group(0)
        source_cluster = membership.get(edge_ids[0])
        target_cluster = membership.get(edge_ids[1])
        if not source_cluster or not target_cluster or source_cluster == target_cluster:
            return match.group(0)
        attrs = match.group(2)
        if "constraint=" not in attrs:
            attrs += " constraint=false"
        return match.group(1) + attrs + match.group(3)

    return _DOT_EDGE_RE.sub(replace, dot_source)


def _sequence_category_clusters_horizontally(dot_source: str) -> str:
    found: dict[str, tuple[str, int, int]] = {}
    for name in _HORIZONTAL_CLUSTER_ORDER:
        extracted = _extract_dot_subgraph(dot_source, f"subgraph cluster_{name} {{")
        if extracted is not None:
            found[name] = extracted
    if len(found) < 2:
        return dot_source
    first = min(item[1] for item in found.values())
    last = max(item[2] for item in found.values())
    ordered_parts = [
        found[name][0].replace(" rank=min", "").replace("rank=min ", "")
        for name in _HORIZONTAL_CLUSTER_ORDER
        if name in found
    ]
    if not ordered_parts:
        return dot_source
    return dot_source[:first] + "\n".join(ordered_parts) + "\n" + dot_source[last:]


def _rank_wrap_lines(node_ids: list[str]) -> list[str]:
    unique = list(dict.fromkeys(_dot_quote(node_id) for node_id in node_ids))
    if len(unique) < 2:
        return []
    chunks = [
        unique[index : index + _MAX_NODES_PER_ROW]
        for index in range(0, len(unique), _MAX_NODES_PER_ROW)
    ]
    lines = [f"\t{{ rank=same; {'; '.join(chunk)}; }}" for chunk in chunks]
    for left, right in zip(chunks, chunks[1:], strict=False):
        lines.append(f"\t{left[0]} -> {right[0]} [style=invis weight=80 minlen=1];")
    return lines


def _layout_rank_constraints(
    dot_source: str,
    *,
    layout_profile: LayoutProfile = "diagram",
) -> str:
    workloads = _extract_dot_subgraph(dot_source, "subgraph cluster_Workloads {")
    pods_src = None
    pod_nodes: list[str] = []
    controller_nodes: list[str] = []
    if workloads is not None:
        pods_src = _extract_dot_subgraph(workloads[0], "subgraph cluster_Pods {")
        pod_nodes = _dot_node_ids(pods_src[0]) if pods_src is not None else []
        workload_nodes = _dot_node_ids(workloads[0])
        pod_node_set = set(pod_nodes)
        controller_nodes = [node for node in workload_nodes if node not in pod_node_set]
    config = _extract_dot_subgraph(dot_source, "subgraph cluster_Configuration {")
    storage = _extract_dot_subgraph(dot_source, "subgraph cluster_Storage {")
    networking = _extract_dot_subgraph(dot_source, "subgraph cluster_Networking {")
    nodes_cluster = _extract_dot_subgraph(dot_source, "subgraph cluster_Nodes {")
    config_nodes = _dot_node_ids(config[0]) if config is not None else []
    storage_nodes = _dot_node_ids(storage[0]) if storage is not None else []
    network_nodes = _dot_node_ids(networking[0]) if networking is not None else []
    infra_nodes = _dot_node_ids(nodes_cluster[0]) if nodes_cluster is not None else []

    grouped = [
        controller_nodes,
        pod_nodes,
        config_nodes,
        storage_nodes,
        network_nodes,
        infra_nodes,
    ]
    if layout_profile == "architecture" and not any(grouped):
        grouped = [_dot_node_ids(dot_source)]

    lines: list[str] = []
    for group in grouped:
        lines.extend(_rank_wrap_lines(group))

    anchors: list[str] = []
    for group in grouped:
        if group:
            quoted = _dot_quote(group[0])
            if not anchors or anchors[-1] != quoted:
                anchors.append(quoted)
    for source_id, target_id in zip(anchors, anchors[1:], strict=False):
        lines.append(
            f"\t{source_id} -> {target_id} "
            "[style=invis weight=200 minlen=1];"
        )
    if not lines:
        return dot_source
    closing = dot_source.rfind("}")
    if closing < 0:
        return dot_source
    return dot_source[:closing] + "\n" + "\n".join(lines) + "\n" + dot_source[closing:]


def _tune_dot_layout(
    dot_source: str,
    *,
    layout_profile: LayoutProfile = "diagram",
) -> str:
    tuned = (
        _force_landscape_rows(dot_source)
        if layout_profile == "architecture"
        else _force_horizontal_rankdir(dot_source)
    )
    membership: dict[str, str] = {}
    for name in _CATEGORY_CLUSTER_NAMES:
        extracted = _extract_dot_subgraph(tuned, f"subgraph cluster_{name} {{")
        if extracted is not None:
            for node_id in _dot_node_ids(extracted[0]):
                membership[node_id] = name
    tuned = _sequence_category_clusters_horizontally(tuned)
    tuned = tuned.replace(" rank=min", "").replace("rank=min ", "")
    if membership and layout_profile != "architecture":
        tuned = _relax_inter_cluster_edges(tuned, membership)
    tuned = _ensure_root_layout_attrs(tuned, layout_profile=layout_profile)
    return _layout_rank_constraints(tuned, layout_profile=layout_profile)


def _dot_png_graph_args(output_path: Path) -> list[str]:
    is_architecture = layout_profile_for_output(output_path) == "architecture"
    width = REPORT_ARCHITECTURE_PAGE_WIDTH_IN if is_architecture else REPORT_DIAGRAM_PAGE_WIDTH_IN
    height = REPORT_ARCHITECTURE_PAGE_HEIGHT_IN if is_architecture else REPORT_DIAGRAM_PAGE_HEIGHT_IN
    return [
        f"-Gsize={width},{height}",
        f"-Gdpi={REPORT_ARCHITECTURE_DPI}",
        "-Gratio=compress",
        f"-Grankdir={'TB' if is_architecture else 'LR'}",
    ]


def _dot_icon_volume_args(dot_source: str) -> list[str]:
    images = [
        Path(path)
        for path in re.findall(r'image="([^"]+)"', dot_source)
        if path.startswith("/")
    ]
    existing = [path for path in images if path.is_file()]
    if not existing:
        return []
    root = Path(os.path.commonpath([str(path) for path in existing]))
    if root.is_file():
        root = root.parent
    return ["-v", f"{root}:{root}:ro,Z"]


def _render_dot_to_png(dot_source: str, output_path: Path) -> bool:
    dot_bin = shutil.which("dot")
    if dot_bin is not None:
        with tempfile.NamedTemporaryFile(
            prefix="kd_layout_",
            suffix=".dot",
            delete=False,
        ) as tmp:
            dot_path = Path(tmp.name)
        try:
            dot_path.write_text(dot_source, encoding="utf-8")
            result = subprocess.run(
                [
                    dot_bin,
                    "-Tpng",
                    *_dot_png_graph_args(output_path),
                    "-o",
                    str(output_path),
                    str(dot_path),
                ],
                capture_output=True,
                text=True,
                timeout=_DEFAULT_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.warning("Falha ao renderizar DOT: %s", exc)
            result = None
        finally:
            dot_path.unlink(missing_ok=True)
        if _png_output_ok(output_path):
            if result is not None and result.returncode != 0:
                logger.warning(
                    "dot retornou código %s, mas PNG foi gerado: %s",
                    result.returncode,
                    output_path,
                )
            _finalize_png(output_path)
            return True

    runtime = find_container_runtime()
    if runtime is None:
        return False

    assets_dir = output_path.parent
    dot_name = f".kd_layout_{output_path.stem}.dot"
    host_dot = assets_dir / dot_name
    result = None
    try:
        host_dot.write_text(dot_source, encoding="utf-8")
        command = [
            runtime,
            "run",
            "--rm",
            "-v",
            f"{assets_dir.resolve()}:/out:Z",
            *_dot_icon_volume_args(dot_source),
            KUBEDIAGRAMS_IMAGE,
            "dot",
            "-Tpng",
            *_dot_png_graph_args(output_path),
            "-o",
            f"/out/{output_path.name}",
            f"/out/{dot_name}",
        ]
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=_DEFAULT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("Falha ao renderizar DOT via container: %s", exc)
        return False
    finally:
        host_dot.unlink(missing_ok=True)

    if _png_output_ok(output_path):
        if result is not None and result.returncode != 0:
            logger.warning(
                "dot em container retornou código %s, mas PNG foi gerado: %s",
                result.returncode,
                output_path,
            )
        _finalize_png(output_path)
        return True
    return False


def _invoke_local_kube_diagrams(
    manifests: tuple[Path, ...],
    output_path: Path,
    *,
    use_config: bool,
) -> bool:
    executable = shutil.which("kube-diagrams")
    if executable is None:
        return False

    config = bundled_config_path()
    with tempfile.NamedTemporaryFile(
        prefix="kd_dot_",
        suffix=".dot",
        dir=output_path.parent,
        delete=False,
    ) as tmp:
        dot_output = Path(tmp.name)

    try:
        command: list[str] = [
            executable,
            "-f",
            "dot",
            "-o",
            str(dot_output),
        ]
        if use_config and config.is_file():
            command.extend(["-c", str(config)])
        command.extend(str(path) for path in manifests)
        subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=_DEFAULT_TIMEOUT_SECONDS,
            check=False,
        )
        source = _read_generated_dot(dot_output)
        if not source:
            return False
        tuned = _tune_dot_layout(
            source,
            layout_profile=layout_profile_for_output(output_path),
        )
        return _render_dot_to_png(tuned, output_path)
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as exc:
        logger.warning("KubeDiagrams local falhou: %s", exc)
        return False
    finally:
        for path in (dot_output, dot_output.with_suffix("")):
            path.unlink(missing_ok=True)


def _invoke_container_kube_diagrams(
    runtime: str,
    manifests: tuple[Path, ...],
    output_path: Path,
    *,
    use_config: bool,
) -> bool:
    if not manifests:
        return False

    resolved = [path.resolve() for path in manifests]
    work_root = Path(os.path.commonpath([str(path) for path in resolved]))
    if work_root.is_file():
        work_root = work_root.parent

    assets_dir = output_path.parent.resolve()
    container_manifests = [
        f"/work/{path.relative_to(work_root).as_posix()}" for path in resolved
    ]
    container_output = f"/out/{output_path.name}"

    volumes = [
        "-v",
        f"{work_root}:/work:ro,Z",
        "-v",
        f"{assets_dir}:/out:Z",
    ]
    config = bundled_config_path()
    if use_config and config.is_file():
        volumes.extend(["-v", f"{config.parent.resolve()}:/kdconfig:ro,Z"])

    command: list[str] = [
        runtime,
        "run",
        "--rm",
        *volumes,
        KUBEDIAGRAMS_IMAGE,
        "kube-diagrams",
        "-f",
        "png",
        "-o",
        container_output,
    ]
    if use_config and config.is_file():
        command.extend(["-c", "/kdconfig/kube-diagrams.yml"])
    command.extend(container_manifests)

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=_DEFAULT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("KubeDiagrams em container falhou: %s", exc)
        return False

    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        logger.warning(
            "KubeDiagrams em container retornou código %s: %s",
            result.returncode,
            stderr[:1000] if stderr else "(sem stderr)",
        )

    if _png_output_ok(output_path):
        _finalize_png(output_path)
        return True
    return False


def render_manifests(manifests: tuple[Path, ...], output_path: Path) -> bool:
    """Gera PNG a partir de manifests YAML. Retorna True se bem-sucedido."""
    if not manifests:
        return False
    valid = tuple(path for path in manifests if path.is_file())
    if not valid:
        return False

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.unlink(missing_ok=True)

    runtime = find_container_runtime()
    dot_available = shutil.which("dot") is not None
    is_architecture = layout_profile_for_output(output_path) == "architecture"

    # Diagramas de arquitetura precisam do DOT ajustado antes da rasterização.
    if not is_architecture and not dot_available and runtime is not None:
        if _invoke_container_kube_diagrams(runtime, valid, output_path, use_config=True):
            return True
        if _invoke_container_kube_diagrams(runtime, valid, output_path, use_config=False):
            return True

    if _invoke_local_kube_diagrams(valid, output_path, use_config=True):
        return True
    if _invoke_local_kube_diagrams(valid, output_path, use_config=False):
        return True

    if runtime is not None and not is_architecture:
        if _invoke_container_kube_diagrams(runtime, valid, output_path, use_config=True):
            return True
        if _invoke_container_kube_diagrams(runtime, valid, output_path, use_config=False):
            return True
    return False
