#!/usr/bin/env python3
"""Validate ArtifactGenerator ExternalArtifact source mappings.

Artifacts are declared in kubernetes/clusters/<cluster>/flux-instance/artifactgenerator.yaml.
Each copies one kubernetes/apps/base/<namespace>/<app> directory plus shared
kubernetes/components/** into an artifact named after the directory. Overlay
Kustomizations may read an artifact only when their spec.path resolves inside
the copy rules' destination (@artifact/...) — which is what Flux mounts — and
the mapped source (@repo/...) must exist on Git.

--inventory-base <git-ref> compares Flux Kustomizations and kustomize resource
entries against the branch merge base. A resource entry dropped while its
target still exists fails (accidental pruning), and a Flux Kustomization that
disappeared while its spec.path directory still exists also fails (stale-tree
overwrite). A Kustomization whose spec.path directory is gone too is treated
as an intentional decommission and reported as a note.

Note: shared components (kubernetes/components/**) are copied into every
artifact because child Kustomizations mount them via relative paths inside the
artifact. A shared-component change therefore invalidates and republishes all
artifacts at once; that churn is an accepted cost of the shared tree, not a
mapping error.
"""

from __future__ import annotations

import argparse
import glob
import os
import subprocess
import sys

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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


def strip_alias(path):
    for alias in ("@repo/", "@artifact/"):
        if path.startswith(alias):
            return path[len(alias):]
    return path


def base_dirs():
    """[(namespace, app, repo_rel)] for every level-2 kubernetes/apps/base directory."""
    out = []
    for d in sorted(glob.glob(os.path.join(REPO, "kubernetes/apps/base/*/*/"))):
        relp = rel(d.rstrip("/"))
        namespace, app = relp.split(os.sep)[3:5]
        out.append((namespace, app, relp))
    return out


def expand(template, namespace, app):
    return template.replace("{namespace}", namespace).replace("{app}", app)


class Generator:
    def __init__(self, cluster, doc):
        self.cluster = cluster
        self.name = doc["metadata"]["name"]
        self.sources = {(s["kind"], s["name"]) for s in doc["spec"]["sources"]}
        self.pattern = doc["spec"]["pathPattern"]
        self.artifacts = doc["spec"]["artifacts"]

    def instances(self):
        """[(artifact_name, dest_prefix, src_prefix)] produced by this generator.

        dest_prefix is a path inside the artifact (what spec.path resolves against);
        src_prefix is the matching repository path.
        """
        head = strip_alias(self.pattern.split("{namespace}")[0])
        for namespace, app, relp in base_dirs():
            if not relp.startswith(head):
                continue
            if relp[len(head):].count("/") != 1:
                continue
            for art in self.artifacts:
                name = expand(art["name"], namespace, app)
                for rule in art["copy"]:
                    src, to = rule.get("from", ""), rule.get("to", "")
                    if not src.endswith("/**") or not to:
                        continue
                    yield (
                        name,
                        expand(strip_alias(to.rstrip("/")), namespace, app),
                        expand(strip_alias(src[:-3]), namespace, app),
                    )

    def match(self, spec_path):
        """(artifact_name, repo_path) whose destination covers spec.path (longest dest wins)."""
        best = None
        for name, dest, src in self.instances():
            if spec_path == dest or spec_path.startswith(dest + "/"):
                if best is None or len(dest) > best[0]:
                    repo_path = src + spec_path[len(dest):]
                    best = (len(dest), name, repo_path)
        return (best[1], best[2]) if best else (None, None)


def load_generators():
    gens = []
    for f in glob.glob(os.path.join(REPO, "kubernetes/clusters/*/flux-instance/artifactgenerator.yaml")):
        cluster = rel(f).split(os.sep)[2]
        for doc in load_docs(f):
            if doc.get("kind") == "ArtifactGenerator":
                gens.append(Generator(cluster, doc))
    return gens


def iter_overlay_files():
    for f in sorted(glob.glob(os.path.join(REPO, "kubernetes/apps/*/**/*.yaml"), recursive=True)):
        cluster = rel(f).split(os.sep)[2]
        if cluster in ("base", "flux-system") or os.path.basename(f) == "kustomization.yaml":
            continue
        yield cluster, f


def flux_ks_docs(fh):
    try:
        docs = list(yaml.safe_load_all(fh))
    except yaml.YAMLError:
        return
    for d in docs:
        if isinstance(d, dict) and d.get("kind") == "Kustomization" and str(d.get("apiVersion", "")).startswith("kustomize.toolkit.fluxcd.io/"):
            yield d


def ks_cluster(path):
    # kubernetes/apps/<cluster>/... or kubernetes/clusters/<cluster>/...
    parts = path.split("/")
    return parts[2] if len(parts) > 2 else "?"


def kustomize_entries(text):
    """Deployment-listing entries: kustomize resources plus Flux KS spec.path values."""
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
    ks, entries, paths = set(), set(), {}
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
    """True when the KS spec.path directory still exists in the worktree.

    ${CLUSTER}-templated paths resolve against the KS's own cluster directory;
    ExternalArtifact paths share the repo layout, so a repo check is meaningful.
    """
    if not spec_path:
        return False
    return os.path.isdir(os.path.join(REPO, norm(spec_path.replace("${CLUSTER}", cluster))))


