#!/usr/bin/env python3
"""Regression tests for scripts/artifact-generators.py.

Builds a throwaway git repository fixture on the directory-discovered layout
(kubernetes/apps/<cluster>/<ns>/apps/<app>/ks.yaml + canonical pathPattern
ArtifactGenerator) and runs the validator against mutations: the add/remove
flows must pass without generator edits, and every invariant the discovery
template depends on must fail when violated.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "artifact-generators.py")

def generator_for(cluster):
    return GENERATOR.replace("apps/test/", f"apps/{cluster}/")


GENERATOR = """---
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
  pathPattern: "@repo/kubernetes/apps/test/{namespace}/apps/{app}"
  artifacts:
    - name: "{app}"
      originRevision: "@repo"
      copy:
        - from: "@repo/kubernetes/apps/test/{namespace}/apps/{app}/**"
          to: "@artifact/kubernetes/apps/test/{namespace}/apps/{app}/"
        - from: "@repo/kubernetes/apps/base/{namespace}/{app}/**"
          to: "@artifact/kubernetes/apps/base/{namespace}/{app}/"
          optional: true
        - from: "@repo/kubernetes/components/**"
          to: "@artifact/kubernetes/components/"
"""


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


def app_ks(app, ns="media", path=None):
    return ks(app, "ExternalArtifact", app, path or f"./kubernetes/apps/base/{ns}/{app}")


NS_KUSTOMIZE = """---
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - ./apps/alpha/ks.yaml
  - ./apps/gamma/ks.yaml
  - ./apps/delta/ks.yaml
"""

DELTA = (
    app_ks("delta")
    + """---
apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata:
  name: delta-config
spec:
  interval: 1h
  dependsOn:
    - name: delta
  path: ./kubernetes/apps/test/media/apps/delta/config
  sourceRef:
    kind: ExternalArtifact
    name: delta
    namespace: flux-system
"""
)

BASE_FILES = {
    "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml": GENERATOR,
    "kubernetes/components/namespace/dummy.yaml": "# shared components tree\n",
    "kubernetes/apps/base/media/alpha/helmrelease.yaml": "# alpha app\n",
    "kubernetes/apps/base/media/gamma/helmrelease.yaml": "# gamma app\n",
    "kubernetes/apps/base/media/delta/helmrelease.yaml": "# delta app\n",
    "kubernetes/apps/base/media/ghost/helmrelease.yaml": "# undeployed app\n",
    "kubernetes/apps/test/media/kustomization.yaml": NS_KUSTOMIZE,
    "kubernetes/apps/test/media/apps/alpha/ks.yaml": app_ks("alpha"),
    "kubernetes/apps/test/media/apps/gamma/ks.yaml": app_ks("gamma"),
    "kubernetes/apps/test/media/apps/delta/ks.yaml": DELTA,
    "kubernetes/apps/test/media/apps/delta/config/kustomization.yaml": "# cluster-local delta config\n",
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
    """Positive: canonical generator plus discovered apps directories passes."""
    code, out = run(repo)
    return code == 0 and "test=3" in out, out


@case
def add_app_without_generator_edit(repo):
    """Positive: a new apps directory with base pair is discovered with no generator edit."""
    write(repo, "kubernetes/apps/base/media/newapp/helmrelease.yaml", "# new app\n")
    write(repo, "kubernetes/apps/test/media/apps/newapp/ks.yaml", app_ks("newapp"))
    p = "kubernetes/apps/test/media/kustomization.yaml"
    write(repo, p, open(os.path.join(repo, p)).read().replace(
        "  - ./apps/gamma/ks.yaml\n", "  - ./apps/gamma/ks.yaml\n  - ./apps/newapp/ks.yaml\n"
    ))
    code, out = run(repo)
    return code == 0 and "test=4" in out, out


@case
def remove_app_without_generator_edit(repo):
    """Positive: deleting directory, entry and base needs no generator edit."""
    shutil.rmtree(os.path.join(repo, "kubernetes/apps/test/media/apps/gamma"))
    shutil.rmtree(os.path.join(repo, "kubernetes/apps/base/media/gamma"))
    p = "kubernetes/apps/test/media/kustomization.yaml"
    write(repo, p, open(os.path.join(repo, p)).read().replace("  - ./apps/gamma/ks.yaml\n", ""))
    code, out = run(repo)
    return code == 0 and "test=2" in out, out


@case
def static_inventory_generator_rejected(repo):
    """Negative: per-app static entries reintroduce the stale-inventory hazard."""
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
  artifacts:
    - name: alpha
      originRevision: "@repo"
      copy:
        - from: "@repo/kubernetes/apps/base/media/alpha/**"
          to: "@artifact/kubernetes/apps/base/media/alpha/"
""")
    code, out = run(repo)
    return code == 1 and "canonical discovery template" in out, out


@case
def missing_optional_flag_rejected(repo):
    """Negative: dropping optional from the base copy would allow stall-on-removal."""
    t = open(os.path.join(repo, "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml")).read()
    write(repo, "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml", t.replace("          optional: true\n", ""))
    code, out = run(repo)
    return code == 1 and "canonical discovery template" in out, out


