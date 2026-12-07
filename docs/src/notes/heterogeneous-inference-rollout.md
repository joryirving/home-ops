# Heterogeneous inference rollout

This note records the planned placement of qualified Qwen4 performance on Strata. The qualification report is on the [Qwen4 Strata qualification branch](https://github.com/joryirving/repo-bench/tree/results/qwen4-strata-qualification). Utility quality remains untested. The rollout and cache-loss recovery are not operationally verified.

The prepared MTP files are at `/data/strata-qwen4-qualification/models/qwen4-35b-a3b/prepared/UD-IQ4_XS/mtp-rt`. Cold-cache preparation through the native Strata setup is unverified. Do not invent or use a custom initializer. MTP can remain off.

## Consumer inventory and placement

QFN means the current Qwen3.8-Flash-Next inference service. Qwen4 is the qualified-performance model proposed for Strata. This table separates current routes from planned changes.

| Consumer | Current route or behavior | Planned placement |
| --- | --- | --- |
| Dispatch groomer | QFN, one global run | Keep on QFN |
| Memini chat | QFN | Keep on QFN |
| Memini reranker | Separate reranker | Keep separate and unchanged |
| PR reviewer | Existing GLM route; GitHub Action uses MiniMax primary and QFN chat fallback | Keep existing routes unchanged |
| Courier coordinator | Local/rebase QFN coordinators, one each under independent limits | Keep both coordinators on QFN and preserve independent limits |
| Courier worker | QFN shared with coordinators | Move text implementation and exploration to Qwen4 |
| Paseo coordinator | QFN | Keep on QFN |
| Paseo vision | QFN | Keep on QFN |
| OpenClaw in the cluster | Multiple QFN consumers | Leave unchanged unless each consumer is explicitly migrated |
| OpenClaw on laptop | Previously used QFN primary and hosted MiniMax fallback. Local configuration now uses Qwen4 primary and QFN fallback, pending service rollout | Keep local-only routing; QFN fallback must remain local |
| Utility alias | Separate Layla qualification; utility quality untested | Keep separate; do not assume local service if utility is rerouted |
| Hermes | QFN | Keep on QFN unless explicitly migrated |
| repo-wiki | QFN | Keep on QFN unless explicitly migrated |
| Open WebUI | Manual model selection | Keep manual selection |
| Embedding and reranking | Separate services | Keep unchanged |
| `reasoning-pool` | Direct QFN rung and separate deployment | Keep unchanged as a separate deployment; do not treat an alias as a reservation |

## Concurrency and capacity

LiteLLM has three proxy replicas and can expose multiple aliases. Alias limits do not reserve capacity on the shared backend. One configured limit per alias or coordinator does not provide a global backend limit. QFN consumers that remain active can still send work to QFN while Qwen4 runs on Strata.

Dispatch groomer runs once globally. Courier's local and rebase coordinators have independent limits of one each. Preserve those limits during migration. Do not infer that those controls cap total requests across all consumers.

## Privacy

Laptop OpenClaw previously used a hosted MiniMax fallback. Its changed local configuration awaits service rollout. Keep its QFN fallback local. Do not send private prompts, repository data, or secrets to a cloud fallback as part of this rollout. Keep Open WebUI selection manual so a user chooses the intended model. Confirm each consumer's fallback route before enabling it.

## Merge order

1. Merge the home-ops changes first. This establishes the Strata deployment and shared aliases.
2. Check the resulting deployment and routes before changing clients.
3. Merge dotfiles and laptop changes second. Keep the laptop route local-only, with QFN as its local fallback.
4. Migrate only the listed consumers that have an explicit change. Leave other QFN users untouched.

Do not treat a successful merge as proof of a working route. Follow the acceptance checks below.

## Rollback

If the Strata Qwen4 route fails, revert the home-ops PR to restore QFN from its retained cache. Then revert any client changes that route traffic to Qwen4. Keep the utility alias on its separate Layla qualification unless that route is explicitly changed. Do not delete retained QFN cache as part of rollback.

Cache-loss recovery is explicitly unverified. No custom initializer exists. If the Qwen4 cache is cold or missing, use the native Strata setup to reproduce preparation. MTP can be disabled while recovery is assessed. Do not claim recovery until the service and consumer checks pass.

## Acceptance checks

Qwen4 performance is qualified on Strata, as recorded in the linked report. Utility quality and cold-cache recovery are unverified. Do not treat these gaps as a failure of the measured Strata qualification.

Before rollout, check the native Strata setup with the prepared files and document whether MTP is enabled. Test cold-cache preparation through that native setup. Do not add a custom initializer to make the test pass.

After the home-ops merge, check that the Strata deployment is ready and that requests through each intended alias reach the expected model. Check the three proxy replicas and test concurrent requests from the planned consumers. Confirm that the separate coordinator limits still apply and record any shared-backend contention.

For each migrated consumer, test its normal request, fallback behavior, and privacy boundary. Confirm that laptop OpenClaw stays local-only, that Open WebUI remains manual, and that embedding and reranking still use their existing services. Confirm that unmigrated OpenClaw, Hermes, repo-wiki, and `reasoning-pool` routes remain unchanged.

Test rollback by confirming the documented revert path and the retained QFN cache location. Record results and failures. These checks are planned; this note does not report them as complete.

## Risks

- The cold-cache native preparation path is unverified. Cache loss can delay recovery.
- MTP preparation exists at the stated path, but runtime use is not established. MTP can be off.
- Multiple aliases and three proxy replicas do not reserve global Strata capacity. Concurrent consumers can contend.
- Some QFN consumers stay active. QFN fallback or unchanged routes can continue to use that backend.
- A utility reroute can invalidate the assumption that its alias uses local capacity. Layla's qualification is separate.
- A client change before the home-ops deployment is ready can send requests to a route that does not exist.
- Cloud fallback can expose private prompts or repository data. Preserve the local-only laptop policy and verify other fallback paths before migration.
