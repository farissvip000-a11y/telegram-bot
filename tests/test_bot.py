# -*- coding: utf-8 -*-
"""Tests for the APEX Telegram bot using a fake Telegram bot object.

Run with either:
    python -m unittest discover -s tests -v
or:
    pytest -q
"""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import main  # noqa: E402


class FakeBot:
    def __init__(self, fail_chats=()):
        self.sent = []
        self.callback_answers = []
        self.inline_answers = []
        self.edits = []
        self.fail_chats = set(fail_chats)
        self.download_payload = b"{}"

    def _record(self, kind, chat_id, *args, **kwargs):
        if chat_id in self.fail_chats:
            raise RuntimeError("simulated Telegram failure")
        self.sent.append((kind, chat_id, args, kwargs))
        return SimpleNamespace(message_id=len(self.sent), chat=SimpleNamespace(id=chat_id))

    def send_message(self, chat_id, text, **kwargs):
        return self._record("message", chat_id, text, **kwargs)

    def send_document(self, chat_id, file_id, **kwargs):
        return self._record("document", chat_id, file_id, **kwargs)

    def send_photo(self, chat_id, file_id, **kwargs):
        return self._record("photo", chat_id, file_id, **kwargs)

    def send_video(self, chat_id, file_id, **kwargs):
        return self._record("video", chat_id, file_id, **kwargs)

    def send_audio(self, chat_id, file_id, **kwargs):
        return self._record("audio", chat_id, file_id, **kwargs)

    def send_voice(self, chat_id, file_id, **kwargs):
        return self._record("voice", chat_id, file_id, **kwargs)

    def send_animation(self, chat_id, file_id, **kwargs):
        return self._record("animation", chat_id, file_id, **kwargs)

    def send_video_note(self, chat_id, file_id, **kwargs):
        return self._record("video_note", chat_id, file_id, **kwargs)

    def send_sticker(self, chat_id, file_id, **kwargs):
        return self._record("sticker", chat_id, file_id, **kwargs)

    def answer_callback_query(self, call_id, text=None, **kwargs):
        self.callback_answers.append((call_id, text))

    def edit_message_text(self, text, chat_id=None, message_id=None, **kwargs):
        self.edits.append((text, chat_id, message_id, kwargs))

    def edit_message_reply_markup(self, chat_id=None, message_id=None, reply_markup=None, **kwargs):
        self.edits.append(("reply_markup", chat_id, message_id, {"reply_markup": reply_markup}))

    def answer_inline_query(self, query_id, results, **kwargs):
        self.inline_answers.append((query_id, results, kwargs))

    def get_file(self, file_id):
        return SimpleNamespace(file_path=f"files/{file_id}.json")

    def download_file(self, file_path):
        return self.download_payload

    def texts(self):
        return [args[0] for kind, _chat, args, _kw in self.sent if kind == "message"]

    def kinds(self):
        return [kind for kind, _chat, _args, _kw in self.sent]