@case
def underscore_artifact_name(repo):
    """Negative: underscores are invalid in Kubernetes object names even though label values allow them."""
    write(repo, "kubernetes/apps/base/media/bad_name/helmrelease.yaml", "# underscore app\n")
    write(repo, "kubernetes/apps/test/media/apps/bad_name/ks.yaml", app_ks("bad_name"))
    p = "kubernetes/apps/test/media/kustomization.yaml"
    write(repo, p, open(os.path.join(repo, p)).read().replace(
        "  - ./apps/gamma/ks.yaml\n", "  - ./apps/gamma/ks.yaml\n  - ./apps/bad_name/ks.yaml\n"
    ))
    code, out = run(repo)
    return code == 1 and "DNS label" in out, out


@case
def invalid_label_name(repo):
    """Negative: directory names outside Kubernetes label-value rules stall the generator."""
    write(repo, "kubernetes/apps/test/media/apps/Bad_Name/ks.yaml", app_ks("Bad_Name"))
    code, out = run(repo)
    return code == 1 and "DNS label" in out, out


@case
def artifact_name_collision(repo):
    """Negative: the same app directory name in two namespaces collides on one artifact."""
    write(repo, "kubernetes/apps/base/other/alpha/helmrelease.yaml", "# other alpha\n")
    write(repo, "kubernetes/apps/test/other/kustomization.yaml", "---\napiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\nresources:\n  - ./apps/alpha/ks.yaml\n")
    write(repo, "kubernetes/apps/test/other/apps/alpha/ks.yaml", app_ks("alpha", ns="other"))
    code, out = run(repo)
    return code == 1 and "discovered in multiple namespaces" in out, out


@case
def missing_base_pair(repo):
    """Negative: apps directory without its shared base directory fails the pairing check."""
    shutil.rmtree(os.path.join(repo, "kubernetes/apps/base/media/gamma"))
    code, out = run(repo)
    return code == 1 and "no shared base directory" in out, out


@case
def dormant_apps_directory(repo):
    """Negative: a scale-down that comments the entry but keeps the directory publishes an orphan artifact."""
    p = "kubernetes/apps/test/media/kustomization.yaml"
    write(repo, p, open(os.path.join(repo, p)).read().replace("  - ./apps/gamma/ks.yaml\n", "  # - ./apps/gamma/ks.yaml\n"))
    code, out = run(repo)
    return code == 1 and "not listed in the namespace kustomization" in out, out


@case
def ea_name_mismatch(repo):
    """Negative: a KS inside apps/gamma/ reading a different artifact fails."""
    p = "kubernetes/apps/test/media/apps/gamma/ks.yaml"
    write(repo, p, open(os.path.join(repo, p)).read().replace("name: gamma", "name: alpha"))
    code, out = run(repo)
    return code == 1 and "reads artifact 'alpha' but lives in apps/gamma/" in out, out


@case
def path_outside_artifact_layout(repo):
    """Negative: spec.path pointing into another app's tree fails."""
    p = "kubernetes/apps/test/media/apps/gamma/ks.yaml"
    write(repo, p, open(os.path.join(repo, p)).read().replace("base/media/gamma", "base/media/alpha"))
    code, out = run(repo)
    return code == 1 and "outside the gamma artifact layout" in out, out


@case
def git_ks_inside_apps(repo):
    """Negative: Git-backed Kustomizations must not live inside a discovered apps directory."""
    p = "kubernetes/apps/test/media/apps/gamma/ks.yaml"
    write(repo, p, ks("gamma", "GitRepository", "flux-system", "./kubernetes/apps/base/media/gamma"))
    code, out = run(repo)
    return code == 1 and "Git-backed Kustomizations live outside apps/" in out, out


@case
def cluster_substitution_path_rejected(repo):
    """Negative: ${CLUSTER} spec.path into the old cluster-local dir is outside the artifact layout."""
    p = "kubernetes/apps/test/media/apps/delta/ks.yaml"
    write(repo, p, open(os.path.join(repo, p)).read().replace(
        "path: ./kubernetes/apps/test/media/apps/delta/config", "path: ./kubernetes/apps/${CLUSTER}/media/config"
    ))
    os.makedirs(os.path.join(repo, "kubernetes/apps/test/media/config"))
    code, out = run(repo)
    return code == 1 and "outside the delta artifact layout" in out, out


@case
def config_path_missing(repo):
    """Negative: spec.path resolving inside the layout but not existing in the repo fails."""
    p = "kubernetes/apps/test/media/apps/delta/ks.yaml"
    write(repo, p, open(os.path.join(repo, p)).read().replace("apps/delta/config", "apps/delta/nope"))
    code, out = run(repo)
    return code == 1 and "does not exist in the repo" in out, out


@case
def dropped_entry_target_exists(repo):
    """Negative: resource entry removed while the ks.yaml remains (accidental pruning)."""
    p = "kubernetes/apps/test/media/kustomization.yaml"
    write(repo, p, open(os.path.join(repo, p)).read().replace("  - ./apps/alpha/ks.yaml\n", ""))
    code, out = run(repo, "--inventory-base", "main")
    return code == 1 and "dropped resource entry './apps/alpha/ks.yaml'" in out and "still exists" in out, out


