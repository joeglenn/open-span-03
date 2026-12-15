"""A fake Open-Span-03 API for the unit tests: an httpx mock transport over plain dicts, plus a
scripted WebSocket server. Shapes follow docs/api.md and docs/openapi.json."""

import asyncio
import io
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import websockets
from PIL import Image
from websockets.asyncio.server import Server, ServerConnection

T0 = datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC)
TOKEN = "osp_supersecrettoken1234567890"
STREAM = "s" * 32
RUN = "r" * 32
ASK_YN = "a1" + "0" * 30
ASK_COUNT = "a2" + "0" * 30
ASK_CHOICE = "a3" + "0" * 30


def jpeg(w: int = 1280, h: int = 720, colour: tuple[int, int, int] = (40, 90, 160)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(out, format="JPEG")
    return out.getvalue()


def problem(
    status: int, code: str, detail: str = "", headers: dict[str, str] | None = None
) -> httpx.Response:
    body = {
        "type": f"urn:openspan03:problem:{code}",
        "title": code,
        "status": status,
        "code": code,
        "detail": detail,
    }
    return httpx.Response(
        status, json=body, headers={"content-type": "application/problem+json", **(headers or {})}
    )


def iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def spec(kind: str, keys: list[str], *, target: str | None = None, hz: float = 2.0) -> dict[str, Any]:
    return {
        "kind": kind,
        "probe": "q",
        "options": [{"label": "A", "key": k, "description": k} for k in [*keys, "abstain"]],
        "target": target,
        "cadence_hz": hz,
        "alert": None,
    }


def make_ask(ask_id: str, question: str, kind: str, keys: list[str], **kw: Any) -> dict[str, Any]:
    return {
        "id": ask_id,
        "stream_id": STREAM,
        "question": question,
        "spec": spec(kind, keys, **kw),
        "preview": f"{kind} preview",
        "enabled": True,
        "position": 0,
        "created_at": iso(T0),
    }


class FakeApi:
    """State plus a request handler. `calls` records (method, path, query) for assertions."""

    def __init__(self) -> None:
        self.now = T0 + timedelta(seconds=30)
        self.calls: list[tuple[str, str, dict[str, str]]] = []
        self.auth_ok = True
        self.status: dict[str, Any] = {
            "stream_id": STREAM,
            "run_id": RUN,
            "mode": "live",
            "state": "running",
            "reason": None,
            "stats": {},
            "demand_hz": 4.0,
            "effective_hz": 2.0,
            "answers_hz": 4.0,
            "capacity_hz": 8.0,
            "dropped_rows": 0,
            "head_ms": 30_000,
            "source_kind": "rtsp",
            "followable": True,
            "reason_code": None,
            "detail": None,
            "raw": "ffmpeg said rtsp://user:hunter2@cam.example/x failed",
            "notes": [],
        }
        self.streams: list[dict[str, Any]] = [
            {
                "id": STREAM,
                "name": "Gate",
                "kind": "rtsp",
                "has_uri": True,
                "created_at": iso(T0),
                "upload": None,
            }
        ]
        self.asks: list[dict[str, Any]] = [
            make_ask(ASK_YN, "Is the gate open?", "bool", ["yes", "no"], target="gate"),
            make_ask(ASK_COUNT, "How many cars?", "count", [str(i) for i in range(11)] + ["11_plus"], hz=1.0),
            make_ask(ASK_CHOICE, "Day or night?", "choice", ["day", "night"], hz=1.0),
        ]
        self.rows: list[dict[str, Any]] = []
        self.set_rows(age_s=1.0)
        self.events: list[dict[str, Any]] = [
            {
                "id": "e" * 32,
                "run_id": RUN,
                "ask_id": ASK_YN,
                "kind": "state_change",
                "from_state": "off",
                "to_state": "on",
                "start_ms": 25_000,
                "end_ms": None,
                "confirmed": None,
                "frame_id": "f" * 32,
                "frame_url": f"/api/v1/frames/{'f' * 32}.jpg",
                "acknowledged": False,
                "stream_id": STREAM,
                "stream_name": "Gate",
                "question": "Is the gate open?",
                "at": iso(T0 + timedelta(seconds=25)),
            }
        ]
        self.frames: dict[str, bytes] = {"f" * 32: jpeg()}
        self.kept_frame: bytes | None = jpeg()
        self.webcams: list[dict[str, Any]] | None = None
        self.camera_templates: list[dict[str, Any]] | None = None  # None: a server before 1.1.0
        self.applied: list[tuple[str, dict[str, Any]]] = []
        self.apply_problem: httpx.Response | None = None
        self.resolve: Callable[[str], httpx.Response] | None = None
        self.memory: list[dict[str, Any]] = []
        self.localizations: list[dict[str, Any]] = []
        self.created_streams: list[dict[str, Any]] = []
        self.frame_cap = 1920  # the server's OPENSPAN03_FRAME_MAX_SIDE_LIMIT (polish)
        self.polish = False  # True: behave like a server with the API polish (answers, paging, frame, ...)
        self.scope = "write"
        self.frame_now: bytes | None = None  # GET /streams/{id}/frame (polish); None: no frame yet
        self.memory_page = 2  # polish: hits per page of the memory search when `limit` is bigger

    def set_rows(
        self, *, age_s: float, yn_state: str = "on", count_state: str = "3", choice_state: str = "day"
    ) -> None:
        wall = self.now - timedelta(seconds=age_s)
        base = {
            "confidence": 0.93,
            "probs": {},
            "carried": False,
            "latency_ms": 5.0,
            "wall_time": iso(wall),
            "t_ms": 29_500,
        }
        self.rows = [
            {**base, "ask_id": ASK_YN, "answer": "yes" if yn_state == "on" else "no", "state": yn_state},
            {**base, "ask_id": ASK_COUNT, "answer": count_state, "state": count_state},
            {**base, "ask_id": ASK_CHOICE, "answer": choice_state, "state": choice_state},
        ]

    # ------------------------------------------------------------------ transport

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        query = dict(request.url.params.multi_items())
        self.calls.append((request.method, path, query))
        if request.headers.get("authorization") != f"Bearer {TOKEN}" or not self.auth_ok:
            return problem(401, "auth.required", "sign in or send an API token")
        response = self.route(request, path, query)
        response.headers["date"] = self.now.strftime("%a, %d %b %Y %H:%M:%S GMT")
        return response

    def body(self, request: httpx.Request) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(request.content) if request.content else {}
        return data

    def route(self, request: httpx.Request, path: str, q: dict[str, str]) -> httpx.Response:
        m = request.method
        if self.polish and (answer := self.polished_route(request, path, q)) is not None:
            return answer
        if (m, path) == ("GET", "/streams"):
            return httpx.Response(200, json=self.streams)
        if (m, path) == ("POST", "/streams"):
            body = self.body(request)
            if any(s["name"] == body["name"] for s in self.streams):
                return problem(409, "resource.conflict", "name taken")
            created = {
                "id": f"{len(self.streams):032x}",
                "name": body["name"],
                "kind": body["kind"],
                "has_uri": True,
                "created_at": iso(T0),
                "upload": None,
                **(
                    {
                        "detail": body.get("detail", "standard"),
                        "detail_in_effect": "standard",
                        "frame_max_side": body.get("frame_max_side"),
                        "frame_side_in_effect": min(body.get("frame_max_side") or 448, self.frame_cap),
                        "frame_side_notes": (
                            ["capped_by_operator"]
                            if (body.get("frame_max_side") or 448) > self.frame_cap
                            else []
                        ),
                    }
                    if self.polish
                    else {}
                ),
            }
            self.streams.insert(0, created)
            self.created_streams.append({**created, "uri": body.get("uri")})
            return httpx.Response(201, json=created)
        if (m, path) == ("POST", "/streams/resolve-check"):
            if self.resolve is None:
                return problem(405, "http.405", "Method Not Allowed")
            return self.resolve(self.body(request)["uri"])
        if (m, path) == ("GET", "/auth/me"):
            me = {"id": "u", "username": "admin", "via": "token"}
            return httpx.Response(200, json={**me, "scope": self.scope} if self.polish else me)
        if (m, path) == ("GET", "/system/status"):
            return httpx.Response(
                200,
                json={
                    **({"server_time": iso(self.now)} if self.polish else {}),
                    "version": "1.2.3",
                    "endpoints": [
                        {"name": "fast", "configured": True, "state": "ready", "model": "m", "detail": None},
                        {
                            "name": "perception",
                            "configured": False,
                            "state": "unknown",
                            "model": None,
                            "detail": None,
                        },
                    ],
                    "perception": {
                        "configured": True,
                        "state": "ready",
                        "reported": True,
                        "stale": False,
                        "age_s": 2.5,
                        "models": [
                            {
                                "id": "tips",
                                "role": "heatmaps",
                                "name": "google/tipsv2-b14",
                                "revision": "0123456789abcdef0123456789abcdef01234567",
                                "state": "not_loaded",
                                "default": False,
                                "device": "cuda (Test GPU 9000)",
                            },
                            {
                                "id": "owlv2",
                                "role": "boxes",
                                "name": "x" * 500,
                                "state": "loaded",
                                "default": True,
                            },
                        ],
                        "problems": ["sam3: no --sam3-dir given"] + ["p" * 900] * 20,
                        "capabilities": ["heatmap", "detect"],
                    },
                    "capacity": {
                        "demand_hz": 9.0,
                        "capacity_hz": 6.6,
                        **({"overloaded": False} if self.polish else {}),
                        "endpoints": [],
                        "streams": [
                            {
                                "stream_id": STREAM,
                                "name": "Gate",
                                "state": "running",
                                "demand_hz": 9.0,
                                "answers_hz": 2.2,
                                "effective_hz": 1.1,
                                "share": 1.0,
                                **({"limited_by": "source"} if self.polish else {}),
                            }
                        ],
                    },
                },
            )
        if (m, path) == ("POST", "/asks/compile"):
            body = self.body(request)
            return httpx.Response(
                200,
                json={
                    "spec": spec("bool", ["yes", "no"], target="gate"),
                    "preview": "Yes/No",
                    "source": "heuristic",
                    "warnings": ["no deep model"],
                    "q": body["question"],
                },
            )
        if path == "/camera-templates" and m == "GET":
            if self.camera_templates is None:
                return problem(404, "resource.not_found", "Not Found")
            return httpx.Response(200, json=self.camera_templates)
        if (mm := re.fullmatch(r"/camera-templates/([^/]+)/apply", path)) and m == "POST":
            return self.apply_template(mm.group(1), self.body(request))
        if path == "/webcams" and m == "GET":
            if self.webcams is None:
                return problem(404, "resource.not_found", "Not Found")
            return httpx.Response(200, json=self.webcams)
        if (mm := re.fullmatch(r"/webcams/([^/]+)", path)) and m == "GET":
            for cam in self.webcams or []:
                if cam["id"] == mm.group(1):
                    return httpx.Response(200, json=cam)
            return problem(404, "webcam.not_found", "no such cam")
        if (m, path) == ("GET", "/events"):
            items = [
                e
                for e in self.events
                if (not q.get("stream_id") or e["stream_id"] == q["stream_id"])
                and (not q.get("ask_id") or e["ask_id"] == q["ask_id"])
                and (not q.get("kind") or e["kind"] == q["kind"])
            ]
            return httpx.Response(200, json={"items": items[: int(q.get("limit", 50))], "next_cursor": None})
        if (m, path) == ("GET", "/memory/search"):
            return httpx.Response(
                200, json={"query": q["q"], "items": self.memory[: int(q.get("limit", 10))]}
            )
        if mm := re.fullmatch(r"/frames/([0-9a-f]+)\.jpg", path):
            data = self.frames.get(mm.group(1))
            return (
                httpx.Response(200, content=data, headers={"content-type": "image/jpeg"})
                if data
                else problem(404, "resource.not_found")
            )
        if mm := re.fullmatch(r"/runs/([^/]+)/(decisions/rows|frame|localizations)", path):
            if mm.group(1) != RUN:
                return problem(404, "resource.not_found", "run")
            kind = mm.group(2)
            if kind == "decisions/rows":
                rows = [r for r in self.rows if r["t_ms"] >= int(q.get("from_ms", 0))]
                return httpx.Response(200, json={"run_id": RUN, "items": rows, "next_cursor": None})
            if kind == "frame":
                if self.kept_frame is None:
                    return problem(404, "resource.not_found", "no frame of run")
                return httpx.Response(
                    200,
                    content=self.kept_frame,
                    headers={"content-type": "image/jpeg", "x-frame-t-ms": "29000"},
                )
            lo, hi = int(q.get("from_ms", 0)), int(q["to_ms"]) if q.get("to_ms") else None
            window = [x for x in self.localizations if x["t_ms"] >= lo and (hi is None or x["t_ms"] < hi)]
            return httpx.Response(200, json={"items": window, "next_cursor": None})
        if mm := re.fullmatch(r"/streams/([^/]+)(?:/(status|asks|monitor|start|stop))?(?:/([^/]+))?", path):
            sid, sub, ask_id = mm.groups()
            if sid not in {s["id"] for s in self.streams}:
                return problem(404, "resource.not_found", f"stream {sid}")
            if sub is None and m == "GET":
                return httpx.Response(200, json=next(s for s in self.streams if s["id"] == sid))
            if sub == "status":
                return httpx.Response(
                    200,
                    json={
                        **self.status,
                        "stream_id": sid,
                        **({} if sid == STREAM else {"run_id": None, "state": "idle", "head_ms": 0}),
                    },
                )
            if sub == "asks":
                return self.asks_route(request, ask_id)
            if sub == "monitor" and m == "PATCH":
                self.status["state"] = "starting" if self.body(request).get("enabled") else "stopped"
                return httpx.Response(200, json={"enabled": self.body(request).get("enabled")})
            if sub in ("start", "stop") and m == "POST":
                if sub == "start" and self.status["state"] == "running":
                    return problem(409, "stream.running", "already")
                if sub == "stop" and self.status["state"] != "running":
                    return problem(409, "stream.not_running", "not running")
                self.status["state"] = "running" if sub == "start" else "stopped"
                return httpx.Response(200, json=self.status)
        return problem(404, "resource.not_found", f"{m} {path}")

    # ------------------------------------------------------------------ the newer calls

    def answer_items(self, include_archived: bool = False) -> list[dict[str, Any]]:
        by_ask = {r["ask_id"]: r for r in self.rows}
        out = []
        for ask in self.asks:
            if ask.get("archived") and not include_archived:
                continue
            row = by_ask.get(ask["id"])
            raw = ask["spec"]["kind"]
            base = {
                "ask_id": ask["id"],
                "question": ask["question"],
                "kind": raw,
                "enabled": ask["enabled"],
                "archived": bool(ask.get("archived")),
                "stale_after_ms": 5000 if (ask["spec"]["cadence_hz"] or 1) >= 0.6 else 6000,
            }
            if row is None:
                out.append(
                    {
                        **base,
                        "value": None,
                        "state": None,
                        "answer": None,
                        "confidence": None,
                        "no_clear_reading": False,
                        "carried": False,
                        "t_ms": None,
                        "read_at": None,
                        "age_ms": None,
                        "since_ms": None,
                        "since": None,
                        "status": "no_readings",
                    }
                )
                continue
            state = row["state"]
            value = {"on": "yes", "off": "no", "unknown": None}.get(state, state) if raw == "bool" else state
            wall = datetime.fromisoformat(row["wall_time"].replace("Z", "+00:00"))
            age_ms = round((self.now - wall).total_seconds() * 1000)
            running = self.status["state"] in ("running", "degraded")
            verdict = (
                "run_not_active"
                if not running
                else ("stale" if age_ms > base["stale_after_ms"] else "current")
            )
            out.append(
                {
                    **base,
                    "value": value,
                    "state": state,
                    "answer": row["answer"],
                    "confidence": row["confidence"],
                    "no_clear_reading": row["answer"] is None,
                    "carried": False,
                    "t_ms": row["t_ms"],
                    "read_at": row["wall_time"],
                    "age_ms": age_ms,
                    "since_ms": 25_000,
                    "since": iso(T0 + timedelta(seconds=25)),
                    "status": verdict,
                }
            )
        return out

    def polished_route(self, request: httpx.Request, path: str, q: dict[str, str]) -> httpx.Response | None:
        m = request.method
        if (m, path) == ("GET", "/streams"):
            streams = sorted((dict(s) for s in self.streams), key=lambda s: str(s["id"]), reverse=True)
            if q.get("kind"):
                streams = [s for s in streams if s["kind"] == q["kind"]]
            if q.get("state"):
                streams = [s for s in streams if self.state_of(s["id"]) == q["state"]]
            nxt = None
            if q.get("cursor"):
                streams = [s for s in streams if s["id"] < q["cursor"]]
            if q.get("limit") and len(streams) > int(q["limit"]):
                streams = streams[: int(q["limit"])]
                nxt = streams[-1]["id"]
            include = set(q.get("include", "").split(","))
            for s in streams:
                if "status" in include:
                    s["status"] = {
                        **self.status,
                        "stream_id": s["id"],
                        **({} if s["id"] == STREAM else {"run_id": None, "state": "idle", "head_ms": 0}),
                    }
                if "asks" in include:
                    s["asks"] = self.answer_items() if s["id"] == STREAM else []
            return httpx.Response(200, json=streams, headers={"x-next-cursor": nxt} if nxt else {})
        if (mm := re.fullmatch(r"/streams/([^/]+)/answers", path)) and m == "GET":
            if mm.group(1) not in {s["id"] for s in self.streams}:
                return problem(404, "resource.not_found", "stream")
            return httpx.Response(
                200,
                json={
                    "stream_id": mm.group(1),
                    "run_id": RUN,
                    "run_state": self.status["state"],
                    "server_time": iso(self.now),
                    "answers": self.answer_items(q.get("include_archived") == "true"),
                },
            )
        if (mm := re.fullmatch(r"/streams/([^/]+)/frame", path)) and m == "GET":
            if self.frame_now is None:
                return problem(404, "stream.no_frame", "not running")
            return httpx.Response(
                200,
                content=self.frame_now,
                headers={"content-type": "image/jpeg", "x-frame-t-ms": "29900", "x-frame-age-ms": "400"},
            )
        if (mm := re.fullmatch(r"/streams/([^/]+)/asks", path)) and m == "GET":
            return httpx.Response(
                200,
                json=[a for a in self.asks if q.get("include_archived") == "true" or not a.get("archived")],
            )
        if (mm := re.fullmatch(r"/streams/([^/]+)", path)) and m == "PATCH":
            stream = next((x for x in self.streams if x["id"] == mm.group(1)), None)
            if stream is None:
                return problem(404, "resource.not_found", "stream")
            body = self.body(request)
            if "frame_max_side" in body and body["frame_max_side"] not in (None, 448, 672, 896, 1280, 1920):
                return problem(
                    422,
                    "stream.frame_size_invalid",
                    "frame_max_side must be one of 448, 672, 896, 1280, 1920",
                )
            stream.update(body)
            stream["detail_in_effect"] = "standard"
            if "frame_max_side" in body:
                wanted = body["frame_max_side"] or 448
                stream["frame_side_in_effect"] = min(wanted, self.frame_cap)
                stream["frame_side_notes"] = ["capped_by_operator"] if wanted > self.frame_cap else []
            return httpx.Response(200, json=stream)
        if (m, path) == ("GET", "/memory/search"):
            start = int(json.loads(q["cursor"])) if q.get("cursor") else 0
            size = min(int(q.get("limit", 10)), self.memory_page)
            page = self.memory[start : start + size]
            more = start + size < len(self.memory)
            return httpx.Response(
                200,
                json={
                    "query": q["q"],
                    "items": page,
                    "next_cursor": json.dumps(start + size) if more else None,
                },
            )
        return None

    def apply_template(self, template_id: str, body: dict[str, Any]) -> httpx.Response:
        """POST /camera-templates/{id}/apply, as docs/api.md describes it (one transaction)."""
        found = next((t for t in self.camera_templates or [] if t["id"] == template_id), None)
        if found is None:
            return problem(404, "resource.not_found", "no such camera template")
        if self.apply_problem is not None:
            return self.apply_problem
        picks = [a["index"] for a in body["asks"]] if body.get("asks") else list(range(len(found["asks"])))
        if body.get("uri"):
            if any(s["name"] == body["name"] for s in self.streams):
                return problem(409, "resource.conflict", "a stream with that name exists")
            stream = {
                "id": f"{len(self.streams):032x}",
                "name": body["name"],
                "kind": "rtsp" if body["uri"].startswith("rtsp") else "http",
                "has_uri": True,
                "created_at": iso(T0),
                "upload": None,
            }
            self.streams.insert(0, stream)
            self.created_streams.append({**stream, "uri": body["uri"]})
            asked: list[str] = []
        else:
            known = [s for s in self.streams if s["id"] == body["stream_id"]]
            if not known:
                return problem(404, "resource.not_found", "no such stream")
            stream = known[0]
            asked = [a["question"] for a in self.asks]
        added, skipped = [], []
        for i in picks:
            item = found["asks"][i]
            if item["question"] in asked:
                skipped.append(item["question"])
            else:
                added.append(
                    {
                        "id": f"b{i:031x}",
                        "stream_id": stream["id"],
                        "question": item["question"],
                        "spec": item["spec"],
                        "preview": item["preview"],
                        "enabled": True,
                        "position": i,
                        "created_at": iso(T0),
                    }
                )
        self.applied.append((template_id, body))
        return httpx.Response(
            201,
            json={
                "stream": stream,
                "created_stream": bool(body.get("uri")),
                "added": added,
                "skipped": skipped,
            },
        )

    def state_of(self, stream_id: str) -> str:
        return str(self.status["state"]) if stream_id == STREAM else "idle"

    def asks_route(self, request: httpx.Request, ask_id: str | None) -> httpx.Response:
        m = request.method
        if ask_id is None and m == "GET":
            return httpx.Response(200, json=self.asks)
        if ask_id is None and m == "POST":
            body = self.body(request)
            ask = make_ask(
                f"{len(self.asks) + 1:032x}",
                body["question"],
                "count" if "How many" in body["question"] else "bool",
                [str(i) for i in range(11)] if "How many" in body["question"] else ["yes", "no"],
                target="thing",
            )
            self.asks.append(ask)
            return httpx.Response(201, json=ask)
        found = next((a for a in self.asks if a["id"] == ask_id), None)
        if found is None:
            return problem(404, "resource.not_found", f"ask {ask_id}")
        if m == "GET":
            return httpx.Response(200, json=found)
        if m == "PATCH":
            found.update(self.body(request))
            return httpx.Response(200, json=found)
        return problem(405, "http.405")


async def serve_ws(script: Callable[[str, ServerConnection], Any]) -> tuple[Server, str]:
    """A WebSocket server on a free local port; `script(path, ws)` plays the server's side."""

    async def handler(ws: ServerConnection) -> None:
        await script(ws.request.path if ws.request else "", ws)

    server = await websockets.serve(handler, "127.0.0.1", 0)
    port = next(iter(server.sockets)).getsockname()[1]
    return server, f"http://127.0.0.1:{port}"


async def sleep_forever() -> None:
    await asyncio.sleep(3600)
