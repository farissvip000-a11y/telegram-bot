# -*- coding: utf-8 -*-
"""Tests for edit mode (Fariss, 2026-12-21): press an entry to get
rename/move/copy/delete/add-content, plus move-for-ordering.

Run: python -m unittest tests.test_edit_mode -v  (from repo root)
"""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import main  # noqa: E402
from test_bot import FakeBot, callback, msg  # noqa: E402

ADMIN = main.PRIMARY_ADMIN_ID


def inline_callbacks(markup):
    rows = getattr(markup, "inline_keyboard", None) or getattr(markup, "keyboard", []) or []
    return [getattr(b, "callback_data", "") for row in rows for b in row]


def inline_labels(markup):
    rows = getattr(markup, "inline_keyboard", None) or getattr(markup, "keyboard", []) or []
    return [getattr(b, "text", "") for row in rows for b in row]


class EditModeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = main.DataStore(Path(self.tmp.name) / "data.json")
        data = main.default_data()
        data["settings"]["seeded_skeleton"] = True
        data["structure"] = {
            "مكتبة تجريبية": {
                "desc": "", "items": [],
                "sub": {
                    "فرع أ": {"desc": "", "sub": {}, "items": []},
                    "فرع ب": {
                        "desc": "", "sub": {},
                        "items": [
                            {"id": "i1", "name": "محاضرة أ", "type": "text", "text": "أ"},
                            {"id": "i2", "name": "محاضرة ب", "type": "text", "text": "ب"},
                            {"id": "i3", "name": "محاضرة ج", "type": "text", "text": "ج"},
                        ],
                    },
                },
            },
        }
        self.store.save(data)
        self.bot = FakeBot()
        self.service = main.BotService(self.bot, self.store, sleep=lambda _s: None)
        self.sem2 = ["مكتبة تجريبية", "فرع ب"]

    def tearDown(self):
        self.tmp.cleanup()

    def admin_at_sem2(self):
        data = self.store.load()
        self.store.set_path(data, ADMIN, self.sem2)
        self.store.save(data)

    def item_names(self, path=None):
        data = self.store.load()
        node = self.store.get_node(data, path or self.sem2)
        return [i["name"] for i in node["items"]]

    # ---------- store: copy + reorder ----------

    def test_copy_item_gets_new_id_and_unique_name(self):
        data = self.store.load()
        copied = self.store.copy_entry(data, self.sem2, "محاضرة أ", self.sem2)
        self.assertEqual(copied, "محاضرة أ (نسخة)")
        node = self.store.get_node(data, self.sem2)
        copy_item = node["items"][-1]
        self.assertNotEqual(copy_item["id"], "i1")
        self.assertEqual(copy_item["text"], "أ")
        copied2 = self.store.copy_entry(data, self.sem2, "محاضرة أ", self.sem2)
        self.assertEqual(copied2, "محاضرة أ (نسخة 2)")

    def test_copy_section_deep_copies_with_fresh_ids(self):
        data = self.store.load()
        copied = self.store.copy_entry(data, ["مكتبة تجريبية"], "فرع ب", ["مكتبة تجريبية"])
        self.assertEqual(copied, "فرع ب (نسخة)")
        node = self.store.get_node(data, ["مكتبة تجريبية", copied])
        ids = [i["id"] for i in node["items"]]
        self.assertEqual(len(ids), 3)
        self.assertTrue(set(ids).isdisjoint({"i1", "i2", "i3"}))
        with self.assertRaises(ValueError):
            self.store.copy_entry(data, ["مكتبة تجريبية"], "فرع ب", self.sem2)

    def test_move_entry_by_and_to_position_for_items_and_folders(self):
        data = self.store.load()
        self.assertEqual(self.store.move_entry_by(data, self.sem2, "محاضرة ج", -1), 2)
        self.assertEqual([i["name"] for i in self.store.get_node(data, self.sem2)["items"]],
                         ["محاضرة أ", "محاضرة ج", "محاضرة ب"])
        self.assertEqual(self.store.move_entry_to_position(data, self.sem2, "محاضرة ب", 1), 1)
        # Folders move among folders.
        self.assertEqual(self.store.move_entry_by(data, ["مكتبة تجريبية"], "فرع ب", -1), 1)
        self.assertEqual(list(self.store.get_node(data, ["مكتبة تجريبية"])["sub"].keys()),
                         ["فرع ب", "فرع أ"])
        # Edge: already first, moving up stays put.
        self.assertEqual(self.store.move_entry_by(data, ["مكتبة تجريبية"], "فرع ب", -1), 1)
        self.assertEqual(self.store.entry_position(data, self.sem2, "محاضرة ب"), ("محتوى", 1, 3))

    def test_manual_order_survives_reload_over_channel_order(self):
        data = self.store.load()
        node = self.store.get_node(data, self.sem2)
        node["items"][0]["channel_message_id"] = 30
        node["items"][1]["channel_message_id"] = 10
        node["items"][2]["channel_message_id"] = 20
        self.store.save(data)
        # Fresh reload (service restart): channel posting order rules.
        fresh = main.DataStore(self.store.path).load()
        self.assertEqual(
            [i["name"] for i in self.store.get_node(fresh, self.sem2)["items"]],
            ["محاضرة ب", "محاضرة ج", "محاضرة أ"])
        # Fariss moves محاضرة أ up twice manually; his order must stick.
        data = self.store.load()
        self.store.move_entry_to_position(data, self.sem2, "محاضرة أ", 1)
        self.store.save(data)
        reloaded = main.DataStore(self.store.path).load()
        names = [i["name"] for i in self.store.get_node(reloaded, self.sem2)["items"]]
        self.assertEqual(names[0], "محاضرة أ")

    # ---------- service: panel + menus ----------

    def test_edit_mode_toggle_shows_panel_with_all_actions(self):
        self.admin_at_sem2()
        self.service.handle_message(msg(main.BTN_EDIT_MODE, user_id=ADMIN))
        texts = self.bot.texts()
        self.assertTrue(any("وضع التحرير اشتغل" in t for t in texts))
        panel_markup = self.bot.sent[-1][3]["reply_markup"]
        callbacks = inline_callbacks(panel_markup)
        self.assertIn("ed:open:0", callbacks)
        self.assertIn("ed:up:0", callbacks)
        self.assertIn("ed:dn:2", callbacks)
        self.assertIn("ed:addsec", callbacks)
        self.assertIn("ed:addcon", callbacks)
        self.assertIn("ed:off", callbacks)
        # Opening an entry shows the full action menu Fariss asked for.
        self.service.handle_callback(callback("ed:open:1", user_id=ADMIN))
        menu_text, _chat, _mid, kwargs = self.bot.edits[-1]
        self.assertIn("محاضرة ب", menu_text)
        labels = inline_labels(kwargs["reply_markup"])
        for expected in ("✏️ تغيير الاسم", "📦 نقل", "📄 نسخ", "🗑️ حذف",
                         "📥 إضافة محتوى هنا", "⬆️ رفع", "⬇️ خفض", "🎯 نقل لموضع"):
            self.assertIn(expected, labels)

    def test_panel_up_down_reorders_and_rerenders(self):
        self.admin_at_sem2()
        self.service.handle_message(msg(main.BTN_EDIT_MODE, user_id=ADMIN))
        self.service.handle_callback(callback("ed:up:2", user_id=ADMIN))
        self.assertEqual(self.item_names(), ["محاضرة أ", "محاضرة ج", "محاضرة ب"])
        panel_text = self.bot.edits[-1][0]
        self.assertIn("2. 📄 محاضرة ج", panel_text)

    def test_rename_from_menu(self):
        self.admin_at_sem2()
        self.service.handle_message(msg(main.BTN_EDIT_MODE, user_id=ADMIN))
        self.service.handle_callback(callback("ed:ren:0", user_id=ADMIN))
        self.service.handle_message(msg("محاضرة أ المعدلة", user_id=ADMIN, message_id=5))
        self.assertEqual(self.item_names()[0], "محاضرة أ المعدلة")
        # Back in edit mode: the panel follows the confirmation home.
        self.assertIn("ed:open:0", inline_callbacks(self.bot.sent[-1][3]["reply_markup"]))

    def test_copy_from_menu_to_destination(self):
        self.admin_at_sem2()
        self.service.handle_message(msg(main.BTN_EDIT_MODE, user_id=ADMIN))
        self.service.handle_callback(callback("ed:cpy:0", user_id=ADMIN))
        self.service.handle_message(
            msg("مكتبة تجريبية / فرع أ", user_id=ADMIN, message_id=5))
        self.assertEqual(self.item_names(["مكتبة تجريبية", "فرع أ"]), ["محاضرة أ"])
        self.assertEqual(self.item_names(), ["محاضرة أ", "محاضرة ب", "محاضرة ج"])

    def test_move_from_menu_stays_in_edit_folder(self):
        self.admin_at_sem2()
        self.service.handle_message(msg(main.BTN_EDIT_MODE, user_id=ADMIN))
        self.service.handle_callback(callback("ed:mov:2", user_id=ADMIN))
        self.service.handle_message(
            msg("مكتبة تجريبية / فرع أ", user_id=ADMIN, message_id=5))
        self.assertEqual(self.item_names(), ["محاضرة أ", "محاضرة ب"])
        data = self.store.load()
        self.assertEqual(data["chat_paths"][str(ADMIN)], self.sem2)

    def test_delete_from_menu_needs_confirmation(self):
        self.admin_at_sem2()
        self.service.handle_message(msg(main.BTN_EDIT_MODE, user_id=ADMIN))
        self.service.handle_callback(callback("ed:del:1", user_id=ADMIN))
        self.assertEqual(self.item_names(), ["محاضرة أ", "محاضرة ب", "محاضرة ج"])
        confirm_text = self.bot.edits[-1][0]
        self.assertIn("هل أنت متأكد", confirm_text)
        self.service.handle_callback(callback("ed:delok:1", user_id=ADMIN))
        self.assertEqual(self.item_names(), ["محاضرة أ", "محاضرة ج"])

    def test_position_from_menu(self):
        self.admin_at_sem2()
        self.service.handle_message(msg(main.BTN_EDIT_MODE, user_id=ADMIN))
        self.service.handle_callback(callback("ed:pos:0", user_id=ADMIN))
        self.service.handle_message(msg("3", user_id=ADMIN, message_id=5))
        self.assertEqual(self.item_names(), ["محاضرة ب", "محاضرة ج", "محاضرة أ"])

    def test_add_content_inside_folder_from_menu(self):
        self.admin_at_sem2()
        self.service.handle_message(msg(main.BTN_EDIT_MODE, user_id=ADMIN))
        # Go up to the parent where folders live, open the first folder menu.
        self.service.handle_message(msg(main.BTN_BACK, user_id=ADMIN, message_id=3))
        self.service.handle_callback(callback("ed:open:0", user_id=ADMIN))
        labels = inline_labels(self.bot.edits[-1][3]["reply_markup"])
        self.assertIn("📥 إضافة محتوى داخله", labels)
        self.assertIn("➕ قسم فرعي داخله", labels)
        self.service.handle_callback(callback("ed:add:0", user_id=ADMIN))
        self.service.handle_message(msg("ملخص جديد", user_id=ADMIN, message_id=6))
        doc = SimpleNamespace(file_id="F1", file_unique_id="U1", file_name="s.pdf")
        self.service.handle_message(msg("", user_id=ADMIN, message_id=7, document=doc))
        self.assertEqual(self.item_names(["مكتبة تجريبية", "فرع أ"]), ["ملخص جديد"])

    def test_item_card_edit_button_opens_menu(self):
        data = self.store.load()
        item = self.store.get_node(data, self.sem2)["items"][1]
        markup = self.service._item_actions_markup(ADMIN, data, item)
        self.assertIn("ed:item:i2", inline_callbacks(markup))
        self.service.handle_callback(callback("ed:item:i2", user_id=ADMIN))
        menu_text = self.bot.texts()[-1]
        self.assertIn("محاضرة ب", menu_text)
        data = self.store.load()
        self.assertTrue(data["edit_mode"][str(ADMIN)])

    def test_non_admin_cannot_use_edit_mode(self):
        self.service.handle_message(msg(main.BTN_EDIT_MODE, user_id=111))
        self.assertTrue(any("للمشرفين فقط" in t for t in self.bot.texts()))
        self.service.handle_callback(callback("ed:open:0", user_id=111))
        self.assertTrue(any("للمشرفين فقط" in (text or "")
                            for _cid, text in self.bot.callback_answers))
        data = self.store.load()
        self.assertFalse(data.get("edit_mode", {}).get("111"))

    def test_edit_off_hides_panel(self):
        self.admin_at_sem2()
        self.service.handle_message(msg(main.BTN_EDIT_MODE, user_id=ADMIN))
        self.service.handle_callback(callback("ed:off", user_id=ADMIN))
        data = self.store.load()
        self.assertFalse(data["edit_mode"][str(ADMIN)])
        last_markup = self.bot.sent[-1][3].get("reply_markup")
        self.assertNotIn("ed:open:0", inline_callbacks(last_markup))


if __name__ == "__main__":
    unittest.main()
