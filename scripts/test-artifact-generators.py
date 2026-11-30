#!/usr/bin/env python3
"""Regression tests for scripts/artifact-generators.py.

Builds a throwaway git repository fixture and runs the validator against
mutations: cluster-segregation and inventory-drift must fail, correct derived
inventories, decommissions and --generate round-trips must pass.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "artifact-generators.py")


def generator_yaml(entries):
    body = "".join(
        """    - name: %s
      originRevision: "@repo"
      copy:
%s        - from: "@repo/kubernetes/components/**"
          to: "@artifact/kubernetes/components/"
""" % (app, "".join(
            f'        - from: "@repo/{o}/**"\n          to: "@artifact/{o}/"\n' for o in origins
        ))
        for app, origins in entries.items()
    )
    return f"""---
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
{body}"""


def ks(name, kind, source, path, depends_on=()):
    deps = "".join(f"  - name: {d}\n" for d in depends_on)
    dep_block = f"  dependsOn:\n{deps}" if deps else ""
    return f"""---
apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata:
  name: {name}
spec:
{dep_block}  interval: 1h
  path: {path}
  sourceRef:
    kind: {kind}
    name: {source}
    namespace: flux-system
"""


AGGREGATION = """---
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - ./alpha.yaml
  - ./gamma.yaml
"""

BASE_ORIGINS = lambda app: [f"kubernetes/apps/base/media/{app}"]

FIXTURE_GENERATOR = generator_yaml({
    "alpha": BASE_ORIGINS("alpha"),
    "gamma": BASE_ORIGINS("gamma"),
    "delta": BASE_ORIGINS("delta") + ["kubernetes/apps/test/media/config"],
})

BASE_FILES = {
    "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml": FIXTURE_GENERATOR,
    "kubernetes/components/namespace/dummy.yaml": "# shared components tree\n",
    "kubernetes/apps/base/media/alpha/helmrelease.yaml": "# alpha app\n",
    "kubernetes/apps/base/media/gamma/helmrelease.yaml": "# gamma app\n",
    "kubernetes/apps/base/media/delta/helmrelease.yaml": "# delta app\n",
    "kubernetes/apps/base/media/ghost/helmrelease.yaml": "# undeployed app\n",
    "kubernetes/apps/test/media/kustomization.yaml": AGGREGATION,
    "kubernetes/apps/test/media/config/kustomization.yaml": "# cluster-local delta config\n",
    "kubernetes/apps/test/media/alpha.yaml": ks("alpha", "GitRepository", "flux-system", "./kubernetes/apps/base/media/alpha"),
    "kubernetes/apps/test/media/gamma.yaml": ks("gamma", "ExternalArtifact", "gamma", "./kubernetes/apps/base/media/gamma"),
    "kubernetes/apps/test/media/delta.yaml": ks("delta", "ExternalArtifact", "delta", "./kubernetes/apps/base/media/delta"),
    "kubernetes/apps/test/media/delta-config.yaml": ks("delta-config", "ExternalArtifact", "delta", "./kubernetes/apps/${CLUSTER}/media/config", depends_on=("delta",)),
}


def git(repo, *args, check=True):
    return subprocess.run(["git", *args], cwd=repo, check=check, capture_output=True, text=True)


def write(repo, path, content):
    full = os.path.join(repo, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w") as fh:
        fh.write(content)


def build_fixture():
    repo = tempfile.mkdtemp(prefix="ag-test-")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "test")
    os.makedirs(os.path.join(repo, "scripts"))
    shutil.copy(SCRIPT, os.path.join(repo, "scripts", "artifact-generators.py"))
    for path, content in BASE_FILES.items():
        write(repo, path, content)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    return repo


def run(repo, *extra):
    result = subprocess.run(
        [sys.executable, os.path.join(repo, "scripts", "artifact-generators.py"), *extra],
        cwd=repo, capture_output=True, text=True,
    )
    return result.returncode, result.stdout + result.stderr


CASES = []


def case(fn):
    CASES.append(fn)
    return fn


@case
def clean_tree(repo):
    """Positive: derived static inventory matching consumers passes."""
    code, out = run(repo)
    return code == 0 and "test=3" in out, out


@case
def extra_artifact_not_consumed(repo):
    """Negative: cluster generates an artifact it does not deploy (segregation violation)."""
    write(repo, "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml", generator_yaml({"alpha": BASE_ORIGINS("alpha"), "gamma": BASE_ORIGINS("gamma"), "ghost": BASE_ORIGINS("ghost")}))
    code, out = run(repo)
    return code == 1 and "'ghost' is generated but no consumer overlay" in out, out


@case
def missing_artifact_for_consumer(repo):
    """Negative: consumer deploys an app the generator does not declare."""
    write(repo, "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml", generator_yaml({"alpha": BASE_ORIGINS("alpha")}))
    code, out = run(repo)
    return code == 1 and "declares no artifact 'gamma'" in out, out


@case
def pathpattern_rejected(repo):
    """Negative: pathPattern enumeration is rejected in favour of the derived inventory."""
    write(repo, "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml", """---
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
  pathPattern: "@repo/kubernetes/apps/base/{namespace}/{app}"
  artifacts:
    - name: "{app}"
      copy:
        - from: "@repo/kubernetes/apps/base/{namespace}/{app}/**"
          to: "@artifact/kubernetes/apps/base/{namespace}/{app}/"
        - from: "@repo/kubernetes/components/**"
          to: "@artifact/kubernetes/components/"
