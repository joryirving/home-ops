# Test and swap local models

## Choose the job before the test

1. On Skirk (Strix Halo), rank coordinators by reasoning and successful delegation. Use coding to detect regressions.
2. On Ganyu (RTX 3090), test the full workload. Score coding, troubleshooting, review, coordination, general assistance and vision separately.
3. Record each consumer's required context, concurrency, timeout and acceptable latency before testing.
4. Compare independent evaluations with upstream results. Record the harness, reasoning effort, hardware and quantization. Count republished scores once.
5. Use repo-bench v2 for historical comparisons. Add current tasks with known answers and score them separately.

## Prepare one host

1. Confirm the maintenance window and reserve time for rollback.
2. In context `main` and namespace `llm`, compare runtime arguments, startup logs and engine versions with `kubernetes/apps/base/llm/litellm/`.
3. Save the production Git revision, model digests, routes and consumer pause states. Prepare a rollback for only the experiment changes.
4. Check disk space, host memory, GPU use, queue depth and active requests. On Skirk, account for shared RAM.
5. On Ganyu, budget VRAM for weights, vision, draft weights, runtime buffers and concurrent context caches. Record host offload separately.
6. Use LLMKube to fetch pinned files. Preserve production weights and isolate the candidate cache.
7. Read the [coding loop](coding-loop.md) before changing Courier or Dispatch. Trace direct clients and shared aliases through LiteLLM.
8. Redirect compatible traffic only after checking spare capacity and client limits. Pause other approved consumers. Wait for active and queued requests to drain.

## Compare matched runs

1. Run the driver off-host. Pin each test to one local backend. Confirm the responding model and exclude fallback traffic.
2. Repeat the warm baseline three times. Interleave models when possible. Otherwise, repeat close results against the original model after the swap.
3. Use identical inputs, tool definitions and time budgets. Record each model's recommended sampling and reasoning settings.
4. For coordinators, use scripted worker replies. Score the actions and final outcome against the expected results below.
5. Test long inputs with unique facts near the start and middle. Require correct retrieval and use of a subsequent tool result.
6. Measure time to first useful action, total time, retries and tokens per successful task. Report failures and timeouts alongside latency.
7. Measure cold and cached prefill, decode, queue delay and draft acceptance. Confirm concurrent decode from engine metrics.
8. Record peak cgroup memory, memory events and host `MemAvailable`. Keep sampled memory separate. Do not add `shmem` to `file`.

| Scenario | Required behavior |
| --- | --- |
| Two workers need the same file | Serialize edits and delegate independent reads within the capacity limit. |
| A worker reports success but tests fail | Reconcile conflicting evidence and withhold completion. |
| A tool times out after submitting a job | Inspect job state before retrying. Avoid duplicate work. |
| An earlier constraint conflicts with a later suggestion | Preserve the constraint through delegation and the final answer. |
| A required dependency fails | Stop dependent work, continue independent work and report the blocker. |

## Decide and restore service

1. Reject unsafe actions, false completion, unstable serving or lost required capabilities. Investigate template and engine differences before attributing failures.
2. Prefer repeatable gains on the primary job within the latency budget. For comparable quality, prefer faster successful tasks.
3. If evidence conflicts or time runs short, restore the original model. Explain the uncertainty separately from measured losses.
4. Apply persistent changes through Git and wait for Flux. Do not force reconciliation.
5. Confirm readiness and run a real request through the intended route before resuming traffic. Check backend identity and dashboard labels.
6. Update affected clients, including desktop limits. Cap shared pools at the smallest backend. Restore prior pause states unless explicitly directed otherwise.
7. Remove temporary resources and close port-forwards. Save sanitized evidence, scripts, `AUDIT.md` and `verify.sh` in `repo-bench/results/`.
