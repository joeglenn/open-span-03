"""H1: first-token readout over option letters, three ways, on the real server.

Routes:
  a  chat completions, OpenAI ``logprobs`` + ``top_logprobs``
  b  chat completions, llama.cpp sampler fields: ``logit_bias`` on the option tokens,
     ``top_k`` = number of options, ``post_sampling_probs`` (temperature 1, no top_p/min_p)
  c  raw ``/completion`` with the media marker from ``/props`` (prompt from ``/apply-template``)

Also checks the largest accepted ``top_logprobs``, 24-option coverage, and whether thinking
output takes the first token (and which request field stops it).

    python3 h1_readout.py --label qwen3.5-2b --fixtures fixtures/
"""

from __future__ import annotations

import base64
import json
import math
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import (  # noqa: E402
    NO_THINK,
    SYSTEM_PROMPT,
    Ask,
    Client,
    asks,
    base_parser,
    chat_first_probs,
    completion_first_probs,
    data_url,
    dump_json,
    load_frames,
    many_option_ask,
    read_key,
    readout,
    strip_images,
    write_csv,
)


def split_messages(frames: list[bytes], ask: Ask, system: str = SYSTEM_PROMPT) -> list[dict[str, Any]]:
    """System, then the image(s) in one user message, then the task in its own user message."""
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": data_url(f)}} for f in frames]},
        {"role": "user", "content": ask.task_json()},
    ]


def body_a(frames: list[bytes], ask: Ask, top: int = 20, think: dict[str, Any] | None = None) -> dict[str, Any]:
    b: dict[str, Any] = {
        "messages": split_messages(frames, ask),
        "max_tokens": 1,
        "temperature": 0,
        "logprobs": True,
        "top_logprobs": top,
        "cache_prompt": True,
        "id_slot": 0,
    }
    b.update(NO_THINK if think is None else think)
    return b


def body_b(frames: list[bytes], ask: Ask, label_ids: dict[str, int]) -> dict[str, Any]:
    n = len(ask.labels)
    b = body_a(frames, ask, top=n)
    b.update(
        {
            "temperature": 1.0,
            "top_k": n,
            "top_p": 1.0,
            "min_p": 0.0,
            "typical_p": 1.0,
            "logit_bias": {str(label_ids[lab]): 100 for lab in ask.labels},
            "post_sampling_probs": True,
            "n_probs": n,
        }
    )
    return b


def body_c(c: Client, frames: list[bytes], ask: Ask, top: int = 20) -> dict[str, Any]:
    code, tmpl, _ = c.post("/apply-template", {"messages": split_messages(frames, ask), **NO_THINK})
    if code != 200:
        raise RuntimeError(f"/apply-template failed: {code} {tmpl}")
    return {
        "prompt": {
            "prompt_string": tmpl["prompt"],
            "multimodal_data": [base64.b64encode(f).decode("ascii") for f in frames],
        },
        "n_predict": 1,
        "n_probs": top,
        "temperature": 0,
        "cache_prompt": True,
        "id_slot": 0,
    }


