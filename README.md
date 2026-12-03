# Impact Relay

Model provider plugin for [Dify](https://dify.ai) that connects to [Impact Relay](https://impact-relay.com): GPT, Claude, Gemini and Grok chat models through one API key and one prepaid balance, over Impact Relay's OpenAI-compatible API at `https://api.impact-relay.com/v1`.

Source repository: https://github.com/regimen9u/impact-relay-dify-plugin

## Models

Predefined chat models, with context window, output limit, features and prices from the public model list (https://impact-relay.com/models):

| Model ID | Context | Max output | Input / output, USD per 1M tokens |
|---|---|---|---|
| `gpt-6.2-sol` | 872,000 | 128,000 | 0.10 / 0.50 |
| `claude-fable-5-2` | 1,000,000 | 128,000 | 1.60 / 6.40 |
| `gemini-4-carbon` | 1,048,576 | 65,536 | 0.40 / 2.50 |
| `claude-opus-5-5` | 1,000,000 | 128,000 | 0.40 / 2.00 |
| `claude-sonnet-5-5` | 1,000,000 | 128,000 | 0.20 / 1.00 |
| `grok-4.7` | 500,000 | 128,000 | 0.10 / 0.30 |

All six support tool calling, image input, structured output (`response_format`) and a `reasoning_effort` parameter. Prices can change; the model list is the current source. Cached input is billed at a lower rate, shown on the model list.

Any other model on the list can be added as a custom model by its ID, and so can:

- `auto`: Impact Relay picks the model and reasoning effort for each conversation from your default preset ([Smart routing](https://impact-relay.com/docs/auto-routing)).
- `preset/<slug>`: one of the routing presets you created on https://impact-relay.com/presets.

## Setup

1. Sign up at https://impact-relay.com with your email and top up the balance on the Billing page (card, SBP or crypto). A request needs a balance or plan credits; listing models does not.
2. Create an API key on https://impact-relay.com/api-keys. A separate key for Dify is a good idea: you can give it a **Monthly limit, USD** so it cannot spend more than that per calendar month (requests then return `402`), and its traffic shows separately in Logs.
3. In Dify, open **Settings > Model Provider**, find **Impact Relay**, click **Setup** and paste the key (`sk-imp-...`). The key is checked with a free `GET /v1/models` request; no chat request is made and nothing is charged.
4. Choose an Impact Relay model in your app or workflow.

To add a custom model, click **Add Model**, enter the model ID (for example `auto`), its context size and output limit from the model list, and whether it takes tools and images. The ID is checked against your key's model list, again without a paid request.

## Usage notes

- Connection requirements: outbound HTTPS from the Dify plugin runtime to `api.impact-relay.com`. The base URL is fixed in the plugin.
- Streaming responses ask for usage in the last chunk, so Dify records the tokens Impact Relay bills. Each request's cost is also visible in Logs on https://impact-relay.com/logs.
- Reasoning returned by the model (`reasoning_content`) is shown as the model's thinking in Dify.

## Privacy

See [PRIVACY.md](PRIVACY.md) and https://impact-relay.com/privacy.

## Support

support@impact-relay.com, Telegram @impact_sup. Documentation: https://impact-relay.com/docs/quickstart
