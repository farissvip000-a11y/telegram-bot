# -*- coding: utf-8 -*-
"""Tests for the official lectures-channel link + ordered channel import.

Run: python -m unittest tests.test_channel -v  (from repo root)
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
from test_bot import FakeBot  # noqa: E402


def channel_post(message_id=1, text="", caption=None, username=main.CHANNEL_USERNAME, **media):
    return SimpleNamespace(
        text=text,
        caption=caption,
        message_id=message_id,
        media_group_id=None,
        chat=SimpleNamespace(id=-100123, username=username, type="channel"),
        from_user=None,
        document=media.get("document"),
        photo=media.get("photo"),
        video=media.get("video"),
        audio=media.get("audio"),
        voice=media.get("voice"),
        animation=media.get("animation"),
        video_note=media.get("video_note"),
        sticker=media.get("sticker"),
    )


def user_msg(text, user_id=111, message_id=1):
    return SimpleNamespace(
        text=text,
        caption=None,
        message_id=message_id,
        media_group_id=None,
        forward_origin=None,
        forward_from=None,
        forward_from_chat=None,
        forward_date=None,
        chat=SimpleNamespace(id=user_id),
        from_user=SimpleNamespace(id=user_id, first_name="طالب", username="student"),
        document=None, photo=None, video=None, audio=None, voice=None,
        animation=None, video_note=None, sticker=None,
    )


class ChannelFeatureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = main.DataStore(Path(self.tmp.name) / "data.json")
        data = main.default_data()
        data["settings"]["seeded_skeleton"] = True
        data["structure"] = {}
        self.store.save(data)
        self.bot = FakeBot()
        self.service = main.BotService(self.bot, self.store, sleep=lambda _s: None)

    def tearDown(self):
        self.tmp.cleanup()

    def channel_items(self):
        data = self.store.load()
        node = self.store.get_node(data, [main.CHANNEL_SECTION])
        return node.get("items", []) if node else []

    def test_channel_post_filed_in_order_and_deduped(self):
        doc = SimpleNamespace(file_id="F1", file_unique_id="U1", file_name="lec1.pdf")
        self.service.handle_channel_post(channel_post(10, document=doc, caption="محاضرة 1"))
        self.service.handle_channel_post(channel_post(11, text="تنبيه: امتحان الأسبوع الجاي"))
        # Duplicate delivery of message 10 must not double-file.
        self.service.handle_channel_post(channel_post(10, document=doc, caption="محاضرة 1"))

        items = self.channel_items()
        self.assertEqual(len(items), 2)
        self.assertEqual([i["channel_message_id"] for i in items], [10, 11])
        self.assertEqual(items[0]["file_id"], "F1")
        self.assertEqual(items[0]["channel_url"], f"{main.CHANNEL_URL}/10")
        self.assertEqual(items[1]["type"], "text")
        # Silent filing (Fariss 2026-12-21): no admin notification
        # naming the new content — it just lands in its section.
        admin_texts = [args[0] for (kind, cid, args, _kw) in self.bot.sent
                       if kind == "message" and cid == main.PRIMARY_ADMIN_ID]
        self.assertEqual(admin_texts, [])

    def test_buttons_follow_channel_order_even_out_of_sequence(self):
        # Posts arriving out of sequence still render as buttons in
        # the channel's own posting order (message_id ascending).
        for mid in (12, 10, 11):
            doc = SimpleNamespace(file_id=f"F{mid}", file_unique_id=f"U{mid}")
            self.service.handle_channel_post(channel_post(mid, document=doc, caption=f"محاضرة {mid}"))
        items = self.channel_items()
        self.assertEqual([i["channel_message_id"] for i in items], [10, 11, 12])

        data = self.store.load()
        markup = self.service.keyboard(111, [main.CHANNEL_SECTION], data)
        labels = [getattr(b, "text", None) or (b.get("text") if isinstance(b, dict) else None)
                  for row in markup.keyboard for b in row]
        item_labels = [label for label in labels if label and label.startswith("محاضرة")]
        self.assertEqual(item_labels, ["محاضرة 10", "محاضرة 11", "محاضرة 12"])

    def test_pressing_item_button_shows_content_directly(self):
        doc = SimpleNamespace(file_id="F1", file_unique_id="U1")
        self.service.handle_channel_post(channel_post(10, document=doc, caption="محاضرة 1"))
        self.service.handle_message(user_msg(main.CHANNEL_SECTION))
        self.service.handle_message(user_msg("محاضرة 1", message_id=2))
        docs = [e for e in self.bot.sent if e[0] == "document"]
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0][2][0], "F1")
        markup = docs[0][3].get("reply_markup")
        rows = getattr(markup, "inline_keyboard", None) or getattr(markup, "keyboard", []) or []
        callbacks = [getattr(b, "callback_data", "") for row in rows for b in row]
        self.assertFalse(any(str(c).startswith("dl:") for c in callbacks))
        self.assertTrue(any(str(c).startswith("fav:") for c in callbacks))

    def test_foreign_channel_post_ignored(self):
        self.service.handle_channel_post(channel_post(5, text="spam", username="OtherChannel"))
        self.assertEqual(self.channel_items(), [])

    def forwarded_channel_msg(self, channel_message_id, caption, username=main.CHANNEL_USERNAME):
        doc = SimpleNamespace(file_id=f"F{channel_message_id}",
                              file_unique_id=f"U{channel_message_id}")
        msg = user_msg("", user_id=main.PRIMARY_ADMIN_ID, message_id=900 + channel_message_id)
        msg.caption = caption
        msg.document = doc
        msg.forward_origin = SimpleNamespace(
            type="channel", message_id=channel_message_id,
            chat=SimpleNamespace(id=-100123, username=username, type="channel"))
        return msg

    def test_forwarded_channel_post_filed_in_order_without_admin(self):
        # Fariss (2026-12-21) has no channel-admin rights: forwarding a
        # channel post to the bot files it into the channel section in
        # posting order, deduplicated by the original channel message_id.
        self.service.handle_message(self.forwarded_channel_msg(12, "محاضرة 12"))
        self.service.handle_message(self.forwarded_channel_msg(10, "محاضرة 10"))
        self.service.handle_message(self.forwarded_channel_msg(10, "محاضرة 10"))

        items = self.channel_items()
        self.assertEqual([i["channel_message_id"] for i in items], [10, 12])
        self.assertEqual(items[0]["file_id"], "F10")
        self.assertEqual(items[0]["channel_url"], f"{main.CHANNEL_URL}/10")
        # Confirmation names no content (Fariss's silent-filing rule).
        texts = self.bot.texts()
        self.assertTrue(any("قسم القناة" in t for t in texts))
        self.assertFalse(any("محاضرة 10" in t and "اتحفظ" in t for t in texts))

    def test_forwarded_foreign_channel_post_not_filed_as_channel(self):
        self.service.handle_message(
            self.forwarded_channel_msg(7, "غريب", username="OtherChannel"))
        self.assertEqual(self.channel_items(), [])

    def test_channel_button_and_start_carry_link(self):
        self.service.handle_message(user_msg("/start"))
        start_text = self.bot.texts()[-1]
        self.assertIn(main.CHANNEL_URL, start_text)

        self.service.handle_message(user_msg(main.BTN_CHANNEL, message_id=2))
        # Fariss (2026-12-21 «رتب ازرار القائمة الرئيسية حسب الترتيب
        # وامسح الزر في محل القناة»): the button sends the channel
        # card, and the student lands on the main menu — the channel
        # indexes are arranged inside the years, with no separate
        # channel section button.
        texts = self.bot.texts()
        card_text = texts[-2]
        self.assertIn(main.CHANNEL_URL, card_text)
        self.assertIn("الدفعة 2023", card_text)
        card_markup = self.bot.sent[-2][3]["reply_markup"]
        rows = getattr(card_markup, "inline_keyboard", None) or card_markup.keyboard
        urls = [getattr(b, "url", None) or (b.get("url") if isinstance(b, dict) else None)
                for row in rows for b in row]
        self.assertEqual(urls, [main.CHANNEL_URL])
        browse_markup = self.bot.sent[-1][3]["reply_markup"]
        labels = [getattr(b, "text", None) or (b.get("text") if isinstance(b, dict) else None)
                  for row in browse_markup.keyboard for b in row]
        self.assertNotIn(main.CHANNEL_SECTION, labels)
        data = self.store.load()
        self.assertEqual(data["chat_paths"].get("111"), [])
        # The admin instead lands in the channel inbox, where newly
        # captured posts wait to be filed into their subjects.
        self.service.handle_message(
            user_msg(main.BTN_CHANNEL, user_id=main.PRIMARY_ADMIN_ID, message_id=3))
        data = self.store.load()
        self.assertEqual(data["chat_paths"].get(str(main.PRIMARY_ADMIN_ID)),
                         [main.CHANNEL_SECTION])

    def test_channel_index_buttons_match_pinned_names_and_order(self):
        # Fariss (2026-12-21): button names match the channel's pinned
        # index verbatim, in the channel's own display order.
        node = main.channel_index_node()
        self.assertEqual(list(node["sub"].keys()),
                         ["Embryology", "Anatomy", "Physiology", "Clinical", "Hematology"])
        self.assertEqual(node["sub"]["Anatomy"]["desc"], "(د. ريم الضو)")
        self.assertEqual([i["name"] for i in node["sub"]["Anatomy"]["items"]],
                         ["شيتات الدكتورة", "الشيتات مترجمة"])
        self.assertEqual(node["sub"]["Anatomy"]["items"][0]["url"],
                         f"{main.CHANNEL_URL}/511?single")
        self.assertEqual([i["name"] for i in node["sub"]["Clinical"]["items"]],
                         ["جزئية بوص الفاتح", "جزئية بوص احمد عبد الواحد",
                          "جزئية بوص الضاوي", "جزئية بوص احمد الشريف"])
        # Hematology keeps pinned display order (589 before 564/567),
        # not posting order.
        self.assertEqual([i["name"] for i in node["sub"]["Hematology"]["items"]],
                         ["شيتات الكورس", "الشيتين 18 و 19",
                          "باقي شيتات الكورس", "شيتات الكورس مترجمة"])
        # Normalization must not re-sort index items by message id.
        # The index now lives inside Year 2 (Fariss, 2026-12-21): a
        # channel-section copy is absorbed into the main tree.
        data = self.store.load()
        data["structure"][main.CHANNEL_SECTION] = {
            "desc": "", "items": [],
            "sub": {main.CHANNEL_INDEX_SEMESTER: main.channel_index_node()},
        }
        self.store.save(data)
        # Fresh store = service restart: alignment/absorption run on
        # the on-disk load.
        reloaded = main.DataStore(self.store.path).load()
        semester = self.store.get_node(
            reloaded, ["السنة الثانية", "السمستر الثالث"])
        self.assertEqual([i["name"] for i in semester["sub"]["Hematology"]["items"]],
                         ["شيتات الكورس", "الشيتين 18 و 19",
                          "باقي شيتات الكورس", "شيتات الكورس مترجمة"])
        channel_node = self.store.get_node(reloaded, [main.CHANNEL_SECTION])
        self.assertNotIn(main.CHANNEL_INDEX_SEMESTER, channel_node["sub"])
        self.store.save(reloaded)

        # Pressing a subject button then an item button delivers the
        # channel link directly.
        self.service.handle_message(user_msg("السنة الثانية"))
        self.service.handle_message(user_msg("السمستر الثالث", message_id=2))
        self.service.handle_message(user_msg("Anatomy", message_id=3))
        self.service.handle_message(user_msg("شيتات الدكتورة", message_id=4))
        texts = self.bot.texts()
        self.assertTrue(any(f"{main.CHANNEL_URL}/511?single" in t for t in texts))

    def test_inline_item_button_label_matches_item_name_exactly(self):
        name = "شيتات الدكتورة — نسخة مترجمة كاملة للسمستر الثالث"
        item = {"id": "x1", "name": name, "type": "link", "url": "https://example.com"}
        markup = self.service._items_inline_markup(
            [([main.CHANNEL_SECTION, main.CHANNEL_INDEX_SEMESTER, "Anatomy"], item)])
        rows = getattr(markup, "inline_keyboard", None) or getattr(markup, "keyboard", []) or []
        labels = [getattr(b, "text", None) for row in rows for b in row]
        self.assertEqual(labels, [name])

    def test_global_semester_numbering_and_channel_subject_match(self):
        # Fariss (2026-12-21): every year holds two semesters with
        # continuous numbering (Year 3 = semesters 5-6), and subject
        # names match the channel — Year 2 / semester 3 carries the
        # channel index subjects verbatim, in channel order.
        structure = main.sennar_skeleton()
        self.assertEqual(list(structure["السنة الأولى"]["sub"].keys()),
                         ["السمستر الأول", "السمستر الثاني"])
        self.assertEqual(list(structure["السنة الثانية"]["sub"].keys()),
                         ["السمستر الثالث", "السمستر الرابع"])
        self.assertEqual(list(structure["السنة الثالثة"]["sub"].keys()),
                         ["السمستر الخامس", "السمستر السادس"])
        self.assertEqual(list(structure["السنة السادسة"]["sub"].keys()),
                         ["السمستر الحادي عشر", "السمستر الثاني عشر"])
        sem3 = structure["السنة الثانية"]["sub"]["السمستر الثالث"]
        self.assertEqual(list(sem3["sub"].keys()),
                         ["Embryology", "Anatomy", "Physiology", "Clinical", "Hematology"])
        self.assertEqual([i["name"] for i in sem3["sub"]["Anatomy"]["items"]],
                         ["شيتات الدكتورة", "الشيتات مترجمة"])

    def test_align_migrates_legacy_names_and_keeps_content(self):
        # Legacy per-year semester names migrate to global numbers;
        # stored content survives; empty invented semester-3 subjects
        # are replaced by the channel's names.
        data = main.default_data()
        # Rebuild a legacy-shaped structure with one stored item.
        legacy = {}
        for year in main.YEAR_NAMES:
            legacy[year] = {"desc": "", "items": [], "sub": {
                "السمستر الأول": {"desc": "", "items": [], "sub": {
                    "مادة قديمة": {"desc": "", "sub": {}, "items": [
                        {"name": "محاضرة محفوظة", "type": "text", "text": "x"}]}}},
                "السمستر الثاني": {"desc": "", "items": [], "sub": {}},
            }}
        data["structure"] = legacy
        data["chat_paths"] = {"111": ["السنة الثالثة", "السمستر الثاني"]}
        self.store.save(data)
        reloaded = self.store.load()
        self.assertEqual(list(reloaded["structure"]["السنة الثالثة"]["sub"].keys()),
                         ["السمستر الخامس", "السمستر السادس"])
        sem5 = reloaded["structure"]["السنة الثالثة"]["sub"]["السمستر الخامس"]
        self.assertEqual(sem5["sub"]["مادة قديمة"]["items"][0]["name"], "محاضرة محفوظة")
        sem3 = reloaded["structure"]["السنة الثانية"]["sub"]["السمستر الثالث"]
        # Channel subjects first; the content-bearing legacy subject kept.
        self.assertEqual(list(sem3["sub"].keys())[:5],
                         ["Embryology", "Anatomy", "Physiology", "Clinical", "Hematology"])
        self.assertIn("مادة قديمة", sem3["sub"])
        self.assertEqual(reloaded["chat_paths"]["111"],
                         ["السنة الثالثة", "السمستر السادس"])
        # Idempotent: a second load changes nothing (stable item ids).
        first_ids = [i["id"] for i in sem3["sub"]["Anatomy"]["items"]]
        again = self.store.load()
        sem3_again = again["structure"]["السنة الثانية"]["sub"]["السمستر الثالث"]
        self.assertEqual([i["id"] for i in sem3_again["sub"]["Anatomy"]["items"]],
                         first_ids)

    def test_semester2_buttons_match_fariss_index_order(self):
        # Fariss (2026-12-21, order 1a0d06d39aa0): Year 1 / semester 2
        # buttons match the channel index he sent verbatim — subjects,
        # teacher lines, entries and order, including the channel's
        # own "Genral pathology" spelling and Pathology's «المراجع»
        # grouping. His later order 435dc79fb8ca («الباثولوجي اضيف
        # فيه المايكرو والفيروسات والمناعة والفطريات») nests
        # Microbiology, Virology, Immunology and Mycology inside
        # Pathology as Arabic-named branches, entries preserved.
        node = main.semester2_index_node()
        self.assertEqual(list(node["sub"].keys()), [
            "Physiology", "NUTRITION", "Pathology",
            "Genral pathology", "Genetic", "Medical Statistics",
            "English",
        ])
        self.assertEqual(node["sub"]["Physiology"]["desc"], "(د.فارس)")
        self.assertEqual(list(node["sub"]["Physiology"]["sub"].keys())[:3], [
            "رسالة فيها تفاصيل المصادر البنحتاجها",
            "مرجع core part 1&2",
            "مراجع أخرى",
        ])
        self.assertEqual(len(node["sub"]["Physiology"]["sub"]), 12)
        self.assertEqual(list(node["sub"]["Pathology"]["sub"].keys()), [
            "امتحانات باثولوجي", "المراجع", "المايكرو", "الفيروسات",
            "المناعة", "الفطريات",
        ])
        self.assertEqual(list(node["sub"]["Pathology"]["sub"]["المراجع"]["sub"].keys()), [
            "مرجع روبن", "مرجع Danish", "مرجع د. سامح غازي",
            "مرجع باثوما", "تفريغات د. سامح غازي", "مرجع BRS",
        ])
        branches = node["sub"]["Pathology"]["sub"]
        self.assertEqual(branches["المايكرو"]["desc"], "Microbiology (د. حامد)")
        self.assertEqual(list(branches["المناعة"]["sub"].keys()), [
            "شيتات الدكتور", "الباقي", "شيتات الدكتور مترجمة", "ملخص ظريف",
        ])
        self.assertEqual(list(branches["الفطريات"]["sub"].keys()), [
            "شيت المادة", "شيت المادة مترجم", "ملخص ظريف",
        ])
        self.assertEqual(list(node["sub"]["English"]["sub"].keys()), ["شيت الكورس"])
        # The skeleton carries the same semester-2 buttons.
        structure = main.sennar_skeleton()
        sem2 = structure["السنة الأولى"]["sub"]["السمستر الثاني"]
        self.assertEqual(list(sem2["sub"].keys()), list(node["sub"].keys()))

    def test_pathology_branches_fold_stored_subjects(self):
        # Order 435dc79fb8ca migration: stored top-level Microbiology
        # (with a filed item) folds into Pathology › المايكرو on load,
        # keeping the item; no top-level duplicates remain.
        data = main.default_data()
        sem2 = data["structure"]["السنة الأولى"]["sub"]["السمستر الثاني"]
        sem2["sub"]["Microbiology"] = {
            "desc": "(د. حامد)", "items": [],
            "sub": {"شيتات الدكتور": {"desc": "", "sub": {}, "items": [
                {"id": "micro1", "name": "محاضرة مايكرو", "type": "text",
                 "text": "x", "order": 0}]}}}
        self.store.save(data)
        reloaded = self.store.load()
        sem2 = reloaded["structure"]["السنة الأولى"]["sub"]["السمستر الثاني"]
        self.assertNotIn("Microbiology", sem2["sub"])
        micro = sem2["sub"]["Pathology"]["sub"]["المايكرو"]
        items = micro["sub"]["شيتات الدكتور"]["items"]
        self.assertEqual([i["id"] for i in items], ["micro1"])
        for branch in ("الفيروسات", "المناعة", "الفطريات"):
            self.assertIn(branch, sem2["sub"]["Pathology"]["sub"])

    def test_main_menu_has_no_channel_section_button(self):
        # Fariss (2026-12-21 «امسح الزر في محل القناة»): the main menu
        # shows the years in order and no channel section button,
        # even while the channel inbox section exists for capture.
        data = main.default_data()
        data["structure"][main.CHANNEL_SECTION] = {
            "desc": "", "sub": {}, "items": []}
        self.store.save(data)
        reloaded = self.store.load()
        self.assertEqual(list(reloaded["structure"].keys())[:6], main.YEAR_NAMES)
        markup = self.service.keyboard(111, [], reloaded)
        labels = [getattr(b, "text", None) or (b.get("text") if isinstance(b, dict) else None)
                  for row in markup.keyboard for b in row]
        self.assertNotIn(main.CHANNEL_SECTION, labels)
        for year in main.YEAR_NAMES:
            self.assertIn(year, labels)
        # The inbox still receives captured channel posts.
        doc = SimpleNamespace(file_id="F9", file_unique_id="U9")
        self.service.handle_channel_post(channel_post(20, document=doc, caption="جديد"))
        self.assertEqual([i["channel_message_id"] for i in self.channel_items()], [20])

    def test_absorb_duplicate_remaps_favorites(self):
        # A favorite pointing at the channel-section duplicate copy is
        # remapped to the main Year-2 copy when the duplicate folds in.
        data = main.default_data()
        duplicate = main.channel_index_node()
        dup_item = duplicate["sub"]["Anatomy"]["items"][0]
        data["structure"][main.CHANNEL_SECTION] = {
            "desc": "", "items": [],
            "sub": {main.CHANNEL_INDEX_SEMESTER: duplicate},
        }
        data["users"] = {"111": {"favorites": [dup_item["id"]], "history": []}}
        self.store.save(data)
        reloaded = self.store.load()
        main_item = reloaded["structure"]["السنة الثانية"]["sub"]["السمستر الثالث"]["sub"]["Anatomy"]["items"][0]
        self.assertEqual(reloaded["users"]["111"]["favorites"], [main_item["id"]])
        channel_node = reloaded["structure"][main.CHANNEL_SECTION]
        self.assertNotIn(main.CHANNEL_INDEX_SEMESTER, channel_node["sub"])

    def test_keyboard_has_channel_button(self):
        data = self.store.load()
        markup = self.service.keyboard(111, [], data)
        labels = [getattr(b, "text", None) or (b.get("text") if isinstance(b, dict) else None)
                  for row in markup.keyboard for b in row]
        self.assertIn(main.BTN_CHANNEL, labels)


if __name__ == "__main__":
    unittest.main()
