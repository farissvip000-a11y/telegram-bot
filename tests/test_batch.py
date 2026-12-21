# -*- coding: utf-8 -*-
"""Tests for batch-forward add, ordering, comments, send queue, load.

Run: python -m unittest tests.test_batch -v  (from repo root)
"""

import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import main  # noqa: E402
from test_bot import FakeBot, callback  # noqa: E402


def fmsg(text="", user_id=111, chat_id=None, first_name="طالب", message_id=1,
         forwarded=True, media_group_id=None, **media):
    return SimpleNamespace(
        text=text,
        caption=media.pop("caption", None),
        message_id=message_id,
        media_group_id=media_group_id,
        forward_origin=SimpleNamespace(type="user") if forwarded else None,
        forward_from=None,
        forward_from_chat=None,
        forward_date=1700000000 if forwarded else None,
        chat=SimpleNamespace(id=chat_id if chat_id is not None else user_id),
        from_user=SimpleNamespace(id=user_id, first_name=first_name, username="student"),
        document=media.get("document"),
        photo=media.get("photo"),
        video=media.get("video"),
        audio=media.get("audio"),
        voice=media.get("voice"),
        animation=media.get("animation"),
        video_note=media.get("video_note"),
        sticker=media.get("sticker"),
    )


def doc(file_id, unique, file_name=None):
    return SimpleNamespace(file_id=file_id, file_unique_id=unique, file_name=file_name)


def inline_cbs(markup):
    out = []
    rows = getattr(markup, "inline_keyboard", None) or getattr(markup, "keyboard", []) or []
    for row in rows:
        for b in row:
            out.append(getattr(b, "callback_data", None) or (b.get("callback_data") if isinstance(b, dict) else None))
    return out


SECTION = ["السنة الثانية", "السمستر الثالث", "Anatomy", "المحاضرات"]


class BatchFeatureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_path = Path(self.tmp.name) / "data.json"
        self.store = main.DataStore(self.data_path)
        data = main.default_data()
        data["settings"]["seeded_skeleton"] = True
        data["structure"] = {
            "السنة الثانية": {
                "desc": "",
                "sub": {
                    "السمستر الثالث": {
                        "desc": "",
                        "sub": {
                            "Anatomy": {
                                "desc": "",
                                "sub": {
                                    "المحاضرات": {"desc": "", "sub": {}, "items": []},
                                    "الشيتات": {"desc": "", "sub": {}, "items": []},
                                },
                                "items": [],
                            }
                        },
                        "items": [],
                    }
                },
                "items": [],
            }
        }
        self.store.save(data)
        self.bot = FakeBot()
        self.service = main.BotService(
            self.bot, self.store, sleep=lambda _s: None, batch_debounce=None
        )
        self.admin = main.PRIMARY_ADMIN_ID
        self.student = 111

    def tearDown(self):
        self.tmp.cleanup()

    def items_at(self, path):
        data = self.store.load()
        node = self.store.get_node(data, path)
        return node.get("items", []) if node else []

    def test_forward_batch_collect_pick_confirm_adds_in_order(self):
        svc = self.service
        svc.handle_message(fmsg("", user_id=self.admin, message_id=10,
                                document=doc("F1", "U1", "lec1.pdf"), caption="محاضرة المفاصل 1"))
        svc.handle_message(fmsg("", user_id=self.admin, message_id=11,
                                document=doc("F2", "U2", "lec2.pdf"), caption="محاضرة المفاصل 2"))
        svc.handle_message(fmsg("", user_id=self.admin, message_id=12,
                                document=doc("F3", "U3", "lec3.pdf")))
        pending = self.store.load()["pending"][str(self.admin)]
        self.assertEqual(pending["action"], "batch_collect")
        self.assertEqual(len(pending["items"]), 3)

        # Debounce fires (simulated): picker appears with nav buttons.
        svc._batch_prompt_target(self.admin, self.store.load())
        picker = [e for e in self.bot.sent if e[0] == "message"][-1]
        self.assertIn("bt:nav:0", inline_cbs(picker[3]["reply_markup"]))

        svc.handle_callback(callback("bt:nav:0", user_id=self.admin))  # السنة الثانية
        svc.handle_callback(callback("bt:nav:0", user_id=self.admin))  # السمستر الثالث
        svc.handle_callback(callback("bt:nav:1", user_id=self.admin))  # Anatomy
        svc.handle_callback(callback("bt:nav:0", user_id=self.admin))  # المحاضرات
        svc.handle_callback(callback("bt:here", user_id=self.admin))
        svc.handle_callback(callback("bt:skip", user_id=self.admin))
        confirm = [e for e in self.bot.sent if e[0] == "message"][-1]
        self.assertIn("أضيف 3 عنصرًا", confirm[2][0])

        svc.handle_callback(callback("bt:confirm", user_id=self.admin))
        items = self.items_at(SECTION)
        self.assertEqual([i["name"] for i in items], ["محاضرة المفاصل 1", "محاضرة المفاصل 2", "lec3"])
        self.assertEqual([i["order"] for i in items], [0, 1, 2])
        self.assertEqual(items[0]["caption"], "محاضرة المفاصل 1")
        self.assertNotIn(str(self.admin), self.store.load()["pending"])

        # Student sees them numbered in order.
        for name in SECTION:
            svc.handle_message(fmsg(name, user_id=self.student, forwarded=False))
        joined = "\n".join(self.bot.texts())
        self.assertIn("1. محاضرة المفاصل 1", joined)
        self.assertIn("3. lec3", joined)

    def test_batch_dedupe_within_batch_and_against_section(self):
        svc = self.service
        path = ["السنة الثانية", "السمستر الثالث", "Anatomy", "الشيتات"]
        # Seed an existing item with unique U9 in target section.
        data = self.store.load()
        self.store.add_item(data, path, {
            "name": "موجود", "type": "document", "file_id": "FX",
            "file_unique_id": "U9", "downloads": 0, "added_at": "",
        })
        self.store.save(data)

        svc.handle_message(fmsg("", user_id=self.admin, message_id=20, document=doc("F9", "U9", "dup.pdf"), caption="مكرر موجود"))
        svc.handle_message(fmsg("", user_id=self.admin, message_id=21, document=doc("F8", "U8", "a.pdf"), caption="جديد"))
        svc.handle_message(fmsg("", user_id=self.admin, message_id=22, document=doc("F8b", "U8", "a2.pdf"), caption="مكرر داخل الدفعة"))
        svc._batch_prompt_target(self.admin, self.store.load())
        svc.handle_callback(callback("bt:nav:0", user_id=self.admin))  # السنة الثانية
        svc.handle_callback(callback("bt:nav:0", user_id=self.admin))  # السمستر الثالث
        svc.handle_callback(callback("bt:nav:1", user_id=self.admin))  # Anatomy
        svc.handle_callback(callback("bt:nav:1", user_id=self.admin))  # الشيتات
        svc.handle_callback(callback("bt:here", user_id=self.admin))
        svc.handle_callback(callback("bt:skip", user_id=self.admin))
        confirm = [e for e in self.bot.sent if e[0] == "message"][-1][2][0]
        self.assertIn("أضيف 1 عنصرًا", confirm)
        self.assertIn("مكررات ستُتخطى (2)", confirm)
        svc.handle_callback(callback("bt:confirm", user_id=self.admin))
        items = self.items_at(path)
        self.assertEqual([i["name"] for i in items], ["موجود", "جديد"])
        report = "\n".join(self.bot.texts())
        self.assertIn("تُخطيت 2 مكررة", report)

    def test_batch_new_section_and_album_order(self):
        svc = self.service
        # Album parts arrive out of order by message_id; add must sort them.
        svc.handle_message(fmsg("", user_id=self.admin, message_id=32, media_group_id="G1",
                                document=doc("FB", "UB", "b.pdf"), caption="الثاني"))
        svc.handle_message(fmsg("", user_id=self.admin, message_id=31, media_group_id="G1",
                                document=doc("FA", "UA", "a.pdf"), caption="الأول"))
        svc._batch_prompt_target(self.admin, self.store.load())
        svc.handle_callback(callback("bt:new", user_id=self.admin))
        svc.handle_message(fmsg("قسم جديد", user_id=self.admin, forwarded=False))
        pending = self.store.load()["pending"][str(self.admin)]
        self.assertEqual(pending["target"], ["قسم جديد"])
        svc.handle_callback(callback("bt:here", user_id=self.admin))
        svc.handle_callback(callback("bt:skip", user_id=self.admin))
        svc.handle_callback(callback("bt:confirm", user_id=self.admin))
        items = self.items_at(["قسم جديد"])
        self.assertEqual([i["name"] for i in items], ["الأول", "الثاني"])

    def _goto(self, user_id, path):
        for name in path:
            self.service.handle_message(fmsg(name, user_id=user_id, forwarded=False))

    def test_batch_shared_comment_then_edit_and_delete_comment(self):
        svc = self.service
        svc.handle_message(fmsg("", user_id=self.admin, message_id=40, document=doc("FC", "UC", "c.pdf"), caption="شيت مهم"))
        svc._batch_prompt_target(self.admin, self.store.load())
        svc.handle_callback(callback("bt:nav:0", user_id=self.admin))  # السنة الثانية
        svc.handle_callback(callback("bt:nav:0", user_id=self.admin))  # السمستر الثالث
        svc.handle_callback(callback("bt:nav:1", user_id=self.admin))  # Anatomy
        svc.handle_callback(callback("bt:nav:0", user_id=self.admin))  # المحاضرات
        svc.handle_callback(callback("bt:here", user_id=self.admin))
        svc.handle_callback(callback("bt:comment", user_id=self.admin))
        svc.handle_message(fmsg("ركزوا على الصفحات 1-5", user_id=self.admin, forwarded=False))
        svc.handle_callback(callback("bt:confirm", user_id=self.admin))
        items = self.items_at(SECTION)
        self.assertEqual(items[0]["comment"], "ركزوا على الصفحات 1-5")

        # Direct display: the press delivers the document at once and
        # its caption carries the comment (no card, no download press).
        self._goto(self.student, SECTION)
        svc.handle_message(fmsg("شيت مهم", user_id=self.student, forwarded=False))
        sent_doc = [e for e in self.bot.sent if e[0] == "document"][-1]
        self.assertIn("💬 ركزوا على الصفحات 1-5", sent_doc[3]["caption"])

        # Edit via card button, then delete with "-".
        svc.handle_callback(callback(f"cmt:{items[0]['id']}", user_id=self.admin))
        svc.handle_message(fmsg("تعليق محدث", user_id=self.admin, forwarded=False))
        self.assertEqual(self.items_at(SECTION)[0]["comment"], "تعليق محدث")
        svc.handle_callback(callback(f"cmt:{items[0]['id']}", user_id=self.admin))
        svc.handle_message(fmsg("-", user_id=self.admin, forwarded=False))
        self.assertEqual(self.items_at(SECTION)[0]["comment"], "")

        # Non-admin cannot comment.
        svc.handle_callback(callback(f"cmt:{items[0]['id']}", user_id=self.student))
        self.assertTrue(any("للمشرفين فقط" in (t or "") for _id, t in self.bot.callback_answers))

    def test_comment_via_admin_menu(self):
        svc = self.service
        data = self.store.load()
        self.store.add_item(data, SECTION, {"name": "عنصر", "type": "text", "text": "محتوى", "downloads": 0})
        self.store.save(data)
        self._goto(self.admin, SECTION)
        svc.handle_message(fmsg(main.BTN_COMMENT, user_id=self.admin, forwarded=False))
        svc.handle_message(fmsg("عنصر", user_id=self.admin, forwarded=False))
        svc.handle_message(fmsg("ملاحظة للطلاب", user_id=self.admin, forwarded=False))
        self.assertEqual(self.items_at(SECTION)[0]["comment"], "ملاحظة للطلاب")

    def test_ordering_position_and_alpha(self):
        svc = self.service
        data = self.store.load()
        for name in ["باء", "ألف", "جيم"]:
            self.store.add_item(data, SECTION, {"name": name, "type": "text", "text": "x", "downloads": 0})
        self.store.save(data)
        self._goto(self.admin, SECTION)

        # Move جيم to position 1.
        svc.handle_message(fmsg(main.BTN_REORDER, user_id=self.admin, forwarded=False))
        svc.handle_message(fmsg("جيم", user_id=self.admin, forwarded=False))
        svc.handle_message(fmsg(main.BTN_TO_POS, user_id=self.admin, forwarded=False))
        svc.handle_message(fmsg("1", user_id=self.admin, forwarded=False))
        svc.handle_message(fmsg(main.BTN_DONE, user_id=self.admin, forwarded=False))
        self.assertEqual([i["name"] for i in self.items_at(SECTION)], ["جيم", "باء", "ألف"])
        self.assertEqual([i["order"] for i in self.items_at(SECTION)], [0, 1, 2])

        # Invalid position is rejected with guidance.
        svc.handle_message(fmsg(main.BTN_REORDER, user_id=self.admin, forwarded=False))
        svc.handle_message(fmsg("باء", user_id=self.admin, forwarded=False))
        svc.handle_message(fmsg(main.BTN_TO_POS, user_id=self.admin, forwarded=False))
        svc.handle_message(fmsg("99", user_id=self.admin, forwarded=False))
        self.assertTrue(any("بين 1 و3" in t for t in self.bot.texts()))
        svc.handle_message(fmsg(main.BTN_CANCEL, user_id=self.admin, forwarded=False))

        # Alphabetical sort (cancel returned home; navigate back first).
        self._goto(self.admin, SECTION)
        svc.handle_message(fmsg(main.BTN_REORDER, user_id=self.admin, forwarded=False))
        svc.handle_message(fmsg(main.BTN_SORT_ALPHA, user_id=self.admin, forwarded=False))
        self.assertEqual([i["name"] for i in self.items_at(SECTION)], ["ألف", "باء", "جيم"])

    def test_non_admin_forward_rejected_and_admin_button_starts_batch(self):
        svc = self.service
        svc.handle_message(fmsg("", user_id=self.student, message_id=50, document=doc("FS", "US", "s.pdf")))
        self.assertNotIn(str(self.student), self.store.load()["pending"])
        self.assertTrue(any("للمشرفين فقط" in t for t in self.bot.texts()))

        svc.handle_message(fmsg(main.BTN_BATCH, user_id=self.admin, forwarded=False))
        pending = self.store.load()["pending"][str(self.admin)]
        self.assertEqual(pending["action"], "batch_collect")
        svc.handle_message(fmsg("", user_id=self.admin, message_id=51, document=doc("FZ", "UZ", "z.pdf"), caption="من الزر"))
        svc.handle_message(fmsg(main.BTN_DONE, user_id=self.admin, forwarded=False))
        pending = self.store.load()["pending"][str(self.admin)]
        self.assertEqual(pending["action"], "batch_target")
        svc.handle_callback(callback("bt:cancel", user_id=self.admin))
        self.assertNotIn(str(self.admin), self.store.load()["pending"])
        self.assertEqual(self.items_at([]), [])

    def test_schema_migration_adds_order_and_comment(self):
        store = main.DataStore(Path(self.tmp.name) / "legacy.json")
        legacy = {
            "structure": {"قسم": {"desc": "", "sub": {}, "items": [
                {"name": "قديم 2", "type": "text", "text": "x"},
                {"name": "قديم 1", "type": "text", "text": "y"},
            ]}},
            "settings": {}, "users": {}, "admins": [self.admin],
        }
        data = store.normalize(legacy)
        items = data["structure"]["قسم"]["items"]
        self.assertEqual([i["name"] for i in items], ["قديم 2", "قديم 1"])
        self.assertEqual([i["order"] for i in items], [0, 1])
        self.assertEqual([i["comment"] for i in items], ["", ""])


