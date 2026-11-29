#!/usr/bin/env python3
"""Validate ArtifactGenerator ExternalArtifact source mappings.

Artifacts are declared in kubernetes/clusters/<cluster>/flux-instance/artifactgenerator.yaml.
Each copies one kubernetes/apps/base/<namespace>/<app> directory plus shared
kubernetes/components/** into an artifact named after the directory. Overlay
Kustomizations may read an artifact only when their spec.path resolves inside
content that the generator's copy rules actually place there.
"""

from __future__ import annotations

import argparse
import glob
import os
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
        """(artifact_name, repo_origin) pairs the generator really produces.

        The matched directory is kubernetes/apps/base/<ns>/<app>; each '/**' copy
        rule says where inside the artifact that subtree lands.
        """
        head = self.pattern[len("@repo/"):] if self.pattern.startswith("@repo/") else self.pattern
        head = head.split("{namespace}")[0]
        for namespace, app, relp in base_dirs():
            if not relp.startswith(head):
                continue
            if relp[len(head):].count("/") != 1:
                continue
            for art in self.artifacts:
                name = expand(art["name"], namespace, app)
                for rule in art["copy"]:
                    src = rule["from"]
                    if src.endswith("/**"):
                        origin = expand(src[:-3], namespace, app)
                        if origin.startswith("@repo/"):
                            origin = origin[len("@repo/"):]
                        yield name, origin

    def match(self, spec_path):
        """Artifact whose copied tree contains spec_path (longest origin wins), else None."""
        best = None
        for name, origin in self.instances():
            if spec_path == origin or spec_path.startswith(origin + "/"):
                if best is None or len(origin) > best[0]:
                    best = (len(origin), name)
        return best[1] if best else None


def load_generators():
    gens = []
    for f in glob.glob(os.path.join(REPO, "kubernetes/clusters/*/flux-instance/artifactgenerator.yaml")):
        cluster = rel(f).split(os.sep)[2]
        for doc in load_docs(f):
            if doc.get("kind") == "ArtifactGenerator":
                gens.append(Generator(cluster, doc))
    return gens


def iter_overlays():
    for f in sorted(glob.glob(os.path.join(REPO, "kubernetes/apps/*/**/*.yaml"), recursive=True)):
        cluster = rel(f).split(os.sep)[2]
        if cluster in ("base", "flux-system") or os.path.basename(f) == "kustomization.yaml":
            continue
        yield cluster, f


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cluster", action="append", help="limit to cluster(s); default all with a generator")
    ap.add_argument("--verbose", action="store_true", help="list overlays still on GitRepository")
    args = ap.parse_args()

    problems = []
    gens = load_generators()
    if not gens:
        print("ERROR: no ArtifactGenerator manifests found")
        return 1
    clusters = sorted({g.cluster for g in gens})
    if args.cluster:
        clusters = [c for c in clusters if c in args.cluster]
    by_cluster = {c: [g for g in gens if g.cluster == c] for c in clusters}

    # 1. Unique artifact names per cluster: source-watcher publishes them in the source's namespace.
    for cluster in clusters:
        owners = {}
        for gen in by_cluster[cluster]:
            for name, _origin in gen.instances():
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

    # 3. Shared components must be copied into every artifact: child Kustomizations mount
    #    kubernetes/components relative to spec.path, resolved against the artifact root.
    for cluster in clusters:
        for gen in by_cluster[cluster]:
            for art in gen.artifacts:
                if not any("kubernetes/components/" in r["to"] for r in art["copy"]):
                    problems.append(f"{cluster}/{gen.name}: artifact {art['name']!r} copies no kubernetes/components tree")

    # 4. Overlay source mapping and path resolution.
    stats = {"ea": 0, "git": 0, "other": 0}
    for cluster, f in iter_overlays():
        for doc in load_docs(f):
            if not isinstance(doc, dict) or doc.get("kind") != "Kustomization":
                continue
            if not str(doc.get("apiVersion", "")).startswith("kustomize.toolkit.fluxcd.io/"):
                continue  # kustomize.config.k8s.io aggregation files are not Flux sources
            meta = doc.get("metadata") or {}
            if "name" not in meta:
                problems.append(f"{f}: Kustomization document without metadata.name")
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
                computed = {g.match(path) for g in by_cluster[cluster]}
                computed = {c for c in computed if c}
                art = src.get("name")
                if not computed:
                    problems.append(f"{cluster}/{name}: spec.path {path} not covered by any ArtifactGenerator pathPattern")
                elif art not in computed:
                    problems.append(f"{cluster}/{name}: artifact {art!r} does not match computed {sorted(computed)}")
                elif not os.path.isdir(os.path.join(REPO, path)):
                    problems.append(f"{cluster}/{name}: spec.path {path} maps to missing repo directory")
            elif src.get("kind") == "GitRepository" and src.get("name") == "flux-system" and path.startswith("kubernetes/apps/base/"):
                stats["git"] += 1
                if args.verbose:
                    print(f"eligible-for-artifact {cluster}/{name} {path}")
            else:
                stats["other"] += 1

    for p in problems:
        print(f"ERROR: {p}")
    print(f"clusters={clusters} overlays: external={stats['ea']} git-flux-system={stats['git']} other={stats['other']}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
