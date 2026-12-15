#!/usr/bin/env python3
"""Record scripted sessions of the TaskBoard app with Playwright.

Runs inside the official Playwright Python image, e.g.

  docker run --rm -v <repo>/bench:/work/bench -v <data-root>:/data \
    mcr.microsoft.com/playwright/python:v1.49.1-noble \
    python /work/bench/spanbench/datasets/screen_app/record.py --data-root /data

Writes <data-root>/screen/raw/recNN.webm and recNN.json. The JSON holds the
in-page click log (event time in page ms, x/y in CSS px = video px, clicked
element and its box) and the page time at which the sync flash turned white.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

W, H = 1280, 720
APP = Path(__file__).resolve().parent / "index.html"
WORDS = [
    "Fix the fence",
    "Plant garlic",
    "Email Sam",
    "Book dentist",
    "Clean gutters",
    "Order filters",
    "Pay rent",
    "Walk the dog",
]


class Session:
    def __init__(self, page: Page, rng: random.Random) -> None:
        self.page, self.rng = page, rng
        self.view = "inbox"
        self.mx, self.my = W / 2, H / 2

    def pause(self, lo: int = 700, hi: int = 1600) -> None:
        self.page.wait_for_timeout(self.rng.randint(lo, hi))

    def click(self, selector: str) -> None:
        box = self.page.locator(selector).first.bounding_box()
        if box is None:
            raise RuntimeError(f"{selector} not visible")
        x = box["x"] + box["width"] * self.rng.uniform(0.3, 0.7)
        y = box["y"] + box["height"] * self.rng.uniform(0.3, 0.7)
        self.page.mouse.move(x, y, steps=self.rng.randint(8, 20))
        self.page.wait_for_timeout(self.rng.randint(150, 400))
        self.page.mouse.click(x, y, delay=self.rng.randint(40, 90))
        self.mx, self.my = x, y

    def n_tasks(self) -> int:
        return self.page.locator("#tasks li").count()

    # ---- actions; each returns False if not possible in the current state ----
    def nav(self) -> bool:
        view = self.rng.choice([v for v in ("inbox", "projects", "settings") if v != self.view])
        self.click(f"#nav-{view}")
        self.view = view
        return True

    def new_task(self) -> bool:
        self.click("#btn-new")
        self.pause(400, 900)
        self.click("#task-title")
        self.page.keyboard.type(self.rng.choice(WORDS), delay=self.rng.randint(50, 110))
        self.pause(300, 700)
        self.page.select_option("#task-priority", self.rng.choice(["low", "normal", "high"]))
        self.pause(300, 700)
        if self.rng.random() < 0.2:
            self.click("#btn-cancel")
        else:
            self.click("#btn-save")
            self.view = "inbox"
        return True

    def toggle_task(self) -> bool:
        if self.view != "inbox" or self.n_tasks() == 0:
            return False
        i = self.rng.randrange(self.n_tasks())
        self.click(f"#tasks li:nth-child({i + 1}) input[type=checkbox]")
        return True

    def delete_task(self) -> bool:
        if self.view != "inbox" or self.n_tasks() < 2:
            return False
        i = self.rng.randrange(self.n_tasks())
        self.click(f"#tasks li:nth-child({i + 1}) button")
        return True

    def search(self) -> bool:
        if self.view != "inbox":
            return False
        self.click("#search")
        self.page.keyboard.type(self.rng.choice(["the", "pl", "e", "dog"]), delay=90)
        self.pause(700, 1200)
        self.page.keyboard.press("Control+A")
        self.page.keyboard.press("Backspace")
        return True

    def project(self) -> bool:
        if self.view != "projects":
            return False
        self.click(f"#proj-{self.rng.choice(['garden', 'house', 'work'])}")
        return True

    def setting(self) -> bool:
        if self.view != "settings":
            return False
        self.click(f"#set-{self.rng.choice(['dark', 'notify', 'compact'])}")
        return True


def record_one(browser, out_dir: Path, idx: int, seed: int) -> dict:
    rng = random.Random(seed)
    tmp = out_dir / f"_tmp{idx:02d}"
    ctx = browser.new_context(
        viewport={"width": W, "height": H},
        record_video_dir=str(tmp),
        record_video_size={"width": W, "height": H},
    )
    page = ctx.new_page()
    page.goto(APP.as_uri())
    page.wait_for_function("window.__sync.done !== null")
    s = Session(page, rng)
    s.pause(500, 900)
    actions = [s.nav, s.new_task, s.toggle_task, s.delete_task, s.search, s.project, s.setting]
    weights = [3, 2, 3, 1, 1, 2, 2]
    n_done, target = 0, rng.randint(6, 10)
    while n_done < target:
        act = rng.choices(actions, weights)[0]
        if act():
            n_done += 1
            s.pause()
    page.wait_for_timeout(1000)
    log = {
        "recording": f"rec{idx:02d}",
        "seed": seed,
        "viewport": [W, H],
        "sync": page.evaluate("window.__sync"),
        "clicks": page.evaluate("window.__clicks"),
    }
    video = page.video
    ctx.close()
    video.save_as(str(out_dir / f"rec{idx:02d}.webm"))
    shutil.rmtree(tmp, ignore_errors=True)
    (out_dir / f"rec{idx:02d}.json").write_text(json.dumps(log, indent=1) + "\n")
    return log


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--data-root", required=True, type=Path)
    ap.add_argument("--count", type=int, default=20)
    ap.add_argument("--seed", type=int, default=1000)
    args = ap.parse_args()
    out = args.data_root / "screen" / "raw"
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for i in range(args.count):
            log = record_one(browser, out, i, args.seed + i)
            print(f"rec{i:02d}: {len(log['clicks'])} clicks", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
