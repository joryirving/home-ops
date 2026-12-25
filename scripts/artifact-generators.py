#!/usr/bin/env python3
"""Generate and validate one app artifact inventory per cluster.

Only Flux Kustomizations reached through a cluster's active Kustomize
resources contribute to its inventory. --generate writes the derived specs;
CI checks for drift and --inventory-base REF guards against accidental pruning.
"""

from __future__ import annotations

import argparse
import glob
import os
import re
import subprocess
import sys

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLUSTER_GLOB = "kubernetes/apps/*/"
NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
NAME_63 = 63


def load_docs(path):
    with open(path) as fh:
        return [d for d in yaml.safe_load_all(fh) if isinstance(d, dict)]


def norm(path):
    p = (path or "").strip()
    if p.startswith("./"):
        p = p[2:]
    elif p.startswith("/"):
        p = p[1:]
    return os.path.normpath(p)


def rel(path):
    return os.path.relpath(path, REPO)


def clusters():
    return sorted(
        rel(d).split(os.sep)[2]
        for d in glob.glob(os.path.join(REPO, CLUSTER_GLOB))
        if rel(d).split(os.sep)[2] != "base"
    )


def ks_docs(text):
    for d in yaml.safe_load_all(text):
        if isinstance(d, dict) and d.get("kind") == "Kustomization" and str(
            d.get("apiVersion", "")
        ).startswith("kustomize.toolkit.fluxcd.io/"):
            yield d


def active_files(directory):
    """Follow local resource entries from the namespace Kustomizations."""
    visited = set()

    def walk(directory):
        kustomization = os.path.join(directory, "kustomization.yaml")
        if kustomization in visited:
            return
        visited.add(kustomization)
        if not os.path.isfile(kustomization):
            raise ValueError(f"{rel(directory)}: missing kustomization.yaml")
        for doc in load_docs(kustomization):
            for resource in doc.get("resources") or []:
                path = os.path.normpath(os.path.join(directory, resource))
                if os.path.isdir(path):
                    yield from walk(path)
                elif not os.path.isfile(path):
                    raise ValueError(f"{rel(kustomization)}: missing resource {resource!r}")
                elif path not in visited:
                    visited.add(path)
                    yield path

    yield from walk(directory)


def copy_rule(path, directory=False, optional=False):
    rule = {
        "from": f"@repo/{path}" + ("/**" if directory else ""),
        "to": f"@artifact/{path}" + ("/" if directory else ""),
    }
    if optional:
        rule["optional"] = True
    return rule


def custom_artifact_names(cluster):
    directory = os.path.join(REPO, f"kubernetes/clusters/{cluster}/flux-instance")
    return {
        artifact["name"]
        for path in glob.glob(os.path.join(directory, "*.yaml"))
        if os.path.basename(path) != "artifactgenerator.yaml"
        for doc in load_docs(path)
        if doc.get("kind") == "ArtifactGenerator"
        for artifact in doc["spec"]["artifacts"]
    }