def label_token_ids(c: Client, labels: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for lab in labels:
        ids = c.tokenize(lab)
        if len(ids) != 1:
            raise RuntimeError(f"label {lab!r} is not one token: {ids}")
        out[lab] = ids[0]
    return out


def no_paths(obj: Any) -> Any:
    """Replace absolute file paths (model paths in responses) by their file name."""
    if isinstance(obj, dict):
        return {k: no_paths(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [no_paths(v) for v in obj]
    if isinstance(obj, str) and obj.startswith("/") and "/" in obj[1:] and len(obj) < 512:
        return Path(obj).name
    return obj


def fixture_safe(obj: Any, fixture_jpeg: bytes) -> Any:
    rep = data_url(fixture_jpeg)
    obj = no_paths(strip_images(obj, rep))
    if isinstance(obj, dict) and isinstance(obj.get("prompt"), dict) and "multimodal_data" in obj["prompt"]:
        obj["prompt"]["multimodal_data"] = [base64.b64encode(fixture_jpeg).decode("ascii")] * len(
            obj["prompt"]["multimodal_data"]
        )
    return obj


def main() -> None:
    p = base_parser(__doc__ or "")
    p.add_argument("--asks", type=int, default=4)
    p.add_argument("--fixtures", default="", help="write golden request/response JSON here")
    p.add_argument("--fixture-image", default="", help="tiny JPEG that replaces image payloads in fixtures")
    a = p.parse_args()
    c = Client(a.url, read_key(a.key_file))
    out = Path(a.out)
    frames = load_frames(a.images)
    props = c.props()
    label = a.label or Path(str(props.get("model_path", "model"))).stem
    fx_img = Path(a.fixture_image).read_bytes() if a.fixture_image else frames[0][1][:0]
    rows: list[dict[str, Any]] = []
    fixtures: dict[str, Any] = {}

    def save_fx(name: str, req: dict[str, Any], resp: Any) -> None:
        if a.fixtures and fx_img:
            fixtures[name] = {"request": fixture_safe(req, fx_img), "response": no_paths(resp)}

    diffs: dict[str, float] = {"a_b": 0.0, "a_c": 0.0, "b_c": 0.0}
    agree_top = 0
    total = 0
    min_cov = 1.0
    for name, jpeg in frames:
        for ask in asks(a.asks):
            ids = label_token_ids(c, ask.labels)
            ra = body_a([jpeg], ask)
            code, resp_a, ta = c.post("/v1/chat/completions", ra)
            assert code == 200, resp_a
            rb = body_b([jpeg], ask, ids)
            code, resp_b, tb = c.post("/v1/chat/completions", rb)
            assert code == 200, resp_b
            rc = body_c(c, [jpeg], ask)
            code, resp_c, tc = c.post("/completion", rc)
            assert code == 200, resp_c
            pa, cov_a = readout(chat_first_probs(resp_a), ask.labels)
            pb, _ = readout(chat_first_probs(resp_b), ask.labels)
            pc, cov_c = readout(completion_first_probs(resp_c), ask.labels)
            for k, (x, y) in {"a_b": (pa, pb), "a_c": (pa, pc), "b_c": (pb, pc)}.items():
                diffs[k] = max(diffs[k], max(abs(x[lab] - y[lab]) for lab in ask.labels))
            tops = {max(d, key=d.__getitem__) for d in (pa, pb, pc)}
            agree_top += len(tops) == 1
            total += 1
            min_cov = min(min_cov, cov_a)
            rows.append(
                {
                    "model": label,
                    "image": name,
                    "question": ask.question,
                    "top_a": max(pa, key=pa.__getitem__),
                    "conf_a": round(max(pa.values()), 5),
                    "covered_a": round(cov_a, 5),
                    "covered_c": round(cov_c, 5),
                    "maxdiff_ab": round(max(abs(pa[x] - pb[x]) for x in ask.labels), 6),
                    "maxdiff_ac": round(max(abs(pa[x] - pc[x]) for x in ask.labels), 6),
                    "ms_a": round(ta * 1000, 1),
                    "ms_b": round(tb * 1000, 1),
                    "ms_c": round(tc * 1000, 1),
                }
            )
            if not fixtures:
                save_fx("route_a_chat_logprobs", ra, resp_a)
                save_fx("route_b_chat_logit_bias_post_sampling", rb, resp_b)
                save_fx("route_c_completion_media_marker", rc, resp_c)

    # largest accepted top_logprobs and 24-option coverage
    name0, jpeg0 = frames[0]
    top_limits: dict[str, Any] = {}
    for n in (20, 24, 50, 100, 1000):
        code, resp, dt = c.post("/v1/chat/completions", body_a([jpeg0], asks(1)[0], top=n))
        got = len(resp["choices"][0]["logprobs"]["content"][0]["top_logprobs"]) if code == 200 else 0
        top_limits[str(n)] = {"http": code, "returned": got, "ms": round(dt * 1000, 1)}
    ask24 = many_option_ask(24)
    cover24: dict[str, int] = {}
    for n in (24, 50, 100, 200, 500):
        code, resp, _ = c.post("/v1/chat/completions", body_a([jpeg0], ask24, top=n))
        toks = {t.strip() for t in chat_first_probs(resp)}
        cover24[str(n)] = sum(lab in toks for lab in ask24.labels)
        if n == 24:
            save_fx("route_a_24_options", body_a([jpeg0], ask24, top=n), resp)
    ids24 = label_token_ids(c, ask24.labels)
    code, resp, _ = c.post("/v1/chat/completions", body_b([jpeg0], ask24, ids24))
    cover24["route_b"] = len(chat_first_probs(resp))

    # thinking: what is the first token without and with each switch
    think_cases: dict[str, dict[str, Any]] = {
        "no_switch": {},
        "chat_template_kwargs.enable_thinking=false": dict(NO_THINK),
        "reasoning_effort=none": {"reasoning_effort": "none"},
        "reasoning_format=none+enable_thinking=false": {**NO_THINK, "reasoning_format": "none"},
    }
    think: dict[str, Any] = {}
    for case, extra in think_cases.items():
        req = body_a([jpeg0], asks(1)[0], think=extra)
        code, resp, dt = c.post("/v1/chat/completions", req)
        if code != 200:
            think[case] = {"http": code, "error": str(resp)[:200]}
            continue
        first = resp["choices"][0]["logprobs"]["content"][0]
        lp = chat_first_probs(resp)
        _, cov = readout(lp, asks(1)[0].labels)
        think[case] = {
            "http": code,
            "first_token": first["token"],
            "covered_mass": round(cov, 5),
            "content": resp["choices"][0]["message"].get("content"),
            "reasoning_content": resp["choices"][0]["message"].get("reasoning_content"),
        }
        if case == "no_switch":
            save_fx("thinking_no_switch", req, resp)

    result = {
        "model": label,
        "n_decisions": total,
        "max_abs_prob_diff": {k: round(v, 6) for k, v in diffs.items()},
        "top_label_agreement": f"{agree_top}/{total}",
        "min_covered_mass_route_a_top20": round(min_cov, 5),
        "top_logprobs_accepted": top_limits,
        "options24_labels_covered_by_top_n": cover24,
        "thinking": think,
        "props": {k: props.get(k) for k in ("media_marker", "build_info", "modalities", "total_slots")},
    }
    print(json.dumps(result, indent=1))
    dump_json(out / f"h1_{label}.json", result)
    write_csv(out / "h1_readout.csv", rows, append=True)
    if a.fixtures:
        for k, v in fixtures.items():
            dump_json(Path(a.fixtures) / f"{label}__{k}.json", v)
    if math.isnan(diffs["a_b"]):
        sys.exit(1)


if __name__ == "__main__":
    main()