class SendQueueTest(unittest.TestCase):
    def test_priority_interactive_before_broadcast(self):
        queue = main.SendQueue(rate_per_sec=1000)
        gate = threading.Event()
        order = []

        def blocker():
            gate.wait(timeout=5)
            order.append("blocker")

        first = queue.submit(blocker, priority=main.SendQueue.PRIORITY_INTERACTIVE)
        low = queue.submit(lambda: order.append("broadcast"), priority=main.SendQueue.PRIORITY_BROADCAST)
        high = queue.submit(lambda: order.append("interactive"), priority=main.SendQueue.PRIORITY_INTERACTIVE)
        gate.set()
        first.result(timeout=5)
        low.result(timeout=5)
        high.result(timeout=5)
        queue.stop()
        self.assertEqual(order, ["blocker", "interactive", "broadcast"])

    def test_429_retry_after_is_honored(self):
        queue = main.SendQueue(rate_per_sec=1000, sleep=lambda _s: None)
        attempts = {"n": 0}

        class Flood(Exception):
            result_json = {"parameters": {"retry_after": 1}}

        def flaky():
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise Flood("Too Many Requests: retry after 1")
            return "ok"

        future = queue.submit(flaky)
        self.assertEqual(future.result(timeout=5), "ok")
        self.assertEqual(attempts["n"], 2)
        queue.stop()