""")
    code, out = run(repo)
    return code == 1 and "pathPattern" in out, out


@case
def wrong_copy_source(repo):
    """Negative: artifact copying a base dir different from the consumer's app fails."""
    t = open(os.path.join(repo, "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml")).read()
    write(repo, "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml", t.replace("base/media/gamma/**", "base/media/ghost/**").replace("to: \"@artifact/kubernetes/apps/base/media/gamma/\"", "to: \"@artifact/kubernetes/apps/base/media/gamma/\""))
    code, out = run(repo)
    return code == 1 and "copies ['kubernetes/apps/base/media/ghost'], expected ['kubernetes/apps/base/media/gamma']" in out, out


@case
def generate_roundtrip(repo):
    """Positive: --generate rewrites the inventory from consumers and is idempotent."""
    write(repo, "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml", generator_yaml({"alpha": BASE_ORIGINS("alpha")}))
    code, out = run(repo)
    assert code == 1, out
    code, out = run(repo, "--generate")
    if code != 0:
        return False, out
    code, out = run(repo)
    if code != 0:
        return False, out
    first = open(os.path.join(repo, "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml")).read()
    run(repo, "--generate")
    second = open(os.path.join(repo, "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml")).read()
    return "name: gamma" in first and first == second, out


@case
def dropped_entry_target_exists(repo):
    """Negative: resource entry removed while the overlay file remains (accidental pruning)."""
    p = "kubernetes/apps/test/media/kustomization.yaml"
    with open(os.path.join(repo, p)) as fh:
        text = fh.read().replace("  - ./alpha.yaml\n", "")
    write(repo, p, text)
    code, out = run(repo, "--inventory-base", "main")
    return code == 1 and "dropped resource entry './alpha.yaml'" in out and "still exists" in out, out


@case
def decommission_entry_overlay_and_base_removed(repo):
    """Positive: intentional decommission — entry, overlay and base directory all removed."""
    p = "kubernetes/apps/test/media/kustomization.yaml"
    with open(os.path.join(repo, p)) as fh:
        text = fh.read().replace("  - ./alpha.yaml\n", "")
    write(repo, p, text)
    os.remove(os.path.join(repo, "kubernetes/apps/test/media/alpha.yaml"))
    shutil.rmtree(os.path.join(repo, "kubernetes/apps/base/media/alpha"))
    code, out = run(repo, "--generate")  # decommission includes regenerating the inventory
    if code != 0:
        return False, out
    code, out = run(repo, "--inventory-base", "main")
    return code == 0 and "note: Flux Kustomization test/alpha decommissioned" in out and "generated but no consumer" not in out, out


@case
def ks_gone_base_dir_remains(repo):
    """Negative: overlay and entry removed but the base app directory remains (stale-tree overwrite)."""
    p = "kubernetes/apps/test/media/kustomization.yaml"
    with open(os.path.join(repo, p)) as fh:
        text = fh.read().replace("  - ./alpha.yaml\n", "")
    write(repo, p, text)
    os.remove(os.path.join(repo, "kubernetes/apps/test/media/alpha.yaml"))
    code, out = run(repo, "--inventory-base", "main")
    return code == 1 and "disappeared but its spec.path kubernetes/apps/base/media/alpha still exists" in out, out


