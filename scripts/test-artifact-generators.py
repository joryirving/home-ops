#!/usr/bin/env python3
"""Regression tests for scripts/artifact-generators.py.

Builds a throwaway git repository fixture and runs the validator against
mutations, covering both directions: accidental pruning/stale-tree overwrites
must fail, intentional decommissions must pass.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "artifact-generators.py")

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
  pathPattern: "@repo/kubernetes/apps/base/{namespace}/{app}"
  artifacts:
    - name: "{app}"
      originRevision: "@repo"
      copy:
        - from: "@repo/kubernetes/apps/base/{namespace}/{app}/**"
          to: "@artifact/kubernetes/apps/base/{namespace}/{app}/"
        - from: "@repo/kubernetes/components/**"
          to: "@artifact/kubernetes/components/"
"""

AGGREGATION = """---
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - ./alpha.yaml
  - ./gamma.yaml
"""


def ks(name: str, kind: str, source: str, path: str) -> str:
    return f"""---
apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata:
  name: {name}
spec:
  interval: 1h
  path: {path}
  sourceRef:
    kind: {kind}
    name: {source}
    namespace: flux-system
"""


BASE_FILES = {
    "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml": GENERATOR,
    "kubernetes/components/namespace/dummy.yaml": "# shared components tree\n",
    "kubernetes/apps/base/media/alpha/helmrelease.yaml": "# alpha app\n",
    "kubernetes/apps/base/media/gamma/helmrelease.yaml": "# gamma app\n",
    "kubernetes/apps/test/media/kustomization.yaml": AGGREGATION,
    "kubernetes/apps/test/media/alpha.yaml": ks("alpha", "GitRepository", "flux-system", "./kubernetes/apps/base/media/alpha"),
    "kubernetes/apps/test/media/gamma.yaml": ks("gamma", "ExternalArtifact", "gamma", "./kubernetes/apps/base/media/gamma"),
}


def git(repo, *args, check=True):
    return subprocess.run(["git", *args], cwd=repo, check=check, capture_output=True, text=True)


def write(repo, path, content):
    full = os.path.join(repo, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w") as fh:
        fh.write(content)


def build_fixture() -> str:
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


def reset(repo):
    git(repo, "checkout", "-q", "--", ".")
    git(repo, "clean", "-q", "-f", "-d")


def run(repo):
    result = subprocess.run(
        [sys.executable, os.path.join(repo, "scripts", "artifact-generators.py"), "--inventory-base", "main"],
        cwd=repo, capture_output=True, text=True,
    )
    return result.returncode, result.stdout + result.stderr


CASES = []


def case(fn):
    CASES.append(fn)
    return fn


@case
def clean_tree(repo):
    """Positive: untouched tree passes."""
    code, out = run(repo)
    return code == 0, out


@case
def dropped_entry_target_exists(repo):
    """Negative: resource entry removed while the overlay file remains (accidental pruning)."""
    p = "kubernetes/apps/test/media/kustomization.yaml"
    with open(os.path.join(repo, p)) as fh:
        text = fh.read().replace("  - ./alpha.yaml\n", "")
    write(repo, p, text)
    code, out = run(repo)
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
    code, out = run(repo)
    return code == 0 and "note: Flux Kustomization test/alpha decommissioned" in out, out


@case
def ks_gone_base_dir_remains(repo):
    """Negative: overlay and entry removed but the base app directory remains (stale-tree overwrite)."""
    p = "kubernetes/apps/test/media/kustomization.yaml"
    with open(os.path.join(repo, p)) as fh:
        text = fh.read().replace("  - ./alpha.yaml\n", "")
    write(repo, p, text)
    os.remove(os.path.join(repo, "kubernetes/apps/test/media/alpha.yaml"))
    code, out = run(repo)
    return code == 1 and "disappeared but its spec.path kubernetes/apps/base/media/alpha still exists" in out, out


@case
def ea_app_decommissioned(repo):
    """Positive: an ExternalArtifact-backed app decommissioned the same way also passes."""
    p = "kubernetes/apps/test/media/kustomization.yaml"
    with open(os.path.join(repo, p)) as fh:
        text = fh.read().replace("  - ./gamma.yaml\n", "")
    write(repo, p, text)
    os.remove(os.path.join(repo, "kubernetes/apps/test/media/gamma.yaml"))
    shutil.rmtree(os.path.join(repo, "kubernetes/apps/base/media/gamma"))
    code, out = run(repo)
    return code == 0 and "note: Flux Kustomization test/gamma decommissioned" in out, out


@case
def wrong_copy_destination(repo):
    """Negative: artifact copy destination not matching overlay spec.path fails mapping."""
    p = "kubernetes/clusters/test/flux-instance/artifactgenerator.yaml"
    with open(os.path.join(repo, p)) as fh:
        text = fh.read().replace('to: "@artifact/kubernetes/apps/base/{namespace}/{app}/"', 'to: "@artifact/renamed/{namespace}/{app}/"')
    write(repo, p, text)
    code, out = run(repo)
    return code == 1 and "not inside any artifact copy destination" in out, out


@case
def wrong_artifact_name(repo):
    """Negative: overlay reading a mismatched artifact name fails mapping."""
    p = "kubernetes/apps/test/media/gamma.yaml"
    with open(os.path.join(repo, p)) as fh:
        text = fh.read().replace("kind: ExternalArtifact\n    name: gamma", "kind: ExternalArtifact\n    name: wrong")
    write(repo, p, text)
    code, out = run(repo)
    return code == 1 and "does not match computed" in out, out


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
