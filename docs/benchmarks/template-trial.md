# Camera template trial: the answers

Front door / entrance on `security-v1.mp4` (90 s) and Yard / wildlife feeder on `wildlife-v1-h264.mp4` (40 s), the
demo clips of [demos.md](../demos.md), with the real model servers (docs/img/README.md). One run each, on 2026-12-15. The logs are
[template-trial-front-door.json](data/template-trial-front-door.json) and
[template-trial-yard.json](data/template-trial-yard.json); the script is `frontend/e2e/template-trial.spec.ts` and
the tables are the unedited output of `bench/template-trial/summarize.py` ([README](../../bench/template-trial/README.md)).

How to read a cell: `answer (confidence), state S`. *Answer* is the model's reading nearest to that second
(*no clear answer* is an abstention); *state* is what the app shows after its debouncing, which changes only after
a few readings and so lags the answer. Nothing here was compared with
a label: whether an answer is right needs someone to look at that second of the clip, and that was not done in a
way that is logged, so it is not claimed.

## Front door / entrance on security-v1.mp4

| t (s) | Is a person at the door? | How many people are in view? | Is a package on the ground near the door? | Is the door open? |
|---|---|---|---|---|
| 6 | no (0.60), state off | 0 (0.99), state 0 | no (0.61), state off | no clear answer (0.89), state off |
| 12 | no (0.99), state off | 0 (1.00), state 0 | no (0.99), state off | no (0.99), state off |
| 18 | no (0.99), state off | 0 (1.00), state 0 | no (0.99), state off | no (0.99), state off |
| 24 | no (0.99), state off | 0 (1.00), state 0 | no (0.99), state off | no (0.99), state off |
| 30 | no (0.99), state off | 0 (1.00), state 0 | no (0.99), state off | no (0.99), state off |
| 36 | no (0.99), state off | 0 (1.00), state 0 | no (0.99), state off | no (0.99), state off |
| 42 | no (0.99), state off | 0 (1.00), state 0 | no (0.99), state off | no (0.99), state off |
| 48 | no (0.99), state off | 0 (1.00), state 0 | no (0.99), state off | no (0.99), state off |
| 54 | no (0.99), state off | 0 (1.00), state 0 | no (0.99), state off | no (0.99), state off |
| 60 | no (0.89), state off | 1 (0.94), state 0 | no (0.98), state off | no (0.98), state off |
| 66 | yes (0.96), state on | 1 (0.97), state 0 | no (0.99), state off | no (0.97), state off |
| 72 | yes (0.97), state on | 1 (0.97), state 0 | no (0.99), state off | no (0.98), state off |
| 78 | yes (0.97), state on | 1 (0.99), state 0 | no (0.99), state off | no (0.99), state off |
| 84 | yes (0.72), state on | 1 (0.98), state 0 | no (0.99), state off | no (0.99), state off |

## Yard / wildlife feeder on wildlife-v1-h264.mp4

| t (s) | Is an animal in view? | Which animal is in view? | How many animals are in view? | Is a person in view? |
|---|---|---|---|---|
| 3 | no clear answer (0.55), state unknown | none (0.91), state none | 0 (0.83), state 0 | no clear answer (0.89), state unknown |
| 6 | yes (0.99), state on | deer (1.00), state deer | 1 (0.99), state 0 | no (0.91), state off |
| 9 | yes (0.99), state on | deer (0.96), state deer | 1 (0.99), state 1 | no (1.00), state off |
| 12 | yes (0.99), state on | deer (0.85), state deer | 1 (0.98), state 1 | no (1.00), state off |
| 15 | no (0.91), state on | none (0.73), state none | 0 (0.90), state 1 | yes (0.96), state on |
| 18 | yes (0.99), state on | deer (1.00), state none | 2 (0.98), state 0 | no (0.99), state on |
| 21 | yes (0.99), state on | deer (1.00), state deer | 2 (0.99), state 0 | no (0.99), state on |
| 24 | yes (0.96), state on | no clear answer (0.26), state deer | 2 (0.95), state 0 | no (0.98), state off |
| 27 | yes (0.98), state on | deer (0.95), state deer | 2 (0.97), state 2 | no (0.99), state off |
| 30 | yes (0.97), state on | deer (0.95), state deer | 2 (0.89), state 2 | no (0.99), state off |
| 33 | yes (0.76), state on | no clear answer (0.53), state deer | no clear answer (0.60), state 2 | no (0.99), state off |
| 36 | no (0.87), state on | none (0.87), state deer | 0 (0.78), state 2 | no (0.99), state off |
| 39 | no (0.89), state on | none (0.87), state none | 0 (0.79), state 2 | no (0.99), state off |

Not run: the Driveway / parking and Shop or office interior sets (there is no real footage of either).
