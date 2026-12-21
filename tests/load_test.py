# -*- coding: utf-8 -*-
"""Standalone load test: 1,000 concurrent mock students.

Simulates browse + search + download handler calls against BotService with
an instant fake Telegram API, measuring in-process handler latency.
Telegram network/API limits are NOT included (see report notes).

Run: .venv/bin/python tests/load_test.py
"""

import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import main  # noqa: E402
from test_batch import fmsg  # noqa: E402
from test_bot import FakeBot, callback  # noqa: E402


def pct(sorted_values, q):
    return sorted_values[min(len(sorted_values) - 1, int(len(sorted_values) * q))]


def main_load(users=1000, workers=32):
    tmp = tempfile.TemporaryDirectory()
    store = main.DataStore(Path(tmp.name) / "data.json", write_debounce=0.3)
    data = main.default_data()
    data["settings"]["seeded_skeleton"] = True
    data["structure"] = {
        "الموسكلو": {"desc": "", "sub": {"المفاصل": {"desc": "", "sub": {}, "items": [
            {"id": f"it{i}", "name": f"شيت {i}", "type": "document",
             "file_id": f"F{i}", "downloads": 0, "added_at": ""}
            for i in range(20)
        ]}}, "items": []}
    }
    store.save(data)
    store.flush()
    bot = FakeBot()
    queue = main.SendQueue(rate_per_sec=100000)  # measure handler, not pacing
    service = main.BotService(bot, store, sleep=lambda _s: None, batch_debounce=None, send_queue=queue)
    durations = []
    lock = threading.Lock()

    def flow(uid):
        steps = [
            lambda: service.handle_message(fmsg("الموسكلو", user_id=uid, forwarded=False)),
            lambda: service.handle_message(fmsg("المفاصل", user_id=uid, forwarded=False)),
            lambda: service.handle_message(fmsg("شيت 3", user_id=uid, forwarded=False)),
            lambda: service.handle_callback(callback("dl:it3", user_id=uid)),
            lambda: service.handle_message(fmsg("/search شيت", user_id=uid, forwarded=False)),
        ]
        for step in steps:
            start = time.perf_counter()
            step()
            with lock:
                durations.append(time.perf_counter() - start)

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(flow, range(1000, 1000 + users)))
    wall = time.perf_counter() - started
    store.flush()
    queue.stop()
    durations.sort()
    final = store.load()
    downloads = final["structure"]["الموسكلو"]["sub"]["المفاصل"]["items"][3]["downloads"]
    print(f"users={users} workers={workers} handler_calls={len(durations)} wall={wall:.2f}s")
    print(f"p50={pct(durations, 0.50)*1000:.2f}ms p95={pct(durations, 0.95)*1000:.2f}ms "
          f"p99={pct(durations, 0.99)*1000:.2f}ms max={durations[-1]*1000:.2f}ms")
    print(f"throughput={len(durations)/wall:.0f} handler-calls/s; downloads counted={downloads} (expected {users})")
    print("NOTE: in-process handler latency with an instant fake API; Telegram Bot API "
          "delivery (~30 msg/s global) is paced separately by SendQueue.")
    tmp.cleanup()


if __name__ == "__main__":
    main_load()
