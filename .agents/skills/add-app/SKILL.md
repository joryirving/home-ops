---
name: add-app
description: Scaffold a new app-template application for this home-ops repository
---

# Add New Application

This skill scaffolds a new application for this repository's Flux layout.

## Repository-specific assumptions

- Base app manifests live in `kubernetes/apps/base/<namespace>/<app>/`
- Cluster overlays live in `kubernetes/apps/<cluster>/<namespace>/<app>.yaml`
- Run `python3 scripts/artifact-generators.py --generate` after you change the list of active apps. Do not edit the generated inventories by hand.
- Use a lowercase DNS label of at most 63 characters for each artifact name. Use each name only once per cluster.
- Match the overlay file name and `sourceRef.name` to the shared base directory name.

## Workflow

### Step 1: Collect application details

Ask the user for:

1. App name
2. Namespace/category, such as `downloads`, `media`, or `self-hosted`
3. Target cluster or clusters: `main`, `utility`, and/or `test`
4. Image repository
5. Image tag or digest
6. Primary service port
7. Whether the app needs `ExternalSecret`
8. Whether the app needs persistence
9. Whether the app needs ingress or gateway route
10. Any Flux `dependsOn` entries for the cluster overlay manifest

Always ask for confirmation before writing files.

### Step 2: Inspect neighboring apps

Before generating files:

1. Read 1-2 existing apps in the same namespace.
2. Prefer matching the local patterns for probes, persistence, routes, and secret templates.
3. If the namespace overlay does not exist for a requested cluster, ask the user how they want to proceed.

### Step 3: Create the base app directory

Create:

`kubernetes/apps/base/<namespace>/<app>/`

At minimum, create:

- `kustomization.yaml`
- `helmrelease.yaml`
- `ocirepository.yaml`

Optionally create:

- `externalsecret.yaml`
- other app-specific manifests such as `prometheusrule.yaml`, `configmap.yaml`, or `pvc.yaml`

### Step 4: Generate base app files

#### `kubernetes/apps/base/<namespace>/<app>/kustomization.yaml`

```yaml
---
# yaml-language-server: $schema=https://json.schemastore.org/kustomization
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
    - ./helmrelease.yaml
```

Add `./externalsecret.yaml` only if secrets are needed. Add other resource files only when required. Keep the resource list in alphabetical order. Run `python3 scripts/artifact-generators.py --generate` after you update it. An unlisted overlay does not publish an artifact.

#### `kubernetes/apps/base/<namespace>/<app>/helmrelease.yaml`

```yaml
---
# yaml-language-server: $schema=https://raw.githubusercontent.com/bjw-s-labs/helm-charts/main/charts/other/app-template/schemas/helmrelease-helm-v2.schema.json
apiVersion: helm.toolkit.fluxcd.io/v2
kind: HelmRelease
metadata:
    name: <app>
spec:
    chart:
        kind: OCIRepository
        spec:
            ref:
                tag: <app-template-tag>
            url: oci://ghcr.io/bjw-s-labs/helm/app-template
    interval: 1h
    dependsOn: []
    values:
        defaultPodOptions:
            securityContext:
                fsGroup: 1000
                fsGroupChangePolicy: OnRootMismatch
                runAsGroup: 1000
                runAsNonRoot: true
                runAsUser: 1000
        controllers:
            <app>:
                containers:
                    app:
                        image:
                            repository: <image-repository>
                            tag: <image-tag-or-digest>
                        probes:
                            liveness:
                                enabled: true
                            readiness:
                                enabled: true
                        resources:
                            requests:
                                cpu: 10m
                        securityContext:
                            allowPrivilegeEscalation: false
                            capabilities:
                                drop:
                                    - ALL
                            readOnlyRootFilesystem: true
        service:
            app:
                ports:
                    http:
                        port: <port>
```

Keep `dependsOn: []` even when empty: components such as `components/postgres` append to it. Copy the current `app-template` `ref.tag` from a neighbouring `helmrelease.yaml` (or set `url` and `ref.tag` to a non-`app-template` chart's OCI source). Adjust the template to match local patterns in the same namespace. Add `route`, `persistence`, `env`, `envFrom`, or extra manifests only when needed.

#### `kubernetes/apps/base/<namespace>/<app>/externalsecret.yaml`

```yaml
---
# yaml-language-server: $schema=https://k8s-schemas.home-operations.com/external-secrets.io/externalsecret_v1.json
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
    name: <app>
spec:
    refreshInterval: 5m
    secretStoreRef:
        kind: ClusterSecretStore
        name: onepassword
    target:
        name: <app>
    dataFrom:
        - extract:
              key: <app>
```

If the app needs templated secret data, mirror patterns from similar existing apps instead of forcing a generic template.

### Step 5: Generate cluster overlay manifests

For each selected cluster, create:

`kubernetes/apps/<cluster>/<namespace>/<app>.yaml`

Template:

```yaml
---
# yaml-language-server: $schema=https://k8s-schemas.home-operations.com/kustomize.toolkit.fluxcd.io/kustomization_v1.json
apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata:
    name: &app <app>
spec:
    interval: 1h
    path: ./kubernetes/apps/base/<namespace>/<app>
    postBuild:
        substitute:
            APP: *app
    prune: true
    sourceRef:
        kind: ExternalArtifact
        name: <app>
        namespace: flux-system
    wait: false
```

Match `sourceRef.name` to the overlay file name without `.yaml`. Put cluster-specific files in `apps/<app>/config/`. For an example with a separate Kustomization that reads those files, see `tuppr.yaml`.

The cluster's `cluster-apps` Kustomization sets `CLUSTER` and the storage variables. Follow the overlay files in the same namespace for `components` and `dependsOn`.

### Step 6: Update overlay kustomizations

For each selected cluster, update:

`kubernetes/apps/<cluster>/<namespace>/kustomization.yaml`

Add:

```yaml
resources:
    - ./<app>.yaml
```

Keep the resource list alphabetized. The directory itself is what creates the artifact, so removing an app means deleting `apps/<app>/` (plus the base directory when decommissioning everywhere): commenting out the entry while keeping the directory publishes an orphan artifact and fails validation.

### Step 7: Verify

Verify that:

1. The base app directory contains the expected files.
2. Every selected cluster has an overlay app manifest.
3. Every selected cluster overlay `kustomization.yaml` references the new app.
4. The `HelmRelease` declares its inline `spec.chart` (`kind: OCIRepository`) with `spec.chart.spec.url` and a pinned `spec.chart.spec.ref.tag`.
5. No plain-text secrets were introduced.
6. `python3 scripts/artifact-generators.py` passes (artifact name validity, base pairing, consumer/path consistency, no name collisions).

## Notes

- One artifact can serve several apps. Put their Flux Kustomizations in one `<artifact>.yaml` and the app manifests under `kubernetes/apps/base/<namespace>/<artifact>/`. See `plex.yaml` and `exporters.yaml`.
- Declare chart sources inline in `helmrelease.yaml` via `spec.chart` (`kind: OCIRepository`); standalone `ocirepository.yaml` files are only for non-HelmRelease consumers.
- Prefer minimal scaffolding that matches existing apps in the same namespace.
- If the workload is not a good fit for `app-template`, stop and ask the user before continuing.