@case
def decommission_app(repo):
    """Positive: full decommission (entry, overlay, base) passes with a note."""
    shutil.rmtree(os.path.join(repo, "kubernetes/apps/test/media/apps/gamma"))
    shutil.rmtree(os.path.join(repo, "kubernetes/apps/base/media/gamma"))
    p = "kubernetes/apps/test/media/kustomization.yaml"
    write(repo, p, open(os.path.join(repo, p)).read().replace("  - ./apps/gamma/ks.yaml\n", ""))
    code, out = run(repo, "--inventory-base", "main")
    return code == 0 and "note: Flux Kustomization test/gamma decommissioned" in out, out


@case
def ks_gone_base_dir_remains(repo):
    """Negative: sole consumer removed while the base app directory remains (stale-tree overwrite)."""
    shutil.rmtree(os.path.join(repo, "kubernetes/apps/test/media/apps/alpha"))
    p = "kubernetes/apps/test/media/kustomization.yaml"
    write(repo, p, open(os.path.join(repo, p)).read().replace("  - ./apps/alpha/ks.yaml\n", ""))
    code, out = run(repo, "--inventory-base", "main")
    return code == 1 and "disappeared but its spec.path kubernetes/apps/base/media/alpha still exists" in out, out


@case
def dotted_artifact_name(repo):
    """Negative: dots are valid DNS subdomains but not DNS labels used for artifact names."""
    write(repo, "kubernetes/apps/base/media/app.example/helmrelease.yaml", "# dotted app\n")
    write(repo, "kubernetes/apps/test/media/apps/app.example/ks.yaml", app_ks("app.example"))
    p = "kubernetes/apps/test/media/kustomization.yaml"
    write(repo, p, open(os.path.join(repo, p)).read().replace(
        "  - ./apps/gamma/ks.yaml\n", "  - ./apps/gamma/ks.yaml\n  - ./apps/app.example/ks.yaml\n"
    ))
    code, out = run(repo)
    return code == 1 and "DNS label" in out, out


@case
def leading_hyphen_artifact_name(repo):
    """Negative: names must start and end with an alphanumeric character."""
    write(repo, "kubernetes/apps/base/media/-leading/helmrelease.yaml", "# hyphen app\n")
    write(repo, "kubernetes/apps/test/media/apps/-leading/ks.yaml", app_ks("-leading"))
    p = "kubernetes/apps/test/media/kustomization.yaml"
    write(repo, p, open(os.path.join(repo, p)).read().replace(
        "  - ./apps/gamma/ks.yaml\n", "  - ./apps/gamma/ks.yaml\n  - ./apps/-leading/ks.yaml\n"
    ))
    code, out = run(repo)
    return code == 1 and "DNS label" in out, out


@case
def second_cluster_removal_isolated(repo):
    """Positive: removing one cluster's consumer passes --inventory-base while the shared base stays consumed."""
    write(repo, "kubernetes/apps/base/media2/shared/helmrelease.yaml", "# shared app\n")
    write(repo, "kubernetes/clusters/main/flux-instance/artifactgenerator.yaml", generator_for("main"))
    for cluster in ("main", "test"):
        write(repo, f"kubernetes/apps/{cluster}/media2/kustomization.yaml", "---\napiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\nresources:\n  - ./apps/shared/ks.yaml\n")
        write(repo, f"kubernetes/apps/{cluster}/media2/apps/shared/ks.yaml", app_ks("shared", ns="media2"))
    code, out = run(repo)
    if code != 0:
        return False, out
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "shared app")
    shutil.rmtree(os.path.join(repo, "kubernetes/apps/test/media2"))
    code, out = run(repo)
    if code != 0 or "main=1" not in out:
        return False, out
    code, out = run(repo, "--inventory-base", "HEAD")
    return code == 0 and "test/shared removed from this cluster" in out and "still consumed by other clusters" in out, out


@case
def base_remains_all_clusters_removed(repo):
    """Negative: dropping every consumer while the base dir remains is still accidental pruning."""
    write(repo, "kubernetes/apps/base/media2/shared/helmrelease.yaml", "# shared app\n")
    write(repo, "kubernetes/clusters/main/flux-instance/artifactgenerator.yaml", generator_for("main"))
    for cluster in ("main", "test"):
        write(repo, f"kubernetes/apps/{cluster}/media2/kustomization.yaml", "---\napiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\nresources:\n  - ./apps/shared/ks.yaml\n")
        write(repo, f"kubernetes/apps/{cluster}/media2/apps/shared/ks.yaml", app_ks("shared", ns="media2"))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "shared app")
    for cluster in ("main", "test"):
        shutil.rmtree(os.path.join(repo, f"kubernetes/apps/{cluster}/media2"))
    code, out = run(repo, "--inventory-base", "HEAD")
    return code == 1 and out.count("disappeared but its spec.path kubernetes/apps/base/media2/shared still exists") == 2, out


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