def inventory(cluster):
    root = f"kubernetes/apps/{cluster}"
    custom = custom_artifact_names(cluster)
    entries = {}
    for directory in sorted(glob.glob(os.path.join(REPO, root, "*/"))):
        namespace = os.path.basename(os.path.normpath(directory))
        for file in active_files(directory):
            for doc in ks_docs(open(file).read()):
                spec = doc["spec"]
                source = spec.get("sourceRef") or {}
                if source.get("kind") != "ExternalArtifact":
                    continue
                name = source.get("name", "")
                if not NAME_RE.fullmatch(name) or len(name) > NAME_63:
                    raise ValueError(f"{rel(file)}: artifact name {name!r} must be a DNS label")
                if source.get("namespace") != "flux-system":
                    raise ValueError(f"{rel(file)}: {name} must read its artifact from flux-system")
                target = norm(spec.get("path"))
                if not os.path.isdir(os.path.join(REPO, target)):
                    raise ValueError(f"{rel(file)}: spec.path {target!r} does not exist")
                base = f"kubernetes/apps/base/{namespace}/{name}"
                config = f"{root}/{namespace}/apps/{name}/config"
                overlay = f"{root}/{namespace}/{name}.yaml"
                if rel(file) != overlay:
                    raise ValueError(f"{rel(file)}: artifact consumer must live at {overlay}")
                if name in custom:
                    continue
                if not any(target == p or target.startswith(p + "/") for p in (base, config)):
                    raise ValueError(f"{rel(file)}: spec.path {target!r} is outside the {name} artifact")
                if not os.path.isdir(os.path.join(REPO, base)):
                    raise ValueError(f"{rel(file)}: no shared base directory {base}")
                if name in entries and entries[name][0] != overlay:
                    raise ValueError(f"{cluster}: artifact name {name!r} is used in multiple namespaces")
                entries[name] = (overlay, base, config)
    if not entries:
        raise ValueError(f"{cluster}: at least one app artifact is required")
    return {
        "sources": [{"alias": "repo", "kind": "GitRepository", "name": "flux-system", "namespace": "flux-system"}],
        "artifacts": [
            {
                "name": name,
                "originRevision": "@repo",
                # Missing app files must not stall reconciliation for other artifacts.
                "copy": [
                    copy_rule(overlay, optional=True),
                    copy_rule(base, directory=True, optional=True),
                    *([copy_rule(config, directory=True, optional=True)] if os.path.isdir(os.path.join(REPO, config)) else []),
                    copy_rule("kubernetes/components", directory=True),
                ],
            }
            for name, (overlay, base, config) in sorted(entries.items())
        ],
    }


HEADER = """---
# yaml-language-server: $schema=https://k8s-schemas.home-operations.com/source.extensions.fluxcd.io/artifactgenerator_v1beta1.json
# Generated by scripts/artifact-generators.py --generate. Do not edit by hand.
"""


class GeneratorDumper(yaml.SafeDumper):
    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, False)


def reconcile_generators(selected, generate):
    specs = {}
    for cluster in selected:
        specs[cluster] = inventory(cluster)
    problems = []
    for cluster, want in specs.items():
        path = os.path.join(REPO, f"kubernetes/clusters/{cluster}/flux-instance/artifactgenerator.yaml")
        doc = {
            "apiVersion": "source.extensions.fluxcd.io/v1beta1",
            "kind": "ArtifactGenerator",
            "metadata": {"name": "apps"},
            "spec": want,
        }
        if generate:
            with open(path, "w") as file:
                file.write(HEADER + yaml.dump(doc, Dumper=GeneratorDumper, sort_keys=False))
        elif not os.path.isfile(path) or load_docs(path) != [doc]:
            problems.append(f"{cluster}: artifact inventory is stale; run scripts/artifact-generators.py --generate")
    print("app artifacts: " + " ".join(f"{c}={len(s['artifacts'])}" for c, s in specs.items()))
    return problems


def flux_ks_docs(text):
    try:
        docs = list(yaml.safe_load_all(text))
    except yaml.YAMLError:
        return
    for d in docs:
        if isinstance(d, dict) and d.get("kind") == "Kustomization" and str(d.get("apiVersion", "")).startswith("kustomize.toolkit.fluxcd.io/"):
            yield d


def ks_cluster(path):
    parts = path.split("/")
    return parts[2] if len(parts) > 2 else "?"


def kustomize_entries(text):
    out = set()
    try:
        docs = list(yaml.safe_load_all(text))
    except yaml.YAMLError:
        return out
    for d in docs:
        if not isinstance(d, dict):
            continue
        if str(d.get("apiVersion", "")).startswith("kustomize.config.k8s.io/"):
            for r in d.get("resources") or []:
                out.add(f"res:{r}")
        elif str(d.get("apiVersion", "")).startswith("kustomize.toolkit.fluxcd.io/") and d.get("kind") == "Kustomization":
            p = (d.get("spec") or {}).get("path")
            if p:
                out.add(f"flux-path:{p}")
    return out


def worktree_inventory():
    ks, entries, paths = set(), set(), set()
    files = glob.glob(os.path.join(REPO, "kubernetes/apps/**", "*.yaml"), recursive=True)
    files = [p for p in files if "/apps/base/" not in p]
    files += glob.glob(os.path.join(REPO, "kubernetes/clusters/**", "*.yaml"), recursive=True)
    for f in files:
        rp = rel(f)
        text = open(f).read()
        for d in flux_ks_docs(text):
            name = (d.get("metadata") or {}).get("name")
            if name:
                ks.add((ks_cluster(rp), name))
            p = (d.get("spec") or {}).get("path")
            if p:
                paths.add(norm(p.replace("${CLUSTER}", ks_cluster(rp))))
        for entry in kustomize_entries(text):
            entries.add((os.path.dirname(rp), entry))
    return ks, entries, paths


