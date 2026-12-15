#!/usr/bin/env bash
# H10 latency table in one command (run on the inference node, GPU otherwise idle).
#
# Every timed block holds the shared GPU lock (flock on $OPENSPAN03_GPU_LOCK) and
# records GPU busy % before/after, so a busy GPU shows up in the table.
# Writes JSON lines to $OUT (default results/latency.jsonl); p2_report.py turns
# them into the latency table.
#
# Needed env (example values in brackets):
#   PY                 python with torch ROCm + transformers   [.../envs/pytorch_rocm/bin/python]
#   PYTHONPATH         this dir, h7_heatmap, the --target dir with ultralytics/clip/pycocotools
#   MB                 model root holding the snapshots named below
#   H7                 H7 data dir (manifest.json + images/)
#   LLAMA_SERVER       llama-server binary (pinned build)
#   OPENSPAN03_INFERENCE_KEY_FILE, OPENSPAN03_GPU_LOCK
#   WEDETECT_CODE      checkout of WeChatCV/WeDetect (optional; skipped if unset)
#   PORT               free port for the WeVisOne server [8107]
# Optional: ONLY="tips wevisone owlv2 yolo wedetect molmo" to run a subset.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=${OUT:-results/latency.jsonl}
PORT=${PORT:-8107}
ONLY=${ONLY:-"tips wevisone owlv2 yolo wedetect molmo"}
export YOLO_AUTOINSTALL=False  # ultralytics must never pip-install into the env
mkdir -p "$(dirname "$OUT")"
want() { [[ " $ONLY " == *" $1 "* ]]; }

if want tips; then
  for m in tipsv2-b14 tipsv2-l14; do
    $PY "$HERE/p2_tips.py" --model-dir "$MB/$m" --data "$H7" --latency --res 448 672 896 --zoom 2 \
      | grep '^{' >> "$OUT"
  done
fi

if want wevisone; then
  for t in 256 576 1024 1960; do
    "$LLAMA_SERVER" -m "$MB/wevisone-vl-2b/WeVisOne-VL-2B.Q8_0.gguf" --mmproj "$MB/wevisone-vl-2b/WeVisOne-VL-2B.mmproj-f16.gguf" \
      --host 127.0.0.1 --port "$PORT" --api-key-file "$OPENSPAN03_INFERENCE_KEY_FILE" -ngl 999 -c 8192 -np 1 -fa on --jinja \
      --no-webui --image-min-tokens "$t" --image-max-tokens "$t" > /dev/null 2>&1 &
    pid=$!
    for _ in $(seq 90); do curl -sf -m2 -H "Authorization: Bearer $(cat "$OPENSPAN03_INFERENCE_KEY_FILE")" "http://127.0.0.1:$PORT/health" > /dev/null && break; sleep 2; done
    $PY "$HERE/p2_wevisone.py" --url "http://127.0.0.1:$PORT" --data "$H7" --task latency --tag "t$t" --n 30 | grep '^{' >> "$OUT"
    kill "$pid"; wait "$pid" 2> /dev/null
  done
fi

if want owlv2; then
  $PY "$HERE/p2_detectors.py" --model owlv2 --model-dir "$MB/owlv2-base-ensemble" --data "$H7" --task latency | grep '^{' >> "$OUT"
  $PY "$HERE/p2_detectors.py" --model owlv2 --model-dir "$MB/owlv2-base-ensemble" --data "$H7" --task latency --bf16 | grep '^{' >> "$OUT"
fi

if want yolo; then
  (cd "$MB/ultralytics" && for spec in yoloe-26s-seg.pt:640 yoloe-26l-seg.pt:640 yoloe-26x-seg.pt:640 yoloe-26l-seg.pt:1280 \
      yoloe-26l-seg-pf.pt:640 yolov8x-worldv2.pt:640; do
    $PY "$HERE/p2_yolo.py" --weights "${spec%%:*}" --imgsz "${spec#*:}" --data "$H7" --task latency | grep '^{' >> "$OUT"
  done)
fi

if want wedetect && [ -n "${WEDETECT_CODE:-}" ]; then
  for v in base large; do
    x=xlm-roberta-base; [ "$v" = large ] && x=xlm-roberta-large
    $PY "$HERE/p2_wedetect.py" --code "$WEDETECT_CODE" --variant "$v" --checkpoint "$MB/wedetect/wedetect_$v.pth" \
      --xlmr "$MB/wedetect/$x" --data "$H7" --task latency | grep '^{' >> "$OUT"
  done
fi

if want molmo; then
  $PY "$HERE/p2_molmo.py" --model-dir "$MB/molmo3-4b" --data "$H7" --task latency --n 10 | grep '^{' >> "$OUT"
fi
echo "latency rows in $OUT: $(wc -l < "$OUT")"
