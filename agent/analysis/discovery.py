"""Artifact layout discovery (legacy collector or resources/ layout)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from agent.analysis.yaml_util import (
    app_label,
    load_yaml_docs,
    meta_name,
)


NON_NAMESPACE_DIRECTORY_NAMES = frozenset(
    {"worknodes", "_cluster", "_collection-metadata"}
)
_NAMESPACE_NAME_PATTERN = re.compile(r"^[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?$")


def is_namespace_directory_name(name: str) -> bool:
    return (
        bool(name)
        and _NAMESPACE_NAME_PATTERN.fullmatch(name) is not None
        and not name.startswith(".")
        and not name.startswith("_")
        and name not in NON_NAMESPACE_DIRECTORY_NAMES
    )


@dataclass
class NamespaceArtifacts:
    name: str
    root: Path
    yaml_files: list[Path] = field(default_factory=list)
    deployments: list[Path] = field(default_factory=list)
    services: list[Path] = field(default_factory=list)
    routes: list[Path] = field(default_factory=list)
    configmaps: list[Path] = field(default_factory=list)
    pods: list[Path] = field(default_factory=list)
    hpas: list[Path] = field(default_factory=list)
    log_files: list[Path] = field(default_factory=list)
    service_monitors: list[Path] = field(default_factory=list)
    pod_monitors: list[Path] = field(default_factory=list)
    prometheus_rules: list[Path] = field(default_factory=list)
    clusterserviceversions: list[Path] = field(default_factory=list)
    subscriptions: list[Path] = field(default_factory=list)
    packagemanifests: list[Path] = field(default_factory=list)
    resource_files: list[Path] = field(default_factory=list)
    daemonsets: list[Path] = field(default_factory=list)
    deploymentconfigs: list[Path] = field(default_factory=list)
    jobs: list[Path] = field(default_factory=list)
    cronjobs: list[Path] = field(default_factory=list)
    replicasets: list[Path] = field(default_factory=list)
    resourcequotas: list[Path] = field(default_factory=list)
    limitranges: list[Path] = field(default_factory=list)
    poddisruptionbudgets: list[Path] = field(default_factory=list)
    networkpolicies: list[Path] = field(default_factory=list)
    endpointslices: list[Path] = field(default_factory=list)
    nodes: list[Path] = field(default_factory=list)
    pvcs: list[Path] = field(default_factory=list)
    ingresses: list[Path] = field(default_factory=list)
    roles: list[Path] = field(default_factory=list)
    rolebindings: list[Path] = field(default_factory=list)
    clusterroles: list[Path] = field(default_factory=list)
    clusterrolebindings: list[Path] = field(default_factory=list)
    secrets: list[Path] = field(default_factory=list)
    events: list[Path] = field(default_factory=list)
    quantum_files: list[Path] = field(default_factory=list)


def _glob_resource_dirs(resources: Path, *names: str) -> list[Path]:
    files: list[Path] = []
    for name in names:
        d = resources / name
        if d.is_dir():
            files.extend(sorted(d.glob("*.yaml")))
            files.extend(sorted(d.glob("*.yml")))
    return files


def _path_layout_priority(path: Path) -> int:
    """Prefer canonical resources/ layout over legacy apps/ duplicates."""
    parts = path.parts
    if "resources" in parts:
        return 0
    if "apps" in parts:
        return 1
    return 2


def _resource_identity(path: Path) -> tuple[str, str] | None:
    docs = load_yaml_docs(path)
    if not docs:
        return None
    doc = docs[0]
    kind = str(doc.get("kind") or "")
    name = meta_name(doc)
    if not kind or not name:
        return None
    return (kind, name)


def _dedupe_resource_paths(paths: list[Path]) -> list[Path]:
    """Drop duplicate manifests collected from both resources/ and apps/ layouts."""
    by_key: dict[tuple[str, str], Path] = {}
    order: list[tuple[str, str]] = []
    for path in paths:
        key = _resource_identity(path) or ("__path__", str(path.resolve()))
        if key not in by_key:
            by_key[key] = path
            order.append(key)
            continue
        if _path_layout_priority(path) < _path_layout_priority(by_key[key]):
            by_key[key] = path
    return [by_key[key] for key in order]


def _dedupe_log_paths(paths: list[Path]) -> list[Path]:
    by_name: dict[str, Path] = {}
    order: list[str] = []
    for path in paths:
        name = path.name
        if name not in by_name:
            by_name[name] = path
            order.append(name)
            continue
        if _path_layout_priority(path) < _path_layout_priority(by_name[name]):
            by_name[name] = path
    return [by_name[name] for name in order]


def _discover_namespace_root(root: Path, name: str) -> NamespaceArtifacts:
    ns = NamespaceArtifacts(
        name=name,
        root=root,
        yaml_files=sorted(
            path
            for path in root.rglob("*")
            if path.is_file() and path.suffix.lower() in {".yaml", ".yml"}
        ),
        quantum_files=sorted(
            path
            for path in root.rglob("evidence.json")
        ),
    )
    resources = root / "resources"
    if resources.is_dir():
        ns.resource_files = sorted(
            path for path in resources.rglob("*")
            if path.is_file() and path.suffix.lower() in {".yaml", ".yml"}
        )
        ns.deployments = _glob_resource_dirs(
            resources,
            "deployments.apps",
            "deployments",
            "statefulsets.apps",
            "statefulsets",
        )
        ns.deploymentconfigs = _glob_resource_dirs(
            resources, "deploymentconfigs.apps.openshift.io", "deploymentconfigs"
        )
        ns.daemonsets = _glob_resource_dirs(resources, "daemonsets.apps", "daemonsets")
        ns.jobs = _glob_resource_dirs(resources, "jobs.batch", "jobs")
        ns.cronjobs = _glob_resource_dirs(resources, "cronjobs.batch", "cronjobs")
        ns.replicasets = _glob_resource_dirs(resources, "replicasets.apps", "replicasets")
        ns.resourcequotas = _glob_resource_dirs(resources, "resourcequotas", "resourcequotas.v1")
        ns.limitranges = _glob_resource_dirs(resources, "limitranges")
        ns.poddisruptionbudgets = _glob_resource_dirs(
            resources, "poddisruptionbudgets.policy", "poddisruptionbudgets"
        )
        ns.networkpolicies = _glob_resource_dirs(
            resources, "networkpolicies.networking.k8s.io", "networkpolicies"
        )
        ns.endpointslices = _glob_resource_dirs(
            resources, "endpointslices.discovery.k8s.io", "endpointslices"
        )
        ns.nodes = _glob_resource_dirs(resources, "nodes")
        ns.pvcs = _glob_resource_dirs(resources, "persistentvolumeclaims", "pvcs")
        ns.ingresses = _glob_resource_dirs(
            resources, "ingresses.networking.k8s.io", "ingresses"
        )
        ns.roles = _glob_resource_dirs(resources, "roles.rbac.authorization.k8s.io", "roles")
        ns.rolebindings = _glob_resource_dirs(
            resources, "rolebindings.rbac.authorization.k8s.io", "rolebindings"
        )
        ns.clusterroles = _glob_resource_dirs(
            resources, "clusterroles.rbac.authorization.k8s.io", "clusterroles"
        )
        ns.clusterrolebindings = _glob_resource_dirs(
            resources, "clusterrolebindings.rbac.authorization.k8s.io", "clusterrolebindings"
        )
        ns.secrets = _glob_resource_dirs(resources, "secrets")
        ns.events = _glob_resource_dirs(resources, "events")
        ns.services = _glob_resource_dirs(resources, "services")
        ns.routes = _glob_resource_dirs(
            resources, "routes.route.openshift.io", "routes"
        )
        ns.configmaps = _glob_resource_dirs(resources, "configmaps")
        ns.pods = _glob_resource_dirs(resources, "pods")
        ns.hpas = _glob_resource_dirs(
            resources,
            "horizontalpodautoscalers.autoscaling",
            "horizontalpodautoscalers",
            "hpa",
        )
        ns.service_monitors = _glob_resource_dirs(
            resources, "servicemonitors.monitoring.coreos.com"
        )
        ns.pod_monitors = _glob_resource_dirs(
            resources, "podmonitors.monitoring.coreos.com"
        )
        ns.prometheus_rules = _glob_resource_dirs(
            resources, "prometheusrules.monitoring.coreos.com"
        )
        ns.clusterserviceversions = _glob_resource_dirs(
            resources,
            "clusterserviceversions.operators.coreos.com",
            "clusterserviceversions",
        )
        ns.subscriptions = _glob_resource_dirs(
            resources,
            "subscriptions.operators.coreos.com",
            "subscriptions",
        )
        ns.packagemanifests = _glob_resource_dirs(
            resources,
            "packagemanifests.packages.operators.coreos.com",
            "packagemanifests",
            "resource_files",
            "daemonsets",
            "deploymentconfigs",
            "jobs",
            "cronjobs",
            "replicasets",
            "resourcequotas",
            "limitranges",
            "poddisruptionbudgets",
            "networkpolicies",
            "endpointslices",
            "nodes",
            "pvcs",
            "ingresses",
            "roles",
            "rolebindings",
            "clusterroles",
            "clusterrolebindings",
            "secrets",
            "events",
        )

    for logs_dir_name in ("pods-logs", "pod-logs"):
        logs_dir = root / logs_dir_name
        if logs_dir.is_dir():
            ns.log_files.extend(sorted(logs_dir.rglob("*.log")))
            ns.log_files.extend(sorted(logs_dir.rglob("*.txt")))

    # Legacy layout: apps/<app>/<type>/
    apps = root / "apps"
    if apps.is_dir():
        for app_dir in sorted(p for p in apps.iterdir() if p.is_dir()):
            for sub, attr in (
                ("deployments", "deployments"),
                ("deploymentconfigs", "deployments"),
                ("statefulsets", "deployments"),
                ("services", "services"),
                ("routes", "routes"),
                ("configmaps", "configmaps"),
                ("hpa", "hpas"),
                ("pod-logs", "log_files"),
            ):
                d = app_dir / sub
                if not d.is_dir():
                    continue
                files = sorted(d.rglob("*"))
                files = [f for f in files if f.is_file()]
                getattr(ns, attr).extend(files)

    # Deduplicate paths (same file) and resource manifests (resources/ + apps/).
    for attr in (
        "deployments",
        "services",
        "routes",
        "configmaps",
        "pods",
        "hpas",
        "service_monitors",
        "pod_monitors",
        "prometheus_rules",
        "clusterserviceversions",
        "subscriptions",
        "packagemanifests",
    ):
        setattr(ns, attr, _dedupe_resource_paths(getattr(ns, attr)))
    ns.log_files = _dedupe_log_paths(ns.log_files)

    return ns


def discover_namespaces(artifacts_dir: Path) -> list[NamespaceArtifacts]:
    artifacts_dir = artifacts_dir.resolve()
    if not artifacts_dir.is_dir():
        return []
    # Case 1: the directory itself is a namespace (has resources/ or pods-logs/).
    if (
        (artifacts_dir / "resources").is_dir()
        or (artifacts_dir / "apps").is_dir()
        or (artifacts_dir / "pods-logs").is_dir()
    ):
        return [_discover_namespace_root(artifacts_dir, artifacts_dir.name)]

    namespaces: list[NamespaceArtifacts] = []
    for child in sorted(artifacts_dir.iterdir()):
        if not child.is_dir() or not is_namespace_directory_name(child.name):
            continue
        if (child / "resources").is_dir() or (child / "apps").is_dir() or (
            child / "pods-logs"
        ).is_dir():
            namespaces.append(_discover_namespace_root(child, child.name))
    if not namespaces:
        fallback = _discover_namespace_root(artifacts_dir, artifacts_dir.name)
        direct_yaml_files = [
            path for path in fallback.yaml_files
            if path.parent == artifacts_dir
        ]
        direct_log_files = [
            path for path in fallback.log_files
            if path.parent == artifacts_dir
        ]
        if direct_yaml_files or direct_log_files:
            namespaces.append(fallback)
    return namespaces


def list_apps(ns: NamespaceArtifacts) -> list[str]:
    apps: set[str] = set()
    skip = {
        "kube-root-ca.crt",
        "openshift-service-ca.crt",
        "kube-root-ca",
        "openshift-service-ca",
    }
    for path in ns.deployments + ns.services + ns.routes:
        for doc in load_yaml_docs(path):
            name = app_label(doc, meta_name(doc))
            if name and name not in skip:
                apps.add(name)
    return sorted(apps)
