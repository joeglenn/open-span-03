"""One vocabulary for what an ask says (docs/api.md, "One vocabulary for states").

Three kinds of words grew in different places: the stored *state* of a yes/no ask is
`on` / `off` / `unknown`; a *reading* (answer) is the option key, `yes` / `no`; an alert
names the option key that raises it (`yes`). Clients should read `value`, which is the same
word everywhere: `yes` / `no` for a yes/no ask, the count as text (`"3"`) for a count ask,
the option key for a choice ask, and null when the ask does not know (`unknown`, or a
reading that abstained). The old fields stay as they are.
"""

from __future__ import annotations

_STATE_VALUES: dict[str, str | None] = {"on": "yes", "off": "no", "unknown": None}


def value_of_state(state: str | None) -> str | None:
    """`on` -> `yes`, `off` -> `no`, `unknown` -> null; a count or choice state is its own value."""
    if state is None:
        return None
    return _STATE_VALUES.get(state, state)


# Video codecs (ffprobe names) a current browser plays inside mp4/webm/mov, and the ones it does not.
# HEVC depends on the browser and the machine, so it is neither.
BROWSER_PLAYS = frozenset({"h264", "vp8", "vp9", "av1"})
BROWSER_CANNOT = frozenset(
    {"mpeg4", "msmpeg4v1", "msmpeg4v2", "msmpeg4v3", "mpeg1video", "mpeg2video", "h263", "mjpeg",
     "wmv1", "wmv2", "wmv3", "vc1", "rawvideo", "huffyuv", "ffv1", "prores", "dnxhd", "cinepak", "indeo3"}
)  # fmt: skip


def browser_playable(video_codec: str | None) -> bool | None:
    """Whether a browser's video element can play a recording of this codec: true (h264, vp8, vp9,
    av1), false (MPEG-4 part 2 and the other legacy or editing codecs), null (not known, or it depends on
    the browser: hevc). The container is not looked at."""
    if video_codec is None:
        return None
    codec = video_codec.lower()
    if codec in BROWSER_PLAYS:
        return True
    return False if codec in BROWSER_CANNOT else None


def value_of_answer(answer: str | None) -> str | None:
    """A reading is already an option key; null stays null (the beat abstained)."""
    return answer
