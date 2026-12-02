#!/usr/bin/env python3
"""Validate the directory-discovered ArtifactGenerator architecture.

Artifacts come from source-watcher pathPattern discovery over
kubernetes/<cluster>/apps/{namespace}/apps/{app} consumer directories; there is
no committed inventory to regenerate. This validator keeps the invariant the
discovery template relies on, so a broken layout can never merge:

  - each cluster declares exactly one canonical discovery ArtifactGenerator
    (per-app entries cannot silently reintroduce the stale-inventory hazard)
  - every discovered apps/<app> directory names a valid artifact (lowercase DNS
    label, max 63 characters; the controller enforces stricter rules with
    terminal errors), contains
    a ks.yaml consumed by the namespace kustomization, and pairs with the
    shared base directory kubernetes/apps/base/<namespace>/<app>
  - ExternalArtifact consumers inside apps/<app>/ read artifact {app} and
    their spec.path resolves inside the artifact layout (base app, cluster
    apps tree, or shared components); Git Kustomizations live outside apps/
  - artifact names (directory basenames) are unique per cluster: two apps
    directories with the same name in different namespaces collide in the
    same ArtifactGenerator
  - dormant (commented-out) apps must not leave apps/ directories behind:
    every apps/<app> directory must be actively listed

--inventory-base <git-ref> compares Flux Kustomizations and kustomize resource
entries against the branch merge base. A resource entry dropped while its
target still exists fails (accidental pruning). A Flux Kustomization that
disappeared while its spec.path directory still exists also fails
(stale-tree overwrite), unless another cluster's surviving Kustomization
still consumes that spec.path (single-cluster removal, reported as a note).
A Kustomization whose spec.path directory is gone too is treated as an
intentional decommission and reported as a note.

Usage:
  python3 scripts/artifact-generators.py [--cluster C] [--inventory-base REF]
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
GENERATOR_GLOB = "kubernetes/clusters/*/flux-instance/artifactgenerator.yaml"
# artifact name becomes the ExternalArtifact name and capture label values
NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
NAME_63 = 63


def load_docs(path):
    with open(path) as fh:
        return [d for d in yaml.safe_load_all(fh) if d]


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


def canonical_generator(cluster):
    return {
        "sources": [
            {"alias": "repo", "kind": "GitRepository", "name": "flux-system", "namespace": "flux-system"}
        ],
        "pathPattern": f"@repo/kubernetes/apps/{cluster}/" + "{namespace}/apps/{app}",
        "artifacts": [
            {
                "name": "{app}",
                "originRevision": "@repo",
                "copy": [
                    {
                        "from": f"@repo/kubernetes/apps/{cluster}/" + "{namespace}/apps/{app}/**",
                        "to": f"@artifact/kubernetes/apps/{cluster}/" + "{namespace}/apps/{app}/",
                    },
                    {
                        "from": "@repo/kubernetes/apps/base/{namespace}/{app}/**",
                        "to": "@artifact/kubernetes/apps/base/{namespace}/{app}/",
                        "optional": True,
                    },
                    {"from": "@repo/kubernetes/components/**", "to": "@artifact/kubernetes/components/"},
                ],
            }
        ],
    }


def check_generators():
    problems = []
    seen = {}
    for f in glob.glob(os.path.join(REPO, GENERATOR_GLOB)):
        cluster = rel(f).split(os.sep)[2]
        for doc in load_docs(f):
            if doc.get("kind") != "ArtifactGenerator":
                continue
            if cluster in seen:
                problems.append(f"{cluster}: multiple ArtifactGenerators are not supported by the discovery architecture")
            seen[cluster] = True
            want = canonical_generator(cluster)
            got = {k: (doc.get("spec") or {}).get(k) for k in want}
            if got != want:
                problems.append(
                    f"{cluster}: ArtifactGenerator must be the canonical discovery template "
                    f"(pathPattern + {cluster} apps tree + base + components copies); "
                    "static per-app entries would reintroduce the stale-inventory hazard"
                )
    for cluster in clusters():
        if cluster not in seen:
            problems.append(f"{cluster}: no ArtifactGenerator found for consumer discovery")
    return problems


def active_listed_files(cluster_ns_dir):
    """Files transitively referenced by active kustomize resource entries."""
    out = set()

    def walk(d):
        k = os.path.join(d, "kustomization.yaml")
        if not os.path.isfile(k):
            return
        for ln in open(k):
            s = ln.strip()
            if s.startswith("#"):
                continue
            m = re.match(r"^- (\S+)$", s)
            if not m:
                continue
            full = os.path.normpath(os.path.join(REPO, d, m.group(1)))
            if os.path.isdir(full):
                walk(full)
            elif full.endswith(".yaml"):
                out.add(full)

    walk(cluster_ns_dir)
    return out


def check_apps_dirs():
    problems = []
    for cluster in clusters():
        names = {}
        for appsdir in sorted(glob.glob(os.path.join(REPO, f"kubernetes/apps/{cluster}/*/apps/*"))):
            parts = rel(appsdir).split(os.sep)
            ns, app = parts[3], parts[5]
            if not NAME_RE.match(app) or len(app) > NAME_63:
                problems.append(
                    f"{cluster}/{ns}/apps/{app}: directory name must be a lowercase DNS label "
                    "(alphanumerics and hyphens) of at most 63 characters (captures become the "
                    "ExternalArtifact name and label values; the controller fails the whole "
                    "generator otherwise)"
                )
                continue
            names.setdefault(app, []).append(ns)
            if not os.path.isdir(os.path.join(REPO, f"kubernetes/apps/base/{ns}/{app}")):
                problems.append(
                    f"{cluster}/{ns}/apps/{app}: no shared base directory kubernetes/apps/base/{ns}/{app} "
                    "(the optional base copy would silently publish an artifact without manifests)"
                )
            if not os.path.isfile(os.path.join(appsdir, "ks.yaml")):
                problems.append(f"{cluster}/{ns}/apps/{app}: missing ks.yaml consumer")
            listed = any(
                rel(p) == f"kubernetes/apps/{cluster}/{ns}/apps/{app}/ks.yaml"
                for p in active_listed_files(f"kubernetes/apps/{cluster}/{ns}")
            )
            if os.path.isfile(os.path.join(appsdir, "ks.yaml")) and not listed:
                problems.append(
                    f"{cluster}/{ns}/apps/{app}: ks.yaml is not listed in the namespace kustomization; "
                    "a dormant app must not leave a discovered artifact behind (remove the directory)"
                )
        for app, nss in sorted(names.items()):
            if len(nss) > 1:
                problems.append(f"{cluster}: artifact name {app!r} discovered in multiple namespaces {nss}")
    return problems


def check_consumers():
    """KS documents inside apps/<app>/ must match the discovered artifact."""
    problems = []
    for cluster in clusters():
        for f in sorted(glob.glob(os.path.join(REPO, f"kubernetes/apps/{cluster}/*/apps/*/*.yaml"), recursive=True)):
            parts = rel(f).split(os.sep)
            ns, app = parts[3], parts[5]
            for doc in ks_docs(open(f).read()):
                name = (doc.get("metadata") or {}).get("name") or rel(f)
                spec = doc.get("spec") or {}
                src = spec.get("sourceRef") or {}
                path = norm(spec.get("path", "")).replace("${CLUSTER}", cluster)
                if src.get("kind") != "ExternalArtifact":
                    problems.append(
                        f"{cluster}/{name}: Kustomization inside apps/{app}/ must read the "
                        f"ExternalArtifact {app!r}; Git-backed Kustomizations live outside apps/"
                    )
                    continue
                if src.get("name") != app:
                    problems.append(f"{cluster}/{name}: reads artifact {src.get('name')!r} but lives in apps/{app}/")
                allowed = (
                    f"kubernetes/apps/base/{ns}/{app}",
                    f"kubernetes/apps/{cluster}/{ns}/apps/{app}",
                )
                if not (path in allowed or any(path.startswith(a + "/") for a in allowed)):
                    problems.append(f"{cluster}/{name}: spec.path {path} is outside the {app} artifact layout")
                elif not os.path.isdir(os.path.join(REPO, path)):
                    problems.append(f"{cluster}/{name}: spec.path {path} does not exist in the repo")
    return problems


# ---------------------------------------------------------------- inventory-base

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
        if target.startswith("./"):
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
    ap.add_argument("--cluster", action="append", help="limit checks to cluster(s)")
    ap.add_argument("--inventory-base", metavar="REF", help="fail on accidental pruning versus REF's merge-base")
    args = ap.parse_args()

    problems = check_generators()
    if args.cluster:
        problems = [p for p in problems if p.split("/")[0].split(":")[0] in args.cluster]
    if not args.cluster:
        problems += check_apps_dirs() + check_consumers()

    for p in problems:
        print(f"ERROR: {p}")
    counts = []
    for cluster in clusters():
        apps = glob.glob(os.path.join(REPO, f"kubernetes/apps/{cluster}/*/apps/*"))
        counts.append(f"{cluster}={len(apps)}")
    print(f"discovered artifacts: {' '.join(counts)}")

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
