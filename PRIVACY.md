# Privacy Policy

This plugin connects Dify to the Impact Relay API. Impact Relay's own privacy policy is at https://impact-relay.com/privacy and governs the data the service processes.

## What the plugin sends

- **Request content**: the messages, images, tool definitions and model parameters of each Dify model call are sent over HTTPS to `https://api.impact-relay.com/v1/chat/completions`. When a request fails and the plugin retries it or sends it to the fallback model you set, the same content is sent again to the same address. Texts to embed are sent to `https://api.impact-relay.com/v1/embeddings`. Impact Relay passes the content to the provider of the chosen model (for example OpenAI, Anthropic, Google or xAI), which processes it under its own terms and privacy policy. For the `auto` model and presets, the latest messages of the conversation also go to Impact Relay's routing service, with secrets and code blocks removed, to choose the model.
- **API key**: your Impact Relay API key is stored by Dify as a secret credential and sent only in the `Authorization` header to `api.impact-relay.com`.
- **Key check and model list**: saving the key, adding a custom model or reading a custom model's settings sends a `GET /v1/models` request to `api.impact-relay.com`. Adding a custom embedding model embeds the word "ping".

## What is stored

- The plugin itself stores nothing on disk, logs no content and sends no telemetry. It keeps your key's model list (model IDs, limits and prices; no request content) in memory for up to five minutes. It contacts no host other than `api.impact-relay.com`.
- Per its privacy policy, Impact Relay does not store the text of requests and answers. It keeps request metadata (time, endpoint, model, token counts, cost, status, response time, client name, and an end-user ID if one is sent) for 90 days, for billing and the request log. Model providers may keep data they receive under their own policies.

## Contact

support@impact-relay.com
