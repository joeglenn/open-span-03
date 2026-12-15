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
