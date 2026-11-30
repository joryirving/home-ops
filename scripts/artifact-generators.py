#!/usr/bin/env python3
"""Validate and generate per-cluster ArtifactGenerator inventories.

Consumers define the inventory: every Flux Kustomization under
kubernetes/apps/<cluster>/ makes its resolved spec.path's app directory an
artifact member, whether the overlay currently reads the GitRepository or the
ExternalArtifact. Base directories kubernetes/apps/base/<ns>/<app> define
artifacts; a cluster-local ${CLUSTER} config directory (cilium networking,
tuppr upgrades, multus networks, tofu terraforms) joins the artifact named by
its single dependsOn, so config and app keep one source and Flux revision
ordering. Each cluster's ArtifactGenerator must declare exactly those
artifacts — never the whole base tree — so a cluster never publishes
artifacts it does not deploy. The generator spec is derived state: edit
overlays, then regenerate; CI fails on any drift.

Deliberately Git-backed (never artifact inventory members): the flux-operator
bootstrap overlay (it manages FluxInstance and source-watcher itself;
flux-instance, cluster-apps and the root flux-system Kustomization live
outside kubernetes/apps/base/ anyway), and external sources (e.g.
GitRepository/fenrir CRDs).

Every artifact copies shared kubernetes/components/** because child Flux
Kustomizations mount them via relative paths inside the artifact; a
shared-component change therefore invalidates that cluster's artifacts at
once — accepted cost of the shared tree.

Checks (default):
  - inventory equality per cluster (missing/extra artifacts, wrong copy source)
  - every artifact copies shared kubernetes/components/** (child Kustomizations
    mount them relative to spec.path inside the artifact)
  - static artifact entries only: pathPattern enumerates the whole matched
    subtree and cannot express per-cluster segregation
  - EA consumers resolve through copy destinations to the right artifact
  - base-directory basenames unique across namespaces
  - --inventory-base REF: accidental pruning detection (dropped resource
    entries / disappeared Kustomizations whose spec.path still exists fail;
    complete decommissions pass as notes)

Usage:
  python3 scripts/artifact-generators.py [--cluster C] [--inventory-base REF] [--generate]
"""

from __future__ import annotations

import argparse
import glob
import os
import subprocess
import sys

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE_HEAD = "kubernetes/apps/base/"
COMPONENTS = "kubernetes/components/"
GENERATOR_GLOB = "kubernetes/clusters/*/flux-instance/artifactgenerator.yaml"

HEADER = """---
# yaml-language-server: $schema=https://k8s-schemas.home-operations.com/source.extensions.fluxcd.io/artifactgenerator_v1beta1.json
# Derived from the cluster's consumer Kustomizations by scripts/artifact-generators.py --generate.
# Do not edit by hand: CI regenerates and fails on drift. Only apps deployed by this
# cluster are listed; kubernetes/base flux-system overlays stay on the GitRepository.
apiVersion: source.extensions.fluxcd.io/v1beta1
kind: ArtifactGenerator
metadata:
  name: apps
spec:
  sources:
    - alias: repo
      kind: GitRepository
      name: flux-system
      namespace: flux-system
  artifacts:
"""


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
    out = []
    for d in sorted(glob.glob(os.path.join(REPO, "kubernetes/apps/base/*/*/"))):
        relp = rel(d.rstrip("/"))
        out.append((relp.split(os.sep)[3], relp.split(os.sep)[4], relp))
    return out


def cluster_dirs():
    return sorted(
        rel(d).split(os.sep)[2]
        for d in glob.glob(os.path.join(REPO, "kubernetes/clusters/*/"))
    )


class Generator:
    """A static-inventory ArtifactGenerator (pathPattern is rejected)."""

    def __init__(self, cluster, doc):
        self.cluster = cluster
        self.name = doc["metadata"]["name"]
        self.doc = doc
        self.pattern = doc["spec"].get("pathPattern")
        self.artifacts = doc["spec"].get("artifacts") or []

    def entries(self):
        """{artifact_name: {copy origin repo paths}}."""
        out = {}
        for art in self.artifacts:
            name = art.get("name", "")
            if "{" in name or "}" in name:
                continue
            out.setdefault(name, set()).update(
                strip_alias(rule["from"][:-3])
                for rule in art.get("copy") or []
                if str(rule.get("from", "")).endswith("/**")
            )
        return out

    def missing_components(self):
        """Artifact entries lacking the shared kubernetes/components copy."""
        out = []
        for art in self.artifacts:
            name = art.get("name", "")
            if "{" in name or "}" in name:
                continue
            if not any(
                strip_alias(str(rule.get("from", ""))) == COMPONENTS + "**"
                and strip_alias(str(rule.get("to", "")).rstrip("/")) == COMPONENTS.rstrip("/")
                for rule in art.get("copy") or []
            ):
                out.append(name)
        return out

    def dest_map(self):
        """[(artifact, dest_prefix, origin_prefix)] from copy rules."""
        for art in self.artifacts:
            name = art.get("name", "")
            for rule in art.get("copy") or []:
                src, to = str(rule.get("from", "")), str(rule.get("to", ""))
                if src.endswith("/**") and to:
                    yield name, strip_alias(to.rstrip("/")), strip_alias(src[:-3])

    def match(self, spec_path):
        """(artifact, repo_path) whose destination covers spec.path; longest wins."""
        best = None
        for name, dest, origin in self.dest_map():
            if spec_path == dest or spec_path.startswith(dest + "/"):
                if best is None or len(dest) > best[0]:
                    best = (len(dest), name, origin + spec_path[len(dest):])
        return (best[1], best[2]) if best else (None, None)


