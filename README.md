# Impact Relay

Model provider plugin for [Dify](https://dify.ai) that connects to [Impact Relay](https://impact-relay.com): GPT, Claude, Gemini and Grok chat models and two free embedding models through one API key and one prepaid balance, over Impact Relay's OpenAI-compatible API at `https://api.impact-relay.com/v1`.

Besides sending chat requests, the plugin itself:

- **Routes**: `auto` is a model in the list, with a **Preset** parameter that sends the request to one of your routing presets; every model has a **Fallback model** parameter, and the plugin moves the request to that model when the first one fails.
- **Retries**: failed requests are sent again, up to **Max retries** times, waiting for `Retry-After`.
- **Meters**: Dify records the cost Impact Relay billed for each request (`usage.cost`), priced on the model that answered.
- **Discovers models**: a model added by ID gets its context window, output limit, tool and image support, reasoning levels and prices from your key's live model list.

Each is described under [What the plugin does](#what-the-plugin-does), with what stays on the Impact Relay service.

Source repository: https://github.com/impact-tools/impact-relay-dify-plugin

## Models

The plugin ships every model that Impact Relay's model list (`GET /v1/models`, also https://impact-relay.com/models) returned when this version was built: 38 chat models from OpenAI, Anthropic, Google and xAI plus several free models, and `auto`, each with its context window, output limit, tool and image support, reasoning-effort levels and price per 1M tokens. These are shown first:

| Model ID | Context | Max output | Input / output, USD per 1M tokens |
|---|---|---|---|
| `gpt-6.2-sol` | 872,000 | 128,000 | 0.10 / 0.50 |
| `claude-fable-5-2` | 1,000,000 | 128,000 | 1.60 / 6.40 |
| `gemini-4-carbon` | 1,048,576 | 65,536 | 0.40 / 2.50 |
| `claude-opus-5-5` | 1,000,000 | 128,000 | 0.40 / 2.00 |
| `claude-sonnet-5-5` | 1,000,000 | 128,000 | 0.20 / 1.00 |
| `grok-4.7` | 500,000 | 128,000 | 0.10 / 0.30 |

Dify reads a plugin's model list from the files in the package, so the list is fixed per plugin version. In the source repository, a scheduled workflow regenerates it from `/v1/models` with `scripts/generate_models.py` and opens a pull request when it changes; new versions are released from there. Models whose IDs mark them as abliterated or uncensored are not in the predefined list. Prices can change; the model list is the current source. Cached input is billed at a lower rate, shown on the model list.

A model added to Impact Relay after this version, or any other model your key can call, can be added as a custom model by its ID alone, and so can `preset/<slug>`, one of the routing presets you created on https://impact-relay.com/presets. The plugin reads the rest from your key's model list.

Embedding models, for knowledge bases: `qwen3-embedding-0.6b` and `bge-m3` (1,024-dimensional vectors, inputs up to 8,192 tokens). Embeddings are free on Impact Relay and need no balance. Another embedding model from https://impact-relay.com/models can be added by ID.

## What the plugin does

### Routing

- **`auto` and presets.** With the model `auto`, Impact Relay picks the model and reasoning effort for each conversation from your default preset ([Smart routing](https://impact-relay.com/docs/auto-routing)). Put a preset's ID in the **Preset** parameter of `auto` and the plugin sends the request to `preset/<ID>` instead, so one Dify app can use one preset and another app a different one, without adding a model for each. The choice of the model for a message is made by the Impact Relay service, not by the plugin.
- **Fallback model.** Every model has a **Fallback model** parameter: a model ID, `auto` or `preset/<slug>`. When the request to the chosen model fails with `404` (the model is unknown or unavailable right now), `429` or `5xx`, or the connection fails, the plugin sends the same request to the fallback model. Code: `models/recovery.py`, `models/llm/llm.py` (`_invoke`).

### Retries

**Max retries** (0 to 3, default 2) is how many times the plugin sends a request again to the same model after `429`, `500`, `502`, `503`, `504` or a failed connection. It waits as long as the `Retry-After` header says, or 0.5, 1 and 2 seconds without one; all waits of one request together stay under 20 seconds, and a longer `Retry-After` ends the retries. `400`, `401`, `402` and `413` are never retried or sent to the fallback model. Neither is a read timeout, or an answer that has started: a stream that breaks midway is reported as an error, not replayed. Per Impact Relay's billing rules, a request that returns nothing costs nothing.

### Cost in Dify

Impact Relay returns what each request took from your balance in `usage.cost`. The plugin records it as the request's total price in Dify, for streamed and non-streamed answers, so the price is right when cached input was billed lower and when `auto`, a preset or the fallback model answered. The unit prices Dify shows are the list prices of the model that answered: the plugin reads its ID from the `x-impact-routed-model` header. Without `usage.cost` in a response, Dify's total is tokens times list price. Code: `models/llm/llm.py` (`_get_response_usage`).

### Model list for custom models

When you add a model by ID, the plugin looks it up in `GET /v1/models` with your key and fills in its name, context window, output limit, tool and image support, reasoning-effort levels and prices. The list is kept in memory for five minutes. A value you type in the form is used instead of the list's. Code: `models/common.py` (`lookup_model`), `models/llm/llm.py` (`get_customizable_model_schema`).

### What stays on Impact Relay

The plugin does not do these; they are settings of your Impact Relay account that apply to the plugin's requests: choosing a model for each message of `auto` and presets, per-key monthly spending limits, prompt caching and its lower cached-input price, web search and image descriptions for models without them, and the request log.

## Setup

1. Sign up at https://impact-relay.com with your email and add credits to your account. A chat request needs credits; listing models does not.
2. Create an API key on https://impact-relay.com/api-keys. A separate key for Dify is a good idea: you can give it a **Monthly limit, USD** so it cannot spend more than that per calendar month (requests then return `402`), and its traffic shows separately in Logs.
3. In Dify, open **Settings > Model Provider**, find **Impact Relay**, click **Setup** and paste the key (`sk-imp-...`). The key is checked with a `GET /v1/models` request, which costs nothing; no chat request is made.
4. Choose an Impact Relay model in your app or workflow.

To add a custom model, click **Add Model** and enter the model ID (for example `preset/my-preset`). Leave the other fields empty to take them from your key's model list, or fill one in to override it. The ID of a chat model is checked against your key's model list, again without a paid request; an embedding model is checked by embedding one word, which is free.

## Usage notes

- Connection requirements: outbound HTTPS from the Dify plugin runtime to `api.impact-relay.com`. The base URL is fixed in the plugin.
- Streaming responses ask for usage in the last chunk, so Dify records the tokens and the cost Impact Relay bills. Each request's cost is also visible in Logs on https://impact-relay.com/logs.
- When a request fails, the error names the status, Impact Relay's error code and request ID, and each model the plugin tried.
- Reasoning returned by the model (`reasoning_content`) is shown as the model's thinking in Dify.

## Privacy

See [PRIVACY.md](PRIVACY.md) and https://impact-relay.com/privacy.

## Support

support@impact-relay.com, Telegram @impact_sup. Documentation: https://impact-relay.com/docs/quickstart
