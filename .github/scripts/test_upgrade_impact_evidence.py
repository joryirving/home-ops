#!/usr/bin/env python3
"""Regression tests for upgrade_impact_evidence.parse_bumps."""
import unittest

import upgrade_impact_evidence as uie


class ParseBumpsTests(unittest.TestCase):
    def test_inline_helmrelease_chart_bump(self):
        diff = """\
+++ b/kubernetes/apps/base/network/echo/helmrelease.yaml
@@ -6,7 +6,7 @@ spec:
   chart:
     kind: OCIRepository
     spec:
       ref:
-        tag: 4.5.0
+        tag: 4.6.2
       url: oci://ghcr.io/bjw-s-labs/helm/app-template
"""
        bumps = uie.parse_bumps(diff)
        self.assertEqual(
            bumps,
            [
                {
                    "path": "kubernetes/apps/base/network/echo/helmrelease.yaml",
                    "kind": "chart",
                    "artifact": "ghcr.io/bjw-s-labs/helm/app-template",
                    "old": "4.5.0",
                    "new": "4.6.2",
                }
            ],
        )

    def test_helmrelease_image_bump(self):
        diff = """\
+++ b/kubernetes/apps/base/network/echo/helmrelease.yaml
@@ -20,7 +20,7 @@ spec:
           app:
             image:
               repository: ghcr.io/mendhak/http-https-echo
-              tag: 35@sha256:aaa
+              tag: 36@sha256:bbb
"""
        bumps = uie.parse_bumps(diff)
        self.assertEqual(
            bumps,
            [
                {
                    "path": "kubernetes/apps/base/network/echo/helmrelease.yaml",
                    "kind": "image",
                    "artifact": "ghcr.io/mendhak/http-https-echo",
                    "old": "35",
                    "new": "36",
                }
            ],
        )

    def test_inline_chart_and_image_in_same_helmrelease(self):
        diff = """\
+++ b/kubernetes/apps/base/network/echo/helmrelease.yaml
@@ -6,7 +6,7 @@ spec:
   chart:
     kind: OCIRepository
     spec:
       ref:
-        tag: 4.5.0
+        tag: 4.6.2
       url: oci://ghcr.io/bjw-s-labs/helm/app-template
@@ -20,7 +20,7 @@ spec:
           app:
             image:
               repository: ghcr.io/mendhak/http-https-echo
-              tag: 35
+              tag: 36
"""
        bumps = uie.parse_bumps(diff)
        self.assertEqual(len(bumps), 2)
        self.assertEqual(bumps[0]["kind"], "chart")
        self.assertEqual(bumps[0]["artifact"], "ghcr.io/bjw-s-labs/helm/app-template")
        self.assertEqual(bumps[1]["kind"], "image")
        self.assertEqual(bumps[1]["artifact"], "ghcr.io/mendhak/http-https-echo")

    def test_legacy_standalone_ocirepository_bump(self):
        diff = """\
+++ b/kubernetes/apps/base/network/echo/ocirepository.yaml
@@ -10,4 +10,4 @@ spec:
   ref:
-    tag: 4.5.0
+    tag: 4.6.2
   url: oci://ghcr.io/bjw-s-labs/helm/app-template
"""
        bumps = uie.parse_bumps(diff)
        self.assertEqual(bumps[0]["kind"], "chart")
        self.assertEqual(bumps[0]["artifact"], "ghcr.io/bjw-s-labs/helm/app-template")

    def test_inline_chart_bump_with_url_outside_diff_hunk(self):
        import os
        import tempfile

        manifest = """\
apiVersion: helm.toolkit.fluxcd.io/v2
kind: HelmRelease
metadata:
  name: echo
spec:
  chart:
    kind: OCIRepository
    spec:
      ref:
        tag: 4.6.2
      url: oci://ghcr.io/bjw-s-labs/helm/app-template
  interval: 1h
"""
        with tempfile.TemporaryDirectory() as tmp:
            hr_path = os.path.join(tmp, "kubernetes", "apps", "base", "network", "echo", "helmrelease.yaml")
            os.makedirs(os.path.dirname(hr_path), exist_ok=True)
            with open(hr_path, "w", encoding="utf-8") as f:
                f.write(manifest)
            rel_path = "kubernetes/apps/base/network/echo/helmrelease.yaml"
            diff = f"""\
+++ b/{rel_path}
@@ -8,3 +8,3 @@ spec:
       ref:
-        tag: 4.5.0
+        tag: 4.6.2
"""
            bumps = uie.parse_bumps(diff)
            self.assertEqual(len(bumps), 1)
            self.assertIsNone(bumps[0]["artifact"])
            bumps[0]["path"] = hr_path
            uie.resolve_bump_from_manifest(bumps[0])
            self.assertEqual(bumps[0]["kind"], "chart")
            self.assertEqual(bumps[0]["artifact"], "ghcr.io/bjw-s-labs/helm/app-template")


if __name__ == "__main__":
    unittest.main()