def load_generators():
    gens = []
    for f in glob.glob(os.path.join(REPO, GENERATOR_GLOB)):
        cluster = rel(f).split(os.sep)[2]
        for doc in load_docs(f):
            if doc.get("kind") == "ArtifactGenerator":
                gens.append(Generator(cluster, doc))
    return gens


def iter_overlays():
    for f in sorted(glob.glob(os.path.join(REPO, "kubernetes/apps/*/**/*.yaml"), recursive=True)):
        rp = rel(f)
        cluster = rp.split(os.sep)[2]
        if cluster in ("base", "flux-system") or os.path.basename(f) == "kustomization.yaml":
            continue
        yield cluster, f


def resolve_base_dir(path):
    """Nearest level-2 base ancestor of a repo path, or None."""
    if not path.startswith(BASE_HEAD):
        return None
    p = path
    while p and p != BASE_HEAD.rstrip("/"):
        if p.count("/") == 4:
            return p
        p = p.rsplit("/", 1)[0]
    return None


def resolve_cluster_dir(cluster, path):
    """Nearest kubernetes/apps/<cluster>/<ns>/<dir> ancestor of a repo path, or None."""
    head = f"kubernetes/apps/{cluster}/"
    if not path.startswith(head):
        return None
    p = path
    while p and p != head.rstrip("/"):
        if p.count("/") == 4:
            return p
        p = p.rsplit("/", 1)[0]
    return None


# Bootstrap recovery surface: flux-operator manages FluxInstance and therefore
# source-watcher itself, so it must keep reading Git. The root flux-system,
# cluster-apps and flux-instance Kustomizations live outside kubernetes/apps/
# base directories and are Git-backed by construction.
GIT_RECOVERY = {"kubernetes/apps/base/flux-system/flux-operator"}


def ks_spec_docs(path):
    for doc in load_docs(path):
        if not isinstance(doc, dict) or doc.get("kind") != "Kustomization":
            continue
        if not str(doc.get("apiVersion", "")).startswith("kustomize.toolkit.fluxcd.io/"):
            continue
        yield doc


def consumer_inventory():
    """({cluster: {artifact: {origins}}}, problems) from consumer overlays.

    Source kind is irrelevant: migrating a consumer is a sourceRef flip that
    must not change the derived inventory. Cluster-local ${CLUSTER} config
    directories join the artifact their single dependsOn resolves to.
    """
    dirs = {d for _ns, _app, d in base_dirs()}
    inv, ks_art, local, problems = {}, {}, {}, []
    for cluster, f in iter_overlays():
        for doc in ks_spec_docs(f):
            spec = doc.get("spec") or {}
            src = spec.get("sourceRef") or {}
            if src.get("kind") not in ("ExternalArtifact", "GitRepository"):
                continue
            if src.get("kind") == "GitRepository" and src.get("name") != "flux-system":
                continue
            path = norm(spec.get("path", "")).replace("${CLUSTER}", cluster)
            name = (doc.get("metadata") or {}).get("name") or rel(f)
            base = resolve_base_dir(path)
            if base is not None and base in dirs:
                if base in GIT_RECOVERY:
                    continue
                app = base.split("/")[4]
                inv.setdefault(cluster, {}).setdefault(app, set()).add(base)
                ks_art.setdefault(cluster, {})[name] = app
                continue
            cdir = resolve_cluster_dir(cluster, path)
            if cdir is not None:
                deps = [d.get("name") for d in spec.get("dependsOn") or []]
                local.setdefault(cluster, []).append((name, path, cdir, deps))
    for cluster, items in local.items():
        for name, path, cdir, deps in items:
            arts = {ks_art.get(cluster, {}).get(d) for d in deps}
            if len(arts) != 1 or None in arts:
                problems.append(
                    f"{cluster}/{name}: spec.path {path} is cluster-local configuration but its "
                    f"dependsOn {deps} must name exactly one artifact-backed Kustomization"
                )
                continue
            artifact = arts.pop()
            member = cdir if os.path.isdir(os.path.join(REPO, cdir)) else None
            if member is None:
                problems.append(f"{cluster}/{name}: spec.path {path} resolves to missing directory {cdir}")
                continue
            inv.setdefault(cluster, {}).setdefault(artifact, set()).add(member)
            ks_art.setdefault(cluster, {})[name] = artifact
    return inv, problems