@case
def wrong_copy_destination(repo):
    """Negative: artifact copy destination not matching the EA consumer spec.path fails mapping."""
    t = open(os.path.join(repo, "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml")).read()
    write(repo, "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml", t.replace('to: "@artifact/kubernetes/apps/base/media/gamma/"', 'to: "@artifact/renamed/media/gamma/"'))
    code, out = run(repo)
    return code == 1 and "not inside any artifact copy destination" in out, out


@case
def wrong_artifact_name(repo):
    """Negative: EA consumer reading a mismatched artifact name fails mapping."""
    p = "kubernetes/apps/test/media/gamma.yaml"
    with open(os.path.join(repo, p)) as fh:
        text = fh.read().replace("kind: ExternalArtifact\n    name: gamma", "kind: ExternalArtifact\n    name: wrong")
    write(repo, p, text)
    code, out = run(repo)
    return code == 1 and "does not match computed" in out, out


@case
def missing_components_copy(repo):
    """Negative: an artifact omitting the shared components copy fails."""
    t = open(os.path.join(repo, "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml")).read()
    write(repo, "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml", t.replace(
        """        - from: "@repo/kubernetes/components/**"
          to: "@artifact/kubernetes/components/"
""", "", 1))
    code, out = run(repo)
    return code == 1 and "omits the shared kubernetes/components/** copy" in out, out


@case
def ea_app_decommissioned(repo):
    """Positive: an ExternalArtifact-backed app decommissioned entirely passes."""
    p = "kubernetes/apps/test/media/kustomization.yaml"
    with open(os.path.join(repo, p)) as fh:
        text = fh.read().replace("  - ./gamma.yaml\n", "")
    write(repo, p, text)
    os.remove(os.path.join(repo, "kubernetes/apps/test/media/gamma.yaml"))
    shutil.rmtree(os.path.join(repo, "kubernetes/apps/base/media/gamma"))
    code, out = run(repo, "--generate")  # decommission includes regenerating the inventory
    if code != 0:
        return False, out
    code, out = run(repo, "--inventory-base", "main")
    return code == 0 and "note: Flux Kustomization test/gamma decommissioned" in out and "generated but no consumer" not in out, out


@case
def cluster_local_origin_missing(repo):
    """Negative: artifact missing its cluster-local config directory copy fails."""
    write(repo, "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml", generator_yaml({
        "alpha": BASE_ORIGINS("alpha"),
        "gamma": BASE_ORIGINS("gamma"),
        "delta": BASE_ORIGINS("delta"),
    }))
    code, out = run(repo)
    return code == 1 and "delta' copies" in out and "kubernetes/apps/test/media/config" in out, out


@case
def cluster_local_without_depends_on(repo):
    """Negative: cluster-local config Kustomization without an artifact-backed dependsOn fails attribution."""
    p = "kubernetes/apps/test/media/delta-config.yaml"
    write(repo, p, ks("delta-config", "ExternalArtifact", "delta", "./kubernetes/apps/${CLUSTER}/media/config"))
    code, out = run(repo)
    return code == 1 and "must name exactly one artifact-backed Kustomization" in out, out


@case
def cluster_local_conflicting_depends_on(repo):
    """Negative: cluster-local config Kustomization spanning two artifacts fails attribution."""
    p = "kubernetes/apps/test/media/delta-config.yaml"
    write(repo, p, ks("delta-config", "ExternalArtifact", "delta", "./kubernetes/apps/${CLUSTER}/media/config", depends_on=("delta", "gamma")))
    code, out = run(repo)
    return code == 1 and "must name exactly one artifact-backed Kustomization" in out, out


def main():
    failed = 0
    for fn in CASES:
        repo = build_fixture()
        try:
            ok, out = fn(repo)
        except Exception as exc:  # noqa: BLE001
            ok, out = False, f"exception: {exc}"
        status = "PASS" if ok else "FAIL"
        print(f"{status}: {fn.__name__} — {(fn.__doc__ or '').strip()}")
        if not ok:
            print(out)
            failed += 1
        shutil.rmtree(repo, ignore_errors=True)
    print(f"{len(CASES) - failed}/{len(CASES)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
