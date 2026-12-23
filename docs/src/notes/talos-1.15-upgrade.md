# Talos 1.15 upgrade

[PR 13485](https://github.com/joryirving/home-ops/pull/13485) raises the Tuppr Talos target on all three clusters. Merge starts the rollout through Flux. The machine configuration changes are separate: Tuppr keeps the configuration already on each node.

## Before the upgrade

Use the [upgrade guide](https://docs.siderolabs.com/talos/v1.15/configure-your-talos-cluster/lifecycle-management/upgrading-talos), [release notes](https://github.com/siderolabs/talos/releases/tag/v1.15.0), and [configuration reference](https://docs.siderolabs.com/talos/v1.15/reference/configuration/document-map). The [support matrix](https://docs.siderolabs.com/talos/v1.15/getting-started/support-matrix) lists Kubernetes 1.37 for both Talos releases. Keep the Kubernetes target at 1.37.2. Main's KubernetesUpgrade reports `Failed` after five completion cycles. Layla and Escoffier still run kubelet 1.37.0. Do not reset or retry that upgrade as part of the Talos change.

1. Confirm that each target node still reports `STATE`, `EPHEMERAL`, and any TPM-encrypted volumes as `ready`. All eight nodes reported `STATE` and `EPHEMERAL` ready during the audit. Talos 1.15 holds CRI and kubelet until the TPM lock can complete, even on nodes without a TPM.
2. Confirm that every target installer pulls for its node architecture. All six checked-in schematics matched the seven non-Jetson nodes and returned 1.15.0 installer manifests. The audit did not pull the full image layers. Keep the eGPU schematic on Ganyu.
3. Take etcd snapshots and confirm console and rollback access. Roll out on `test` first, then `utility`, then `main`. Stage or retarget the PR if you want that ordering. The current PR advances all three clusters at once.

The upstream guide recommends 1.14.9 as the latest 1.14 patch before 1.15.0. Main's non-Jetson nodes, utility, and test were on 1.14.8 at audit time. A 1.14.9 step also tests the new CRI boot gate separately. See [1.14.9 release notes](https://github.com/siderolabs/talos/releases/tag/v1.14.9) and the [Talos advisories](https://github.com/siderolabs/talos/security/advisories) for the relevant fixes. Leave Escoffier on its custom build.

There is no multipath extension or configuration in these schematics. None of the repository's containerd overrides use the server sections moved in version 4. The image, runtime, ownership, and Jetson CDI settings use the same plugin paths. No configured IPVS kube-proxy, native Talos BGP, or affected extension mount or apiserver webhook setting was found. There is no custom seccomp profile to migrate. The kubelet's runtime-default seccomp setting stays enabled.

To keep the old image garbage-collection thresholds through the first boot, apply only the `KubeletConfig.config` high/low settings (`85`/`80`) on 1.14 before the upgrade. Without this step, 1.15 uses `75`/`65` until the full configuration is applied. This can remove unused images on nodes above 75% disk usage.

## After each node runs 1.15.0

1. Render and apply the new configuration on one node at a time. Confirm etcd quorum and API health before the next control plane node. The new etcd documents reuse the issuing CA, advertised subnet, and metrics listener. They do not rotate credentials. The Taskfile converts the existing base64-backed 1Password fields to PEM for the new documents.
2. Confirm `CPUScalingSpec` and `CPUScalingStatus` with `talosctl get cpuscalingspec` and `talosctl get cpuscalingstatus`. Match the resources to the planned policies below. Count policies, not CPU threads. The all-policy selector includes both performance and efficiency cores.
3. Confirm node allocatable memory and kubelet reservations. Main control planes keep 1 GiB of system memory and 1 GiB of kube-reserved memory. No workload ceilings are configured. Utility and test keep the 512 MiB default. Workers keep the 384 MiB default.
4. Confirm that Kubernetes stays at its recorded versions and that Ceph remains healthy. The templates match the live 1.37.2 control plane images and keep the two kubelet exceptions. Verify storage, Cilium, and Ganyu's NVIDIA device plugin after reboot.

| Nodes | Observed on 1.14 | Planned on 1.15 |
| --- | --- | --- |
| Ayaka, Eula, Ganyu | 20 `intel_pstate` policies each. All `powersave`; only policy0 used `balance_power`. | `powersave` and `balance_power` on all policies. |
| Layla | 16 Intel policies. The earlier inference tests found a regression with `powersave` and `balance_performance`. | `performance` for both governor and energy preference on all policies. |
| Skirk | 32 AMD policies. All `powersave`; all but policy0 used `balance_performance`. | `powersave` and `balance_performance` on all policies. |
| Celestia, Citlali | 16 and 4 policies, respectively. All `powersave`; only policy0 used `balance_power`. | Target the policy that covers CPU 0. Leave the other policies alone. |
| Escoffier | Two `tegra194` policies, one `powersave` and one `schedutil`. No energy preference interface. | Keep the current custom configuration. |

Keep the previous machine configuration for rollback. If you must return to 1.14 after applying the modern documents, restore the previous configuration while 1.15 is still running, when possible. Do not apply the full 1.15 configuration to a 1.14 control plane.

## Escoffier migration and rollback

Escoffier boots with systemd-boot and Secure Boot off. Its 500 GB NVMe has a 2.2 GB EFI partition and separate META, STATE, and EPHEMERAL partitions. Talos 1.14.7's [upgrade API](https://github.com/siderolabs/talos/blob/v1.14.7/internal/app/lifecycle/lifecycle.go) selects the running system disk and invokes the installer in upgrade mode without force. This path preserves STATE and EPHEMERAL, including the node configuration and the Tegra driver root under `/var/lib`. It updates the EFI partition and boot variables. The [1.15 systemd-boot installer](https://github.com/siderolabs/talos/blob/v1.15.0/internal/app/machined/pkg/runtime/v1alpha1/bootloader/sdboot/sdboot.go) keeps the booted image as the fallback and removes older images.

The [Factory candidate](https://factory.talos.dev/image/fd044166c8fd791f0fd6f924d0b680e1a0746674f601f16c50131f1330a4d79f/v1.15.0/metal-arm64.iso) includes `siderolabs/glibc`, `siderolabs/nvidia-tegra-nvgpu`, and the current console arguments. The [official extension](https://github.com/siderolabs/extensions/tree/v1.15.0/drivers/nvidia-tegra-nvgpu) replaces the custom 39.2.1 modules and GA10B firmware with 39.2.2 on stock Talos. Neither image supplies CUDA userspace. The existing DaemonSets build the pinned 39.2.1 driver root, install the CDI hook, and register two time-sliced allocations. Both live workloads load the injected JetPack `libcuda.so.1.1`; their llama.cpp image supplies the CUDA 12.8 runtime.

The in-place path preserves the userspace files. It does not prove that the 39.2.2 kernel stack boots on 39.2.1 board firmware or works with that userspace. Keep the custom installer and Tuppr exclusion while qualifying this path.

1. With approval, plan downtime for both workloads. Back up the NVMe boot and data partitions off-node, including the local model cache. Confirm serial console access and space for two boot images. Retain the old installer digest from `talos/main/worker/escoffier.yaml`.
2. If equivalent hardware or separate media is available, boot the Factory test ISO first without installing to the existing NVMe. Confirm NVMe, Ethernet, and `Silicon A01`.
3. Use the pinned arm64 installer below with Talos 1.15.0 CLI. Keep the current machine configuration and GPU manifests for this first boot. Do not use the unattended install path, which has `wipe: true`.

```bash
talosctl --context main --nodes 10.69.1.26 upgrade \
  --image factory.talos.dev/metal-installer/fd044166c8fd791f0fd6f924d0b680e1a0746674f601f16c50131f1330a4d79f@sha256:24ee23ff4c95340c6db4206ddadf21c9543a70ee4e66728a3a4c8ff25280babc \
  --reboot-mode powercycle
```

4. Make sure that Talos reports the Factory schematic, the same volumes, and the 39.2.2 extension. Check GPU initialization, the CDI spec, and `nvidia.com/gpu: 2`. Check that both workloads load JetPack `libcuda` and serve concurrent requests. Compare output, latency, and clocks against a pre-upgrade baseline. The current observed GPU ceiling is 1.02 GHz. Repeat after a cold boot.
5. If a check fails and Talos responds, run `talosctl --context main --nodes 10.69.1.26 rollback`. This reboots into the previous image. If the API is down, select `Talos-v1.14.7~1.efi` from the systemd-boot menu. If necessary, restore the EFI backup from recovery media. Confirm the old version, both allocations, and both workloads before returning the node to service.
6. After acceptance, store the Factory schematic, set the installer to the Factory image with `wipe: false`, and remove the Taskfile bypass and Tuppr exclusion. Keep the GPU DaemonSets. If the existing userspace fails, roll back and qualify a matching 39.2.2 driver root separately.
