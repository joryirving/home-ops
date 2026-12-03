import { readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";

function renderPolicy(source, paseoText, configMapText) {
  const names = ["paseo-daemon-system-prompt.md", "shared/agent-authority.md", "shared/agent-coordinator-workflow.md", "opencode-coordinator-prompt.md.tmpl", "opencode-coordinator-local-prompt.md.tmpl"];
  for (const name of names) {
    if (typeof source[name] !== "string" || !source[name].trim() || source[name].includes("{{")) {
      throw new Error(`Expected nonempty plain Markdown in ${name}; review source changes before synchronizing`);
    }
  }
  const dispatch = 'DISPATCH: For every Dispatch tool that accepts agentName, explicitly pass agentName="smurf". The remote MCP server does not inherit this container\'s environment.';
  const policy = source[names[0]];
  const instructions = [policy, source[names[1]], source[names[2]], dispatch].map(s => s.trimEnd()).join("\n\n") + "\n";
  const paseo = JSON.parse(paseoText);
  paseo.daemon.appendSystemPrompt = policy;
  const marker = "  opencode.json: |\n";
  const parts = configMapText.split(marker);
  if (parts.length !== 2) throw new Error("Expected exactly one opencode.json block");
  const [prefix, block] = parts;
  const lines = block.trimEnd().split("\n");
  if (lines.some(line => line.length && !line.startsWith("    "))) throw new Error("Unexpected content after opencode.json block");
  let json = lines.map(line => line.slice(4)).join("\n");
  const config = JSON.parse(json);
  function replaceOnce(text, from, to) {
    if (text.split(from).length !== 2) throw new Error("Expected exactly one generated field");
    return text.replace(from, () => to);
  }
  for (const [role, name] of [["coordinator", names[3]], ["coordinator-local", names[4]]]) {
    const oldPrompt = config.agent[role].prompt;
    if (typeof oldPrompt !== "string") throw new Error(`Missing prompt for ${role}`);
    const newPrompt = [source[name], dispatch, source[names[2]]].map(text => text.trimEnd()).join("\n\n");
    json = replaceOnce(json, JSON.stringify(oldPrompt), JSON.stringify(newPrompt));
    config.agent[role].prompt = newPrompt;
  }
  const path = "/etc/paseo/agent-policy.md";
  const previous = config.instructions;
  if (previous !== undefined && !Array.isArray(previous)) throw new Error("Invalid OpenCode instructions");
  const next = [...new Set([...(previous ?? []), path])];
  if (previous === undefined) {
    const schema = `"${"$"}schema": ${JSON.stringify(config.$schema)},`;
    json = replaceOnce(json, schema, `${schema}\n  "instructions": ${JSON.stringify(next)},`);
  } else {
    // Match the entire property so an unrelated array cannot be modified.
    const pattern = /("instructions"\s*:\s*)\[[^\n]*\]/g;
    const matches = [...json.matchAll(pattern)];
    if (matches.length !== 1) throw new Error("Expected one single-line instructions array");
    json = json.replace(pattern, (_, key) => key + JSON.stringify(next));
  }
  config.instructions = next;
  const parsed = JSON.parse(json);
  const sort = value => Array.isArray(value) ? value.map(sort) : value && typeof value === "object" ? Object.fromEntries(Object.keys(value).sort().map(k => [k, sort(value[k])])) : value;
  if (JSON.stringify(sort(parsed)) !== JSON.stringify(sort(config))) throw new Error("OpenCode render changed unrelated settings");
  const configmap = prefix + marker + json.split("\n").map(line => line ? "    " + line : "").join("\n") + "\n";
  return { "config/paseo.json": JSON.stringify(paseo, null, 2) + "\n", "configmap.yaml": configmap, "config/agent-policy.md": instructions };
}

const root = fileURLToPath(new URL("../../", import.meta.url));
const app = path.join(root, "kubernetes/apps/base/llm/paseo");
const pinPath = path.join(app, "policy-revision.txt");
const args = process.argv.slice(2);
const check = args[0] === "--check";
if (!(args.length === 0 || (check && args.length === 1) || (args[0] === "--revision" && args.length === 2))) {
  throw new Error("Usage: node .github/scripts/sync-paseo-policy.mjs [--check | --revision SHA]");
}
const revision = args[0] === "--revision" ? args[1] : (await readFile(pinPath, "utf8")).trim();
if (!/^[0-9a-f]{40}$/.test(revision)) throw new Error("Expected a full dotfiles commit SHA");
const names = ["paseo-daemon-system-prompt.md","shared/agent-authority.md","shared/agent-coordinator-workflow.md","opencode-coordinator-prompt.md.tmpl","opencode-coordinator-local-prompt.md.tmpl"];
const source = Object.fromEntries(await Promise.all(names.map(async name => {
  const url = `https://raw.githubusercontent.com/joryirving/dotfiles/${revision}/home/.chezmoitemplates/${name}`;
  const response = await fetch(url, { signal: AbortSignal.timeout(15000) });
  if (!response.ok) throw new Error(`Cannot read ${name} at ${revision}: HTTP ${response.status}`);
  return [name, await response.text()];
})));
const generated = renderPolicy(source, await readFile(path.join(app, "config/paseo.json"), "utf8"), await readFile(path.join(app, "configmap.yaml"), "utf8"));
generated["policy-revision.txt"] = revision + "\n";
let drift = false;
for (const [name, content] of Object.entries(generated)) {
  const target = path.join(app, name);
  if (check) {
    const existing = await readFile(target, "utf8").catch(error => {
      if (error.code === "ENOENT") return null;
      throw error;
    });
    if (existing !== content) {
      console.error(`Policy drift: ${name}`);
      drift = true;
    }
  } else {
    await writeFile(target, content);
  }
}
if (drift) process.exitCode = 1;
else console.log(`Paseo policy ${check ? "verified" : "synchronized"} at ${revision}`);
