# Sorting instructions for all yaml files

Whenever asked to sort these files, follow these instructions:

- **Default rule**: All fields and properties should be sorted alphabetically at every level of the YAML structure, regardless of how deeply nested they are, unless a specific override rule is provided below or in other applicable instructions files.
- All yaml files should start with `---` at the top of the document.
- All documents should have a `YAML` LSP schema associated with them, if possible, to enable validation and auto-completion features in editors that support it. This is especially important for Kubernetes-related files, which should use the appropriate Kubernetes schema based on their `apiVersion` and `kind` fields. It should be below the `---` at the top of the document.

## Override rules for Kubernetes related file types

- Whenever they are present on the same level of a YAML structure, these fields should be sorted as follows:
    - `apiVersion`
    - `kind`
    - `metadata`
    - `spec`

- The items within the `metadata` section should be sorted as follows:
    - `name`
    - `namespace`
    - `annotations`
    - `labels`

## ExternalSecret conventions

Before adding or editing an `ExternalSecret`, read 1-2 neighboring `externalsecret.yaml` files and match their structure, templating, naming anchors, and indentation. Apply this to integrations within existing apps as well as new apps.

For the usual 1Password-backed secret:

- Use `secretStoreRef` with `kind: ClusterSecretStore` and `name: onepassword`.
- Keep `spec` fields in this order: `refreshInterval` (if used locally), `secretStoreRef`, `target`, `dataFrom`. This overrides alphabetical sorting.
- Use `dataFrom.extract.key` for the 1Password item, matching neighboring manifests. Do not replace it with individual `data.remoteRef.property` mappings just because only one field is needed.
- When selecting, renaming, or formatting output keys, use `target.template.data`; for example, `Authorization: "Bearer {{ .MCP_ACCESS_TOKEN }}"`. Keep credentials out of manifests.
- Preserve specialized existing configurations. If a different retrieval structure is required, explain the concrete reason instead of silently introducing a new pattern.

## HelmRelease rules for app-template

This section gives instructions specifically for HelmReleases that are based on the `app-template` chart. In this repository every app has its own `OCIRepository` (named after the app), so identify app-template by the `OCIRepository` that `spec.chartRef.name` points at: its `spec.url` is `oci://ghcr.io/bjw-s-labs/helm/app-template`. The app-template schema comment at the top of the HelmRelease is only a hint; a few non-app-template HelmReleases carry it too.

### Sorting rules

Whenever asked to sort these files, follow these instructions:

- Whenever there is an `enabled` field, it should be the first field within its section, unless a more specific rule below dictates otherwise.

- The items within the `spec` section should be sorted as follows:
    - `chartRef`
    - `interval`
    - `dependsOn`
    - `install`
    - `upgrade`
    - `values`

- Items within the `spec.values` section should be sorted as follows:
    - `defaultPodOptions` (if present)
    - All sibling keys at the `spec.values` level should be sorted alphabetically (e.g., `controllers`, `persistence`, `route`, `service`)

Note: Sibling keys within `persistence.*`, `service.*`, `route.*`, `configMaps.*`, etc. are NOT required to be sorted - only the keys within each individual item. For example, if `persistence` has `config`, `data`, and `tmpfs` as children, they can be in any order. Only the keys within `persistence.config`, `persistence.data`, etc. should be sorted.

**Important:** The sorting rules apply to the HelmRelease structure itself. Do NOT sort arbitrary YAML content embedded within string fields (e.g., `configMap.data.*` values containing YAML configurations).

### General pattern for section keys

Unless a more specific rule applies, keys within any section should be ordered as:

- `annotations` (if present)
- `labels` (if present)
- All other keys should be sorted alphabetically

### Detailed sorting rules for nested sections

- Items within the `spec.values.controllers.*` sections should be sorted as follows:
    - `type` (if present, always first)
    - `annotations` (if present)
    - `labels` (if present)
    - Controller-specific fields such as `cronjob` or `statefulset` (if present)
    - `pod`
    - Any other fields should be sorted alphabetically, except the following fields which should come last (and in this order):
    - `initContainers` (if present)
    - `containers` (if present)

- Items within `spec.values.controllers.*.containers.*` sections should be sorted as follows:
    - `image`
    - Any other fields should be added next in alphabetical order.

- Items within `spec.values.controllers.*.containers.resources` and `spec.values.controllers.*.initContainers.resources` sections should be sorted as follows:
    - `requests`
    - `limits`

- Items within `spec.values.service.*` sections should be sorted as follows:
    - `type` (if present)
    - `annotations` (if present)
    - `labels` (if present)
    - Any other fields should be added next in alphabetical order.

- Items within `persistence.*` sections should be sorted as follows:
    - `type` (if present)
    - `annotations` (if present)
    - `labels` (if present)
    - Any other fields should be sorted alphabetically, except the following fields which should come last (and in this order):
    - `globalMounts` (if present)
    - `advancedMounts` (if present)

### Quick reference

**Before sorting, verify the chart is app-template based:**

1. Check that the app's `helmrelease.yaml` has `spec.chart.spec.url: oci://ghcr.io/bjw-s-labs/helm/app-template`.
2. If not app-template, do not apply these sorting rules

**Decision tree for sorting HelmRelease fields:**

```
At spec.values level?
  → Yes: defaultPodOptions first (if present), then alphabetical

Within controllers.*.containers.* or .initContainers.*?
  → Yes: image first, then alphabetical

Within persistence.*, service.*, etc. siblings?
  → No: Do not sort siblings (e.g., persistence.config vs persistence.data order doesn't matter)
  → Yes: Sort keys within each item (type → annotations → labels → alphabetical)
```
