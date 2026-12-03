# Paseo

Paseo runs coding agents in this cluster. A client sends a task to the daemon, the daemon starts an agent in a workspace, and the client reads the result back.

The daemon speaks MCP (Model Context Protocol, a JSON-RPC protocol for tool calls) on one HTTP endpoint. This page documents that endpoint, the credential it needs, the tools it exposes, and the checks to run after each change.

## Endpoint

- URL: `https://paseo.jory.dev/mcp/agents`
- Transport: Streamable HTTP, stateless. The daemon builds a new MCP server for each request, so there is no session id to keep.
- Method: `POST` only.
- Required request header: `Accept: application/json, text/event-stream`

Use the path `/mcp/agents`. The separate path `/mcp` is not an endpoint: a request to `/mcp` without a credential gets `401` from the daemon password middleware, and a request to `/mcp` with a valid credential passes that middleware and then gets an Express `404`, because no route is registered there. That `404` describes `/mcp` only, never `/mcp/agents`.

The daemon checks the `Host` header against `PASEO_HOSTNAMES`, which holds only `paseo.jory.dev`. A client that calls the Service DNS name `paseo.llm.svc.cluster.local:6767` gets `403 {"error":"Invalid Host header"}`. Every client must therefore use the route hostname, and must resolve it to the internal gateway.

The route `route.app` in `helmrelease.yaml` attaches to `envoy-internal` in the `network` namespace, so the endpoint is reachable inside the network only. No public route, gateway, or OIDC application fronts it. The certificate is `*.jory.dev` from the `letsencrypt-production` `ClusterIssuer`, so a stock trust store verifies it and no `caBundle` is needed.

A disabled endpoint answers before authentication. While `daemon.mcp.enabled` is `false`, a request to `/mcp/agents` returns `404 {"error":"Agent MCP endpoint disabled"}` even with a correct credential.

## Configuration

`config/paseo.json` becomes the `paseo-config` ConfigMap through the `configMapGenerator` in `kustomization.yaml`. The image entrypoint copies that file to `~/.paseo/config.json` on every container start, and the daemon reads only the copy in the home directory. A change therefore takes effect on the next start.

```json
"daemon": {
  "relay": { "enabled": false },
  "mcp": { "enabled": true, "injectIntoAgents": false }
}
```

`daemon.mcp.enabled` turns the endpoint on. `daemon.mcp.injectIntoAgents` controls whether agents that the daemon runs also receive the Paseo tool catalog. Keep it `false`. When it is `false`, enabling the endpoint does not let a worker spawn more workers.

Disabling injection is a convenience switch, not an access control. It only stops the daemon from handing the catalog to its own agents. It authenticates nothing and authorizes nothing. A caller that holds the daemon password can still call every tool over HTTPS, whether injection is on or off. An agent with a shell can reach the endpoint by itself. The upstream project states that the per-provider `paseoTools` filter is not a security boundary for an agent that can reach a shell. Treat the daemon password as the only real boundary, and see the risks below.

Reloader watches the ConfigMap. The pod template holds the annotation `reloader.stakater.com/auto: "true"` and Reloader already injects the checksum env `STAKATER_PASEO_CONFIG_CONFIGMAP`, so a content change rolls the Deployment.

Do not merge this file while a session is live. The merge restarts the Paseo pod, and the restart ends every active session. Get an explicit go-ahead first.

### Shared agent policy