def render_generator(cluster, inventory):
    lines = [HEADER]
    for app in sorted(inventory):
        lines.append(f"    - name: {app}\n")
        lines.append('      originRevision: "@repo"\n')
        lines.append("      copy:\n")
        for base in sorted(inventory[app]):
            lines.append(f'        - from: "@repo/{base}/**"\n')
            lines.append(f'          to: "@artifact/{base}/"\n')
        lines.append(f'        - from: "@repo/{COMPONENTS}**"\n')
        lines.append(f'          to: "@artifact/{COMPONENTS}"\n')
    return "".join(lines)


def check_generators(gens, consumers):
    problems = []
    for cluster in sorted({g.cluster for g in gens} | set(consumers)):
        cluster_gens = [g for g in gens if g.cluster == cluster]
        if not cluster_gens and consumers.get(cluster):
            problems.append(f"{cluster}: consumers require artifacts but no ArtifactGenerator exists")
            continue
        committed = {}
        for gen in cluster_gens:
            if gen.pattern:
                problems.append(
                    f"{cluster}/{gen.name}: spec.pathPattern enumerates the whole matched subtree and "
                    "generates artifacts this cluster may not consume; replace with the derived static inventory"
                )
                continue
            for name, origins in gen.entries().items():
                if name in committed:
                    problems.append(f"{cluster}: artifact {name!r} produced by multiple generators")
                committed[name] = origins
            for name in gen.missing_components():
                problems.append(
                    f"{cluster}: artifact {name!r} omits the shared {COMPONENTS}** copy "
                    "required by child Kustomizations mounting components relative to spec.path"
                )
        derived = consumers.get(cluster, {})
        for name in sorted(set(committed) - set(derived)):
            problems.append(f"{cluster}: artifact {name!r} is generated but no consumer overlay under kubernetes/apps/{cluster}/ deploys it (cluster segregation violation)")
        for name in sorted(set(derived) - set(committed)):
            problems.append(f"{cluster}: consumer deploys {sorted(derived[name])} but generator declares no artifact {name!r}")
        for name in sorted(set(committed) & set(derived)):
            want = set(derived[name])
            got = {o for o in committed[name] if o.startswith("kubernetes/apps/")}
            if got != want:
                problems.append(f"{cluster}: artifact {name!r} copies {sorted(got)}, expected {sorted(want)}")
    return problems


def check_mappings(gens):
    """EA consumers must resolve through copy destinations to the right artifact."""
    problems = []
    by_cluster = {}
    for g in gens:
        by_cluster.setdefault(g.cluster, []).append(g)
    for cluster, f in iter_overlays():
        for doc in ks_spec_docs(f):
            meta = doc.get("metadata") or {}
            name = meta.get("name") or rel(f)
            spec = doc.get("spec") or {}
            src = spec.get("sourceRef") or {}
            path = norm(spec.get("path", "")).replace("${CLUSTER}", cluster)
            if src.get("kind") != "ExternalArtifact":
                continue
            computed = {}
            for g in by_cluster.get(cluster, []):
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
    return problems


def check_base_uniqueness():
    problems = []
    seen = {}
    for namespace, app, relp in base_dirs():
        seen.setdefault(app, []).append(relp)
    for app, paths in sorted(seen.items()):
        if len(paths) > 1:
            problems.append(f"artifact name {app!r} ambiguous across {paths}")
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
    ks, entries = set(), set()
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
    return ks, entries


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
    wt_ks, wt_entries = worktree_inventory()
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
    return failed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cluster", action="append", help="limit checks to cluster(s)")
    ap.add_argument("--inventory-base", metavar="REF", help="fail on accidental pruning versus REF's merge-base")
    ap.add_argument("--generate", action="store_true", help="rewrite generator files from the derived inventory and exit")
    args = ap.parse_args()

    consumers, attribution = consumer_inventory()
    if args.cluster:
        consumers = {c: v for c, v in consumers.items() if c in args.cluster}
    for p in attribution:
        print(f"ERROR: {p}")
    if attribution:
        return 1  # ambiguous membership: refuse to validate or generate on a partial inventory

    if args.generate:
        for cluster, inventory in sorted(consumers.items()):
            path = os.path.join(REPO, GENERATOR_GLOB.replace("*", cluster))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write(render_generator(cluster, inventory))
            print(f"wrote {rel(path)}: {len(inventory)} artifacts")
        return 0

    problems = check_base_uniqueness()
    gens = [g for g in load_generators() if not args.cluster or g.cluster in args.cluster]
    problems += check_generators(gens, consumers)
    problems += check_mappings(gens)
    for p in problems:
        print(f"ERROR: {p}")
    counts = " ".join(f"{c}={len(consumers.get(c, {}))}" for c in sorted(set(consumers) | {g.cluster for g in gens}))
    print(f"inventory: {counts}")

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
