#!/usr/bin/env python3
"""Check client references, token budgets and advertised input modalities.

The served set is the union of two things, and using either alone is wrong:

  * `LiteLLMModel` CRs under litellm/models/ -- their `spec.modelName`.
  * llmkube `InferenceService` resources. The litellm-operator projects each
    Ready one into a `LiteLLMModel` named after the InferenceService, so those
    groups are real but exist nowhere in git as a CR. Checking against the CRs
    alone reports every `llama-*` reference as stale.

Deriving projections from the InferenceService names rather than the cluster
keeps this runnable offline, and errs safe: git holds a superset of what is
Ready, so the check cannot invent a stale reference.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
LLM = ROOT / "kubernetes/apps/base/llm"


def docs(path: Path, strict: bool = False):
    """Yield the mapping documents in a YAML file.

    With strict=True the file is required to parse and to contain at least one
    mapping; a truncated or emptied manifest would otherwise contribute zero
    references and let the check pass while the file is broken. The tree-wide
    InferenceService sweep stays lenient, since it legitimately encounters
    list-valued YAML it does not care about.
    """
    try:
        loaded = list(yaml.safe_load_all(path.read_text()))
    except yaml.YAMLError as exc:
        if not strict:
            return
        print(f"{path}: not parseable as YAML -- {exc}", file=sys.stderr)
        raise SystemExit(2)
    if strict and not any(isinstance(d, dict) for d in loaded):
        print(f"{path}: contains no YAML documents -- truncated or emptied?", file=sys.stderr)
        raise SystemExit(2)
    yield from (d for d in loaded if isinstance(d, dict))


def catalog() -> dict[str, list[dict]]:
    groups = {}
    directory = LLM / "litellm/models"
    for resource in next(docs(directory / "kustomization.yaml", strict=True))["resources"]:
        for doc in docs(directory / resource, strict=True):
            if doc.get("kind") == "LiteLLMModel":
                spec = doc["spec"]
                groups.setdefault(spec["modelName"], []).append(spec)
    return groups


def served(groups: dict) -> set[str]:
    names = set(groups)
    for path in (ROOT / "kubernetes").rglob("*.yaml"):
        for doc in docs(path):
            if doc.get("kind") == "InferenceService":
                names.add(doc["metadata"]["name"])
    return names


def known(ref: str, names: set[str]) -> bool:
    """A reference may carry a provider prefix (`litellm/llama-strix`), and a
    served name may itself contain a slash (`chatgpt/gpt-5.6-sol`)."""
    return ref in names or ref.split("/", 1)[-1] in names


def refs_from_virtualkeys() -> list[tuple[str, str]]:
    out = []
    # app-scoped keys (litellmkey.yaml) live with their app, not in virtualkeys/
    paths = list((LLM / "litellm/virtualkeys").glob("*.yaml")) + sorted(LLM.glob("*/litellmkey.yaml"))
    for path in paths:
        for doc in docs(path, strict=True):
            if doc.get("kind") == "LiteLLMVirtualKey":
                for m in doc["spec"].get("models", []):
                    out.append((f"virtualkey {path.parent.name}/{path.stem}", m))
    return out


def routes(groups, fallbacks, name, path=()):
    if name in path or not groups.get(name):
        raise ValueError(f"cyclic or missing route: {' -> '.join((*path, name))}")
    yield from groups[name]
    for target in fallbacks.get(name, []):
        yield from routes(groups, fallbacks, target, (*path, name))


def limits(name, deployments):
    infos = [spec['info'] for spec in deployments]
    # Without an explicit total, treat the input ceiling as the entire window.
    ceiling = 16384 if name.endswith('-pool') or name == 'nemochonk-nano' else 131072
    if name == 'free-pool':
        ceiling = 32768
    output = min(ceiling, *(info['maxOutputTokens'] for info in infos))
    context = min(min(info.get('maxTokens', info['maxInputTokens']), info['maxInputTokens'] + output)
                  for info in infos)
    if not 0 < output < context:
        raise ValueError(f'{name}: no room for input with {output} output tokens')
    budget = {'context': context}
    # OpenCode subtracts a second reserve from explicit input limits.
    if context > min(info['maxInputTokens'] for info in infos):
        budget['input'] = context - output
    budget['output'] = output
    return budget


def courier_models(resolved):
    key = next(d for d in docs(LLM / 'courier/litellmkey.yaml', strict=True)
               if d['kind'] == 'LiteLLMVirtualKey' and d['metadata']['name'] == 'courier')
    providers = {'litellm': {}, 'litellm-anthropic': {}}
    for name in key['spec']['models']:
        deployments = resolved[name]
        modes = {spec['info']['mode'] for spec in deployments}
        if modes == {'messages'}:
            provider = 'litellm-anthropic'
        elif modes <= {'chat', 'responses'}:
            provider = 'litellm'
        else:
            raise ValueError(f'{name}: incompatible Courier modes {modes}')
        providers[provider][name] = {'name': name, 'limit': limits(name, deployments)}

    values = next(docs(LLM / 'courier/helmrelease.yaml', strict=True))['spec']['values']
    for lane, profile in values['laneProfiles'].items():
        for role, ref in profile['roles'].items():
            provider, _, name = ref.partition('/')
            if name not in providers.get(provider, {}):
                raise ValueError(f'{lane}/{role}: {ref} not in the Courier catalog for this provider')
    return providers


def generated_files(resolved):
    path = LLM / 'courier/externalsecret.yaml'
    courier = next(d for d in docs(path, strict=True) if d['metadata']['name'] == 'courier-executor')
    content = courier['spec']['target']['template']['data']['OPENCODE_CONFIG_CONTENT']
    config = json.loads(content)
    providers = courier_models(resolved)
    if config['provider'].keys() != providers.keys():
        raise ValueError('Unexpected Courier provider set')
    for provider, models in providers.items():
        config['provider'][provider]['models'] = models
    raw = path.read_text()
    before = '\n'.join('          ' + line for line in content.splitlines())
    if raw.count(before) != 1:
        raise ValueError(f'{path}: expected a single indented OPENCODE_CONFIG_CONTENT block')
    after = '\n'.join('          ' + line for line in json.dumps(config, indent=2).splitlines())
    yield path, raw.replace(before, after)

    path = LLM / 'openclaw/configmap.yaml'

    def pool_row(match):
        name = match['name']
        budget = limits(name, resolved[name])
        row, count = re.subn(r'contextWindow: \d+, maxTokens: \d+',
                             f"contextWindow: {budget['context']}, maxTokens: {budget['output']}", match[0])
        if count != 1:
            raise ValueError(f'{name}: expected one OpenClaw pool budget')
        return row

    yield path, re.sub(r'^\s*\{ id: "(?P<name>[^"\n]+-pool)", .*$',
                       pool_row, path.read_text(), flags=re.MULTILINE)


def client_limits(groups):
    # OpenClaw embeds one JSON5 model per line, separate from its agent definitions.
    config = next(docs(LLM / "openclaw/configmap.yaml", strict=True))["data"]["openclaw.json"]
    rows = re.findall(r'^\s*\{ id: "([^"]+)"(.*cost:.*)$', config, re.MULTILINE)
    if not rows:
        raise ValueError("no OpenClaw models found")
    for name, row in rows:
        limits = dict(re.findall(r'(contextWindow|maxTokens):\s*(\d+)', row))
        media = re.search(r'input:\s*\[([^]]*)\]', row)
        if not media:
            raise ValueError(f"{name}: missing OpenClaw input modalities")
        if name.endswith("-pool") or name.startswith("MiniMax-"):
            yield "OpenClaw", name, int(limits["contextWindow"]), int(limits["maxTokens"]), None, media[1]
            continue
        # LiteLLM advertises group maxima. Check those against every deployment.
        infos = [spec["info"] for spec in groups.get(name, [])]
        context = max((info["maxInputTokens"] for info in infos), default=0)
        output = max((info["maxOutputTokens"] for info in infos), default=0)
        yield "OpenClaw", name, context, min(output, int(limits.get("maxTokens", output))), None, media[1]
        yield "OpenClaw fallback", name, 131072, 8192, None, media[1]

    courier = next(d for d in docs(LLM / "courier/externalsecret.yaml", strict=True)
                   if d["metadata"]["name"] == "courier-executor")
    data = courier["spec"]["target"]["template"]["data"]
    for provider in json.loads(data["OPENCODE_CONFIG_CONTENT"])["provider"].values():
        for name, model in provider["models"].items():
            budget = model["limit"]
            yield "Courier", name, budget["context"], budget["output"], budget.get("input"), ""

    dispatch = next(docs(LLM / "dispatch/helmrelease.yaml", strict=True))
    env = dispatch["spec"]["values"]["controllers"]["main"]["containers"]["main"]["env"]
    cap = int(env["DISPATCH_GROOMER_MODEL_CONTEXT_TOKENS"])
    yield "Dispatch", env["DISPATCH_GROOMER_MODEL"], cap, 0, cap, ""


def engine_limits():
    for path in (LLM / "litellm").glob("*.yaml"):
        for doc in docs(path):
            if doc.get("kind") != "InferenceService":
                continue
            spec = doc["spec"]
            args = " ".join(spec.get("command", []) + spec.get("args", []))
            for env in spec.get("env", []):
                if env["name"] == "QE_EXTRA_ARGS":
                    args += " " + env["value"]
            limits = {int(n) for n in re.findall(r'--(?:max-ctx|context)\s+(\d+)', args)}
            if spec.get("contextSize"):
                limits.add(spec["contextSize"])
            name = doc["metadata"]["name"]
            if len(limits) > 1:
                raise ValueError(f"{name}: conflicting engine limits {limits}")
            if limits:
                yield name, limits.pop()


def budget_errors(groups: dict, clients: list):
    engines = dict(engine_limits())
    for name, deployments in groups.items():
        for spec in deployments:
            info = spec["info"]
            host = spec["params"].get("apiBase", "").split("://")[-1].split(".")[0]
            if info.get("mode") == "chat" and host in engines and info.get("maxTokens") != engines[host]:
                yield f"{name}: maxTokens must match {host} context {engines[host]}"
            if "maxTokens" in info and info["maxInputTokens"] + info["maxOutputTokens"] > info["maxTokens"]:
                yield f"{name}: input plus output exceeds total context"

    for client, name, context, output, explicit_input, media in clients:
        if name not in groups:
            yield f"{client} {name}: missing LiteLLM budget"
        # A request can land on any deployment, not just the first listed row.
        for spec in groups.get(name, []):
            info = spec["info"]
            label = f'{client} {name} via {spec["params"]["model"]}'
            input_cap = info["maxInputTokens"]
            total = info.get("maxTokens", input_cap)
            if not 0 < context <= total or not 0 <= output <= min(context, info["maxOutputTokens"]):
                yield f"{label}: context/output {context}/{output} exceeds {total}/{info['maxOutputTokens']}"
            requested = context - output if explicit_input is None else explicit_input
            if not 0 < requested <= input_cap or requested + output > context:
                yield f"{label}: input {requested} exceeds input or context budget"
            if '"image"' in media and not info.get("supportsVision"):
                yield f"{label}: vision not advertised"
            if '"video"' in media and not info.get("extra", {}).get("supports_video_input"):
                yield f"{label}: video not advertised"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--generate', action='store_true', help='Update Courier models and OpenClaw pool budgets')
    args = parser.parse_args()
    groups = catalog()
    names = served(groups)
    if not names:
        print("no model definitions found -- has the layout moved?", file=sys.stderr)
        return 2

    router = next(docs(LLM / 'litellm/litellmproxy.yaml', strict=True))['spec']['routerSettings']
    fallbacks = {}
    for rule in router.get('fallbacks', []):
        for source, targets in rule.items():
            fallbacks.setdefault(source, []).extend(targets)
    resolved = {name: list(routes(groups, fallbacks, name)) for name in groups}
    stale_files = []
    for path, rendered in generated_files(resolved):
        if rendered != path.read_text():
            if args.generate:
                path.write_text(rendered)
            else:
                stale_files.append(str(path.relative_to(ROOT)))
    if stale_files:
        print('Stale model catalogs:', *stale_files, sep='\n', file=sys.stderr)
        print('Run python3 .github/scripts/check-model-catalogs.py --generate', file=sys.stderr)
        return 1

    refs = refs_from_virtualkeys()
    clients = list(client_limits(groups))
    refs.extend((client, name) for client, name, *_ in clients)
    errors = list(budget_errors(resolved, clients))
    if errors:
        print(*errors, sep="\n", file=sys.stderr)
        return 1

    stale = sorted({(where, ref) for where, ref in refs if not known(ref, names)})
    if stale:
        print("Model references that litellm does not serve:\n", file=sys.stderr)
        for where, ref in stale:
            print(f"  {where}: {ref}", file=sys.stderr)
        print(
            f"\nServed groups ({len(names)}):\n  " + "  ".join(sorted(names)),
            file=sys.stderr,
        )
        return 1

    print(f"{len(refs)} references checked against {len(names)} served groups -- all resolve")
    return 0


if __name__ == "__main__":
    sys.exit(main())
