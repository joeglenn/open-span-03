"""Follow a run's live answers over /ws/runs/{run_id} and print every change.
   OPENSPAN03_URL=http://localhost:8600 OPENSPAN03_TOKEN=osp_... python follow_run.py STREAM_ID [SECONDS]"""
import asyncio, json, os, sys

import httpx
import websockets

URL = os.environ.get("OPENSPAN03_URL", "http://127.0.0.1:8600").rstrip("/")
HEADERS = {"Authorization": "Bearer " + os.environ["OPENSPAN03_TOKEN"]}


async def main(stream_id: str, seconds: float) -> None:
    async with httpx.AsyncClient(base_url=URL + "/api/v1", headers=HEADERS) as http:
        run_id = (await http.get(f"/streams/{stream_id}/status")).json()["run_id"]
        questions = {a["id"]: a["question"] for a in (await http.get(f"/streams/{stream_id}/asks")).json()}
    last: dict[str, str] = {}
    try:
        async with asyncio.timeout(seconds), websockets.connect(f"ws{URL[4:]}/ws/runs/{run_id}?snapshot=1", additional_headers=HEADERS) as ws:
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "status":
                    print("status:", msg["state"], msg.get("reason_code") or "")
                if msg["type"] == "snapshot":  # every question's current value, before the first beat
                    for a in msg["answers"]:
                        print(f"now: {a['question']!r} = {a['value']} ({a['status']}, {a['age_ms']} ms old)")
                        last[a["ask_id"]] = a["state"]
                for a in msg.get("asks", []):
                    if last.get(a["ask_id"]) != a["state"]:
                        print(f"t={msg['t_ms'] / 1000:7.1f}s {questions[a['ask_id']]!r}: {last.get(a['ask_id'])} -> {a['state']} ({a['confidence']:.2f})")
                        last[a["ask_id"]] = a["state"]
    except TimeoutError:
        print(f"stopped after {seconds:g} s")


asyncio.run(main(sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 3600))