The source is [dotfiles](https://github.com/joryirving/dotfiles/tree/main/home/.chezmoitemplates). `policy-revision.txt` pins the exact commit. The daemon receives the canonical policy in `config/paseo.json`; OpenCode's global config references `/etc/paseo/agent-policy.md` for the shared policy, worker authority, review workflow and cluster Dispatch identity. The generated coordinator prompts also include the review workflow and Dispatch identity inline, preserving those rules even if instruction discovery fails. Both copies are generated from the same sources. Cluster models, providers and MCP settings remain local.

OpenCode 2.0.32's [config loader](https://github.com/anomalyco/opencode/blob/843a6c514e606b436a7fe713422ace0a93ad3d61/packages/core/src/config.ts#L272-L292) loads global config documents; its [instruction plugin](https://github.com/anomalyco/opencode/blob/843a6c514e606b436a7fe713422ace0a93ad3d61/packages/core/src/config/plugin/instruction.ts#L88-L140) collects instructions from config documents and reads absolute paths. The [upstream test](https://github.com/anomalyco/opencode/blob/843a6c514e606b436a7fe713422ace0a93ad3d61/packages/core/test/instruction-discovery.test.ts#L283-L342) exercises absolute configured paths. This is source-level evidence, not a live session test.

The Paseo Policy workflow checks the generated files on PRs and proposes a synchronization PR when the upstream policy changes. It does not merge or deploy. To regenerate manually from a specific revision:

```bash
node .github/scripts/sync-paseo-policy.mjs --revision <dotfiles-commit-sha>
node .github/scripts/sync-paseo-policy.mjs --check
```

Review the generated diff and merge only when no active Paseo sessions would be interrupted. Runtime reads only local mounted configuration; GitHub is required for synchronization and CI, not inference.

## Authentication

The endpoint uses the existing daemon password. Nothing new is involved.

The `paseo` `ExternalSecret` maps the `password` field of the 1Password item `paseo` to the `PASEO_PASSWORD` env var. The daemon hashes that value with bcrypt at process start. A client sends the plaintext password:

```
Authorization: Bearer <daemon password>
```

The scheme is case-sensitive and must read exactly `Bearer`. A lowercase `bearer` fails with `401`. The daemon logs a rejection as `Rejected HTTP request with invalid daemon password`.

`/mcp/agents` is exempt from the global password middleware and authenticates inside the route. It accepts a per-run capability token or a valid daemon password bearer. The password path is the one a long-lived client uses.

If no daemon password is configured, the endpoint is open. `PASEO_PASSWORD` is present in the pod, so the endpoint is protected today. The `ExternalSecret` declares no `refreshInterval`, and the hash happens at process start, so a rotated password needs a pod restart to take effect.

### Rotating the password

One 1Password field — `password` in the item `paseo` — feeds both consumers, and nothing updates them atomically. The daemon re-hashes only at process start, and a container reads its environment only at start. Rotate in this order:

1. Rotate the `password` field of the 1Password item `paseo`.
2. Wait for both `ExternalSecret`s to sync. Verify each Secret separately against the new 1Password value without printing the value. Confirm that both values match the new value; a change in a combined digest does not prove that both Secrets have updated.
3. Restart Paseo first, so the daemon re-hashes the new value: `kubectl -n llm rollout restart deploy/paseo && kubectl -n llm rollout status deploy/paseo`.
4. Then restart OpenClaw, so its environment carries the new value: `kubectl -n llm rollout restart deploy/openclaw && kubectl -n llm rollout status deploy/openclaw`.

Between step 2 and the restarts, old and new values coexist, and OpenClaw's calls can `401` against the daemon until both pods run on the new value. Both deployments carry `reloader.stakater.com/auto: "true"`, so Reloader also rolls a pod when a Secret it consumes changes — but it does not order the two restarts, so expect the same transient `401` window either way.

## Client setup

Use an environment variable for the credential. Do not commit the password and do not paste it into a client file.

### Name the credential for the daemon it unlocks

The daemon reads its own password from `PASEO_PASSWORD`. A remote client must not reuse that name. A client host can also run its own local Paseo daemon, and that daemon holds a different password. OpenClaw therefore stores the value as `REMOTE_PASEO_PASSWORD`, filled from the same 1Password field through its own `ExternalSecret`. Use `REMOTE_PASEO_PASSWORD` in every remote client, and reserve `PASEO_PASSWORD` for the daemon process itself.

### OpenClaw

OpenClaw reads MCP servers from `mcp.servers` in `kubernetes/apps/base/llm/openclaw/configmap.yaml`. The registered entry is:

```javascript
paseo: {
  url: "https://paseo.jory.dev/mcp/agents",
  transport: "streamable-http",
  headers: {
    Accept: "application/json, text/event-stream",
    Authorization: "Bearer $${REMOTE_PASEO_PASSWORD}",
  },
},
```

Write the `Bearer ` prefix in the config. The prefix is not added for you, and a bare token fails with `401`.

The `$$` is a Flux escape, not an OpenClaw one. The `openclaw` Flux `Kustomization` sets `postBuild.substitute`. It rewrites `$${VAR}` to a literal `${VAR}` in the stored ConfigMap. OpenClaw then expands `${VAR}` from its own process environment at run time. The live ConfigMap shows this for the sibling entry: `Authorization: "Bearer ${WAYPOINT_API_KEY}"`.

When the variable is missing, `openclaw config validate` reports `Missing env var "REMOTE_PASEO_PASSWORD"` with the config path that references it, and marks the feature unavailable. The failure is loud rather than silent.

### OpenCode and a local Paseo session

OpenCode reads `mcp` in `opencode.json`:

```json
"mcp": {
  "paseo": {
    "type": "remote",
    "url": "https://paseo.jory.dev/mcp/agents",
    "enabled": true,
    "headers": {
      "Authorization": "Bearer {env:REMOTE_PASEO_PASSWORD}"
    }
  }
}
```

`{env:REMOTE_PASEO_PASSWORD}` is the OpenCode expansion syntax, and it also needs the literal `Bearer ` prefix. Export the variable in the environment that runs the client before you start it. Do not point a local session at the in-cluster daemon without the `https://` route, because the daemon rejects any other `Host` value.

A generic MCP client needs the same three pieces: the URL, the two headers with the `Bearer ` prefix, and `POST`. Prefer a real MCP client over hand-written HTTP, because the handshake and the streaming response carry protocol detail.

### Relationship to ToolHive

The daemon is not registered with the ToolHive MCP gateway, and no `MCPServer` object points at it. Clients connect to the daemon directly. In-cluster consumers that point at `http://vmcp-mcp-gateway-internal.llm:4483/mcp` reach other servers, not Paseo. The direct path keeps the credential boundary in one place: one daemon password and one internal route.

## OpenClaw integration

OpenClaw 2026.11.10 is the first client of this endpoint. It registers the daemon under `mcp.servers` with the name `paseo`, so each Paseo tool reaches a model as `paseo__<tool>`. The prefix comes from the shipped naming module, which joins the sanitized server name and the tool name with `__`. A server key that is already lowercase alphanumeric stays as it is, so the prefix here is `paseo`. Sibling servers keep their own prefix, and `toolhive__find_tool` in the existing configuration shows the same shape.

### Which agents can delegate

`mcp.servers` is global, so tool policy decides who can call these tools:

- Miso (`agents.entries.main`) receives `"paseo__*"` in `tools.alsoAllow`. That policy holds no `allow` list, so Miso is unfiltered today, and the entry records the delegation grant in the open instead of leaving it implicit.
- Saffron (`agents.entries.saffron`) receives `"paseo__*"` appended to its existing `tools.allow` list. This entry is the one that actually opens the tools.
- Matcha's and Sage's `allow` lists gain nothing — no Paseo tool and no wildcard — and a non-empty `allow` treats every name outside it as blocked, so both stay without Paseo tools. This change additionally removes `exec` from Matcha's list (see "Who can reach an agent" below); Sage's list is untouched.

The two restricted lists are therefore the enforcement point, and the change adds nothing to them. `openclaw config validate` accepts both glob entries, and the policy engine treats a `paseo__` prefix as a declared MCP server rather than an unknown name.

The glob is not an assumption. The pinned policy engine compiles allow entries as globs, and `paseo__*` matches `paseo__create_agent` and `paseo__unsubscribe_change_request` while leaving `toolhive__find_tool` and `exec` alone.

Delegation guidance for both agents is the `paseo-delegation` skill, installed locally in each delegated agent's workspace skill directory (`workspace/skills/paseo-delegation` for Miso, `workspace-saffron/skills/paseo-delegation` for Saffron). It is intentionally not projected through GitOps: no ConfigMap, volume mount, or `skills.load.extraDirs` entry ships in this repository, so the skill stays out of the shared skill root and Matcha and Sage never list it.

### Who can reach an agent

Discord routing already limits the two delegated agents, and the two restricted agents cannot hand work to them:

- The `default` and `saffron` accounts list only `${DISCORD_ADMIN_USER_ID}` under `guilds."*".users`, and channel-level `dmPolicy: "pairing"` gates direct messages. Only you drive Miso and Saffron.
- Sage answers in public guilds with `requireMention: true`, but its `allow` list holds no session tool, so it cannot message another agent.
- Matcha answers in the `matcha` channel without a mention, from any member. Its `allow` list holds no session tool — `sessions_spawn` is granted only to Saffron — so Matcha cannot message or spawn another agent.

The credential does not stay inside the tool list, and that is the limitation to understand. A tool allow list filters tool names. It does not confine a process.

Exec runs unsandboxed for the agents that hold it — Miso (unfiltered policy) and Saffron (`exec` in its `allow` list). `openclaw sandbox explain` reports `mode: off` and `runtime: direct` for `main`. Every OpenClaw secret also sits in the container environment, because `envFrom` puts it there. The pinned documentation states that exec environment overrides merge "on top of the inherited environment", so a spawned shell carries those values.

Two protections do not cover this case. The shell snapshot that drops secret-looking variables only covers variables read from shell startup files, not that inherited set. The secret egress proxy is off by default, and it only covers OpenClaw shared-store entries.

I confirmed that `WAYPOINT_API_KEY`, `GITHUB_TOKEN`, and `DISCORD_BOT_TOKEN` are present in that environment.

This change removes `exec` from Matcha's `allow` list, so a member of the `matcha` channel no longer has a shell path from Matcha to the Paseo credential or any other OpenClaw secret; Matcha can only use the tools its list names. The exposure returns if `exec` is ever granted back to a publicly reachable agent: before that, move the agent to its own Gateway or its own Secret, or sandbox it.

### Restart gating on this side too

OpenClaw carries `reloader.stakater.com/auto: "true"`, and an init container copies the projected ConfigMap over `~/.openclaw/openclaw.json` at every start. A config change therefore restarts OpenClaw and drops its in-flight conversations. Restart Paseo first, so the endpoint answers when OpenClaw first connects it. After a later change to the server definition, `openclaw mcp reload` clears cached runtimes without a restart. `openclaw mcp doctor paseo` checks the static shape, and `openclaw mcp probe paseo` connects. Both need the Gateway stopped, because they take exclusive ownership of local state.

## Tool catalog

Paseo 0.18.1 registers 43 tools. The list below comes from the tool registration sites in that release, so run `tools/list` after a restart to confirm the live set. Browser tools are opt-in and `speak` needs a voice session.

An external MCP caller receives the whole catalog. The server applies the per-provider `paseoTools` policy only when the request carries a caller agent id. That filter narrows what an injected in-cluster agent sees. It never narrows what you see over HTTPS.

Create work:

- `create_agent` starts an agent. Pass `workspaceId` to place it, and `initialPrompt` to give it the task. With `background: true` the agent stays out of default lists.
- `create_workspace` makes an isolated workspace, with a branch or a pull-request checkout.
- `create_schedule` and `create_heartbeat` keep running work on a timer after the call ends.
- `list_profiles`, `list_providers`, `list_models`, `inspect_provider`, and `list_hosts` supply the arguments the create tools need.

Send instructions:

- `send_agent_prompt` delivers a follow-up prompt. `activeTurnBehavior` picks `steer` to join the running turn or `interrupt` to replace it.
- `run_schedule_once` triggers a schedule now.
- `send_terminal_keys` writes keystrokes to a terminal.

Watch progress:

- `get_agent_status` reports state, and `get_agent_activity` reports what the agent did.
- `list_agents` covers current agents, and `includeBackground` adds hidden ones.
- `list_workspaces`, `list_terminals`, `list_schedules`, `inspect_schedule`, and `schedule_logs` cover the surrounding machinery.
- `list_pending_permissions` shows permission requests waiting on a human answer, and `respond_to_permission` answers one. See the risks below before you call the second.

Read results:

- `get_agent_status` and `get_agent_activity` are the intended result path for an external MCP client.
- `capture_terminal` returns the visible terminal buffer.
- `schedule_logs` returns run history for a schedule.

Stop work:

- `cancel_agent` aborts the current run and keeps the agent alive.
- `kill_agent` terminates the agent for good.
- `archive_agent` and `archive_workspace` retire an agent or a workspace.
- `kill_terminal`, `stop_workspace_script`, `pause_schedule`, `delete_schedule`, and `delete_heartbeat` stop the other long-lived units.

There is no tool that detaches an agent from the daemon. `update_agent`, `rename_workspace`, `set_agent_mode`, `list_workspace_scripts`, `start_workspace_script`, `resume_schedule`, `subscribe_change_request`, and `unsubscribe_change_request` cover the rest.

## Checks after the restart

Run these in order. Each one prints a status, and no command prints the password.

1. Confirm the pod is new and healthy:

   ```bash
   kubectl -n llm rollout status deploy/paseo
   ```

2. Confirm the enabled config reached the daemon home directory:

   ```bash
   kubectl -n llm exec deploy/paseo -c app -- grep -o '"mcp":[^}]*}' /home/paseo/.paseo/config.json
   ```

3. Complete the MCP handshake through the route, from inside the pod. Expect `200` and a server-info body. Do not expect a `Mcp-Session-Id` to persist, because the transport is stateless:

   ```bash
   kubectl -n llm exec -i deploy/paseo -c app -- sh -lc 'cat > /tmp/mcp.mjs && node /tmp/mcp.mjs' <<'EOF'
   const body = { jsonrpc: "2.0", id: 1, method: "initialize", params: {
     protocolVersion: "2025-03-26", capabilities: {}, clientInfo: { name: "probe", version: "0" } } };
   const r = await fetch("https://paseo.jory.dev/mcp/agents", { method: "POST",
     headers: { Accept: "application/json, text/event-stream", "Content-Type": "application/json",
       Authorization: `Bearer ${process.env.PASEO_PASSWORD}` },
     body: JSON.stringify(body) });
   console.log("authorized initialize:", r.status);
   console.log((await r.text()).slice(0, 400));
   EOF
   ```

4. List the tools with the same request shape and `"method": "tools/list"`. Compare the names against the catalog above.

5. Confirm the endpoint rejects bad credentials. Expect `401` for each row, and expect a different body from the disabled-state `404`:

   ```bash
   kubectl -n llm exec -i deploy/paseo -c app -- sh -lc 'cat > /tmp/auth.mjs && node /tmp/auth.mjs' <<'EOF'
   const body = { jsonrpc: "2.0", id: 1, method: "tools/list", params: {} };
   const pw = process.env.PASEO_PASSWORD;
   const cases = [["no token", null], ["wrong password", "Bearer definitely-not-it"],
     ["lowercase scheme", `bearer ${pw}`], ["correct", `Bearer ${pw}`]];
   for (const [label, value] of cases) {
     const headers = { Accept: "application/json, text/event-stream", "Content-Type": "application/json" };
     if (value) headers.Authorization = value;
     const r = await fetch("http://127.0.0.1:6767/mcp/agents", { method: "POST", headers, body: JSON.stringify(body) });
     console.log(label, "=>", r.status);
   }
   EOF
   ```

6. Confirm an agent can reach the endpoint from inside a Paseo session only if you enabled injection. With `injectIntoAgents: false` the Paseo catalog is absent, which is the expected result.

7. Read the daemon log for unexpected rejections. Filter the runtime metrics lines first, because they are large:

   ```bash
   kubectl -n llm logs deploy/paseo -c app --tail 400 | grep -v ws_runtime_metrics | grep -iE 'mcp|invalid daemon password'
   ```

## Checks after the OpenClaw restart

Run these once the endpoint answers and OpenClaw has restarted with the new Secret. Each command prints a status or a count, so no credential reaches your terminal.

1. Make sure that the OpenClaw Secret carries the key. Expect `1`:

   ```bash
   kubectl -n llm get secret openclaw -o json \
     | jq -r '[.data | keys[] | select(. == "REMOTE_PASEO_PASSWORD")] | length'
   ```

2. Make sure that external-secrets reports the source item healthy:

   ```bash
   kubectl -n llm get externalsecret openclaw
   ```

3. Complete MCP discovery through the route from inside the OpenClaw container, which reads the credential from its own environment. Expect `200` for both calls, and expect bare Paseo names such as `create_agent`, because OpenClaw adds the `paseo__` prefix itself:

   ```bash
   kubectl -n llm exec -i deploy/openclaw -c app -- sh -lc 'cat > /tmp/discover.mjs && node /tmp/discover.mjs' <<'EOF'
   const headers = {
     Accept: "application/json, text/event-stream",
     "Content-Type": "application/json",
     Authorization: `Bearer ${process.env.REMOTE_PASEO_PASSWORD}`,
   };
   const url = "https://paseo.jory.dev/mcp/agents";
   const call = (method, params) => fetch(url, { method: "POST", headers,
     body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }) });
   const init = await call("initialize", { protocolVersion: "2025-03-26", capabilities: {},
     clientInfo: { name: "openclaw-check", version: "0" } });
   console.log("initialize:", init.status);
   const tools = await call("tools/list", {});
   const body = await tools.text();
   const names = (body.match(/"name":"(\w+)"/g) ?? []).map((s) => s.slice(8, -1));
   console.log("tools/list:", tools.status, "count:", new Set(names).size);
   console.log("has create_agent:", names.includes("create_agent"), "| has respond_to_permission:", names.includes("respond_to_permission"));
   EOF
   ```

   A `401` here means the credential OpenClaw holds does not match the daemon. The daemon is the source of truth, so check the 1Password `paseo` item before you change anything else.

4. Make sure that only the two intended agents can call these tools. In the Control UI, open the composer menu, then Plugins, then Tool access, for each agent. Expect the Paseo tools under Miso and Saffron, and absent under Matcha and Sage.

5. Run one harmless delegation. Ask Miso on Discord to create a Paseo workspace, read one file in it, report the result, and archive the workspace. Make sure that `list_agents` shows no leftover agent when it finishes.

6. Confirm the boundary from the unprivileged side. Ask Sage to delegate work to Paseo. Sage must report that it has no such tool, because its `allow` list does not name any.

## Risks

One credential, one identity:

- The daemon password is shared. There is no per-client credential, no read-only role, and no attribution of who called what. A leaked password cannot be rotated for one client only.
- The same bearer authenticates the whole `/api/*` surface, not only the MCP endpoint. An MCP client that keeps the token can use non-MCP daemon routes too.

Delegation reach:

- `respond_to_permission` and `list_pending_permissions` let a caller answer permission prompts that belong to another agent. That replaces the human approval gate. Treat these two tools as the sharpest ones in the catalog.
- `create_terminal`, `send_terminal_keys`, and `capture_terminal` give a shell inside the daemon pod.
- The agents inherit broad credentials. The entrypoint writes `~/.git-credentials` from `GITHUB_TOKEN` in the `paseo` Secret. It also sets the git identity to the bot account. An agent therefore holds GitHub write access, plus the LiteLLM, Memini, and Context7 keys that sit in the environment.

Uncontrolled growth:

- No per-caller quota limits `create_agent`.
- `create_schedule` and `create_heartbeat` outlive the request and keep starting agents on a timer.
- An agent started with `background: true` stays out of the default `list_agents` output, so a caller can hide work.
- Recursion is off today, because `injectIntoAgents` is `false` and the injection path is gated on it. Turning it on makes every worker a potential spawner.

Shared state:

- `/workspace` and `worktrees.root` (`/workspace/worktrees`) live on one PVC. A caller that passes an existing `workspaceId` can enter the tree of a live interactive session. Require callers to create a worktree with `create_workspace` instead.
- Agents from different callers share the pod, its files, and its credentials.

Rate and behavior details:

- Each password check costs bcrypt work at cost 12. A flood of wrong passwords is CPU work, and nothing rate-limits it. This change adds no Envoy policy, by design.
- While the endpoint is disabled, callers see `404` before any `401`. Do not read that `404` as proof that a credential failed.

Separate, pre-existing disagreement:

- `helmrelease.yaml` sets `PASEO_RELAY_ENABLED: "true"`, while `config/paseo.json` sets `daemon.relay.enabled` to `false`. At 0.18.1 the env var wins, and the default relay endpoint is `relay.paseo.sh:443`. I saw no established `:443` peer and the `relayExternalSocketAttached` counters stayed at `0`, so an active relay path is unconfirmed. Reconcile the two values in a separate change.

## Version note

These statements describe Paseo 0.18.1, the pinned image `ghcr.io/joryirving/paseo:0.18.1@sha256:2e8a6ca7...`, built from `getpaseo/paseo` at `v0.18.1`. The endpoint path, the disabled-before-auth order, the `Bearer` casing rule, and the tool count all come from that revision.

The `v0.18.0` to `v0.18.1` delta touches none of the files behind these claims. `bootstrap.ts` keeps `/mcp/agents`, the stateless handler, and the gate-before-auth order. `auth.ts`, `config.ts`, and `agent/tools/paseo-tools.ts` are unchanged. Re-run the checks above after any Paseo version bump.
