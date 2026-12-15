"""T0: does compiled FlexAttention (and a plain Triton kernel) run on this GPU?

Decides whether Falcon-Perception (compiled FlexAttention in every layer plus a
hand-written Triton kernel, no eager path) is worth trying. Run it under an
outer `timeout 600`. Prints one JSON line per check.

Checks: a trivial @triton.jit kernel; torch.compile(flex_attention) with a
causal block mask (B=1, H=16, S=4096, D=128, bf16) with default kernel options
and with the "safe" options (BLOCK_M=BLOCK_N=64, num_stages=1). Pass = runs and
matches SDPA with the same causal mask to 1e-2 (max abs diff).

Usage: python t0_flex_probe.py [--seq 4096]
"""

from __future__ import annotations

import argparse
import json
import time
import traceback
from typing import Any


def report(name: str, **kw: Any) -> None:
    print(json.dumps({"check": name, **kw}), flush=True)


def triton_check() -> None:
    import torch
    import triton
    import triton.language as tl

    @triton.jit
    def add_kernel(x_ptr, y_ptr, out_ptr, n, BLOCK: tl.constexpr):  # noqa: ANN001, N803
        pid = tl.program_id(0)
        offs = pid * BLOCK + tl.arange(0, BLOCK)
        mask = offs < n
        tl.store(out_ptr + offs, tl.load(x_ptr + offs, mask=mask) + tl.load(y_ptr + offs, mask=mask), mask=mask)

    n = 1 << 20
    x = torch.randn(n, device="cuda")
    y = torch.randn(n, device="cuda")
    out = torch.empty_like(x)
    t0 = time.perf_counter()
    add_kernel[(triton.cdiv(n, 1024),)](x, y, out, n, BLOCK=1024)
    torch.cuda.synchronize()
    report("triton_add", ok=bool(torch.allclose(out, x + y)), first_call_s=round(time.perf_counter() - t0, 2))


def flex_check(seq: int, opts: dict[str, Any] | None, label: str) -> None:
    import torch
    import torch.nn.functional as F
    from torch.nn.attention.flex_attention import create_block_mask, flex_attention

    torch.manual_seed(0)
    b, h, d = 1, 16, 128
    q, k, v = (torch.randn(b, h, seq, d, device="cuda", dtype=torch.bfloat16) for _ in range(3))

    def causal(b_: Any, h_: Any, qi: Any, ki: Any) -> Any:
        return qi >= ki

    mask = create_block_mask(causal, B=None, H=None, Q_LEN=seq, KV_LEN=seq, device="cuda")
    fn = torch.compile(flex_attention, fullgraph=True)
    t0 = time.perf_counter()
    out = fn(q, k, v, block_mask=mask, kernel_options=opts) if opts else fn(q, k, v, block_mask=mask)
    torch.cuda.synchronize()
    compile_s = time.perf_counter() - t0
    ref = F.scaled_dot_product_attention(q, k, v, is_causal=True)
    diff = float((out.float() - ref.float()).abs().max())
    times = []
    for _ in range(10):
        t1 = time.perf_counter()
        fn(q, k, v, block_mask=mask, kernel_options=opts) if opts else fn(q, k, v, block_mask=mask)
        torch.cuda.synchronize()
        times.append((time.perf_counter() - t1) * 1000)
    st = []
    for _ in range(10):
        t1 = time.perf_counter()
        F.scaled_dot_product_attention(q, k, v, is_causal=True)
        torch.cuda.synchronize()
        st.append((time.perf_counter() - t1) * 1000)
    report(f"flex_{label}", ok=diff <= 1e-2, max_abs_diff=diff, first_call_s=round(compile_s, 1),
           flex_ms_p50=round(sorted(times)[5], 2), sdpa_ms_p50=round(sorted(st)[5], 2))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seq", type=int, default=4096)
    args = ap.parse_args()
    import torch

    report("env", torch=torch.__version__, device=torch.cuda.get_device_name(0),
           arch=torch.cuda.get_device_properties(0).gcnArchName)
    for name, fn in (
        ("triton_add", triton_check),
        ("flex_default", lambda: flex_check(args.seq, None, "default")),
        ("flex_safe", lambda: flex_check(args.seq, {"BLOCK_M": 64, "BLOCK_N": 64, "num_stages": 1}, "safe")),
    ):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - every failure is a result here
            report(name, ok=False, error=f"{type(exc).__name__}: {str(exc)[:600]}",
                   tail=traceback.format_exc().splitlines()[-3:])


if __name__ == "__main__":
    main()
