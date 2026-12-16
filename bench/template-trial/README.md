# Camera template trial

One run of two built-in camera templates on real footage with the real models, as described in
[docs/templates.md](../../docs/templates.md#what-was-tried-on-real-pictures). It is a trial, not a
benchmark: one clip each, one run each, no labels, no accuracy figure.

- `frontend/e2e/template-trial.spec.ts` applies the Front door / entrance set to `security-v1.mp4` and the
  Yard / wildlife feeder set to `wildlife-v1-h264.mp4` (the demo clips; `docs/demos.md`), lets the run go to
  the end, and writes the asks and the run's decisions to a JSON log. How to run it is in the spec's header.
- `docs/benchmarks/data/template-trial-front-door.json` and `template-trial-yard.json` are the two logs.
- `summarize.py` prints, from a log, the answer and confidence of each ask at fixed seconds; the tables in
  [docs/benchmarks/template-trial.md](../../docs/benchmarks/template-trial.md) are its output, unedited.

## Running a template on a clip without a browser: `run_api.py`

`run_api.py` makes the same calls as the spec (upload the file, make a file stream, apply a built-in template, stop
and start the run, wait until the clip has been analysed, read the asks and the run's decisions) and writes the same
log shape, so `summarize.py` prints its table. It takes any template id and any clip, so it was used for the Driveway
and Shop or office sets ([template-trial-more.md](../../docs/benchmarks/template-trial-more.md)). Stdlib only.

```
python3 bench/template-trial/run_api.py --base http://127.0.0.1:8633 --password-file pw.txt \
    --setup-code-file setup-code --clip driveway-1.mp4 --template driveway --name "Trial driveway" \
    --seconds 150 --out docs/benchmarks/data/template-trial-driveway-1.json
```

`--base` is a production-like stack pointed at the real model servers ([docs/img/README.md](../../docs/img/README.md));
`--setup-code-file` is needed only on a fresh stack (first-run setup); `--seconds` is the clip's length. Hold the GPU
lock of the model machine while it runs.