def ref_inventory(ref):
    ks, entries, paths = set(), set(), {}
    listing = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", ref, "--", "kubernetes/apps", "kubernetes/clusters"],
        cwd=REPO, capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    listing = [p for p in listing if p.endswith(".yaml") and not p.startswith("kubernetes/apps/base/")]
    for path in listing:
        blob = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=REPO, capture_output=True, text=True, check=True).stdout
        for d in flux_ks_docs(blob):
            name = (d.get("metadata") or {}).get("name")
            if name:
                key = (ks_cluster(path), name)
                ks.add(key)
                p = (d.get("spec") or {}).get("path")
                if p and key not in paths:
                    paths[key] = p
        for entry in kustomize_entries(blob):
            entries.add((os.path.dirname(path), entry))
    return ks, entries, paths


def ks_target_present(cluster, spec_path):
    if not spec_path:
        return False
    return os.path.isdir(os.path.join(REPO, norm(spec_path.replace("${CLUSTER}", cluster))))


def check_inventory_base(base_ref):
    print(f"inventory vs {base_ref}:")
    base_ks, base_entries, base_paths = ref_inventory(base_ref)
    wt_ks, wt_entries, wt_paths = worktree_inventory()
    failed = False
    for cluster, name in sorted(base_ks - wt_ks):
        target = base_paths.get((cluster, name))
        nt = norm(target.replace("${CLUSTER}", cluster)) if target else None
        if nt and nt in wt_paths:
            print(
                f"note: Flux Kustomization {cluster}/{name} removed from this cluster; "
                f"{nt} is still consumed by other clusters"
            )
        elif ks_target_present(cluster, target):
            print(f"ERROR: Flux Kustomization {cluster}/{name} disappeared but its spec.path {norm(target)} still exists (accidental pruning or stale-tree overwrite)")
            failed = True
        else:
            print(f"note: Flux Kustomization {cluster}/{name} decommissioned (spec.path {'removed' if target else 'unknown'})")
    for cluster, name in sorted(wt_ks - base_ks):
        print(f"note: new Flux Kustomization {cluster}/{name}")
    for key in sorted(base_entries - wt_entries):
        d, entry = key
        target = entry.split(":", 1)[1]
        if entry.startswith("res:") or target.startswith("./"):
            exists = os.path.exists(os.path.join(REPO, d, target))
        else:
            exists = os.path.isdir(os.path.join(REPO, norm(target)))
        if exists:
            print(f"ERROR: {d} dropped resource entry {target!r} but the target still exists (Flux would prune it)")
            failed = True
        else:
            print(f"note: {d} dropped resource entry {target!r} (target also removed)")
    return failed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cluster", action="append", choices=clusters(), help="limit inventory to cluster(s)")
    ap.add_argument("--generate", action="store_true", help="write the per-cluster app inventories")
    ap.add_argument("--inventory-base", metavar="REF", help="fail on accidental pruning versus REF's merge-base")
    args = ap.parse_args()

    try:
        problems = reconcile_generators(args.cluster or clusters(), args.generate)
    except (ValueError, yaml.YAMLError) as exc:
        print(f"ERROR: {exc}")
        return 1
    for problem in problems:
        print(f"ERROR: {problem}")
    rc = 1 if problems else 0
    if args.inventory_base:
        base = subprocess.run(["git", "rev-parse", "--verify", args.inventory_base], cwd=REPO, capture_output=True, text=True)
        if base.returncode != 0:
            print(f"ERROR: inventory base {args.inventory_base!r} is not a valid git ref")
            return 1
        mb = subprocess.run(["git", "merge-base", "HEAD", base.stdout.strip()], cwd=REPO, capture_output=True, text=True)
        base_ref = mb.stdout.strip() if mb.returncode == 0 else base.stdout.strip()
        if check_inventory_base(base_ref):
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
