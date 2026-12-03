import json, sys, os
src, out = sys.argv[1], sys.argv[2]
ids = ["gpt-6.2-sol","claude-fable-5-2","gemini-4-carbon","claude-opus-5-5","claude-sonnet-5-5","grok-4.7"]
d = {m["id"]: m for m in json.load(open(src))["data"]}
def fmt(x):
    s = repr(float(x)); return s[:-2] if s.endswith(".0") else s
for i in ids:
    m = d[i]; caps = m["capabilities"]
    feats = ["agent-thought"]
    if "tools" in caps: feats += ["tool-call","multi-tool-call","stream-tool-call"]
    if "vision" in caps: feats += ["vision"]
    feats += ["structured-output"]
    effs = m.get("reasoning_efforts") or []
    y = [f"model: {i}", "label:", f"  en_US: {m['display_name']}", "model_type: llm", "features:"]
    y += [f"  - {f}" for f in feats]
    y += ["model_properties:", "  mode: chat", f"  context_size: {m['context_length']}", "parameter_rules:",
          "  - name: temperature", "    use_template: temperature",
          "  - name: top_p", "    use_template: top_p",
          "  - name: max_tokens", "    use_template: max_tokens", "    default: 8192", "    min: 1", f"    max: {m['max_output_tokens']}"]
    if effs:
        y += ["  - name: reasoning_effort", "    label:", "      en_US: Reasoning effort", "    type: string", "    help:",
              "      en_US: How much the model reasons before it answers. Left empty, the model's own default applies.",
              "    required: false", "    options:"] + [f"      - {e}" for e in effs]
    y += ["  - name: response_format", "    label:", "      en_US: Response format", "    type: string", "    help:",
          "      en_US: text, any JSON object, or JSON that follows the schema below.", "    required: false", "    options:",
          "      - text", "      - json_object", "      - json_schema",
          "  - name: json_schema", "    use_template: json_schema",
          "pricing:", f"  input: \"{fmt(m['pricing']['input'])}\"", f"  output: \"{fmt(m['pricing']['output'])}\"",
          "  unit: \"0.000001\"", "  currency: USD", ""]
    open(os.path.join(out, f"{i}.yaml"), "w").write("\n".join(y))
open(os.path.join(out, "_position.yaml"), "w").write("".join(f"- {i}\n" for i in ids))
