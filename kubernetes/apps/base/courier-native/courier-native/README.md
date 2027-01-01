# Native Courier canary

This release serves manual runs in the restricted `courier-native` namespace.
The `local-fast` lane uses the in-cluster `qwen4-35b` route through LiteLLM.
It admits one run at a time and uses the same model for coordinator and reviewer.
The context policy keeps the limits from the first Qwen4 run: 122,880 input tokens
per role, 8,192 reserved output tokens, and compaction at 60%.

Dispatch intake stays disabled. A manual CoderRun must specify `source: manual`
and `lane: local-fast`. Courier does not prune profiles removed from Helm values,
so the chart suspends the old `minimax` lane. The production release still owns
the `llm` namespace and uses its own profiles.

If you need to restore `minimax`, set `suspended: false` explicitly and suspend
`local-fast`. Removing a profile or its suspension field does not clear its
current state.

The operator and secure broker use `courier-native-github` for `misospace/courier`.
The observer flag keeps that credential out of legacy executor pods. The model key
stays in a separate Secret. Workers have no general internet access. The Cilium
policy gives the broker access to the Kubernetes API for run identity checks.
Keep the old `courier-native-observer` ExternalSecret through the rollout. Once
the HelmRelease is ready and the old pod is gone, remove the alias through GitOps.

## Next acceptance run

The first Qwen4 run recorded one heartbeat but stopped at the
[mise shim error](https://github.com/misospace/courier/issues/1185). Courier 0.1.32 includes the fix.
The canary requests `high` reasoning for both roles. Confirm that the gateway accepts it before admission.

The Go dependency cache starts empty. It cannot download missing modules.
From a trusted checkout of the target revision, run `GOMODCACHE=$(mktemp -d)` and then `GOMODCACHE="$GOMODCACHE" go mod download all`.
Load the contents of `$GOMODCACHE/cache/download/` into the cache volume through an approved administrator job.
Confirm that the cache serves the required versions before a dependency-backed test.

1. Make sure that the HelmRelease is ready and the managed `local-fast` profile uses `qwen4-35b`.
2. Make sure that the shared Qwen4 server has a free slot and no queued requests.
3. Start one manual CoderRun for a selected issue in `misospace/courier`.
4. Record bootstrap, heartbeats, checkpoint state, and remote commit and PR evidence in [Courier #102](https://github.com/misospace/courier/issues/102).

Manual runs do not prove Dispatch claim or settlement. Qualify those in a
separate Dispatch slice before moving production work. See the
[graduation plan](https://github.com/misospace/courier/issues/818).
