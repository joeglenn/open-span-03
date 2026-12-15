"""Push your own frames into a Open-Span-03 'push' stream over /ws/push/{stream_id}: one JPEG per binary message.
   OPENSPAN03_URL=http://localhost:8600 OPENSPAN03_TOKEN=osp_... python push_frames.py FRAMES_DIR [FPS]"""
import asyncio, glob, json, os, sys

import httpx
import websockets

URL = os.environ.get("OPENSPAN03_URL", "http://127.0.0.1:8600").rstrip("/")
HEADERS = {"Authorization": "Bearer " + os.environ["OPENSPAN03_TOKEN"]}


async def main(frames: list[str], fps: float) -> None:
    async with httpx.AsyncClient(base_url=URL + "/api/v1", headers=HEADERS) as http:
        stream = (await http.post("/streams", json={"name": f"pushed {os.getpid()}", "kind": "push"})).json()["id"]
        await http.post(f"/streams/{stream}/asks", json={"question": "Is there a person in the frame?"})
        await http.post(f"/streams/{stream}/start", json={"mode": "live"})  # frames are refused until it runs
    print("stream:", stream)
    async with websockets.connect(f"ws{URL[4:]}/ws/push/{stream}", additional_headers=HEADERS) as ws:
        print("ready:", json.loads(await ws.recv())["limits"])
        sent = ok = 0
        for path in frames:
            await ws.send(open(path, "rb").read())  # a binary message = one JPEG
            sent += 1
            while (reply := json.loads(await ws.recv()))["type"] not in ("ack", "rejected"):
                pass  # status messages come in between
            ok += reply["type"] == "ack"
            if reply["type"] == "rejected":
                print("rejected:", reply["reason"], reply["detail"])
            await asyncio.sleep(1 / fps)
    print(f"sent {sent} frames, {ok} acknowledged")
    async with httpx.AsyncClient(base_url=URL + "/api/v1", headers=HEADERS) as http:
        print("answers:", (await http.get(f"/streams/{stream}/status")).json()["stats"]["answers"], "readings so far")


files = sorted(glob.glob(os.path.join(sys.argv[1], "*.jpg")))
asyncio.run(main(files, float(sys.argv[2]) if len(sys.argv) > 2 else 5.0))
