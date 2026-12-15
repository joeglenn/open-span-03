# Open-Span-03 next to Span-03's published results

Span-03 is Respan's hosted model. Its results below are Respan's own, from its launch post of
2026-12-07 as summarised by a third-party write-up; nobody outside Respan has reproduced
them, and we have had no access to the model. Each Span-03 figure comes from one demo clip
(nine short clips for wildlife). Ours come from benchmark sets of many clips, scored on the
half not used for tuning. The two columns are therefore not a like-for-like comparison in
either direction: read them as "what each side has shown so far".

Our figures are for the default profile (Decision-4B Q4_K_M at 256 image tokens) unless a
row says otherwise.

| Task | Span-03, self-reported | Open-Span-03, measured | Our source |
|---|---|---|---|
| Wildlife: which species | 29 of 45 checks right (64 %) watching at 2 frames/s; 33 of 45 (73 %) asked frame by frame | frame by frame: 62.5 % of 56 report-half stills (95 % CI 42.2-81.5; 63.8 % of all 105 at round 2); through the product loop on clips: 43 % (23.2-64.3) at the end of a 6 s hold, 57 % with 896 px frames | [wildlife-loop.md](wildlife-loop.md), [phase0-accuracy-round2.md](phase0-accuracy-round2.md) |
| Wildlife: how many | 31 of 45 (69 %) watching; 38 of 45 (84 %) frame by frame | frame by frame: 75.0 % exact (54.8-94.4), 98 % within one animal (56 report-half stills); through the product loop on clips: 54 % exact (32.1-75.9) at 448 px frames, 70 % (50.0-88.9) with 896 px frames | [wildlife-loop.md](wildlife-loop.md) |
| Security incident (yes/no) | all 15 sampled frames of one incident flagged at 1 frame/s; 1 false alarm before it | 83.0 % of frames right (95 % CI 69.3-92.3); 77 % of incidents found; 0 false alarms in 0.48 h | [phase0-events.md](phase0-events.md) |
| Robot manipulation (yes/no) | last 3 checks of one clip right | 67.5 % of frames right (62.6-72.2); 49 % of events found; 28 false alarms per hour; with 896 px frames at 512 tokens 68.4 % (64.4-72.7), 58 % found, 28 false alarms (report half, 47 clips) | [phase0-events.md](phase0-events.md), [robot-accuracy.md](robot-accuracy.md) |
| Time to notice an incident | a collision marked about 2 s after its labelled time | median 0.6 s after the labelled start, security clips, 2 readings/s | [phase0-events.md](phase0-events.md) |
| Screen recording: clicks found within 0.5 s | 7 of 9 on one 44 s recording, 3 extra marks | not part of Open-Span-03 | |
| Screen recording: step text | written by Gemini 3.5 Flash, not by Span-03 | not part of Open-Span-03 | |
| Speed | 5 frames/s stated; the demos ran at 1 or 2 | 2.6 readings/s with one question, 2.0 with two, 1.4 with four, on an idle AMD Strix Halo GPU | [latency-idle.md](latency-idle.md) |
| Memory | "unlimited"; no length or recall distance published | see [../memory.md](../memory.md) | |
| Cost | 0.20 USD per hour of video | your own hardware; nothing leaves the machine | |

## What this does and does not show

- Open-Span-03 does not reach Span-03's stated 5 frames a second. It runs at the 1 to 2 frames a
  second that Span-03's published demos were taken at.
- On robot footage Open-Span-03 is clearly weak: the model misreads the gripper for whole
  stretches, and we do not meet our own 80 % bar there. The failure analysis and the untrained levers tried (wording, thresholds,
  512 tokens, larger frames, the deep model's check, a 2B model) are in
  [robot-accuracy.md](robot-accuracy.md): none moves the cell by more than about 3 points.
- On security footage we are near our 80 % bar; the interval is wide, so this is "probably
  met", not proven.
- Span-03's demo also turns a screen recording into click marks and step text; the click marks are Span-03's,
  the step text was written by Gemini 3.5 Flash, not by Span-03 (see the rows above). Open-Span-03 does not do
  this: it was built, did not reach its own bar for finding clicks on its own, and was removed
  (see the [roadmap](../roadmap.md)). Those two rows show what Span-03 reports and that we have
  no figure to put beside it.
- Wildlife counts and species were measured through the product loop for the first time
  ([wildlife-loop.md](wildlife-loop.md)). On the frame size the product sends today (448 px)
  our counts are exactly right about half the time (54 %), against Respan's 69 % watching and
  84 % frame by frame; on stills of up to 1920 px they are 75-79 %; with 896 px frames through
  the loop 70-73 %. Their numbers are self-reported on nine demo clips and ours are on a
  different dataset, with counts from a detector checked by one reader: neither side is
  "better" on this evidence, and the frame size, not the model, is what moved our figures.
- Span-03 scored lower watching continuously than frame by frame on wildlife. We saw the
  same kind of effect in our own loop (smoothing over time cost accuracy) and changed the
  yes/no rule because of it; see [phase0-events.md](phase0-events.md) and [../asks.md](../asks.md).