def validate(cluster_filter=None, verbose=False):
    problems = []
    gens = load_generators()
    if not gens:
        return ["ERROR: no ArtifactGenerator manifests found"], {"ea": 0, "git": 0, "other": 0}, []
    clusters = sorted({g.cluster for g in gens})
    if cluster_filter:
        clusters = [c for c in clusters if c in cluster_filter]
    by_cluster = {c: [g for g in gens if g.cluster == c] for c in clusters}

    # 1. Unique artifact names per cluster: source-watcher publishes them in the source's namespace.
    for cluster in clusters:
        owners = {}
        for gen in by_cluster[cluster]:
            for name, _dest, _src in gen.instances():
                owners.setdefault(name, set()).add(gen.name)
        for name, gen_names in sorted(owners.items()):
            if len(gen_names) > 1:
                problems.append(f"{cluster}: artifact {name!r} produced by multiple generators {sorted(gen_names)}")

    # 2. Base directory basenames must be unique across namespaces (artifacts are named after them).
    seen = {}
    for namespace, app, relp in base_dirs():
        seen.setdefault(app, []).append(relp)
    for app, paths in sorted(seen.items()):
        if len(paths) > 1:
            problems.append(f"artifact name {app!r} ambiguous across {paths}")

    # 3. Shared components must be copied into every artifact: child Kustomizations
    #    (e.g. toolhive-config) mount kubernetes/components relative to spec.path,
    #    resolved against the artifact root. Shared-component changes therefore
    #    invalidate every artifact; that is accepted cost of the shared tree.
    for cluster in clusters:
        for gen in by_cluster[cluster]:
            for art in gen.artifacts:
                if not any("kubernetes/components/" in r["to"] for r in art["copy"]):
                    problems.append(f"{cluster}/{gen.name}: artifact {art['name']!r} copies no kubernetes/components tree")

    # 4. Overlay mapping via copy DESTINATIONS: spec.path is resolved inside the artifact.
    stats = {"ea": 0, "git": 0, "other": 0}
    for cluster, f in iter_overlay_files():
        for doc in load_docs(f):
            if not isinstance(doc, dict) or doc.get("kind") != "Kustomization":
                continue
            if not str(doc.get("apiVersion", "")).startswith("kustomize.toolkit.fluxcd.io/"):
                continue  # kustomize.config.k8s.io aggregation files are not Flux sources
            meta = doc.get("metadata") or {}
            if "name" not in meta:
                problems.append(f"{rel(f)}: Kustomization document without metadata.name")
                continue
            name = meta["name"]
            spec = doc.get("spec") or {}
            src = spec.get("sourceRef") or {}
            path = norm(spec.get("path", ""))
            if src.get("kind") == "ExternalArtifact":
                stats["ea"] += 1
                if cluster not in by_cluster:
                    problems.append(f"{cluster}/{name}: ExternalArtifact source but cluster has no ArtifactGenerator")
                    continue
                computed = {}
                for g in by_cluster[cluster]:
                    art, repo_path = g.match(path)
                    if art:
                        computed[art] = repo_path
                art = src.get("name")
                if not computed:
                    problems.append(f"{cluster}/{name}: spec.path {path} is not inside any artifact copy destination")
                elif art not in computed:
                    problems.append(f"{cluster}/{name}: artifact {art!r} does not match computed {sorted(computed)}")
                elif not os.path.isdir(os.path.join(REPO, computed[art])):
                    problems.append(f"{cluster}/{name}: spec.path {path} maps to missing repo directory {computed[art]}")
            elif src.get("kind") == "GitRepository" and src.get("name") == "flux-system" and path.startswith("kubernetes/apps/base/"):
                stats["git"] += 1
                if verbose:
                    print(f"eligible-for-artifact {cluster}/{name} {path}")
            else:
                stats["other"] += 1
    return problems, stats, clusters


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cluster", action="append", help="limit to cluster(s); default all with a generator")
    ap.add_argument("--verbose", action="store_true", help="list overlays still on GitRepository")
    ap.add_argument("--inventory-base", metavar="REF", help="fail when Flux Kustomizations in REF are missing from the worktree")
    args = ap.parse_args()
    problems, stats, clusters = validate(args.cluster, args.verbose)
    for p in problems:
        print(f"ERROR: {p}")
    print(f"clusters={clusters} overlays: external={stats['ea']} git-flux-system={stats['git']} other={stats['other']}")

    if args.inventory_base:
        base = subprocess.run(["git", "rev-parse", "--verify", args.inventory_base], cwd=REPO, capture_output=True, text=True)
        if base.returncode != 0:
            print(f"ERROR: inventory base {args.inventory_base!r} is not a valid git ref")
            return 1
        mb = subprocess.run(["git", "merge-base", "HEAD", base.stdout.strip()], cwd=REPO, capture_output=True, text=True)
        if mb.returncode == 0:
            base_ref = mb.stdout.strip()  # only judge changes this branch actually made
        else:
            base_ref = base.stdout.strip()
        base_ks, base_entries, base_paths = ref_inventory(base_ref)
        wt_ks, wt_entries, _wt_paths = worktree_inventory()
        failed = False
        for cluster, name in sorted(base_ks - wt_ks):
            target = base_paths.get((cluster, name))
            if ks_target_present(cluster, target):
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
        if failed:
            return 1
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
