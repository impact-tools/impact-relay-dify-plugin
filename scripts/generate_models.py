"""Regenerate models/llm/*.yaml and _position.yaml from Impact Relay's model list.

Dify reads a plugin's model list from the YAML files in the package: the plugin
daemon accepts only the `predefined-model` and `customizable-model` configurate
methods and has no action that lists models at runtime. So the list is kept
current by regenerating the YAMLs from GET /v1/models and releasing a new version.

Usage:
    python scripts/generate_models.py                              # fetch live list (public, no key)
    python scripts/generate_models.py --input models.json          # from a saved response
    python scripts/generate_models.py --include-uncensored         # keep abliterated/uncensored ids

GET /v1/models is public: no key is needed (a key, if set, is sent but not required). `auto` is in the
list; `preset/<slug>` IDs are left out (presets belong to one account): users pick one in the
`preset` parameter of `auto` or add it as a custom model.
"""

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LLM_DIR = ROOT / "models" / "llm"
CATALOG = ROOT / "scripts" / "catalog.json"
API = "https://api.impact-relay.com/v1/models"

# Shown first in Dify, in this order, when present in the list.
FEATURED = ["gpt-6.2-sol", "claude-fable-5-2", "gemini-4-carbon", "claude-opus-5-5", "claude-sonnet-5-5", "grok-4.7", "auto"]
UNCENSORED_MARKERS = ("abliterated", "uncensored")


def fetch(api_key: "str | None" = None) -> dict:
    headers = {"User-Agent": "impact-relay-dify-plugin-generator"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(API, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def is_preset(model_id: str) -> bool:
    return model_id.startswith("preset/")


# Appended to every model: settings the plugin acts on itself (models/recovery.py).
RECOVERY_RULES = [
    "  - name: fallback_model",
    "    label:",
    "      en_US: Fallback model",
    "    type: string",
    "    help:",
    "      en_US: A model ID, auto or preset/<slug>. The plugin sends the request to it when this model fails with 404, 429 or 5xx, or can't be reached, before any part of the answer has arrived. Left empty, no other model is tried.",
    "    required: false",
    "  - name: max_retries",
    "    label:",
    "      en_US: Max retries",
    "    type: int",
    "    help:",
    "      en_US: How many times the plugin sends the request again to the same model after 429, 500, 502, 503, 504 or a failed connection. It waits for Retry-After, or 0.5, 1 and 2 seconds, up to 20 seconds in all.",
    "    required: false",
    "    default: 2",
    "    min: 0",
    "    max: 3",
]

# Only on `auto`: the plugin turns a preset chosen here into a request to preset/<slug>.
PRESET_RULE = [
    "  - name: preset",
    "    label:",
    "      en_US: Preset",
    "    type: string",
    "    help:",
    "      en_US: The ID of one of your routing presets on https://impact-relay.com/presets. The plugin then sends the request to preset/<ID>. Left empty, auto uses your default preset.",
    "    required: false",
]


def is_uncensored(model_id: str) -> bool:
    return any(marker in model_id for marker in UNCENSORED_MARKERS)


def price(value) -> str:
    text = format(float(value), "f").rstrip("0").rstrip(".")
    return text or "0"


def to_yaml(m: dict) -> str:
    caps = m.get("capabilities") or []
    features = ["agent-thought"] if "reasoning" in caps else []
    if "tools" in caps:
        features += ["tool-call", "multi-tool-call", "stream-tool-call"]
    if "vision" in caps:
        features.append("vision")
    features.append("structured-output")
    label = json.dumps(m.get("display_name") or m["id"])
    lines = [f"model: {m['id']}", "label:", f"  en_US: {label}", "model_type: llm", "features:"]
    lines += [f"  - {f}" for f in features]
    lines += [
        "model_properties:",
        "  mode: chat",
        f"  context_size: {int(m['context_length'])}",
        "parameter_rules:",
        "  - name: temperature",
        "    use_template: temperature",
        "  - name: top_p",
        "    use_template: top_p",
        "  - name: max_tokens",
        "    use_template: max_tokens",
        f"    default: {min(8192, int(m['max_output_tokens']))}",
        "    min: 1",
        f"    max: {int(m['max_output_tokens'])}",
    ]
    efforts = m.get("reasoning_efforts") or []
    if efforts:
        lines += [
            "  - name: reasoning_effort",
            "    label:",
            "      en_US: Reasoning effort",
            "    type: string",
            "    help:",
            "      en_US: How much the model reasons before it answers. Left empty, the model's own default applies.",
            "    required: false",
            "    options:",
        ] + [f"      - {e}" for e in efforts]
    lines += [
        "  - name: response_format",
        "    label:",
        "      en_US: Response format",
        "    type: string",
        "    help:",
        "      en_US: text, any JSON object, or JSON that follows the schema below.",
        "    required: false",
        "    options:",
        "      - text",
        "      - json_object",
        "      - json_schema",
        "  - name: json_schema",
        "    use_template: json_schema",
    ]
    if m["id"] == "auto":
        lines += PRESET_RULE
    lines += RECOVERY_RULES
    pricing = m.get("pricing") or {}
    if "input" in pricing and "output" in pricing:
        lines += [
            "pricing:",
            f'  input: "{price(pricing["input"])}"',
            f'  output: "{price(pricing["output"])}"',
            '  unit: "0.000001"',
            "  currency: USD",
        ]
    return "\n".join(lines) + "\n"


def select(data: list[dict], include_uncensored: bool) -> list[dict]:
    keep = []
    for m in data:
        mid = m.get("id", "")
        if not mid or is_preset(mid) or (not include_uncensored and is_uncensored(mid)):
            continue
        if not m.get("context_length") or not m.get("max_output_tokens"):
            continue
        keep.append(m)
    featured = [m for f in FEATURED for m in keep if m["id"] == f]
    return featured + [m for m in keep if m["id"] not in FEATURED]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", help="saved GET /v1/models response instead of a live request")
    parser.add_argument("--include-uncensored", action="store_true")
    args = parser.parse_args()

    if args.input:
        payload = json.loads(Path(args.input).read_text())
    else:
        payload = fetch(os.environ.get("IMPACT_API_KEY"))

    models = select(payload.get("data", []), args.include_uncensored)
    if not models:
        print("No models in the response; leaving files unchanged", file=sys.stderr)
        return 1

    for old in LLM_DIR.glob("*.yaml"):
        old.unlink()
    for m in models:
        (LLM_DIR / f"{m['id']}.yaml").write_text(to_yaml(m))
    (LLM_DIR / "_position.yaml").write_text("".join(f"- {m['id']}\n" for m in models))

    fields = ("id", "display_name", "owned_by", "context_length", "max_output_tokens", "capabilities", "reasoning_efforts", "pricing")
    CATALOG.write_text(json.dumps([{k: m.get(k) for k in fields} for m in models], indent=2) + "\n")
    print(f"Wrote {len(models)} models")
    return 0


if __name__ == "__main__":
    sys.exit(main())
