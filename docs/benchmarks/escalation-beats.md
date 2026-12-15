# Does live escalation cost beats?

Question: the live suite saw 45 to 66 dropped beats per run with three asks and background
confirmation. Were they real-time pacing, or did escalation take beats?

## Controlled comparison with a fake model (measured)

`backend/tests/integration/test_escalation_beats.py`. Same real clip (camera footage, 720p
H.264, decoded by the real ffmpeg source in real time), live mode, three bool asks at 5 Hz,
one fast and one deep scheduler slot. Only `escalate.on_transition` differs. The fast model is
a truth-free fake: 200 ms for the first ask of a beat plus 55 ms per further ask (310 ms for
three), answers flipping on the wall clock about every 3 s per ask. The deep fake takes 550 ms
(measured p50 of a check, phase0-deep.md) and agrees. 30 s of media, 3 repeats each, order
alternated:

| Escalation | Dropped beats per run | Mean | Beats processed | Escalations per run |
|---|---|---|---|---|
| off | 34, 34, 35 | 34.3 | 116, 116, 115 | 0 |
| on | 35, 36, 36 | 35.7 | 115, 114, 114 | 32 (all confirmed) |

Verdict (fake inference only): the drops are real-time pacing. Three asks at 310 ms per beat
cannot keep up with a 200 ms beat, and 34 of about 150 frames are dropped with escalation
off. Escalation adds 1.4 beats per 30 s run on average (+4 % of the drops, under 1 % of the
frames) for 32 confirmations: at most a beat or two, no systematic loss. Confirmations run
as background tasks on their own scheduler slot and never hold the beat stage. The test
fails if escalation on drops more than max(3, 10 %) beats above off.

Not measured: contention on a shared GPU, where a deep check slows the fast model. A fake
cannot show that; that is the remaining question for the real models.

## Real models (not run here)

The same comparison on the real fast and deep models is ready as
`tests/live/test_runtime_live.py::test_escalation_on_against_off_on_the_real_models` (30 s
of the clip, 3 repeats each, prints dropped beats, beats, escalations per run). It needs
nothing else on the inference host's GPU: run it in a dedicated window, under the GPU lock.
One command:

```sh
OPENSPAN03_FAST_URL=<fast url> OPENSPAN03_DEEP_URL=<deep url> \
OPENSPAN03_INFERENCE_KEY_FILE=<key file> OPENSPAN03_LIVE_CLIP=<path to general/clips/gen007.mp4> \
  ./x test-live -k escalation_on_against_off
```

It takes about 4 minutes. Compare the printed `dropped_beats` for off and on.