def msg(text="", user_id=111, chat_id=None, first_name="طالب", **media):
    return SimpleNamespace(
        text=text,
        caption=media.pop("caption", None),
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


def callback(data, user_id=111, chat_id=None):
    return SimpleNamespace(
        id="cb1",
        data=data,
        from_user=SimpleNamespace(id=user_id, first_name="طالب", username="student"),
        message=SimpleNamespace(
            message_id=99,
            chat=SimpleNamespace(id=chat_id if chat_id is not None else user_id),
        ),
    )


def inline_buttons(markup):
    buttons = []
    rows = getattr(markup, "inline_keyboard", None) or getattr(markup, "keyboard", []) or []
    for row in rows:
        for button in row:
            buttons.append(button)
    return buttons


class BotLogicTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_path = Path(self.tmp.name) / "data.json"
        self.store = main.DataStore(self.data_path)
        data = main.default_data()
        data["settings"]["seeded_skeleton"] = True
        data["structure"] = {
            "الموسكلو": {
                "desc": "الجهاز العضلي الهيكلي",
                "sub": {
                    "المفاصل": {
                        "desc": "",
                        "sub": {},
                        "items": [
                            {
                                "id": "knee1",
                                "name": "شيت الركبة",
                                "type": "document",
                                "file_id": "FILE-KNEE",
                                "caption": "محاضرة 1",
                                "downloads": 3,
                                "added_at": "2026-12-18T10:00:00+00:00",
                            },
                            {
                                "id": "shoulder1",
                                "name": "شيت الكتف",
                                "type": "document",
                                "file_id": "FILE-SHOULDER",
                                "downloads": 9,
                                "added_at": "2026-12-19T10:00:00+00:00",
                            },
                        ],
                    }
                },
                "items": [
                    {
                        "id": "link1",
                        "name": "رابط مهم",
                        "type": "link",
                        "url": "https://example.com/msk",
                        "downloads": 0,
                        "added_at": "2026-12-17T10:00:00+00:00",
                    }
                ],
            }
        }
        self.store.save(data)
        self.bot = FakeBot()
        self.service = main.BotService(self.bot, self.store, sleep=lambda _s: None)
        self.admin = main.PRIMARY_ADMIN_ID
        self.student = 111

    def tearDown(self):
        self.tmp.cleanup()

    def test_start_registers_user_and_shows_faculty_identity_and_pinned(self):
        data = self.store.load()
        data["settings"]["pinned"] = "امتحان الموسكلو الأحد"
        self.store.save(data)
        self.service.handle_message(msg("/start", user_id=self.student))
        data = self.store.load()
        self.assertIn(str(self.student), data["users"])
        joined = "\n".join(self.bot.texts())
        self.assertIn("جامعة سنار", joined)
        self.assertIn("إعلان مثبت", joined)
        self.assertIn("امتحان الموسكلو الأحد", joined)

    def test_sennar_skeleton_seeded_for_empty_data(self):
        store = main.DataStore(Path(self.tmp.name) / "fresh.json")
        data = store.normalize({"structure": {}, "settings": {}, "users": {}, "admins": []})
        self.assertIn("السنة الأولى", data["structure"])
        self.assertIn("السنة السادسة", data["structure"])
        # Global semester numbering (Fariss 2026-12-21): Year 2 holds
        # semesters 3-4, and semester-3 subjects match the channel.
        year2 = data["structure"]["السنة الثانية"]["sub"]
        self.assertEqual(list(year2.keys()), ["السمستر الثالث", "السمستر الرابع"])
        sem3 = year2["السمستر الثالث"]["sub"]
        self.assertEqual(list(sem3.keys()),
                         ["Embryology", "Anatomy", "Physiology", "Clinical", "Hematology"])
        year1 = data["structure"]["السنة الأولى"]["sub"]["السمستر الأول"]["sub"]
        self.assertIn("المحاضرات", year1["التشريح"]["sub"])

    def test_navigation_card_download_counter_history_back_home(self):
        self.service.handle_message(msg("الموسكلو", user_id=self.student))
        data = self.store.load()
        self.assertEqual(data["chat_paths"][str(self.student)], ["الموسكلو"])
        self.assertTrue(any("الجهاز العضلي الهيكلي" in text for text in self.bot.texts()))

        self.service.handle_message(msg("المفاصل", user_id=self.student))
        # Direct display (Fariss 2026-12-21): one press on the item
        # button delivers the content itself — no card, no download press.
        self.service.handle_message(msg("شيت الركبة", user_id=self.student))
        self.assertIn("document", self.bot.kinds())
        doc_entry = [entry for entry in self.bot.sent if entry[0] == "document"][-1]
        buttons = inline_buttons(doc_entry[3]["reply_markup"])
        self.assertFalse(any(getattr(b, "callback_data", "") == "dl:knee1" for b in buttons))
        self.assertTrue(any(getattr(b, "callback_data", "") == "fav:knee1" for b in buttons))
        self.assertTrue(any(getattr(b, "switch_inline_query", None) for b in buttons))
        doc = [entry for entry in self.bot.sent if entry[0] == "document"][0]
        self.assertEqual(doc[2][0], "FILE-KNEE")
        data = self.store.load()
        item = data["structure"]["الموسكلو"]["sub"]["المفاصل"]["items"][0]
        self.assertEqual(item["downloads"], 4)
        self.assertEqual(data["stats"]["downloads_total"], 1)
        self.assertEqual(data["users"][str(self.student)]["history"][0]["id"], "knee1")

        self.service.handle_message(msg(main.BTN_BACK, user_id=self.student))
        self.assertEqual(self.store.load()["chat_paths"][str(self.student)], ["الموسكلو"])
        self.service.handle_message(msg(main.BTN_HOME, user_id=self.student))
        self.assertEqual(self.store.load()["chat_paths"][str(self.student)], [])

    def test_search_favorites_recent_top_and_history(self):
        self.service.handle_message(msg(main.BTN_SEARCH, user_id=self.student))
        self.service.handle_message(msg("ركبة", user_id=self.student))
        result_msg = [entry for entry in self.bot.sent if entry[0] == "message"][-1]
        self.assertIn("نتائج البحث", result_msg[2][0])
        buttons = inline_buttons(result_msg[3]["reply_markup"])
        self.assertEqual(buttons[0].callback_data, "dl:knee1")

        self.service.handle_callback(callback("fav:knee1", user_id=self.student))
        self.assertIn("knee1", self.store.load()["users"][str(self.student)]["favorites"])
        self.service.handle_message(msg(main.BTN_FAVORITES, user_id=self.student))
        fav_msg = [entry for entry in self.bot.sent if entry[0] == "message"][-1]
        self.assertIn("مفضلتك", fav_msg[2][0])

        self.service.handle_message(msg(main.BTN_RECENT, user_id=self.student))
        recent_msg = [entry for entry in self.bot.sent if entry[0] == "message"][-1]
        recent_buttons = inline_buttons(recent_msg[3]["reply_markup"])
        self.assertEqual(recent_buttons[0].callback_data, "dl:shoulder1")

        self.service.handle_message(msg(main.BTN_TOP, user_id=self.student))
        top_msg = [entry for entry in self.bot.sent if entry[0] == "message"][-1]
        top_buttons = inline_buttons(top_msg[3]["reply_markup"])
        self.assertEqual(top_buttons[0].callback_data, "dl:shoulder1")

        self.service.handle_callback(callback("dl:knee1", user_id=self.student))
        self.service.handle_message(msg(main.BTN_HISTORY, user_id=self.student))
        history_msg = [entry for entry in self.bot.sent if entry[0] == "message"][-1]
        self.assertIn("آخر ما حمّلته", history_msg[2][0])

    def test_inline_results_builder(self):
        data = self.store.load()
        results = self.service.build_inline_results(data, "كتف")
        self.assertEqual(results[0]["id"], "shoulder1")
        self.assertEqual(results[0]["file_id"], "FILE-SHOULDER")
        empty_query = self.service.build_inline_results(data, "")
        self.assertEqual(empty_query[0]["id"], "shoulder1")

    def test_admin_add_section_and_content_then_student_downloads(self):
        self.service.handle_message(msg(main.BTN_ADD_SECTION, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg("الفارما", user_id=self.admin, first_name="فارس"))
        self.assertIn("الفارما", self.store.load()["structure"])

        self.service.handle_message(msg("الفارما", user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg(main.BTN_ADD_CONTENT, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg("شيت المضادات", user_id=self.admin, first_name="فارس"))
        self.service.handle_message(
            msg("", user_id=self.admin, first_name="فارس",
                document=SimpleNamespace(file_id="FILE-ABX"), caption="نسخة 2026")
        )
        item = self.store.load()["structure"]["الفارما"]["items"][0]
        self.assertEqual(item["file_id"], "FILE-ABX")

        self.service.handle_message(msg("الفارما", user_id=self.student))
        # Direct display: the press itself delivers the document.
        self.service.handle_message(msg("شيت المضادات", user_id=self.student))
        docs = [e for e in self.bot.sent if e[0] == "document" and e[1] == self.student]
        self.assertEqual(docs[-1][2][0], "FILE-ABX")

    def test_bulk_add_rename_move_reorder(self):
        self.service.handle_message(msg("الموسكلو", user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg(main.BTN_BULK, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(
            msg("", user_id=self.admin, first_name="فارس",
                document=SimpleNamespace(file_id="F1", file_name="Hip Joint.pdf"))
        )
        self.service.handle_message(
            msg("", user_id=self.admin, first_name="فارس",
                document=SimpleNamespace(file_id="F2", file_name="Knee Joint.pdf"))
        )
        self.service.handle_message(msg(main.BTN_DONE, user_id=self.admin, first_name="فارس"))
        items = self.store.load()["structure"]["الموسكلو"]["items"]
        self.assertEqual([i["name"] for i in items[-2:]], ["Hip Joint", "Knee Joint"])

        self.service.handle_message(msg(main.BTN_REORDER, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg("Knee Joint", user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg(main.BTN_UP, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg(main.BTN_DONE, user_id=self.admin, first_name="فارس"))
        items = self.store.load()["structure"]["الموسكلو"]["items"]
        self.assertLess(
            [i["name"] for i in items].index("Knee Joint"),
            [i["name"] for i in items].index("Hip Joint"),
        )

        self.service.handle_message(msg(main.BTN_RENAME, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg("Hip Joint", user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg("مفصل الورك", user_id=self.admin, first_name="فارس"))
        items = self.store.load()["structure"]["الموسكلو"]["items"]
        self.assertIn("مفصل الورك", [i["name"] for i in items])

        self.service.handle_message(msg(main.BTN_MOVE, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg("مفصل الورك", user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg("الموسكلو / المفاصل", user_id=self.admin, first_name="فارس"))
        moved = self.store.load()["structure"]["الموسكلو"]["sub"]["المفاصل"]["items"]
        self.assertIn("مفصل الورك", [i["name"] for i in moved])

    def test_delete_requires_confirmation_and_student_blocked_from_admin(self):
        self.service.handle_message(msg(main.BTN_ADD_SECTION, user_id=self.student))
        self.assertNotIn(str(self.student), self.store.load()["pending"])
        self.assertTrue(any("للمشرفين فقط" in text for text in self.bot.texts()))

        self.service.handle_message(msg(main.BTN_DELETE, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg("الموسكلو", user_id=self.admin, first_name="فارس"))
        self.assertIn("الموسكلو", self.store.load()["structure"])
        self.service.handle_message(msg(main.BTN_CONFIRM_DELETE, user_id=self.admin, first_name="فارس"))
        self.assertNotIn("الموسكلو", self.store.load()["structure"])

    def test_broadcast_counts_and_scheduled_broadcast(self):
        self.service.handle_message(msg("/start", user_id=201))
        self.service.handle_message(msg("/start", user_id=202))
        failing_bot = FakeBot(fail_chats={202})
        service = main.BotService(failing_bot, self.store, sleep=lambda _s: None)
        service.handle_message(msg(main.BTN_BROADCAST, user_id=self.admin, first_name="فارس"))
        service.handle_message(msg("امتحان الموسكلو يوم الأحد", user_id=self.admin, first_name="فارس"))
        self.assertTrue(any("نجح الإرسال إلى 1" in text for text in failing_bot.texts()))
        self.assertTrue(any("فشل الإرسال إلى 1" in text for text in failing_bot.texts()))

        data = self.store.load()
        data["scheduled"] = [
            {
                "id": "sched1",
                "at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
                "payload": {"id": "x", "name": "إعلان", "type": "text", "text": "محاضرة إضافية"},
            }
        ]
        self.store.save(data)
        sent_count = service.run_due_broadcasts()
        self.assertEqual(sent_count, 1)
        self.assertEqual(self.store.load()["scheduled"], [])
        self.assertTrue(any("محاضرة إضافية" in text for text in failing_bot.texts()))

    def test_backup_export_restore_and_invalid_restore(self):
        self.service.handle_message(msg(main.BTN_BACKUP, user_id=self.admin, first_name="فارس"))
        docs = [e for e in self.bot.sent if e[0] == "document"]
        self.assertTrue(docs)

        backup = self.store.export_bytes(self.store.load())
        self.bot.download_payload = backup
        data = self.store.load()
        data["structure"] = {}
        data["settings"]["seeded_skeleton"] = True
        self.store.save(data)
        self.assertEqual(self.store.load()["structure"], {})

        self.service.handle_message(msg(main.BTN_RESTORE, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(
            msg("", user_id=self.admin, first_name="فارس",
                document=SimpleNamespace(file_id="BACKUP1"))
        )
        self.assertIn("الموسكلو", self.store.load()["structure"])

        self.bot.download_payload = b'{"nope": true}'
        self.service.handle_message(msg(main.BTN_RESTORE, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(
            msg("", user_id=self.admin, first_name="فارس",
                document=SimpleNamespace(file_id="BAD1"))
        )
        self.assertTrue(any("فشلت الاستعادة" in text for text in self.bot.texts()))
        self.assertIn("الموسكلو", self.store.load()["structure"])

    def test_ban_blocks_student_and_stats_dashboard(self):
        self.service.handle_message(msg("/start", user_id=self.student))
        self.service.handle_message(msg(main.BTN_BAN, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg(str(self.student), user_id=self.admin, first_name="فارس"))
        self.assertTrue(self.store.load()["users"][str(self.student)]["banned"])
        self.service.handle_message(msg("الموسكلو", user_id=self.student))
        self.assertTrue(any("تم حظر حسابك" in text for text in self.bot.texts()))

        self.service.handle_message(msg(main.BTN_STATS, user_id=self.admin, first_name="فارس"))
        stats = "\n".join(self.bot.texts())
        self.assertIn("الطلاب المسجلون: 1", stats)
        self.assertIn("الأقسام: 2", stats)
        self.assertIn("عناصر المحتوى: 3", stats)
        self.assertIn("المحظورون: 1", stats)

    def test_rate_limit_blocks_spam(self):
        limiter = main.RateLimiter(limit=3, window=60, clock=lambda: 1000.0)
        service = main.BotService(self.bot, self.store, sleep=lambda _s: None, rate_limiter=limiter)
        for _ in range(4):
            service.handle_message(msg(main.BTN_REFRESH, user_id=self.student))
        self.assertTrue(any("ترسل بسرعة كبيرة" in text for text in self.bot.texts()))

    def test_admin_management_start_and_pin(self):
        self.service.handle_message(msg(main.BTN_ADMINS, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg(main.BTN_ADD_ADMIN, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg("777", user_id=self.admin, first_name="فارس"))
        self.assertIn(777, self.store.load()["admins"])

        self.service.handle_message(msg(main.BTN_CANCEL, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg(main.BTN_EDIT_START, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg("مرحبًا بطلاب طب سنار", user_id=self.admin, first_name="فارس"))
        self.assertEqual(self.store.load()["settings"]["start_msg"], "مرحبًا بطلاب طب سنار")

        self.service.handle_message(msg(main.BTN_PIN, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg("جدول الامتحانات نزل", user_id=self.admin, first_name="فارس"))
        self.assertEqual(self.store.load()["settings"]["pinned"], "جدول الامتحانات نزل")

    def test_pagination_for_long_lists(self):
        data = self.store.load()
        node = data["structure"]["الموسكلو"]["sub"]["المفاصل"]
        for idx in range(15):
            node["items"].append(
                {"id": f"extra{idx}", "name": f"ملف إضافي {idx}", "type": "text", "text": "x", "downloads": 0}
            )
        self.store.save(data)
        self.service.handle_message(msg("الموسكلو", user_id=self.student))
        self.service.handle_message(msg("المفاصل", user_id=self.student))
        first = [e for e in self.bot.sent if e[0] == "message"][-1]
        markup = first[3]["reply_markup"]
        labels = [(b.text if hasattr(b, "text") else b["text"]) for row in markup.keyboard for b in row]
        self.assertIn(main.BTN_NEXT_PAGE, labels)
        self.assertNotIn("ملف إضافي 14", labels)
        self.service.handle_message(msg(main.BTN_NEXT_PAGE, user_id=self.student))
        second = [e for e in self.bot.sent if e[0] == "message"][-1]
        labels2 = [(b.text if hasattr(b, "text") else b["text"]) for row in second[3]["reply_markup"].keyboard for b in row]
        self.assertIn("ملف إضافي 14", labels2)
        self.assertIn(main.BTN_PREV_PAGE, labels2)


    def test_tree_breadcrumb_map_and_search_path(self):
        self.service.handle_message(msg("الموسكلو", user_id=self.student))
        self.service.handle_message(msg("المفاصل", user_id=self.student))
        joined = "\n".join(self.bot.texts())
        self.assertIn("🏠 الرئيسية › الموسكلو › المفاصل", joined)

        self.service.handle_message(msg(main.BTN_MAP, user_id=self.student))
        map_msg = [e for e in self.bot.sent if e[0] == "message"][-1][2][0]
        self.assertIn("🌳 خريطة المكتبة", map_msg)
        self.assertIn("📁 الموسكلو", map_msg)
        self.assertIn("📁 المفاصل", map_msg)
        self.assertIn("📄 شيت الركبة", map_msg)
        self.assertIn("محتوى)", map_msg)

        self.service.handle_message(msg(main.BTN_SEARCH, user_id=self.student))
        self.service.handle_message(msg("ركبة", user_id=self.student))
        search_msg = [e for e in self.bot.sent if e[0] == "message"][-1][2][0]
        self.assertIn("🏠 الرئيسية › الموسكلو › المفاصل", search_msg)

    def test_tree_move_subtree_delete_warning_and_integrity(self):
        # Move the المفاصل subtree (with its items) to the root.
        self.service.handle_message(msg("الموسكلو", user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg(main.BTN_MOVE, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg("المفاصل", user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg(main.BTN_ROOT, user_id=self.admin, first_name="فارس"))
        data = self.store.load()
        self.assertIn("المفاصل", data["structure"])
        self.assertEqual(len(data["structure"]["المفاصل"]["items"]), 2)
        self.assertNotIn("المفاصل", data["structure"]["الموسكلو"]["sub"])

        # Moving a node into its own descendant is rejected.
        with self.assertRaises(ValueError):
            self.store.move_entry(data, [], "الموسكلو", ["الموسكلو", "المفاصل"])

        # Delete-subtree warning shows counts before confirmation.
        self.service.handle_message(msg(main.BTN_HOME, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg(main.BTN_DELETE, user_id=self.admin, first_name="فارس"))
        self.service.handle_message(msg("المفاصل", user_id=self.admin, first_name="فارس"))
        warning = "\n".join(self.bot.texts())
        self.assertIn("شجرته الفرعية", warning)
        self.assertIn("2 محتوى", warning)
        self.service.handle_message(msg(main.BTN_CONFIRM_DELETE, user_id=self.admin, first_name="فارس"))
        self.assertNotIn("المفاصل", self.store.load()["structure"])

        # Integrity check prunes orphan favorites/history.
        data = self.store.load()
        data["users"][str(self.student)] = {
            "name": "طالب", "favorites": ["ghost-id"], "history": [{"id": "ghost-id", "name": "x"}],
        }
        self.store.save(data)
        self.service.handle_message(msg(main.BTN_CHECK_TREE, user_id=self.admin, first_name="فارس"))
        joined = "\n".join(self.bot.texts())
        self.assertIn("يتيمة", joined)
        cleaned = self.store.load()["users"][str(self.student)]
        self.assertEqual(cleaned["favorites"], [])
        self.assertEqual(cleaned["history"], [])

    def test_tree_map_pagination_callback(self):
        data = self.store.load()
        node = data["structure"]["الموسكلو"]["sub"]["المفاصل"]
        for idx in range(60):
            node["items"].append(
                {"id": f"map{idx}", "name": f"عنصر خريطة {idx}", "type": "text", "text": "x", "downloads": 0}
            )
        self.store.save(data)
        self.service.handle_message(msg(main.BTN_MAP, user_id=self.student))
        first = [e for e in self.bot.sent if e[0] == "message"][-1]
        self.assertIn("صفحة 1/", first[2][0])
        buttons = inline_buttons(first[3]["reply_markup"])
        self.assertTrue(any(getattr(b, "callback_data", "") == "map:1" for b in buttons))
        self.service.handle_callback(callback("map:1", user_id=self.student))
        self.assertTrue(self.bot.edits)
        self.assertIn("صفحة 2/", self.bot.edits[-1][0])

    def test_atomic_save_daily_backup_and_corrupt_fallback(self):
        data = self.store.load()
        data["settings"]["start_msg"] = "رسالة محفوظة"
        self.store.save(data)
        self.assertEqual(json.loads(self.data_path.read_text(encoding="utf-8"))["settings"]["start_msg"], "رسالة محفوظة")
        self.assertFalse(list(Path(self.tmp.name).glob(".data.json.*")))
        self.assertTrue(list((Path(self.tmp.name) / "backups").glob("data-*.json")))

        self.data_path.write_text("{not json", encoding="utf-8")
        recovered = self.store.load()
        self.assertEqual(recovered["settings"]["start_msg"], main.default_data()["settings"]["start_msg"])
        self.assertTrue(list(Path(self.tmp.name).glob("data.json.corrupt-*")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
