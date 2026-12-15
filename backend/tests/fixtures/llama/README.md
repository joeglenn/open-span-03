# llama-server golden fixtures

Real request/response pairs recorded from the pinned llama.cpp server (v1.1.1,
Vulkan build) by `bench/scripts/h1_readout.py`. File names are
`<model>__<case>.json`; each file holds `{"request": ..., "response": ...}`.

- Image payloads in requests were replaced after recording by one tiny 64x48
  JPEG, so the files stay small. The responses are unchanged except that
  absolute model paths were reduced to the file name. Replaying a request
  against a server therefore gives different numbers; the fixtures are for
  parsing and contract tests, not for checking values.
- Fixture image: a 64x48 downscale of "Shopping carts littered across a store
  parking lot in El Monte, USA" (Wikimedia Commons), licence CC0.

Cases:

| case | route |
|---|---|
| `route_a_chat_logprobs` | `POST /v1/chat/completions`, `logprobs` + `top_logprobs=20` |
| `route_b_chat_logit_bias_post_sampling` | same route, `logit_bias` +100 on the option tokens, `top_k` = options, `post_sampling_probs` |
| `route_c_completion_media_marker` | `POST /completion`, prompt from `/apply-template` with the media marker, `multimodal_data`, `n_probs` |
| `route_a_24_options` | route a with 24 options and `top_logprobs=24` (not every label is returned) |
| `thinking_no_switch` | route a without `enable_thinking=false`: the first token is reasoning text |
| `joint_json_schema` | fallback: one `response_format` json_schema request answering several asks |