class LoadTest(unittest.TestCase):
    def test_1000_concurrent_students_p95_under_300ms(self):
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
        service = main.BotService(bot, store, sleep=lambda _s: None, batch_debounce=None)
        durations = []
        lock = threading.Lock()

        def student_flow(uid):
            steps = [
                lambda: service.handle_message(fmsg("الموسكلو", user_id=uid, forwarded=False)),
                lambda: service.handle_message(fmsg("المفاصل", user_id=uid, forwarded=False)),
                lambda: service.handle_message(fmsg("شيت 3", user_id=uid, forwarded=False)),
                lambda: service.handle_callback(callback("fav:it3", user_id=uid)),
                lambda: service.handle_message(fmsg("/search شيت", user_id=uid, forwarded=False)),
            ]
            for step in steps:
                start = time.perf_counter()
                step()
                with lock:
                    durations.append(time.perf_counter() - start)

        with ThreadPoolExecutor(max_workers=32) as pool:
            list(pool.map(student_flow, range(1000, 2000)))
        store.flush()
        durations.sort()
        p50 = durations[len(durations) // 2]
        p95 = durations[int(len(durations) * 0.95)]
        final = store.load()
        item = final["structure"]["الموسكلو"]["sub"]["المفاصل"]["items"][3]
        self.assertEqual(item["downloads"], 1000)
        self.assertEqual(final["stats"]["downloads_total"], 1000)
        print(f"\nLOAD: n={len(durations)} p50={p50*1000:.2f}ms p95={p95*1000:.2f}ms max={durations[-1]*1000:.2f}ms")
        self.assertLess(p95, 0.300)
        tmp.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
