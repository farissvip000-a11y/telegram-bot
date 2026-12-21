# -*- coding: utf-8 -*-
"""
APEX / Sennar class-library Telegram bot (@Med_23_24_Sennar_bot).

A comprehensive medical class library for University of Sennar medicine
students, organized year -> semester -> subject -> lectures/sheets.

Production mode on the Muse VM is long polling under systemd, so the bot
keeps running 24/7 without depending on a sleeping free web dyno. Webhook
mode remains available for Render/other hosts through BOT_MODE=webhook.

Data model (data.json, backward compatible with the original bot):

{
  "structure": {
    "السنة الأولى": {
      "desc": "",
      "sub": {"السمستر الأول": {"desc": "", "sub": {}, "items": []}},
      "items": [
        {"id": "a1b2c3", "name": "شيت", "type": "document",
         "file_id": "...", "downloads": 0, "added_at": "..."}
      ]
    }
  },
  "settings": {"start_msg": "...", "pinned": "", "root_desc": ""},
  "users": {"123": {"name": "...", "favorites": ["a1b2c3"],
                    "history": [], "banned": false}},
  "admins": [8426760652],
  "chat_paths": {"123": ["السنة الأولى"]},
  "chat_pages": {"123": 0},
  "pending": {},
  "scheduled": [],
  "stats": {"downloads_total": 0, "downloads_by_day": {}}
}
"""

from __future__ import annotations

import copy
import io
import json
import logging
import logging.handlers
import os
import re
import tempfile
import threading
import time
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

try:
    from zoneinfo import ZoneInfo

    KHARTOUM = ZoneInfo("Africa/Khartoum")
except Exception:  # pragma: no cover
    KHARTOUM = timezone.utc  # type: ignore

try:  # Production dependency; tests can still import the logic without it.
    import telebot
    from telebot import types
except Exception:  # pragma: no cover - exercised only in minimal test envs
    telebot = None  # type: ignore

    class _KeyboardButton:
        def __init__(self, text: str):
            self.text = text

    class _ReplyKeyboardMarkup:
        def __init__(self, resize_keyboard: bool = True, row_width: int = 2):
            self.resize_keyboard = resize_keyboard
            self.row_width = row_width
            self.keyboard: List[List[_KeyboardButton]] = []

        def add(self, *buttons: Any) -> "_ReplyKeyboardMarkup":
            row: List[_KeyboardButton] = []
            for button in buttons:
                row.append(button if isinstance(button, _KeyboardButton) else _KeyboardButton(str(button)))
                if len(row) >= self.row_width:
                    self.keyboard.append(row)
                    row = []
            if row:
                self.keyboard.append(row)
            return self

        def row(self, *buttons: Any) -> "_ReplyKeyboardMarkup":
            self.keyboard.append(
                [b if isinstance(b, _KeyboardButton) else _KeyboardButton(str(b)) for b in buttons]
            )
            return self

    class _InlineKeyboardButton:
        def __init__(self, text: str, callback_data: str = None, switch_inline_query: str = None, url: str = None):
            self.text = text
            self.callback_data = callback_data
            self.switch_inline_query = switch_inline_query
            self.url = url

    class _InlineKeyboardMarkup:
        def __init__(self, row_width: int = 3):
            self.row_width = row_width
            self.inline_keyboard: List[List[_InlineKeyboardButton]] = []

        def add(self, *buttons: Any) -> "_InlineKeyboardMarkup":
            row: List[_InlineKeyboardButton] = []
            for button in buttons:
                row.append(button)
                if len(row) >= self.row_width:
                    self.inline_keyboard.append(row)
                    row = []
            if row:
                self.inline_keyboard.append(row)
            return self

        def row(self, *buttons: Any) -> "_InlineKeyboardMarkup":
            self.inline_keyboard.append(list(buttons))
            return self

    class _Types:
        KeyboardButton = _KeyboardButton
        ReplyKeyboardMarkup = _ReplyKeyboardMarkup
        InlineKeyboardButton = _InlineKeyboardButton
        InlineKeyboardMarkup = _InlineKeyboardMarkup

    types = _Types()  # type: ignore

try:
    from flask import Flask, jsonify, request
except Exception:  # pragma: no cover - polling mode does not need Flask
    Flask = None  # type: ignore
    jsonify = None  # type: ignore
    request = None  # type: ignore


BASE_DIR = Path(__file__).resolve().parent
TOKEN = os.getenv("TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN")
BOT_MODE = (os.getenv("BOT_MODE") or "polling").strip().lower()
PRIMARY_ADMIN_ID = int(os.getenv("PRIMARY_ADMIN_ID") or os.getenv("ADMIN_ID") or "8426760652")
DATA_FILE = Path(os.getenv("DATA_FILE") or (BASE_DIR / "data.json"))
APP_URL = os.getenv("APP_URL") or os.getenv("RENDER_EXTERNAL_URL")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET") or TOKEN
PAGE_SIZE = 12
RATE_LIMIT_MESSAGES = int(os.getenv("RATE_LIMIT_MESSAGES") or "30")
RATE_LIMIT_WINDOW = float(os.getenv("RATE_LIMIT_WINDOW") or "60")
BATCH_DEBOUNCE_SECONDS = float(os.getenv("BATCH_DEBOUNCE_SECONDS") or "3")
COMMENT_MAX_CHARS = int(os.getenv("COMMENT_MAX_CHARS") or "500")
SEND_RATE_PER_SEC = float(os.getenv("SEND_RATE_PER_SEC") or "25")
WRITE_DEBOUNCE_SECONDS = float(os.getenv("WRITE_DEBOUNCE_SECONDS") or "0.3")
BOT_THREADS = int(os.getenv("BOT_THREADS") or "32")

logger = logging.getLogger("apex-telegram-bot")


def setup_logging() -> None:
    if getattr(setup_logging, "_done", False):
        return
    setup_logging._done = True  # type: ignore[attr-defined]
    level = os.getenv("LOG_LEVEL", "INFO")
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(level)
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    root.addHandler(console)
    try:
        log_dir = BASE_DIR / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            log_dir / "bot.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except Exception:
        logger.exception("Could not open the rotating log file")


setup_logging()

# ---------- button labels ----------
BTN_BACK = "⬅️ رجوع"
BTN_HOME = "🏠 الرئيسية"
BTN_REFRESH = "🔄 إنعاش"
BTN_HELP = "ℹ️ مساعدة"
BTN_SEARCH = "🔍 بحث"
BTN_FAVORITES = "⭐ المفضلة"
BTN_RECENT = "🕘 الأحدث"
BTN_TOP = "🔥 الأكثر تحميلًا"
BTN_HISTORY = "📜 سجلّي"
BTN_MAP = "🌳 خريطة المكتبة"
BTN_CHECK_TREE = "🌳 فحص الشجرة"
BTN_NEXT_PAGE = "⏭️ التالي"
BTN_PREV_PAGE = "⏮️ السابق"
BTN_ADD_SECTION = "➕ إضافة قسم"
BTN_ADD_CONTENT = "📥 إضافة محتوى"
BTN_BULK = "📥 إضافة جماعية"
BTN_ADMIN = "🔐 الإدارة"
BTN_STATS = "📊 الإحصائيات"
BTN_BROADCAST = "📢 إذاعة للكل"
BTN_SCHEDULE = "🕐 إذاعة مجدولة"
BTN_DELETE = "🗑️ حذف عنصر"
BTN_RENAME = "✏️ إعادة تسمية"
BTN_MOVE = "📦 نقل عنصر"
BTN_REORDER = "↕️ ترتيب المحتوى"
BTN_DESC = "📝 وصف القسم"
BTN_EDIT_START = "✏️ تعديل رسالة البداية"
BTN_PIN = "📌 الإعلان المثبت"
BTN_USERS = "👥 قائمة الطلاب"
BTN_BAN = "🚫 حظر / إلغاء حظر"
BTN_BACKUP = "💾 نسخة احتياطية"
BTN_RESTORE = "📥 استعادة نسخة"
BTN_ADMINS = "👑 إدارة المشرفين"
BTN_ADD_ADMIN = "➕ إضافة مشرف"
BTN_REMOVE_ADMIN = "➖ حذف مشرف"
BTN_LIST_ADMINS = "📋 قائمة المشرفين"
BTN_CANCEL = "❌ إلغاء"
BTN_CONFIRM_DELETE = "✅ تأكيد الحذف"
BTN_DONE = "✅ إنهاء"
BTN_UP = "⬆️ رفع"
BTN_DOWN = "⬇️ خفض"
BTN_ROOT = "📁 الجذر (الرئيسية)"
BTN_BATCH = "📥 إضافة بالتوجيه"
BTN_COMMENT = "💬 تعليق على عنصر"
BTN_TO_POS = "🎯 نقل إلى موضع"
BTN_SORT_ALPHA = "🔤 ترتيب أبجدي"
BTN_CONFIRM = "✅ تأكيد"
BTN_SKIP = "⏭️ بدون تعليق"
BTN_CHANNEL = "📢 قناة المحاضرات"
# Edit mode (Fariss, 2026-12-21 «اضغط على الزر يظهر لي تغيير اسم نقل
# نسخ حذف إضافة محتوى وأقدر أسحبه وأحرّكه للترتيب»): an admin-only
# inline panel over the current folder — tap an entry to get its
# rename/move/copy/delete/add-content menu, and ⬆️/⬇️/🎯 buttons move
# it for ordering (Telegram inline buttons cannot be finger-dragged,
# so the panel re-renders in place after every move).
BTN_EDIT_MODE = "✏️ وضع التحرير"
BTN_EDIT_DONE = "✅ إنهاء التحرير"
BTN_COPY = "📄 نسخ عنصر"

# Official lectures channel (Fariss sent the link 2026-12-21). New channel
# posts are captured in order into CHANNEL_SECTION once the bot is a
# channel admin; the button below links students to the channel itself.
CHANNEL_USERNAME = "Med_23_24_Sennar"
CHANNEL_URL = "https://t.me/Med_23_24_Sennar"
CHANNEL_TITLE = "MED_Batch 27"
CHANNEL_DESC = (
    "بسم الله الرحمن الرحيم\n"
    "جامعةُ سِّنار - كُلية الطِّب والجِراحة\n\n"
    "قروب المُحاضرات الرسَّمي\n"
    "لطلاب الدفعة 2023 والدفعة 2024\n\n"
    "النشر في القناة مُغلق يتم فقط عن طريق المُشرِّفين ."
)
CHANNEL_SECTION = "📢 قناة المحاضرات الرسمية"

# Button-name matching (Fariss, 2026-12-21 «اعمل تطابق لاسامي الازرار»):
# the channel section mirrors the channel's pinned index (message 509)
# verbatim — semester title, subject names, teacher lines, link names and
# their display order exactly as the channel presents them. The leading
# "_" in the pinned text is the channel's bullet marker, not part of a
# name, so button names carry the name itself only. Items keep pinned
# display order via "order"; "source_channel_message_id" records
# provenance without triggering posting-order re-sorting.
CHANNEL_INDEX_SEMESTER = "السنة الدراسية الثانية (السمستر الثالث)"
CHANNEL_INDEX_URL = f"{CHANNEL_URL}/509"
CHANNEL_INDEX_SUBJECTS = [
    ("Embryology", "", []),
    ("Anatomy", "(د. ريم الضو)", [
        ("شيتات الدكتورة", 511, True),
        ("الشيتات مترجمة", 520, True),
    ]),
    ("Physiology", "(د. عبد الله محمد)", [
        ("شيتات الدكتور", 530, True),
    ]),
    ("Clinical", "", [
        ("جزئية بوص الفاتح", 535, False),
        ("جزئية بوص احمد عبد الواحد", 543, True),
        ("جزئية بوص الضاوي", 545, False),
        ("جزئية بوص احمد الشريف", 546, False),
    ]),
    ("Hematology", "(د. اروى حسين)", [
        ("شيتات الكورس", 547, False),
        ("الشيتين 18 و 19", 589, True),
        ("باقي شيتات الكورس", 564, True),
        ("شيتات الكورس مترجمة", 567, False),
    ]),
]


# Global semester numbering (Fariss, 2026-12-21 «كل سنة سمسترين يعني
# سنة 1 فيها سمستر 1 2، سنة 3 فيها سمستر 5 6»): semesters are numbered
# continuously across years — Year 1 = semesters 1-2, Year 2 = 3-4,
# Year 3 = 5-6, ... Year 6 = 11-12 — exactly as the channel's pinned
# index names Year 2's first semester «السمستر الثالث». The old
# per-year «السمستر الأول/الثاني» repetition was the mix-up Fariss
# reported («اسامي المواد في البوت ملخبطة»).
SEMESTER_ORDINALS = [
    "الأول", "الثاني", "الثالث", "الرابع", "الخامس", "السادس",
    "السابع", "الثامن", "التاسع", "العاشر", "الحادي عشر", "الثاني عشر",
]
YEAR_NAMES = [
    "السنة الأولى", "السنة الثانية", "السنة الثالثة",
    "السنة الرابعة", "السنة الخامسة", "السنة السادسة",
]


def semester_name(year_index: int, half: int) -> str:
    """Global semester label: year_index 0-5, half 0-1 -> «السمستر …»."""
    return f"السمستر {SEMESTER_ORDINALS[year_index * 2 + half]}"


# Year 1 / semester 2 index (Fariss, 2026-12-21, Telegram order
# 1a0d06d39aa0): he sent the channel's semester-2 index verbatim and
# ordered the main-menu buttons arranged in exactly that order.
# Subject names (including the channel's own "Genral pathology"
# spelling), teacher lines, entry names and their order are copied
# as sent — never rewritten. The index text carries no message
# links, so each entry becomes a named button (folder) awaiting its
# file/link; content is filed inside it by forwarding/admin add.
# Pathology's «المراجع» heading groups the reference entries.
SEMESTER2_INDEX_SUBJECTS = [
    ("Physiology", "(د.فارس)", [
        "رسالة فيها تفاصيل المصادر البنحتاجها",
        "مرجع core part 1&2",
        "مراجع أخرى",
        "محاضرات دكتور عبد الله عمر(جامعة شندي)",
        "محاضرات دكتور احمد عدلان (كلية اقرأ)",
        "تسجيلات محاضرات الدكتور",
        "شيتات دكتور الصادق",
        "اخر شيتين لدكتور الصادق",
        "شيتات دكتور فارس",
        "شيتات د. الصادق مترجمة",
        "الجزئيات المقررة علينا مترجمة من المرجع",
        "الاسئلة الوردت في امتحان دفعة 27",
    ]),
    ("NUTRITION", "(د. محمد علي)", [
        "شيتات الدكتور",
        "شيتات الدكتور مترجمة",
        "مراجع اورابي",
        "الجزئيات المقررة علينا مترجمة من المرجع",
        "الاسئلة الوردت في امتحان دفعة 27",
    ]),
    ("Pathology", "", [
        "امتحانات باثولوجي",
        ("المراجع", [
            "مرجع روبن",
            "مرجع Danish",
            "مرجع د. سامح غازي",
            "مرجع باثوما",
            "تفريغات د. سامح غازي",
            "مرجع BRS",
        ]),
    ]),
    ("Microbiology", "(د. حامد)", [
        "شيتات الدكتور",
        "شيتات الدكتور مترجمة",
        "ملخص ظريف",
    ]),
    ("Immunology", "(د. عبد الحليم)", [
        "شيتات الدكتور",
        "الباقي",
        "شيتات الدكتور مترجمة",
        "ملخص ظريف",
    ]),
    ("Mycology", "(د. حامد)", [
        "شيت المادة",
        "شيت المادة مترجم",
        "ملخص ظريف",
    ]),
    ("Genral pathology", "(د. محمد فتح الله)", [
        "شيتات الدكتور",
        "شيتات الدكتور مترجمة",
        "ملخص ظريف",
    ]),
    ("Virology", "(د. حامد مجدداً اللهم بارك)", [
        "شيتات الدكتور",
        "شيتات الدكتور مترجمة",
        "ملخص ظريف",
    ]),
    ("Genetic", "(د.محمد علي)", [
        "شيتات الدكتور",
        "شيتات الدكتور مترجمة",
        "الجزئية المقررة من المرجع",
        "الجزئية المقررة من المرجع مترجمة",
        "اوراق الدكتور(غالباً نص الامتحان بجي منها)",
        "اوراق الدكتور مترجمة",
    ]),
    ("Medical Statistics", "(د.الصادق)", [
        "شيتات الكورس",
        "الشيتات مترجمة",
    ]),
    ("English", "(د.حمد)", [
        "شيت الكورس",
    ]),
]


def _index_entry_node(entry: Any) -> Dict[str, Any]:
    """One semester-2 index entry as a named button (folder).

    A (name, [children]) tuple is a grouping heading («المراجع»).
    """
    if isinstance(entry, tuple):
        name, children = entry
        return {"desc": "", "items": [], "sub": {
            str(child): _index_entry_node(child) for child in children}}
    return {"desc": "", "sub": {}, "items": []}


# Pathology branches (Fariss, 2026-12-21, Telegram order 435dc79fb8ca
# «الباثولوجي اضيف فيه المايكرو والفيروسات والمناعة والفطريات»):
# Microbiology, Virology, Immunology and Mycology live inside
# Pathology in semester 2, in his order, keeping their index entries
# and teacher lines. The English index name stays in the branch desc
# so nothing from the channel index is lost.
PATHOLOGY_BRANCHES = [
    ("Microbiology", "المايكرو"),
    ("Virology", "الفيروسات"),
    ("Immunology", "المناعة"),
    ("Mycology", "الفطريات"),
]


def semester2_index_node() -> Dict[str, Any]:
    """Year-1/semester-2 node whose buttons match Fariss's index exactly."""
    subjects: Dict[str, Any] = {}
    for subject, desc, entries in SEMESTER2_INDEX_SUBJECTS:
        subs: Dict[str, Any] = {}
        for entry in entries:
            name = entry[0] if isinstance(entry, tuple) else entry
            subs[str(name)] = _index_entry_node(entry)
        subjects[subject] = {"desc": desc, "sub": subs, "items": []}
    pathology = subjects.get("Pathology")
    if isinstance(pathology, dict):
        for english, arabic in PATHOLOGY_BRANCHES:
            branch = subjects.pop(english, None)
            if not isinstance(branch, dict):
                continue
            teacher = branch.get("desc") or ""
            branch["desc"] = f"{english} {teacher}".strip()
            pathology["sub"][arabic] = branch
    return {
        "desc": "فهرس السنة الدراسية الاولى (السمستر الثاني) من قناة المحاضرات — الأزرار بنفس أسماء الفهرس وترتيبه.",
        "sub": subjects,
        "items": [],
    }


def channel_index_node() -> Dict[str, Any]:
    """Semester node whose buttons match the pinned channel index exactly."""
    subjects: Dict[str, Any] = {}
    for subject, desc, links in CHANNEL_INDEX_SUBJECTS:
        items = []
        for position, (name, message_id, single) in enumerate(links):
            url = f"{CHANNEL_URL}/{message_id}" + ("?single" if single else "")
            items.append({
                "name": name,
                "type": "link",
                "url": url,
                "channel_url": url,
                "source_channel_message_id": message_id,
                "order": position,
                "id": new_item_id(),
                "downloads": 0,
                "added_at": "",
                "comment": "",
            })
        subjects[subject] = {"desc": desc, "sub": {}, "items": items}
    return {
        "desc": f"الفهرس المثبت في قناة {CHANNEL_TITLE}: {CHANNEL_INDEX_URL}",
        "sub": subjects,
        "items": [],
    }

RESERVED_NAMES = {
    BTN_BACK, BTN_HOME, BTN_REFRESH, BTN_HELP, BTN_SEARCH, BTN_FAVORITES,
    BTN_RECENT, BTN_TOP, BTN_HISTORY, BTN_NEXT_PAGE, BTN_PREV_PAGE,
    BTN_ADD_SECTION, BTN_ADD_CONTENT, BTN_BULK, BTN_ADMIN, BTN_STATS,
    BTN_BROADCAST, BTN_SCHEDULE, BTN_DELETE, BTN_RENAME, BTN_MOVE,
    BTN_REORDER, BTN_DESC, BTN_EDIT_START, BTN_PIN, BTN_USERS, BTN_BAN,
    BTN_BACKUP, BTN_RESTORE, BTN_ADMINS, BTN_ADD_ADMIN, BTN_REMOVE_ADMIN, BTN_MAP, BTN_CHECK_TREE,
    BTN_LIST_ADMINS, BTN_CANCEL, BTN_CONFIRM_DELETE, BTN_DONE, BTN_UP,
    BTN_DOWN, BTN_ROOT, BTN_BATCH, BTN_COMMENT, BTN_TO_POS, BTN_SORT_ALPHA,
    BTN_CONFIRM, BTN_SKIP, BTN_CHANNEL, BTN_EDIT_MODE, BTN_EDIT_DONE,
    BTN_COPY,
}

URL_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)
MEDIA_FIELDS = [
    ("document", "document"),
    ("photo", "photo"),
    ("video", "video"),
    ("audio", "audio"),
    ("voice", "voice"),
    ("animation", "animation"),
    ("video_note", "video_note"),
    ("sticker", "sticker"),
]
ALL_CONTENT_TYPES = [
    "text", "document", "photo", "video", "audio", "voice", "animation",
    "video_note", "sticker", "contact", "location",
]
TYPE_LABELS = {
    "document": "📄 ملف",
    "photo": "🖼️ صورة",
    "video": "🎬 فيديو",
    "audio": "🎧 صوت",
    "voice": "🎙️ رسالة صوتية",
    "animation": "🎞️ متحرك",
    "video_note": "⭕ فيديو دائري",
    "sticker": "🏷️ ملصق",
    "link": "🔗 رابط",
    "text": "📝 نص",
}

START_MSG_DEFAULT = (
    "👋 مرحبًا بكم في بوت مكتبة الدفعة\n"
    "🏥 جامعة سنار – كلية الطب والجراحة\n"
    "📚 شيتات ومحاضرات المقررات الدراسية في مكان واحد 💙\n"
    f"📢 قناة المحاضرات الرسمية: {CHANNEL_URL}\n\n"
    "اختر السنة الدراسية للبدء، أو استخدم 🔍 بحث للوصول السريع."
)


class SimpleNamespaceShim:
    """Tiny attribute bag returned for queued (not yet sent) messages."""

    def __init__(self, **kwargs: Any):
        self.__dict__.update(kwargs)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today_khartoum() -> str:
    return datetime.now(KHARTOUM).date().isoformat()


def new_item_id() -> str:
    return uuid.uuid4().hex[:10]


def _subject_node() -> Dict[str, Any]:
    return {
        "desc": "",
        "sub": {
            "المحاضرات": {"desc": "", "sub": {}, "items": []},
            "الشيتات والملخصات": {"desc": "", "sub": {}, "items": []},
            "الامتحانات السابقة": {"desc": "", "sub": {}, "items": []},
            "التسجيلات الصوتية": {"desc": "", "sub": {}, "items": []},
        },
        "items": [],
    }


def sennar_skeleton() -> Dict[str, Any]:
    """Sennar medicine skeleton: year -> semester -> subject.

    Semesters carry global numbers (Year 3 = semesters 5-6, ...).
    Year 2 / semester 3 mirrors the official channel's pinned index
    verbatim (Fariss, 2026-12-21 «طابقة مع القناة»): Embryology,
    Anatomy, Physiology, Clinical, Hematology with the channel's
    teacher lines and link items in channel order. Other semesters
    keep placeholder subject lists until the channel publishes their
    indexes; channel forwards then file under the channel's names.
    """
    placeholder_subjects: Dict[str, List[List[str]]] = {
        "السنة الأولى": [
            ["التشريح", "علم الأنسجة", "علم الأجنة", "الكيمياء الحيوية", "الفسيولوجي", "مهارات الاتصال"],
            ["التشريح", "الفسيولوجي", "الكيمياء الحيوية", "علم الأنسجة", "الوراثة", "الإحصاء الطبي"],
        ],
        "السنة الثانية": [
            [],  # semester 3: channel index below, verbatim
            ["الجهاز القلبي الوعائي", "الجهاز التنفسي", "الجهاز الهضمي", "الباثولوجي", "الفارماكولوجي", "الطفيليات"],
        ],
        "السنة الثالثة": [
            ["الجهاز البولي", "الغدد الصماء", "الدم والمناعة", "الباثولوجي", "الفارماكولوجي", "المايكروبيولوجي"],
            ["الباطنية", "الجراحة", "طب المجتمع", "الفارماكولوجي السريري", "الأشعة", "التخدير"],
        ],
        "السنة الرابعة": [
            ["الباطنية", "الجراحة", "النساء والتوليد", "طب الأطفال", "الطب النفسي", "طب العيون"],
            ["الباطنية", "الجراحة", "النساء والتوليد", "طب الأطفال", "الأنف والأذن والحنجرة", "الأمراض الجلدية"],
        ],
        "السنة الخامسة": [
            ["الباطنية", "الجراحة العامة", "النساء والتوليد", "طب الأطفال", "طب الطوارئ", "الطب الشرعي"],
            ["الباطنية", "الجراحة", "النساء والتوليد", "طب الأطفال", "طب الأسرة", "الصحة العامة"],
        ],
        "السنة السادسة": [
            ["الامتياز - الباطنية", "الامتياز - الجراحة", "الامتياز - النساء والتوليد", "الامتياز - طب الأطفال", "الامتياز - الطوارئ"],
            ["الامتياز - طب الأسرة", "الامتياز - الطب النفسي", "الامتياز - الأشعة", "الامتياز - التخدير", "مشروع التخرج"],
        ],
    }
    structure: Dict[str, Any] = {}
    for year_index, year in enumerate(YEAR_NAMES):
        year_node: Dict[str, Any] = {"desc": "", "sub": {}, "items": []}
        for half, subjects in enumerate(placeholder_subjects[year]):
            name = semester_name(year_index, half)
            if year_index == 1 and half == 0:
                year_node["sub"][name] = channel_index_node()
                continue
            if year_index == 0 and half == 1:
                # Semester 2 mirrors the channel index Fariss sent
                # verbatim (2026-12-21, order 1a0d06d39aa0).
                year_node["sub"][name] = semester2_index_node()
                continue
            semester_node: Dict[str, Any] = {"desc": "", "sub": {}, "items": []}
            for subject in subjects:
                semester_node["sub"][subject] = _subject_node()
            year_node["sub"][name] = semester_node
        structure[year] = year_node
    return structure


def _node_item_count(node: Any) -> int:
    if not isinstance(node, dict):
        return 0
    total = len(node.get("items", []) or [])
    for child in (node.get("sub") or {}).values():
        total += _node_item_count(child)
    return total


def align_structure_with_channel(structure: Dict[str, Any]) -> Dict[str, Any]:
    """Rename semesters to global numbering; match Year-2/semester-3
    subjects to the channel's pinned index verbatim (Fariss, 2026-12-21).

    Idempotent. Content-bearing legacy subjects in semester 3 are kept
    after the channel subjects so no stored content is ever dropped;
    empty placeholder subjects are replaced by the channel's names.
    """
    if not isinstance(structure, dict):
        return structure
    for year_index, year in enumerate(YEAR_NAMES):
        year_node = structure.get(year)
        if not isinstance(year_node, dict) or not isinstance(year_node.get("sub"), dict):
            continue
        subs = year_node["sub"]
        renamed: Dict[str, Any] = {}
        halves = ["السمستر الأول", "السمستر الثاني"]
        for half in (0, 1):
            global_name = semester_name(year_index, half)
            node = None
            if global_name in subs:
                node = subs.pop(global_name)
            elif halves[half] in subs:
                node = subs.pop(halves[half])
            if node is not None:
                renamed[global_name] = node
        # Any other semester keys (admin-added) keep their names/order.
        for key, node in subs.items():
            renamed[key] = node
        year_node["sub"] = renamed
    # Year 2, semester 3: subjects match the channel index exactly.
    year2 = structure.get(YEAR_NAMES[1])
    if isinstance(year2, dict) and isinstance(year2.get("sub"), dict):
        sem3_name = semester_name(1, 0)
        old = year2["sub"].get(sem3_name)
        if isinstance(old, dict):
            channel_node = channel_index_node()
            old_subjects = old.get("sub") or {}
            merged: Dict[str, Any] = {}
            for name, fresh in channel_node["sub"].items():
                existing = old_subjects.get(name)
                if not isinstance(existing, dict):
                    merged[name] = fresh
                    continue
                # Already channel-named: keep the stored node (stable
                # item ids/downloads/favorites), refresh the teacher
                # line, and reconcile link items with the channel
                # index — channel items first in channel order, then
                # any admin-added items, nothing dropped.
                existing["desc"] = fresh["desc"]
                old_items = list(existing.get("items") or [])
                reconciled: List[Dict[str, Any]] = []
                used_ids = set()
                for fresh_item in fresh["items"]:
                    match = None
                    for candidate in old_items:
                        if id(candidate) in used_ids:
                            continue
                        if (
                            candidate.get("source_channel_message_id")
                            == fresh_item["source_channel_message_id"]
                            or candidate.get("url") == fresh_item["url"]
                        ):
                            match = candidate
                            break
                    if match is None:
                        reconciled.append(fresh_item)
                    else:
                        used_ids.add(id(match))
                        match["name"] = fresh_item["name"]
                        match["url"] = fresh_item["url"]
                        match["channel_url"] = fresh_item["channel_url"]
                        match["source_channel_message_id"] = fresh_item[
                            "source_channel_message_id"
                        ]
                        reconciled.append(match)
                for candidate in old_items:
                    if id(candidate) not in used_ids:
                        reconciled.append(candidate)
                for position, item in enumerate(reconciled):
                    item["order"] = position
                existing["items"] = reconciled
                merged[name] = existing
            for name, node in old_subjects.items():
                if name in merged:
                    continue
                if _node_item_count(node) > 0:
                    merged[name] = node
            channel_node["sub"] = merged
            # Preserve any items stored directly on the semester node.
            if old.get("items"):
                channel_node["items"] = list(old["items"])
            year2["sub"][sem3_name] = channel_node
    # Year 1, semester 2: buttons match the index Fariss sent
    # verbatim (2026-12-21, order 1a0d06d39aa0) — subjects and their
    # entries in index order. Stored content is preserved: matched
    # subject/entry folders keep their nodes, content-bearing legacy
    # subjects stay after the index subjects, nothing is dropped.
    year1 = structure.get(YEAR_NAMES[0])
    if isinstance(year1, dict) and isinstance(year1.get("sub"), dict):
        sem2_name = semester_name(0, 1)
        old = year1["sub"].get(sem2_name)
        if isinstance(old, dict):
            fresh_node = semester2_index_node()
            old_subjects = old.get("sub") or {}
            # Pathology branches (Fariss, 2026-12-21, order
            # 435dc79fb8ca): fold any stored top-level Microbiology /
            # Virology / Immunology / Mycology nodes (and English-named
            # branches already inside Pathology) into Pathology under
            # his Arabic branch names, preserving every stored entry
            # and item before the index merge below runs.
            old_pathology = old_subjects.get("Pathology")
            if isinstance(old_pathology, dict):
                old_path_sub = old_pathology.setdefault("sub", {})
                for english, arabic in PATHOLOGY_BRANCHES:
                    branch = old_subjects.pop(english, None)
                    if not isinstance(branch, dict):
                        branch = old_path_sub.pop(english, None)
                    if not isinstance(branch, dict):
                        continue
                    teacher = (branch.get("desc") or "").replace(
                        english, "").strip()
                    branch["desc"] = f"{english} {teacher}".strip()
                    current = old_path_sub.get(arabic)
                    if isinstance(current, dict):
                        def _fold_into(dst: Dict[str, Any],
                                       src: Dict[str, Any]) -> None:
                            seen = {i.get("id") for i in
                                    (dst.get("items") or [])
                                    if isinstance(i, dict)}
                            for item in src.get("items") or []:
                                if isinstance(item, dict) and \
                                        item.get("id") not in seen:
                                    dst.setdefault("items", []).append(item)
                            for child_name, child_node in (
                                    src.get("sub") or {}).items():
                                existing_child = dst.setdefault(
                                    "sub", {}).get(child_name)
                                if isinstance(existing_child, dict) and \
                                        isinstance(child_node, dict):
                                    _fold_into(existing_child, child_node)
                                else:
                                    dst["sub"][child_name] = child_node
                        _fold_into(current, branch)
                        current["desc"] = branch["desc"]
                    else:
                        old_path_sub[arabic] = branch

            def _merge_entry(fresh: Dict[str, Any], existing: Any) -> Dict[str, Any]:
                if not isinstance(existing, dict):
                    return fresh
                merged_sub: Dict[str, Any] = {}
                old_sub = existing.get("sub") or {}
                for child_name, child_fresh in (fresh.get("sub") or {}).items():
                    merged_sub[child_name] = _merge_entry(
                        child_fresh, old_sub.get(child_name))
                for child_name, child_node in old_sub.items():
                    if child_name in merged_sub:
                        continue
                    if _node_item_count(child_node) > 0:
                        merged_sub[child_name] = child_node
                existing["sub"] = merged_sub
                return existing

            merged_subjects: Dict[str, Any] = {}
            for name, fresh in fresh_node["sub"].items():
                existing = old_subjects.get(name)
                if not isinstance(existing, dict):
                    merged_subjects[name] = fresh
                    continue
                existing["desc"] = fresh["desc"]
                merged_subjects[name] = _merge_entry(fresh, existing)
            for name, node in old_subjects.items():
                if name in merged_subjects:
                    continue
                if _node_item_count(node) > 0:
                    merged_subjects[name] = node
            fresh_node["sub"] = merged_subjects
            if old.get("items"):
                fresh_node["items"] = list(old["items"])
            year1["sub"][sem2_name] = fresh_node
    # Main menu order (Fariss, 2026-12-21 «رتب ازرار القائمة الرئيسية
    # حسب الترتيب»): the six years first, in order; any other root
    # sections after them. CHANNEL_SECTION stays last and is hidden
    # from the main menu (see keyboard/_send_home) — it is now only
    # the inbox for newly captured channel posts.
    ordered: Dict[str, Any] = {}
    for year in YEAR_NAMES:
        if year in structure:
            ordered[year] = structure[year]
    for key, node in structure.items():
        if key not in ordered and key != CHANNEL_SECTION:
            ordered[key] = node
    if CHANNEL_SECTION in structure:
        ordered[CHANNEL_SECTION] = structure[CHANNEL_SECTION]
    return ordered


def absorb_channel_index_duplicate(data: Dict[str, Any]) -> None:
    """Fold the channel section's semester-3 duplicate into Year 2.

    Fariss (2026-12-21, order 1a0d06d39aa0) ordered the channel
    button removed from the main menu: the channel indexes now live
    inside the years (semesters 2 and 3), so the channel section's
    copy of the semester-3 index is a duplicate. Its items are
    merged into Year 2 / semester 3 (matched by channel message id
    or URL; the main copy wins), favorites/history pointing at the
    duplicate copies are remapped to the main copies, and the
    duplicate node is removed. The channel section itself remains
    as the inbox for newly captured channel posts.
    """
    structure = data.get("structure")
    if not isinstance(structure, dict):
        return
    channel_node = structure.get(CHANNEL_SECTION)
    if not isinstance(channel_node, dict):
        return
    channel_sub = channel_node.get("sub") or {}
    duplicate = channel_sub.get(CHANNEL_INDEX_SEMESTER)
    if not isinstance(duplicate, dict):
        return
    year2 = structure.get(YEAR_NAMES[1])
    main_sem3 = None
    if isinstance(year2, dict):
        main_sem3 = (year2.get("sub") or {}).get(semester_name(1, 0))
    if not isinstance(main_sem3, dict):
        # No main semester-3 node to absorb into: move the duplicate
        # whole into Year 2 instead of dropping its content.
        if not isinstance(year2, dict):
            year2 = {"desc": "", "sub": {}, "items": []}
            structure[YEAR_NAMES[1]] = year2
        year2.setdefault("sub", {})[semester_name(1, 0)] = duplicate
        del channel_sub[CHANNEL_INDEX_SEMESTER]
        return
    id_map: Dict[str, str] = {}
    if isinstance(main_sem3, dict):
        main_subjects = main_sem3.get("sub") or {}
        for subject, dup_node in (duplicate.get("sub") or {}).items():
            if not isinstance(dup_node, dict):
                continue
            main_node = main_subjects.get(subject)
            if not isinstance(main_node, dict):
                # Subject only exists in the duplicate: move it whole.
                main_subjects[subject] = dup_node
                continue
            main_items = main_node.setdefault("items", [])
            for dup_item in dup_node.get("items") or []:
                match = None
                for candidate in main_items:
                    if (
                        dup_item.get("source_channel_message_id")
                        and candidate.get("source_channel_message_id")
                        == dup_item.get("source_channel_message_id")
                    ) or (
                        dup_item.get("url")
                        and candidate.get("url") == dup_item.get("url")
                    ):
                        match = candidate
                        break
                if match is None:
                    main_items.append(dup_item)
                elif dup_item.get("id") and match.get("id"):
                    id_map[str(dup_item["id"])] = str(match["id"])
            for position, item in enumerate(main_items):
                item["order"] = position
            # Preserve any sub-folders only the duplicate had.
            main_sub = main_node.setdefault("sub", {})
            for child_name, child_node in (dup_node.get("sub") or {}).items():
                if child_name not in main_sub and _node_item_count(child_node) > 0:
                    main_sub[child_name] = child_node
        if duplicate.get("items"):
            main_sem3.setdefault("items", []).extend(duplicate["items"])
    if id_map:
        for record in (data.get("users") or {}).values():
            if not isinstance(record, dict):
                continue
            favorites = record.get("favorites") or []
            record["favorites"] = [
                id_map.get(str(fid), fid) for fid in favorites]
            for entry in record.get("history") or []:
                if isinstance(entry, dict) and str(entry.get("id")) in id_map:
                    entry["id"] = id_map[str(entry["id"])]
    del channel_sub[CHANNEL_INDEX_SEMESTER]


def default_data() -> Dict[str, Any]:
    return {
        "structure": sennar_skeleton(),
        "settings": {
            "start_msg": START_MSG_DEFAULT,
            "pinned": "",
            "root_desc": "",
            "seeded_skeleton": True,
            "channel": {
                "username": CHANNEL_USERNAME,
                "url": CHANNEL_URL,
                "title": CHANNEL_TITLE,
                "desc": CHANNEL_DESC,
            },
        },
        "channel_seen": [],
        "users": {},
        "admins": [PRIMARY_ADMIN_ID],
        "chat_paths": {},
        "chat_pages": {},
        "pending": {},
        "scheduled": [],
        "stats": {"downloads_total": 0, "downloads_by_day": {}},
    }


def fold_text(text: str) -> str:
    """Normalize Arabic/English text for forgiving search matching."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    replacements = {"إ": "ا", "أ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"}
    for src, dst in replacements.items():
        text = text.replace(src, dst)
    return " ".join(text.casefold().split())


class DataStore:
    """JSON storage with an in-memory cache, atomic writes, daily backups.

    The library tree is loaded once and served from memory; saves are
    write-through (optionally debounced to coalesce bursts under load).
    A lock serializes cache access so threaded handlers stay consistent.
    """

    def __init__(self, path: Path | str = DATA_FILE, write_debounce: float = 0.0):
        self.path = Path(path)
        self.backup_dir = self.path.parent / "backups"
        self._cache: Optional[Dict[str, Any]] = None
        self._cache_stamp: Optional[Tuple[int, int]] = None
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self.write_debounce = float(write_debounce)
        self._dirty = False
        self._flush_timer: Optional[threading.Timer] = None

    def _file_stamp(self) -> Optional[Tuple[int, int]]:
        try:
            stat = self.path.stat()
            return (stat.st_mtime_ns, stat.st_size)
        except OSError:
            return None

    def load(self) -> Dict[str, Any]:
        with self._lock:
            # Serve from memory; a cheap stat() catches external edits or
            # corruption of data.json and forces a safe re-read.
            if self._cache is not None and not self._dirty and self._file_stamp() == self._cache_stamp:
                return self._cache
            if self._cache is not None and self._dirty:
                return self._cache
            if not self.path.exists():
                self._cache = default_data()
                self._cache_stamp = None
                return self._cache
            try:
                with self.path.open("r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                if not isinstance(raw, dict):
                    raise ValueError("data root is not an object")
                self._cache = self.normalize(raw)
                self._cache_stamp = self._file_stamp()
                return self._cache
            except Exception:
                logger.exception("Could not read %s; starting from a safe default", self.path)
                self._backup_corrupt_file()
                self._cache = default_data()
                self._cache_stamp = self._file_stamp()
                return self._cache

    def flush(self) -> None:
        """Persist pending debounced writes immediately.

        The snapshot is taken under the lock but the disk write happens
        outside it, so a slow fsync never stalls interactive handlers.
        """
        snapshot: Optional[Dict[str, Any]] = None
        with self._lock:
            if self._flush_timer is not None:
                self._flush_timer.cancel()
                self._flush_timer = None
            if self._dirty and self._cache is not None:
                snapshot = copy.deepcopy(self._cache)
                self._dirty = False
        if snapshot is not None:
            with self._write_lock:
                self._write_atomic(snapshot)

    def _backup_corrupt_file(self) -> None:
        try:
            if self.path.exists() and self.path.stat().st_size > 0:
                backup = self.path.with_name(f"{self.path.name}.corrupt-{int(time.time())}")
                self.path.replace(backup)
                logger.warning("Moved unreadable data file to %s", backup)
        except Exception:
            logger.exception("Could not back up unreadable data file")

    def _daily_backup(self) -> None:
        try:
            if not self.path.exists():
                return
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            target = self.backup_dir / f"data-{today_khartoum()}.json"
            if not target.exists():
                target.write_bytes(self.path.read_bytes())
            backups = sorted(self.backup_dir.glob("data-*.json"))
            for old in backups[:-7]:
                old.unlink(missing_ok=True)
        except Exception:
            logger.exception("Daily backup failed")

    def save(self, data: Dict[str, Any]) -> None:
        with self._lock:
            # Fast path: the cached object was normalized at load and every
            # mutating operation maintains the schema (order/comment fields
            # included), so re-walking the whole tree per save is wasteful
            # under load. Foreign dicts still get full normalization.
            normalized = data if data is self._cache else self.normalize(data)
            self._cache = normalized
            if self.write_debounce > 0:
                self._dirty = True
                if self._flush_timer is None:
                    self._flush_timer = threading.Timer(self.write_debounce, self.flush)
                    self._flush_timer.daemon = True
                    self._flush_timer.start()
                return
            self._write_atomic(normalized)
            self._dirty = False

    def _write_atomic(self, data: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._daily_backup()
        fd, tmp_name = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.path)
            self._cache_stamp = self._file_stamp()
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def export_bytes(self, data: Dict[str, Any]) -> bytes:
        return (json.dumps(self.normalize(copy.deepcopy(data)), ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    def restore_from_bytes(self, payload: bytes) -> Dict[str, Any]:
        raw = json.loads(payload.decode("utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("ملف النسخة الاحتياطية غير صالح.")
        for key in ("structure", "settings", "users", "admins"):
            if key not in raw:
                raise ValueError("ملف النسخة الاحتياطية ناقص.")
        restored = self.normalize(raw)
        # Safety copy of the pre-restore state.
        try:
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(KHARTOUM).strftime("%Y%m%d-%H%M%S")
            (self.backup_dir / f"pre-restore-{stamp}.json").write_bytes(self.export_bytes(self.load()))
        except Exception:
            logger.exception("Pre-restore safety backup failed")
        self.save(restored)
        return restored

    def normalize(self, data: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(data, dict):
            return default_data()
        # Cheap defaults inline; the 368-node skeleton is built only when
        # the structure is actually empty (see below), never per request.
        data.setdefault("structure", {})
        data.setdefault("settings", {})
        data.setdefault("users", {})
        data.setdefault("admins", [PRIMARY_ADMIN_ID])
        data.setdefault("chat_paths", {})
        data.setdefault("chat_pages", {})
        data.setdefault("edit_mode", {})
        data.setdefault("pending", {})
        data.setdefault("scheduled", [])
        data.setdefault("stats", {"downloads_total": 0, "downloads_by_day": {}})
        if not isinstance(data.get("structure"), dict):
            data["structure"] = {}
        if not isinstance(data.get("settings"), dict):
            data["settings"] = {}
        data["settings"].setdefault("start_msg", START_MSG_DEFAULT)
        data["settings"].setdefault("pinned", "")
        data["settings"].setdefault("root_desc", "")
        if not isinstance(data["settings"].get("channel"), dict):
            data["settings"]["channel"] = {
                "username": CHANNEL_USERNAME,
                "url": CHANNEL_URL,
                "title": CHANNEL_TITLE,
                "desc": CHANNEL_DESC,
            }
        if not isinstance(data.get("channel_seen"), list):
            data["channel_seen"] = []
        if not isinstance(data.get("users"), dict):
            data["users"] = {}
        for record in data["users"].values():
            if isinstance(record, dict):
                record.setdefault("favorites", [])
                record.setdefault("history", [])
                record.setdefault("banned", False)
        if not isinstance(data.get("chat_paths"), dict):
            data["chat_paths"] = {}
        if not isinstance(data.get("chat_pages"), dict):
            data["chat_pages"] = {}
        if not isinstance(data.get("edit_mode"), dict):
            data["edit_mode"] = {}
        if not isinstance(data.get("pending"), dict):
            data["pending"] = {}
        if not isinstance(data.get("scheduled"), list):
            data["scheduled"] = []
        if not isinstance(data.get("stats"), dict):
            data["stats"] = {"downloads_total": 0, "downloads_by_day": {}}
        data["stats"].setdefault("downloads_total", 0)
        if not isinstance(data["stats"].get("downloads_by_day"), dict):
            data["stats"]["downloads_by_day"] = {}

        admins: List[int] = []
        for admin in data.get("admins", []):
            try:
                admin_id = int(admin)
            except Exception:
                continue
            if admin_id not in admins:
                admins.append(admin_id)
        if PRIMARY_ADMIN_ID not in admins:
            admins.insert(0, PRIMARY_ADMIN_ID)
        data["admins"] = admins

        data["structure"] = self._normalize_structure(data["structure"])
        # Global semester numbering + channel-matched semester-3
        # subjects (Fariss, 2026-12-21). Runs on every load; idempotent.
        data["structure"] = align_structure_with_channel(data["structure"])
        # Channel indexes live inside the years now; fold the channel
        # section's semester-3 duplicate into Year 2 (Fariss,
        # 2026-12-21). Runs after alignment; idempotent.
        absorb_channel_index_duplicate(data)
        if not data["structure"] and not data["settings"].get("seeded_skeleton"):
            data["structure"] = sennar_skeleton()
            data["settings"]["seeded_skeleton"] = True

        def _remap_semester_path(path: List[Any]) -> List[str]:
            parts = [str(part) for part in path]
            if len(parts) >= 2 and parts[0] in YEAR_NAMES:
                year_index = YEAR_NAMES.index(parts[0])
                if parts[1] == "السمستر الأول":
                    parts[1] = semester_name(year_index, 0)
                elif parts[1] == "السمستر الثاني":
                    parts[1] = semester_name(year_index, 1)
            return parts

        data["chat_paths"] = {
            str(chat_id): _remap_semester_path(path)
            for chat_id, path in data["chat_paths"].items()
            if isinstance(path, list)
        }
        data["chat_pages"] = {
            str(chat_id): int(page)
            for chat_id, page in data["chat_pages"].items()
            if isinstance(page, int) and page >= 0
        }
        data["pending"] = {
            str(chat_id): pending
            for chat_id, pending in data["pending"].items()
            if isinstance(pending, dict) and pending.get("action")
        }
        data["scheduled"] = [
            entry for entry in data["scheduled"]
            if isinstance(entry, dict) and entry.get("at") and isinstance(entry.get("payload"), dict)
        ]
        return data

    def _normalize_structure(self, structure: Dict[str, Any]) -> Dict[str, Any]:
        return {str(name): self._normalize_node(node) for name, node in structure.items()}

    def _normalize_node(self, node: Any) -> Dict[str, Any]:
        if not isinstance(node, dict):
            return {"desc": "", "sub": {}, "items": []}
        sub = node.get("sub") if isinstance(node.get("sub"), dict) else {}
        items = node.get("items") if isinstance(node.get("items"), list) else []
        clean_items: List[Dict[str, Any]] = []
        for index, item in enumerate(items):
            if not isinstance(item, dict) or not item.get("name"):
                continue
            clean = dict(item)
            clean["name"] = str(clean["name"])
            clean["type"] = str(clean.get("type") or ("link" if clean.get("url") else "text"))
            clean["id"] = str(clean.get("id") or new_item_id())
            try:
                clean["downloads"] = int(clean.get("downloads") or 0)
            except Exception:
                clean["downloads"] = 0
            clean.setdefault("added_at", "")
            # Backward-compatible schema additions (2026-12-21): explicit
            # display order, admin comment, Telegram file_unique_id.
            try:
                clean["order"] = int(clean.get("order"))
            except Exception:
                clean["order"] = index
            clean["comment"] = str(clean.get("comment") or "")[:COMMENT_MAX_CHARS]
            if clean.get("file_unique_id") is not None:
                clean["file_unique_id"] = str(clean["file_unique_id"])
            clean_items.append(clean)
        clean_items.sort(key=lambda it: it["order"])  # stable: keeps prior order
        # Fariss (2026-12-21): buttons follow the channel's own order.
        # Channel-origin items keep their relative posting order
        # (channel_message_id ascending) in whatever section they sit;
        # in the channel section itself that is the full button order.
        channel_slots = [
            pos for pos, it in enumerate(clean_items)
            if int(it.get("channel_message_id") or 0) > 0
            # Fariss's manual reorder (edit mode, 2026-12-21) wins over
            # channel posting order for the items he moved himself.
            and not it.get("manual_order")
        ]
        if len(channel_slots) > 1:
            ordered_channel = sorted(
                (clean_items[pos] for pos in channel_slots),
                key=lambda it: int(it.get("channel_message_id") or 0),
            )
            for pos, it in zip(channel_slots, ordered_channel):
                clean_items[pos] = it
        for position, clean in enumerate(clean_items):
            clean["order"] = position
        return {
            "desc": str(node.get("desc") or ""),
            "sub": self._normalize_structure(sub),
            "items": clean_items,
        }

    @staticmethod
    def renumber_items(node: Dict[str, Any]) -> None:
        for position, item in enumerate(node.get("items", [])):
            item["order"] = position

    def get_node(
        self, data: Dict[str, Any], path: Iterable[str], create: bool = False
    ) -> Optional[Dict[str, Any]]:
        node: Dict[str, Any] = {
            "desc": data["settings"].get("root_desc", ""),
            "sub": data["structure"],
            "items": [],
        }
        for part in path:
            sub = node.setdefault("sub", {})
            if part not in sub:
                if not create:
                    return None
                sub[part] = {"desc": "", "sub": {}, "items": []}
            node = sub[part]
        return node

    def valid_path(self, data: Dict[str, Any], path: Iterable[str]) -> List[str]:
        clean: List[str] = []
        node: Dict[str, Any] = {"sub": data["structure"], "items": []}
        for part in path:
            part = str(part)
            if part not in node.get("sub", {}):
                break
            clean.append(part)
            node = node["sub"][part]
        return clean

    def get_path(self, data: Dict[str, Any], chat_id: int) -> List[str]:
        path = self.valid_path(data, data.get("chat_paths", {}).get(str(chat_id), []))
        data.setdefault("chat_paths", {})[str(chat_id)] = path
        return path

    def set_path(self, data: Dict[str, Any], chat_id: int, path: Iterable[str]) -> List[str]:
        clean = self.valid_path(data, path)
        data.setdefault("chat_paths", {})[str(chat_id)] = clean
        data.setdefault("chat_pages", {})[str(chat_id)] = 0
        return clean

    def get_page(self, data: Dict[str, Any], chat_id: int) -> int:
        return int(data.get("chat_pages", {}).get(str(chat_id), 0))

    def set_page(self, data: Dict[str, Any], chat_id: int, page: int) -> None:
        data.setdefault("chat_pages", {})[str(chat_id)] = max(0, int(page))

    def is_admin(self, data: Dict[str, Any], user_id: int) -> bool:
        return int(user_id) in [int(x) for x in data.get("admins", [])]

    def register_user(self, data: Dict[str, Any], message: Any) -> Dict[str, Any]:
        user = getattr(message, "from_user", None)
        if user is None:
            return {}
        user_id = str(int(user.id))
        record = data.setdefault("users", {}).setdefault(user_id, {})
        record["name"] = getattr(user, "first_name", "") or record.get("name", "")
        record["username"] = getattr(user, "username", None) or record.get("username")
        record["last_chat_id"] = int(message.chat.id)
        record.setdefault("first_seen", now_iso())
        record["last_seen"] = now_iso()
        record.setdefault("favorites", [])
        record.setdefault("history", [])
        record.setdefault("banned", False)
        return record

    def entry_names(self, node: Dict[str, Any]) -> List[str]:
        return list(node.get("sub", {}).keys()) + [str(i["name"]) for i in node.get("items", [])]

    def find_item(self, node: Dict[str, Any], name: str) -> Optional[Dict[str, Any]]:
        for item in node.get("items", []):
            if str(item.get("name")) == name:
                return item
        return None

    def iter_items(
        self, data: Dict[str, Any], node: Optional[Dict[str, Any]] = None, path: Optional[List[str]] = None
    ) -> Iterable[Tuple[List[str], Dict[str, Any]]]:
        if node is None:
            node = {"sub": data["structure"], "items": []}
            path = []
        path = path or []
        for item in node.get("items", []):
            yield list(path), item
        for name, child in node.get("sub", {}).items():
            yield from self.iter_items(data, child, path + [name])

    def find_item_by_id(
        self, data: Dict[str, Any], item_id: str
    ) -> Optional[Tuple[List[str], Dict[str, Any]]]:
        for path, item in self.iter_items(data):
            if str(item.get("id")) == str(item_id):
                return path, item
        return None

    def subtree_counts(self, node: Dict[str, Any]) -> Tuple[int, int]:
        sections = 0
        items = len(node.get("items", []))
        for child in node.get("sub", {}).values():
            sections += 1
            child_sections, child_items = self.subtree_counts(child)
            sections += child_sections
            items += child_items
        return sections, items

    def counts(self, data: Dict[str, Any]) -> Tuple[int, int]:
        return self.subtree_counts({"sub": data["structure"], "items": []})

    def add_section(self, data: Dict[str, Any], path: List[str], name: str) -> None:
        node = self.get_node(data, path, create=True)
        assert node is not None
        if name in self.entry_names(node):
            raise ValueError("يوجد قسم أو محتوى بنفس الاسم هنا.")
        node.setdefault("sub", {})[name] = {"desc": "", "sub": {}, "items": []}

    def add_item(self, data: Dict[str, Any], path: List[str], item: Dict[str, Any]) -> None:
        node = self.get_node(data, path, create=True)
        assert node is not None
        if str(item["name"]) in self.entry_names(node):
            raise ValueError("يوجد قسم أو محتوى بنفس الاسم هنا.")
        item.setdefault("id", new_item_id())
        item.setdefault("downloads", 0)
        item.setdefault("comment", "")
        items = node.setdefault("items", [])
        item["order"] = len(items)
        items.append(item)

    def preview_batch(
        self, data: Dict[str, Any], path: List[str], items: List[Dict[str, Any]]
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """Split a forwarded batch into (to_add, skipped_duplicate_names).

        Duplicates are detected by file_unique_id within the batch itself
        and against items already present in the target section.
        """
        node = self.get_node(data, path) or {"sub": {}, "items": []}
        seen = {
            str(it.get("file_unique_id"))
            for it in node.get("items", [])
            if it.get("file_unique_id")
        }
        to_add: List[Dict[str, Any]] = []
        skipped: List[str] = []
        for item in items:
            unique = str(item.get("file_unique_id") or "")
            if unique and unique in seen:
                skipped.append(str(item.get("name") or "عنصر"))
                continue
            if unique:
                seen.add(unique)
            to_add.append(item)
        return to_add, skipped

    def add_batch(
        self, data: Dict[str, Any], path: List[str], items: List[Dict[str, Any]]
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """Add a forwarded batch in order; returns (added, skipped_names)."""
        node = self.get_node(data, path, create=True)
        assert node is not None
        to_add, skipped = self.preview_batch(data, path, items)
        added: List[Dict[str, Any]] = []
        for item in to_add:
            base_name = str(item.get("name") or "ملف")
            name = base_name
            suffix = 2
            while name in self.entry_names(node):
                name = f"{base_name} ({suffix})"
                suffix += 1
            item["name"] = name
            item.setdefault("id", new_item_id())
            item.setdefault("downloads", 0)
            item["comment"] = str(item.get("comment") or "")[:COMMENT_MAX_CHARS]
            node.setdefault("items", []).append(item)
            added.append(item)
        self.renumber_items(node)
        return added, skipped

    def set_item_comment(
        self, data: Dict[str, Any], path: List[str], item_id: str, comment: str
    ) -> Optional[Dict[str, Any]]:
        node = self.get_node(data, path)
        if node is None:
            return None
        for item in node.get("items", []):
            if str(item.get("id")) == str(item_id):
                item["comment"] = (comment or "").strip()[:COMMENT_MAX_CHARS]
                return item
        return None

    def move_item_to_position(
        self, data: Dict[str, Any], path: List[str], item_id: str, position: int
    ) -> Optional[int]:
        """Move an item to a 1-based position; returns its new 1-based spot."""
        node = self.get_node(data, path)
        if node is None:
            return None
        items = node.get("items", [])
        index = next((i for i, it in enumerate(items) if str(it.get("id")) == str(item_id)), None)
        if index is None:
            return None
        target = min(max(int(position) - 1, 0), len(items) - 1)
        item = items.pop(index)
        item["manual_order"] = True
        items.insert(target, item)
        self.renumber_items(node)
        return target + 1

    def sort_items_alpha(self, data: Dict[str, Any], path: List[str]) -> bool:
        node = self.get_node(data, path)
        if node is None or len(node.get("items", [])) < 2:
            return False
        node["items"].sort(key=lambda it: fold_text(str(it.get("name") or "")))
        for item in node["items"]:
            item["manual_order"] = True
        self.renumber_items(node)
        return True

    def delete_entry(self, data: Dict[str, Any], path: List[str], name: str) -> Tuple[str, str]:
        node = self.get_node(data, path)
        if node is None:
            raise ValueError("المسار الحالي غير موجود.")
        if name in node.get("sub", {}):
            del node["sub"][name]
            return "قسم", name
        items = node.get("items", [])
        for idx, item in enumerate(items):
            if str(item.get("name")) == name:
                del items[idx]
                self.renumber_items(node)
                return "محتوى", name
        raise ValueError("العنصر غير موجود.")

    def rename_entry(self, data: Dict[str, Any], path: List[str], old: str, new: str) -> None:
        node = self.get_node(data, path)
        if node is None:
            raise ValueError("المسار الحالي غير موجود.")
        if new != old and new in self.entry_names(node):
            raise ValueError("يوجد عنصر بنفس الاسم الجديد هنا.")
        if old in node.get("sub", {}):
            rebuilt: Dict[str, Any] = {}
            for key, value in node["sub"].items():
                rebuilt[new if key == old else key] = value
            node["sub"] = rebuilt
            return
        item = self.find_item(node, old)
        if item is None:
            raise ValueError("العنصر غير موجود.")
        item["name"] = new

    def move_entry(self, data: Dict[str, Any], path: List[str], name: str, dest_path: List[str]) -> None:
        src = self.get_node(data, path)
        dest = self.get_node(data, dest_path, create=True)
        if src is None or dest is None:
            raise ValueError("المسار غير موجود.")
        if name in self.entry_names(dest) and dest_path != path:
            raise ValueError("يوجد عنصر بنفس الاسم في الوجهة.")
        if name in src.get("sub", {}):
            if dest_path[: len(path) + 1] == path + [name]:
                raise ValueError("لا يمكن نقل قسم إلى داخل نفسه أو أحد فروعه.")
            dest.setdefault("sub", {})[name] = src["sub"].pop(name)
            return
        item = self.find_item(src, name)
        if item is None:
            raise ValueError("العنصر غير موجود.")
        src["items"] = [i for i in src.get("items", []) if str(i.get("name")) != name]
        dest.setdefault("items", []).append(item)
        self.renumber_items(src)
        self.renumber_items(dest)

    # ---------- edit mode: copy + drag-style reordering ----------

    @staticmethod
    def _copy_name(dest: Dict[str, Any], name: str) -> str:
        taken = set(dest.get("sub", {}).keys()) | {
            str(i.get("name")) for i in dest.get("items", [])
        }
        if name not in taken:
            return name
        candidate = f"{name} (نسخة)"
        counter = 2
        while candidate in taken:
            candidate = f"{name} (نسخة {counter})"
            counter += 1
        return candidate

    @staticmethod
    def _fresh_copy_item(item: Dict[str, Any], name: str) -> Dict[str, Any]:
        copied = copy.deepcopy(item)
        copied["id"] = new_item_id()
        copied["name"] = name
        copied["downloads"] = 0
        copied["added_at"] = now_iso()
        # A copy is a new entry, not the channel original: dropping the
        # channel provenance keeps dedupe and posting-order sorting
        # from treating it as the captured post.
        copied.pop("channel_message_id", None)
        copied.pop("source_channel_message_id", None)
        copied.pop("manual_order", None)
        return copied

    def _fresh_copy_node(self, node: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "desc": str(node.get("desc") or ""),
            "sub": {
                name: self._fresh_copy_node(child)
                for name, child in node.get("sub", {}).items()
            },
            "items": [
                self._fresh_copy_item(item, str(item.get("name") or "محتوى"))
                for item in node.get("items", [])
            ],
        }

    def copy_entry(
        self, data: Dict[str, Any], path: List[str], name: str, dest_path: List[str]
    ) -> str:
        """Deep-copy a section or item; returns the copy's (unique) name."""
        src = self.get_node(data, path)
        dest = self.get_node(data, dest_path, create=True)
        if src is None or dest is None:
            raise ValueError("المسار غير موجود.")
        new_name = self._copy_name(dest, name)
        if name in src.get("sub", {}):
            if dest_path[: len(path) + 1] == path + [name]:
                raise ValueError("لا يمكن نسخ قسم إلى داخل نفسه أو أحد فروعه.")
            dest.setdefault("sub", {})[new_name] = self._fresh_copy_node(src["sub"][name])
            return new_name
        item = self.find_item(src, name)
        if item is None:
            raise ValueError("العنصر غير موجود.")
        dest.setdefault("items", []).append(self._fresh_copy_item(item, new_name))
        self.renumber_items(dest)
        return new_name

    def entry_position(
        self, data: Dict[str, Any], path: List[str], name: str
    ) -> Optional[Tuple[str, int, int]]:
        """(kind, 1-based position, group size) within its own group."""
        node = self.get_node(data, path)
        if node is None:
            return None
        folders = list(node.get("sub", {}).keys())
        if name in folders:
            return "قسم", folders.index(name) + 1, len(folders)
        items = node.get("items", [])
        for index, item in enumerate(items):
            if str(item.get("name")) == name:
                return "محتوى", index + 1, len(items)
        return None

    def move_entry_by(
        self, data: Dict[str, Any], path: List[str], name: str, delta: int
    ) -> Optional[int]:
        """Shift an entry one step within its group; new 1-based spot."""
        node = self.get_node(data, path)
        if node is None:
            return None
        if name in node.get("sub", {}):
            keys = list(node["sub"].keys())
            index = keys.index(name)
            target = index + delta
            if target < 0 or target >= len(keys):
                return index + 1
            keys[index], keys[target] = keys[target], keys[index]
            node["sub"] = {key: node["sub"][key] for key in keys}
            return target + 1
        items = node.get("items", [])
        index = next(
            (i for i, it in enumerate(items) if str(it.get("name")) == name), None
        )
        if index is None:
            return None
        target = index + delta
        if target < 0 or target >= len(items):
            return index + 1
        items[index], items[target] = items[target], items[index]
        items[target]["manual_order"] = True
        self.renumber_items(node)
        return target + 1

    def move_entry_to_position(
        self, data: Dict[str, Any], path: List[str], name: str, position: int
    ) -> Optional[int]:
        """Move an entry to a 1-based spot in its group (clamped)."""
        node = self.get_node(data, path)
        if node is None:
            return None
        if name in node.get("sub", {}):
            keys = list(node["sub"].keys())
            index = keys.index(name)
            target = min(max(int(position) - 1, 0), len(keys) - 1)
            key = keys.pop(index)
            keys.insert(target, key)
            node["sub"] = {k: node["sub"][k] for k in keys}
            return target + 1
        items = node.get("items", [])
        index = next(
            (i for i, it in enumerate(items) if str(it.get("name")) == name), None
        )
        if index is None:
            return None
        target = min(max(int(position) - 1, 0), len(items) - 1)
        item = items.pop(index)
        item["manual_order"] = True
        items.insert(target, item)
        self.renumber_items(node)
        return target + 1

    def all_folder_paths(self, data: Dict[str, Any]) -> List[List[str]]:
        paths: List[List[str]] = [[]]

        def walk(node: Dict[str, Any], prefix: List[str]) -> None:
            for name, child in node.get("sub", {}).items():
                paths.append(prefix + [name])
                walk(child, prefix + [name])

        walk({"sub": data["structure"], "items": []}, [])
        return paths

    def search(self, data: Dict[str, Any], query: str, limit: int = 20) -> List[Tuple[List[str], Dict[str, Any]]]:
        folded = fold_text(query)
        if not folded:
            return []
        results: List[Tuple[List[str], Dict[str, Any]]] = []
        for path, item in self.iter_items(data):
            haystack = fold_text(
                " ".join(
                    [
                        str(item.get("name") or ""),
                        str(item.get("caption") or ""),
                        str(item.get("comment") or ""),
                        " ".join(path),
                    ]
                )
            )
            if folded in haystack:
                results.append((path, item))
                if len(results) >= limit:
                    break
        return results

    def validate_tree(self, data: Dict[str, Any]) -> List[str]:
        """Return integrity issues; orphan favorites/history are pruned."""
        issues: List[str] = []
        seen_ids: Dict[str, str] = {}

        def walk(node: Dict[str, Any], path: List[str]) -> None:
            names = self.entry_names(node)
            if len(names) != len(set(names)):
                issues.append(f"أسماء مكررة في: {' › '.join(path) or 'الجذر'}")
            for name in names:
                if not str(name).strip() or str(name) in RESERVED_NAMES:
                    issues.append(f"اسم غير صالح «{name}» في: {' › '.join(path) or 'الجذر'}")
            for item in node.get("items", []):
                item_id = str(item.get("id") or "")
                if item_id in seen_ids:
                    issues.append(f"معرف محتوى مكرر: {item.get('name')}")
                seen_ids[item_id] = str(item.get("name"))
                item_type = str(item.get("type") or "")
                if item_type == "link" and not item.get("url"):
                    issues.append(f"رابط ناقص: {item.get('name')}")
                elif item_type == "text" and not item.get("text"):
                    issues.append(f"نص ناقص: {item.get('name')}")
                elif item_type not in {"link", "text"} and not item.get("file_id"):
                    issues.append(f"ملف ناقص: {item.get('name')}")
            for child_name, child in node.get("sub", {}).items():
                walk(child, path + [child_name])

        walk({"sub": data["structure"], "items": []}, [])
        valid_ids = set(seen_ids.keys())
        for user_id, record in data.get("users", {}).items():
            favorites = record.get("favorites", [])
            pruned_favorites = [fid for fid in favorites if str(fid) in valid_ids]
            if len(pruned_favorites) != len(favorites):
                issues.append(f"مفضلة يتيمة عند المستخدم {user_id} (حُذفت)")
                record["favorites"] = pruned_favorites
            history = record.get("history", [])
            pruned_history = [h for h in history if str(h.get("id")) in valid_ids]
            if len(pruned_history) != len(history):
                issues.append(f"سجل يتيم عند المستخدم {user_id} (حُذف)")
                record["history"] = pruned_history
        return issues

    def tree_map_lines(self, data: Dict[str, Any]) -> List[str]:
        sections, items = self.counts(data)
        lines = [f"🌳 مكتبة الدفعة — جامعة سنار ({sections} قسم، {items} محتوى)"]

        def walk(node: Dict[str, Any], depth: int) -> None:
            indent = "  " * depth
            for name, child in node.get("sub", {}).items():
                if depth == 0 and name == CHANNEL_SECTION:
                    # New-posts inbox, not a main-menu section
                    # (Fariss, 2026-12-21).
                    continue
                child_sections, child_items = self.subtree_counts(child)
                lines.append(f"{indent}📁 {name} ({child_sections} قسم، {child_items} محتوى)")
                for item in child.get("items", []):
                    lines.append(f"{indent}  📄 {item.get('name')}")
                walk(child, depth + 1)

        walk({"sub": data["structure"], "items": []}, 0)
        return lines

    def toggle_favorite(self, data: Dict[str, Any], user_id: int, item_id: str) -> bool:
        record = data.setdefault("users", {}).setdefault(str(int(user_id)), {})
        favorites = record.setdefault("favorites", [])
        if item_id in favorites:
            favorites.remove(item_id)
            return False
        favorites.append(item_id)
        return True

    def record_download(self, data: Dict[str, Any], user_id: int, path: List[str], item: Dict[str, Any]) -> None:
        item["downloads"] = int(item.get("downloads") or 0) + 1
        stats = data.setdefault("stats", {"downloads_total": 0, "downloads_by_day": {}})
        stats["downloads_total"] = int(stats.get("downloads_total") or 0) + 1
        by_day = stats.setdefault("downloads_by_day", {})
        by_day[today_khartoum()] = int(by_day.get(today_khartoum()) or 0) + 1
        record = data.setdefault("users", {}).setdefault(str(int(user_id)), {})
        history = record.setdefault("history", [])
        history.insert(
            0,
            {"id": str(item.get("id")), "name": str(item.get("name")), "path": list(path), "at": now_iso()},
        )
        record["history"] = history[:20]


def clean_name(raw: str) -> str:
    name = " ".join((raw or "").strip().split())
    if not name:
        raise ValueError("الاسم فارغ.")
    if len(name) > 80:
        raise ValueError("الاسم طويل جدًا (الحد 80 حرفًا).")
    if name in RESERVED_NAMES:
        raise ValueError("هذا الاسم محجوز لأزرار البوت، اختر اسمًا آخر.")
    if "\n" in raw or "\r" in raw:
        raise ValueError("الاسم يجب أن يكون في سطر واحد.")
    return name


def message_text(message: Any) -> str:
    return (getattr(message, "text", None) or "").strip()


def message_caption(message: Any) -> str:
    return (getattr(message, "caption", None) or "").strip()


def is_forwarded(message: Any) -> bool:
    """True when the message arrived via Telegram forwarding (any API era)."""
    return any(
        getattr(message, attr, None)
        for attr in ("forward_origin", "forward_from", "forward_from_chat", "forward_date", "forward_sender_name")
    )


def forwarded_channel_origin(message: Any) -> Optional[tuple]:
    """(channel username, channel message_id) when forwarded from a channel.

    Fariss (2026-12-21) cannot add the bot as a channel admin, so the
    ordered channel import also runs on posts he forwards to the bot:
    Telegram stamps the origin channel + original message_id on every
    forwarded channel post (forward_origin in Bot API 7+, the legacy
    forward_from_chat/forward_from_message_id pair before that).
    """
    origin = getattr(message, "forward_origin", None)
    if origin is not None:
        chat = getattr(origin, "chat", None)
        username = str(getattr(chat, "username", "") or "")
        if username:
            return username, int(getattr(origin, "message_id", 0) or 0)
    chat = getattr(message, "forward_from_chat", None)
    if chat is not None:
        username = str(getattr(chat, "username", "") or "")
        if username:
            return username, int(getattr(message, "forward_from_message_id", 0) or 0)
    return None


def media_unique_id(message: Any) -> str:
    """Stable Telegram file_unique_id of the message media ('' if none)."""
    for attr, _item_type in MEDIA_FIELDS:
        media = getattr(message, attr, None)
        if not media:
            continue
        if attr == "photo":
            photo = media[-1] if isinstance(media, (list, tuple)) else media
            unique = getattr(photo, "file_unique_id", None)
        else:
            unique = getattr(media, "file_unique_id", None)
        if unique:
            return str(unique)
    return ""


def extract_payload(message: Any, name: str, user_id: int) -> Optional[Dict[str, Any]]:
    item: Dict[str, Any] = {
        "id": new_item_id(),
        "name": name,
        "added_by": int(user_id),
        "added_at": now_iso(),
        "downloads": 0,
    }
    caption = message_caption(message)
    if caption:
        item["caption"] = caption

    for attr, item_type in MEDIA_FIELDS:
        media = getattr(message, attr, None)
        if not media:
            continue
        if attr == "photo":
            photo = media[-1] if isinstance(media, (list, tuple)) else media
            file_id = getattr(photo, "file_id", None)
        else:
            file_id = getattr(media, "file_id", None)
        if file_id:
            item.update({"type": item_type, "file_id": str(file_id)})
            unique_id = media_unique_id(message)
            if unique_id:
                item["file_unique_id"] = unique_id
            return item

    text = message_text(message)
    if text:
        if URL_RE.match(text):
            item.update({"type": "link", "url": text})
        else:
            item.update({"type": "text", "text": text})
        return item
    return None


def bulk_item_name(message: Any, fallback_index: int) -> str:
    document = getattr(message, "document", None)
    file_name = getattr(document, "file_name", None) if document else None
    if file_name:
        return clean_name(Path(str(file_name)).stem) if Path(str(file_name)).stem else f"ملف {fallback_index}"
    caption = message_caption(message)
    if caption:
        try:
            return clean_name(caption.splitlines()[0][:80])
        except ValueError:
            pass
    text = message_text(message)
    if text and URL_RE.match(text):
        return f"رابط {fallback_index}"
    return f"ملف {fallback_index}"


def retry_after_seconds(exc: Exception) -> Optional[float]:
    """Extract Telegram's retry_after (429) from an API exception, if any."""
    candidates = [
        getattr(exc, "result_json", None),
        getattr(getattr(exc, "result", None), "json", None),
    ]
    for candidate in candidates:
        try:
            payload = candidate() if callable(candidate) else candidate
            if isinstance(payload, dict):
                params = payload.get("parameters") or {}
                if params.get("retry_after") is not None:
                    return float(params["retry_after"])
        except Exception:
            continue
    match = re.search(r"retry after (\d+)", str(exc), re.IGNORECASE)
    return float(match.group(1)) if match else None


class SendQueue:
    """Priority send queue pacing Telegram API calls under its rate limits.

    Telegram allows roughly 30 messages/second globally for a bot. A single
    worker drains a priority heap (interactive replies first, broadcasts
    last) at a safe sustained rate, retrying 429s after retry_after, so a
    burst of 1,000 students degrades into a short queue instead of errors
    or dropped updates. Handlers only enqueue, so they return instantly.
    """

    PRIORITY_INTERACTIVE = 0
    PRIORITY_BROADCAST = 5

    def __init__(
        self,
        rate_per_sec: float = SEND_RATE_PER_SEC,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        import concurrent.futures
        import heapq

        self._heapq = heapq
        self._futures = concurrent.futures
        self.rate = max(1.0, float(rate_per_sec))
        self.sleep = sleep
        self.clock = clock
        self._heap: List[Tuple[int, int, Callable[[], Any], Any]] = []
        self._seq = 0
        self._cond = threading.Condition()
        self._stopped = False
        self._last_send_at = 0.0
        self._worker = threading.Thread(target=self._run, name="apex-send-queue", daemon=True)
        self._worker.start()

    def submit(self, fn: Callable[[], Any], priority: int = PRIORITY_INTERACTIVE):
        future = self._futures.Future()
        with self._cond:
            self._seq += 1
            self._heapq.heappush(self._heap, (int(priority), self._seq, fn, future))
            self._cond.notify()
        return future

    def qsize(self) -> int:
        with self._cond:
            return len(self._heap)

    def stop(self) -> None:
        with self._cond:
            self._stopped = True
            self._cond.notify()

    def _pace(self) -> None:
        interval = 1.0 / self.rate
        now = self.clock()
        wait = self._last_send_at + interval - now
        if wait > 0:
            self.sleep(wait)
        self._last_send_at = self.clock()

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._heap and not self._stopped:
                    self._cond.wait(timeout=1.0)
                if self._stopped and not self._heap:
                    return
                _priority, _seq, fn, future = self._heapq.heappop(self._heap)
            if future.cancelled():
                continue
            result = None
            error: Optional[Exception] = None
            for _attempt in range(4):
                self._pace()
                try:
                    result = fn()
                    error = None
                    break
                except Exception as exc:  # noqa: BLE001 - delivered to future
                    error = exc
                    wait = retry_after_seconds(exc)
                    if wait is None:
                        break
                    self.sleep(min(wait, 60))
            if error is not None:
                if not future.done():
                    future.set_exception(error)
            elif not future.done():
                future.set_result(result)


class RateLimiter:
    """Simple per-user sliding-window limiter (admins are exempt upstream)."""

    def __init__(self, limit: int = RATE_LIMIT_MESSAGES, window: float = RATE_LIMIT_WINDOW, clock: Callable[[], float] = time.monotonic):
        self.limit = limit
        self.window = window
        self.clock = clock
        self.hits: Dict[int, List[float]] = {}
        self.last_warning: Dict[int, float] = {}

    def allow(self, user_id: int) -> bool:
        now = self.clock()
        bucket = [t for t in self.hits.get(int(user_id), []) if now - t < self.window]
        if len(bucket) >= self.limit:
            self.hits[int(user_id)] = bucket
            return False
        bucket.append(now)
        self.hits[int(user_id)] = bucket
        return True

    def should_warn(self, user_id: int) -> bool:
        now = self.clock()
        if now - self.last_warning.get(int(user_id), -self.window) >= self.window:
            self.last_warning[int(user_id)] = now
            return True
        return False


class BotService:
    """All bot behaviour, separated from TeleBot so it can be unit-tested."""

    def __init__(
        self,
        bot: Any,
        store: DataStore,
        sleep: Callable[[float], None] = time.sleep,
        rate_limiter: Optional[RateLimiter] = None,
        send_queue: Optional[SendQueue] = None,
        batch_debounce: Optional[float] = BATCH_DEBOUNCE_SECONDS,
    ):
        self.bot = bot
        self.store = store
        self.sleep = sleep
        self.rate_limiter = rate_limiter or RateLimiter()
        self.send_queue = send_queue
        self.batch_debounce = batch_debounce
        # Serializes state mutations across handler threads; handlers are
        # in-memory dict work plus enqueued sends, so this stays fast.
        self._lock = threading.RLock()
        self._batch_timers: Dict[int, threading.Timer] = {}

    # ---------- entry points ----------
    def handle_message(self, message: Any) -> None:
        with self._lock:
            try:
                self._handle_message(message)
            except Exception:
                logger.exception("Unhandled error while processing a Telegram message")
                try:
                    data = self.store.load()
                    path = self.store.get_path(data, int(message.chat.id))
                    self._send(
                        int(message.chat.id),
                        "⚠️ حدث خطأ غير متوقع، لكن البوت ما زال يعمل. جرّب مرة أخرى أو اضغط 🏠 الرئيسية.",
                        self.keyboard(int(message.from_user.id), path, data),
                    )
                except Exception:
                    logger.exception("Could not send the fallback error message")

    def handle_callback(self, call: Any) -> None:
        with self._lock:
            try:
                self._handle_callback(call)
            except Exception:
                logger.exception("Unhandled error while processing a callback query")
                self._answer_callback(call, "⚠️ حدث خطأ، جرّب مرة أخرى.")

    def handle_channel_post(self, message: Any) -> None:
        """Capture new official-channel posts in order (ordered import).

        Telegram only delivers channel_post updates when the bot is a
        channel admin, and only for posts made after that. Each post is
        filed into CHANNEL_SECTION preserving posting order (deduplicated
        by channel message_id), silently — Fariss asked for no per-post
        notification naming the content; he moves items into their
        year/semester/subject with the move tool when he chooses.
        """
        with self._lock:
            try:
                self._handle_channel_post(message)
            except Exception:
                logger.exception("Unhandled error while processing a channel post")

    def _handle_channel_post(self, message: Any) -> None:
        chat = getattr(message, "chat", None)
        username = str(getattr(chat, "username", "") or "")
        if username.casefold() != CHANNEL_USERNAME.casefold():
            return
        message_id = int(getattr(message, "message_id", 0) or 0)
        data = self.store.load()
        self._file_channel_post(data, message, message_id)
        self.store.save(data)
        # Fariss (2026-12-21): file new channel content into its section
        # silently — no admin notification naming the content.

    def _file_channel_post(self, data: Dict[str, Any], message: Any, message_id: int) -> bool:
        """File one official-channel post into CHANNEL_SECTION, in order.

        Shared by the admin channel_post path and by posts Fariss
        forwards to the bot (he has no channel-admin rights, 2026-12-21).
        Returns True when the post was newly filed.
        """
        seen = data.setdefault("channel_seen", [])
        if message_id and message_id in seen:
            return False
        name = bulk_item_name(message, message_id or 1)
        item = extract_payload(message, name, PRIMARY_ADMIN_ID)
        if item is None:
            return False
        item["channel_message_id"] = message_id
        item["channel_url"] = f"{CHANNEL_URL}/{message_id}" if message_id else CHANNEL_URL
        if CHANNEL_SECTION not in data["structure"]:
            self.store.add_section(data, [], CHANNEL_SECTION)
            node = self.store.get_node(data, [CHANNEL_SECTION])
            if node is not None:
                node["desc"] = CHANNEL_DESC
        added, _skipped = self.store.add_batch(data, [CHANNEL_SECTION], [item])
        if message_id:
            seen.append(message_id)
        if added:
            # Buttons mirror the channel's posting order exactly, even
            # if a post arrives out of sequence.
            node = self.store.get_node(data, [CHANNEL_SECTION])
            if node is not None:
                node["items"].sort(
                    key=lambda it: int(it.get("channel_message_id") or 0)
                )
                self.store.renumber_items(node)
        return bool(added)

    def _handle_message(self, message: Any) -> None:
        data = self.store.load()
        record = self.store.register_user(data, message)
        chat_id = int(message.chat.id)
        user_id = int(message.from_user.id)
        text = message_text(message)
        path = self.store.get_path(data, chat_id)
        is_admin = self.store.is_admin(data, user_id)

        if not is_admin and not self.rate_limiter.allow(user_id):
            self.store.save(data)
            if self.rate_limiter.should_warn(user_id):
                self._send(chat_id, "⏳ أنت ترسل بسرعة كبيرة. انتظر قليلًا ثم تابع.", self.keyboard(user_id, path, data))
            return
        if record.get("banned") and not is_admin:
            self.store.save(data)
            self._send(chat_id, "🚫 تم حظر حسابك من استخدام البوت. تواصل مع إدارة الدفعة إن كان هذا خطأ.")
            return

        pending = data.get("pending", {}).get(str(chat_id))
        if pending:
            if text in {BTN_CANCEL, BTN_HOME}:
                self._clear_pending(data, chat_id)
                self.store.set_path(data, chat_id, [])
                self.store.save(data)
                self._send_home(chat_id, user_id, data, [], "تم الإلغاء.")
                return
            self._handle_pending(message, data, pending)
            return

        # Forwarded content starts (or continues) an admin batch add.
        if is_forwarded(message) and self._has_payload(message):
            if is_admin:
                origin = forwarded_channel_origin(message)
                if origin and origin[0].casefold() == CHANNEL_USERNAME.casefold():
                    # Official-channel post forwarded by Fariss (he has no
                    # channel-admin rights): file it into the channel
                    # section in posting order, exactly like the admin
                    # channel_post path. Confirmation names no content.
                    added = self._file_channel_post(data, message, origin[1])
                    self.store.save(data)
                    note = ("✅ اتحفظ في قسم القناة بترتيب نشره." if added
                            else "ℹ️ المنشور ده محفوظ أصلًا في قسم القناة.")
                    self._send(chat_id, note, self.keyboard(user_id, path, data))
                    return
                self._batch_add_message(message, data, path)
            else:
                self.store.save(data)
                self._send(
                    chat_id,
                    "📥 إضافة المحتوى بالتوجيه للمشرفين فقط. لو عندك ملف مهم، أرسله لمشرف الدفعة.",
                    self.keyboard(user_id, path, data),
                )
            return

        if text.startswith("/start"):
            self.store.set_path(data, chat_id, [])
            self.store.save(data)
            start_text = str(data["settings"]["start_msg"])
            if CHANNEL_URL not in start_text:
                start_text = f"{start_text}\n\n📢 قناة المحاضرات الرسمية: {CHANNEL_URL}"
            self._send_home(chat_id, user_id, data, [], start_text)
            pinned = str(data["settings"].get("pinned") or "").strip()
            if pinned:
                self._send(chat_id, f"📌 إعلان مثبت:\n{pinned}")
            return
        if text.startswith("/help") or text == BTN_HELP:
            self.store.save(data)
            self._send(chat_id, self.help_text(is_admin), self.keyboard(user_id, path, data))
            return
        if text.startswith("/search"):
            query = text[len("/search"):].strip()
            self.store.save(data)
            if query:
                self._send_search_results(chat_id, user_id, data, query)
            else:
                self._start_search(data, chat_id, user_id, path)
            return
        if text.startswith("/admin") or text == BTN_ADMIN:
            self.store.save(data)
            self._admin_menu(chat_id, user_id, data, path)
            return

        if text == BTN_HOME:
            self.store.set_path(data, chat_id, [])
            self.store.save(data)
            self._send_home(chat_id, user_id, data, [])
            return
        if text == BTN_BACK:
            new_path = path[:-1]
            self.store.set_path(data, chat_id, new_path)
            self.store.save(data)
            self._send_home(chat_id, user_id, data, new_path)
            return
        if text == BTN_REFRESH:
            self.store.save(data)
            self._send_home(chat_id, user_id, data, path, "🔄 تم تحديث القائمة.")
            return
        if text in {BTN_NEXT_PAGE, BTN_PREV_PAGE}:
            page = self.store.get_page(data, chat_id)
            self.store.set_page(data, chat_id, page + (1 if text == BTN_NEXT_PAGE else -1))
            self.store.save(data)
            self._send_home(chat_id, user_id, data, path)
            return
        if text == BTN_SEARCH:
            self._start_search(data, chat_id, user_id, path)
            return
        if text == BTN_FAVORITES:
            self.store.save(data)
            self._send_favorites(chat_id, user_id, data)
            return
        if text == BTN_RECENT:
            self.store.save(data)
            self._send_item_list(chat_id, data, self._recent_items(data), "🕘 أحدث المحتويات المضافة:")
            return
        if text == BTN_TOP:
            self.store.save(data)
            self._send_item_list(chat_id, data, self._top_items(data), "🔥 الأكثر تحميلًا:")
            return
        if text == BTN_HISTORY:
            self.store.save(data)
            self._send_history(chat_id, user_id, data)
            return
        if text == BTN_CHANNEL or text.startswith("/channel"):
            self.store.save(data)
            self._send_channel_info(chat_id, user_id, data, path)
            return
        if text == BTN_MAP or text.startswith("/map"):
            self.store.save(data)
            self._send_tree_map(chat_id, data, page=0)
            return

        if text in {BTN_EDIT_MODE, BTN_EDIT_DONE}:
            if not is_admin:
                self.store.save(data)
                self._send(chat_id, "⛔ وضع التحرير للمشرفين فقط.", self.keyboard(user_id, path, data))
                return
            turning_on = text == BTN_EDIT_MODE
            self._set_edit_mode(data, chat_id, turning_on)
            self.store.save(data)
            if turning_on:
                self._send_home(
                    chat_id, user_id, data, path,
                    "✏️ وضع التحرير اشتغل: تحت كل قائمة حتلقى لوحة تحرير — اضغط اسم أي زر "
                    "عشان تظهر قائمته (تغيير اسم، نقل، نسخ، حذف، إضافة محتوى)، وحرّكه "
                    "للترتيب بـ ⬆️⬇️ أو 🎯 نقل لموضع. تيليجرام ما بدعم سحب الأزرار "
                    "بالإصبع، فالتحريك بالأزرار واللوحة بتتحدث مكانها طوالي.",
                )
            else:
                self._send_home(chat_id, user_id, data, path, "✅ انتهى وضع التحرير.")
            return

        if text in {
            BTN_ADD_SECTION, BTN_ADD_CONTENT, BTN_BULK, BTN_BATCH, BTN_COMMENT,
            BTN_STATS, BTN_BROADCAST,
            BTN_SCHEDULE, BTN_DELETE, BTN_RENAME, BTN_MOVE, BTN_COPY, BTN_REORDER,
            BTN_DESC, BTN_EDIT_START, BTN_PIN, BTN_USERS, BTN_BAN, BTN_BACKUP,
            BTN_RESTORE, BTN_ADMINS, BTN_CHECK_TREE,
        }:
            self._handle_admin_button(message, data, text, path)
            return

        node = self.store.get_node(data, path)
        if node is None:
            self.store.set_path(data, chat_id, [])
            self.store.save(data)
            self._send_home(chat_id, user_id, data, [], "تمت إعادة ضبط المسار لأن القسم لم يعد موجودًا.")
            return

        if text and text in node.get("sub", {}):
            new_path = path + [text]
            self.store.set_path(data, chat_id, new_path)
            self.store.save(data)
            self._send_home(chat_id, user_id, data, new_path)
            return

        item = self.store.find_item(node, text) if text else None
        if item is not None:
            # Fariss (2026-12-21): pressing the item button shows the
            # content itself immediately — no intermediate card and no
            # download button to press.
            self._deliver_item(chat_id, user_id, data, path, item)
            return

        self.store.save(data)
        if text:
            self._send(
                chat_id,
                "لم أفهم هذا الاختيار. اختر من الأزرار، أو استخدم 🔍 بحث، أو اضغط 🏠 الرئيسية.",
                self.keyboard(user_id, path, data),
            )
        else:
            self._send(
                chat_id,
                "أرسل اختيارًا من الأزرار. لو كنت مشرفًا وتضيف محتوى، ابدأ من 📥 إضافة محتوى.",
                self.keyboard(user_id, path, data),
            )

    def _handle_callback(self, call: Any) -> None:
        data = self.store.load()
        user_id = int(call.from_user.id)
        chat_id = int(call.message.chat.id)
        payload = str(getattr(call, "data", "") or "")
        record = data.get("users", {}).get(str(user_id), {})
        if record.get("banned") and not self.store.is_admin(data, user_id):
            self._answer_callback(call, "🚫 حسابك محظور من البوت.")
            return

        if payload.startswith("dl:"):
            found = self.store.find_item_by_id(data, payload[3:])
            if not found:
                self._answer_callback(call, "⚠️ هذا المحتوى لم يعد موجودًا.")
                return
            path, item = found
            self._answer_callback(call, "⬇️ جارٍ الإرسال...")
            markup = self._item_actions_markup(user_id, data, item)
            if self.send_content(chat_id, item, markup=markup):
                self.store.record_download(data, user_id, path, item)
                self.store.save(data)
            return
        if payload.startswith("map:"):
            try:
                page = int(payload[4:])
            except Exception:
                page = 0
            self._answer_callback(call)
            self._send_tree_map(chat_id, data, page=page, edit_message_id=int(call.message.message_id))
            return
        if payload.startswith("fav:"):
            item_id = payload[4:]
            found = self.store.find_item_by_id(data, item_id)
            if not found:
                self._answer_callback(call, "⚠️ هذا المحتوى لم يعد موجودًا.")
                return
            path, item = found
            now_favorite = self.store.toggle_favorite(data, user_id, item_id)
            self.store.save(data)
            self._answer_callback(call, "⭐ أُضيف إلى المفضلة." if now_favorite else "أُزيل من المفضلة.")
            self._refresh_item_card(call, user_id, data, path, item)
            return
        if payload.startswith("ed:"):
            self._handle_edit_callback(call, data, payload)
            return
        if payload.startswith("bt:"):
            self._handle_batch_callback(call, data, payload)
            return
        if payload.startswith("cmt:"):
            if not self.store.is_admin(data, user_id):
                self._answer_callback(call, "⛔ التعليقات للمشرفين فقط.")
                return
            found = self.store.find_item_by_id(data, payload[4:])
            if not found:
                self._answer_callback(call, "⚠️ هذا المحتوى لم يعد موجودًا.")
                return
            path, item = found
            self._answer_callback(call)
            self._start_comment_edit(chat_id, user_id, data, path, item)
            return
        self._answer_callback(call, "⚠️ إجراء غير معروف.")

    def _answer_callback(self, call: Any, text: str = "") -> None:
        try:
            self.bot.answer_callback_query(call.id, text=text or None)
        except TypeError:
            self.bot.answer_callback_query(call.id, text)
        except Exception:
            logger.exception("answer_callback_query failed")

    # ---------- keyboards / sending ----------
    def keyboard(
        self,
        user_id: int,
        path: List[str],
        data: Dict[str, Any],
        mode: str = "browse",
        entries: Optional[List[str]] = None,
    ) -> Any:
        markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
        is_admin = self.store.is_admin(data, user_id)

        if mode == "cancel":
            markup.add(types.KeyboardButton(BTN_CANCEL), types.KeyboardButton(BTN_HOME))
            return markup
        if mode == "confirm_delete":
            markup.add(types.KeyboardButton(BTN_CONFIRM_DELETE), types.KeyboardButton(BTN_CANCEL))
            markup.add(types.KeyboardButton(BTN_HOME))
            return markup
        if mode in {"select", "delete"}:
            for name in entries or []:
                markup.add(types.KeyboardButton(name))
            markup.add(types.KeyboardButton(BTN_CANCEL), types.KeyboardButton(BTN_HOME))
            return markup
        if mode == "dest":
            for name in entries or []:
                markup.add(types.KeyboardButton(name))
            markup.add(types.KeyboardButton(BTN_CANCEL), types.KeyboardButton(BTN_HOME))
            return markup
        if mode == "reorder":
            markup.add(types.KeyboardButton(BTN_UP), types.KeyboardButton(BTN_DOWN))
            markup.add(types.KeyboardButton(BTN_TO_POS))
            markup.add(types.KeyboardButton(BTN_DONE), types.KeyboardButton(BTN_CANCEL))
            return markup
        if mode == "reorder_select":
            for name in entries or []:
                markup.add(types.KeyboardButton(name))
            markup.add(types.KeyboardButton(BTN_SORT_ALPHA))
            markup.add(types.KeyboardButton(BTN_CANCEL), types.KeyboardButton(BTN_HOME))
            return markup
        if mode == "bulk":
            markup.add(types.KeyboardButton(BTN_DONE), types.KeyboardButton(BTN_CANCEL))
            return markup
        if mode == "admins":
            markup.add(types.KeyboardButton(BTN_ADD_ADMIN), types.KeyboardButton(BTN_REMOVE_ADMIN))
            markup.add(types.KeyboardButton(BTN_LIST_ADMINS), types.KeyboardButton(BTN_CANCEL))
            markup.add(types.KeyboardButton(BTN_HOME))
            return markup
        if mode == "admin":
            markup.add(types.KeyboardButton(BTN_STATS), types.KeyboardButton(BTN_USERS))
            markup.add(types.KeyboardButton(BTN_ADD_SECTION), types.KeyboardButton(BTN_ADD_CONTENT))
            markup.add(types.KeyboardButton(BTN_BATCH), types.KeyboardButton(BTN_BULK))
            markup.add(types.KeyboardButton(BTN_COMMENT), types.KeyboardButton(BTN_DELETE))
            markup.add(types.KeyboardButton(BTN_RENAME), types.KeyboardButton(BTN_MOVE))
            markup.add(types.KeyboardButton(BTN_COPY), types.KeyboardButton(BTN_EDIT_MODE))
            markup.add(types.KeyboardButton(BTN_REORDER), types.KeyboardButton(BTN_DESC))
            markup.add(types.KeyboardButton(BTN_BROADCAST), types.KeyboardButton(BTN_SCHEDULE))
            markup.add(types.KeyboardButton(BTN_EDIT_START), types.KeyboardButton(BTN_PIN))
            markup.add(types.KeyboardButton(BTN_BAN), types.KeyboardButton(BTN_ADMINS))
            markup.add(types.KeyboardButton(BTN_BACKUP), types.KeyboardButton(BTN_RESTORE))
            markup.add(types.KeyboardButton(BTN_MAP), types.KeyboardButton(BTN_CHECK_TREE))
            markup.add(types.KeyboardButton(BTN_HOME))
            return markup

        node = self.store.get_node(data, path) or {"sub": {}, "items": []}
        entries_all = list(node.get("sub", {}).keys()) + [str(i["name"]) for i in node.get("items", [])]
        if not path:
            # Fariss (2026-12-21 «امسح الزر في محل القناة»): no channel
            # button in the main menu — the channel indexes are
            # arranged inside the years; the channel section is only
            # the new-posts inbox, reached via BTN_CHANNEL (admin).
            entries_all = [name for name in entries_all if name != CHANNEL_SECTION]
        page = self.store.get_page(data, self._chat_id_for_page(data, user_id))
        max_page = max(0, (len(entries_all) - 1) // PAGE_SIZE) if entries_all else 0
        page = min(page, max_page)
        for name in entries_all[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
            markup.add(types.KeyboardButton(name))

        nav: List[Any] = []
        if path:
            nav.extend([types.KeyboardButton(BTN_BACK), types.KeyboardButton(BTN_HOME)])
        nav.extend([types.KeyboardButton(BTN_REFRESH), types.KeyboardButton(BTN_HELP)])
        markup.add(*nav)
        if max_page > 0:
            page_nav: List[Any] = []
            if page > 0:
                page_nav.append(types.KeyboardButton(BTN_PREV_PAGE))
            if page < max_page:
                page_nav.append(types.KeyboardButton(BTN_NEXT_PAGE))
            if page_nav:
                markup.add(*page_nav)
        markup.add(types.KeyboardButton(BTN_SEARCH), types.KeyboardButton(BTN_FAVORITES))
        markup.add(types.KeyboardButton(BTN_RECENT), types.KeyboardButton(BTN_TOP))
        markup.add(types.KeyboardButton(BTN_HISTORY), types.KeyboardButton(BTN_MAP))
        markup.add(types.KeyboardButton(BTN_CHANNEL))

        if is_admin:
            markup.add(types.KeyboardButton(BTN_ADD_SECTION), types.KeyboardButton(BTN_ADD_CONTENT))
            editing = bool(data.get("edit_mode", {}).get(str(self._chat_id_for_page(data, user_id))))
            markup.add(
                types.KeyboardButton(BTN_EDIT_DONE if editing else BTN_EDIT_MODE),
                types.KeyboardButton(BTN_ADMIN),
            )
        return markup

    def _chat_id_for_page(self, data: Dict[str, Any], user_id: int) -> int:
        record = data.get("users", {}).get(str(int(user_id)), {})
        return int(record.get("last_chat_id") or user_id)

    def _send(self, chat_id: int, text: str, markup: Any = None, **kwargs: Any) -> Any:
        if self.send_queue is not None:
            self.send_queue.submit(
                lambda: self.bot.send_message(chat_id, text, reply_markup=markup, **kwargs),
                priority=SendQueue.PRIORITY_INTERACTIVE,
            )
            return SimpleNamespaceShim(message_id=None, chat_id=chat_id)
        return self.bot.send_message(chat_id, text, reply_markup=markup, **kwargs)

    def _edit(self, text: str, chat_id: int, message_id: int, markup: Any = None) -> None:
        def do_edit() -> None:
            self.bot.edit_message_text(text, chat_id=chat_id, message_id=message_id, reply_markup=markup)

        if self.send_queue is not None:
            self.send_queue.submit(do_edit, priority=SendQueue.PRIORITY_INTERACTIVE)
            return
        try:
            do_edit()
        except Exception:
            logger.exception("Could not edit message %s", message_id)

    def _send_home(
        self,
        chat_id: int,
        user_id: int,
        data: Dict[str, Any],
        path: List[str],
        text: Optional[str] = None,
    ) -> None:
        node = self.store.get_node(data, path) or {"sub": {}, "items": []}
        if text is None:
            breadcrumb = " › ".join(["🏠 الرئيسية"] + list(path))
            lines = [f"📍 {breadcrumb}"]
            desc = str(node.get("desc") or "").strip()
            if desc:
                lines.append(desc)
            folders = node.get("sub", {})
            if not path:
                # Main menu lists the years only; the channel section
                # button was removed (Fariss, 2026-12-21).
                folders = {name: child for name, child in folders.items()
                           if name != CHANNEL_SECTION}
            items = node.get("items", [])
            if not folders and not items:
                lines.append("\nلا يوجد محتوى هنا بعد.")
                if self.store.is_admin(data, user_id):
                    lines.append("استخدم ➕ إضافة قسم أو 📥 إضافة محتوى للبدء.")
            else:
                if folders:
                    lines.append("\n📁 الأقسام:")
                    for name, child in list(folders.items())[:15]:
                        child_sections, child_items = self.store.subtree_counts(child)
                        lines.append(f"• {name} ({child_sections} قسم فرعي، {child_items} محتوى)")
                if items:
                    lines.append(f"\n📄 المحتويات هنا: {len(items)}")
                    for position, item in enumerate(items[:15], start=1):
                        marker = " 💬" if str(item.get("comment") or "").strip() else ""
                        lines.append(f"{position}. {item.get('name')}{marker}")
                    if len(items) > 15:
                        lines.append(f"... و{len(items) - 15} عنصر آخر في الأزرار")
                lines.append("\nاختر من الأزرار:")
            text = "\n".join(lines)
        self._send(chat_id, text, self.keyboard(user_id, path, data))
        if self._edit_mode_on(data, chat_id) and self.store.is_admin(data, user_id):
            self._send_edit_panel(chat_id, user_id, data, path)

    def _send_channel_info(self, chat_id: int, user_id: int, data: Dict[str, Any], path: List[str]) -> None:
        """Channel button: channel card + the arranged main menu.

        Fariss (2026-12-21 «رتب ازرار القائمة الرئيسية حسب الترتيب
        وامسح الزر في محل القناة»): the channel's indexes (semesters
        2 and 3) are arranged inside the years in the main menu, and
        the separate channel section button is gone. Students get the
        channel card and land on the main menu; the admin lands in
        the channel inbox (newly captured posts awaiting filing).
        """
        channel = data["settings"].get("channel") or {}
        url = str(channel.get("url") or CHANNEL_URL)
        desc = str(channel.get("desc") or CHANNEL_DESC)
        markup = types.InlineKeyboardMarkup(row_width=1)
        markup.add(types.InlineKeyboardButton("📢 فتح قناة المحاضرات", url=url))
        node = self.store.get_node(data, [CHANNEL_SECTION], create=True)
        _sections, inbox_count = self.store.subtree_counts(node) if node else (0, 0)
        text = (
            f"📢 قناة المحاضرات الرسمية — {CHANNEL_TITLE}\n\n"
            f"{desc}\n\n"
            f"🔗 {url}\n"
            "📚 محتوى القناة مرتب داخل المكتبة بنفس أسماء فهارس القناة وترتيبها: "
            "السنة الأولى › السمستر الثاني، والسنة الثانية › السمستر الثالث 👇"
        )
        self._send(chat_id, text, markup)
        if self.store.is_admin(data, user_id):
            channel_path = self.store.set_path(data, chat_id, [CHANNEL_SECTION])
            self.store.save(data)
            self._send_home(
                chat_id, user_id, data, channel_path,
                f"📥 منشورات القناة الجديدة المحفوظة بالترتيب: {inbox_count}\n"
                "انقل كل منشور لمكانه في السنة والسمستر والمادة بأداة النقل.")
            return
        root_path = self.store.set_path(data, chat_id, [])
        self.store.save(data)
        self._send_home(chat_id, user_id, data, root_path)

    def _item_actions_markup(self, user_id: int, data: Dict[str, Any], item: Dict[str, Any]) -> Any:
        """Optional actions attached to the delivered content itself.

        There is deliberately no download button: the content is already
        on screen (Fariss, 2026-12-21). Favorite/share (and the admin
        comment button) ride on the content message.
        """
        item_id = str(item.get("id"))
        favorites = data.get("users", {}).get(str(int(user_id)), {}).get("favorites", [])
        is_favorite = item_id in favorites
        markup = types.InlineKeyboardMarkup(row_width=2)
        markup.add(
            types.InlineKeyboardButton("💔 إزالة من المفضلة" if is_favorite else "⭐ مفضلة", callback_data=f"fav:{item_id}"),
            types.InlineKeyboardButton("🔗 مشاركة", switch_inline_query=str(item.get("name") or "")),
        )
        if self.store.is_admin(data, user_id):
            markup.add(
                types.InlineKeyboardButton("💬 تعليق", callback_data=f"cmt:{item_id}"),
                types.InlineKeyboardButton("✏️ تحرير", callback_data=f"ed:item:{item_id}"),
            )
        return markup

    def _deliver_item(self, chat_id: int, user_id: int, data: Dict[str, Any], path: List[str], item: Dict[str, Any]) -> None:
        """Send the content itself at once and count the delivery."""
        markup = self._item_actions_markup(user_id, data, item)
        if self.send_content(chat_id, item, markup=markup):
            self.store.record_download(data, user_id, path, item)
        self.store.save(data)

    def _refresh_item_card(self, call: Any, user_id: int, data: Dict[str, Any], path: List[str], item: Dict[str, Any]) -> None:
        """Flip the favorite label on the delivered content message."""
        markup = self._item_actions_markup(user_id, data, item)
        edit_markup = getattr(self.bot, "edit_message_reply_markup", None)
        if edit_markup is None:
            return
        try:
            edit_markup(
                chat_id=int(call.message.chat.id),
                message_id=int(call.message.message_id),
                reply_markup=markup,
            )
        except Exception:
            logger.exception("Could not refresh item actions markup")

    # ---------- edit mode (press an entry -> its action menu) ----------

    @staticmethod
    def _edit_mode_on(data: Dict[str, Any], chat_id: int) -> bool:
        return bool(data.get("edit_mode", {}).get(str(int(chat_id))))

    def _set_edit_mode(self, data: Dict[str, Any], chat_id: int, on: bool) -> None:
        data.setdefault("edit_mode", {})[str(int(chat_id))] = bool(on)

    def _edit_entries(self, data: Dict[str, Any], path: List[str]) -> List[Tuple[str, str]]:
        """(name, kind) rows the edit panel shows for this folder."""
        node = self.store.get_node(data, path) or {"sub": {}, "items": []}
        entries: List[Tuple[str, str]] = []
        for name in node.get("sub", {}).keys():
            if not path and name == CHANNEL_SECTION:
                continue  # reached via the channel button, as in browse
            entries.append((str(name), "قسم"))
        for item in node.get("items", []):
            entries.append((str(item.get("name")), "محتوى"))
        return entries

    def _edit_panel_text(self, data: Dict[str, Any], path: List[str]) -> str:
        entries = self._edit_entries(data, path)
        label = self._path_label(path)
        lines = [
            f"✏️ وضع التحرير — {label}",
            "اضغط اسم أي زر عشان تظهر ليك قائمته: تغيير الاسم، نقل، نسخ، حذف، إضافة محتوى.",
            "وللترتيب: ⬆️⬇️ جنب الاسم بيحرّكه خطوة، والقائمة فيها 🎯 نقل لموضع برقمه.",
        ]
        if not entries:
            lines.append("\nلا توجد عناصر هنا بعد — أضف قسمًا أو محتوى من الأزرار تحت.")
        else:
            lines.append("")
            for index, (name, kind) in enumerate(entries, start=1):
                icon = "📁" if kind == "قسم" else "📄"
                lines.append(f"{index}. {icon} {name}")
        return "\n".join(lines)

    def _edit_panel_markup(self, data: Dict[str, Any], path: List[str]) -> Any:
        entries = self._edit_entries(data, path)
        markup = types.InlineKeyboardMarkup(row_width=3)
        for index, (name, kind) in enumerate(entries):
            icon = "📁" if kind == "قسم" else "📄"
            markup.row(
                types.InlineKeyboardButton(f"{icon} {name}"[:60], callback_data=f"ed:open:{index}"),
                types.InlineKeyboardButton("⬆️", callback_data=f"ed:up:{index}"),
                types.InlineKeyboardButton("⬇️", callback_data=f"ed:dn:{index}"),
            )
        markup.row(
            types.InlineKeyboardButton("➕ إضافة قسم", callback_data="ed:addsec"),
            types.InlineKeyboardButton("📥 إضافة محتوى", callback_data="ed:addcon"),
        )
        markup.row(types.InlineKeyboardButton("✅ إنهاء التحرير", callback_data="ed:off"))
        return markup

    def _send_edit_panel(
        self,
        chat_id: int,
        user_id: int,
        data: Dict[str, Any],
        path: List[str],
        edit_message_id: Optional[int] = None,
    ) -> None:
        text = self._edit_panel_text(data, path)
        markup = self._edit_panel_markup(data, path)
        if edit_message_id is not None:
            self._edit(text, chat_id, edit_message_id, markup)
            return
        self._send(chat_id, text, markup)

    def _edit_entry_menu_text(
        self, data: Dict[str, Any], path: List[str], name: str, kind: str
    ) -> str:
        position = self.store.entry_position(data, path, name)
        spot = ""
        if position is not None:
            _kind, pos, total = position
            group = "الأقسام" if kind == "قسم" else "المحتويات"
            spot = f"\nموضعه {pos} من {total} بين {group} هنا."
        icon = "📁" if kind == "قسم" else "📄"
        extra = ""
        if kind == "قسم":
            node = self.store.get_node(data, path + [name]) or {}
            sub_sections, sub_items = self.store.subtree_counts(node)
            extra = f"\nداخله: {sub_sections} قسم فرعي و{sub_items} محتوى."
        return (
            f"✏️ تحرير {kind}: {icon} {name}\n"
            f"المكان: {self._path_label(path)}{spot}{extra}\n\n"
            "اختار الإجراء:"
        )

    def _edit_entry_menu_markup(self, index: int, kind: str) -> Any:
        markup = types.InlineKeyboardMarkup(row_width=2)
        markup.row(
            types.InlineKeyboardButton("✏️ تغيير الاسم", callback_data=f"ed:ren:{index}"),
            types.InlineKeyboardButton("📦 نقل", callback_data=f"ed:mov:{index}"),
        )
        markup.row(
            types.InlineKeyboardButton("📄 نسخ", callback_data=f"ed:cpy:{index}"),
            types.InlineKeyboardButton("🗑️ حذف", callback_data=f"ed:del:{index}"),
        )
        if kind == "قسم":
            markup.row(
                types.InlineKeyboardButton("📥 إضافة محتوى داخله", callback_data=f"ed:add:{index}"),
                types.InlineKeyboardButton("➕ قسم فرعي داخله", callback_data=f"ed:addsub:{index}"),
            )
            markup.row(types.InlineKeyboardButton("📂 فتح القسم", callback_data=f"ed:go:{index}"))
        else:
            markup.row(
                types.InlineKeyboardButton("📥 إضافة محتوى هنا", callback_data=f"ed:add:{index}"),
            )
        markup.row(
            types.InlineKeyboardButton("⬆️ رفع", callback_data=f"ed:up:{index}"),
            types.InlineKeyboardButton("⬇️ خفض", callback_data=f"ed:dn:{index}"),
            types.InlineKeyboardButton("🎯 نقل لموضع", callback_data=f"ed:pos:{index}"),
        )
        markup.row(types.InlineKeyboardButton("↩️ رجوع للقائمة", callback_data="ed:back"))
        return markup

    def _show_edit_entry_menu(
        self,
        chat_id: int,
        user_id: int,
        data: Dict[str, Any],
        path: List[str],
        index: int,
        edit_message_id: Optional[int] = None,
    ) -> bool:
        entries = self._edit_entries(data, path)
        if index < 0 or index >= len(entries):
            return False
        name, kind = entries[index]
        text = self._edit_entry_menu_text(data, path, name, kind)
        markup = self._edit_entry_menu_markup(index, kind)
        if edit_message_id is not None:
            self._edit(text, chat_id, edit_message_id, markup)
        else:
            self._send(chat_id, text, markup)
        return True

    def _handle_edit_callback(self, call: Any, data: Dict[str, Any], payload: str) -> None:
        user_id = int(call.from_user.id)
        chat_id = int(call.message.chat.id)
        message_id = int(call.message.message_id)
        if not self.store.is_admin(data, user_id):
            self._answer_callback(call, "⛔ وضع التحرير للمشرفين فقط.")
            return
        path = self.store.get_path(data, chat_id)
        parts = payload.split(":")
        action = parts[1] if len(parts) > 1 else ""

        def resolve_index() -> Optional[int]:
            try:
                return int(parts[2])
            except Exception:
                return None

        if action == "item":
            found = self.store.find_item_by_id(data, parts[2] if len(parts) > 2 else "")
            if not found:
                self._answer_callback(call, "⚠️ هذا المحتوى لم يعد موجودًا.")
                return
            item_path, item = found
            self._set_edit_mode(data, chat_id, True)
            self.store.set_path(data, chat_id, item_path)
            self.store.save(data)
            self._answer_callback(call, "✏️ وضع التحرير")
            entries = self._edit_entries(data, item_path)
            index = next(
                (i for i, (n, _k) in enumerate(entries) if n == str(item.get("name"))),
                None,
            )
            if index is not None:
                self._show_edit_entry_menu(chat_id, user_id, data, item_path, index)
            return

        if action == "off":
            self._set_edit_mode(data, chat_id, False)
            self.store.save(data)
            self._answer_callback(call, "✅ انتهى وضع التحرير.")
            self._edit("✅ انتهى وضع التحرير.", chat_id, message_id)
            self._send_home(chat_id, user_id, data, path)
            return

        if action == "back":
            self._answer_callback(call)
            self._send_edit_panel(chat_id, user_id, data, path, edit_message_id=message_id)
            return

        if action in {"addsec", "addcon"}:
            self._answer_callback(call)
            if action == "addsec":
                self._set_pending(data, chat_id, {"action": "add_section", "path": path, "from_edit": True})
                prompt = "✏️ أرسل اسم القسم الجديد:"
            else:
                self._set_pending(data, chat_id, {"action": "add_content_name", "path": path, "from_edit": True})
                prompt = "✏️ أرسل اسم المحتوى أولًا:"
            self.store.save(data)
            self._send(chat_id, prompt, self.keyboard(user_id, path, data, mode="cancel"))
            return

        index = resolve_index()
        entries = self._edit_entries(data, path)
        if index is None or index < 0 or index >= len(entries):
            self._answer_callback(call, "⚠️ القائمة اتغيّرت — حدّثها من وضع التحرير.")
            self._send_edit_panel(chat_id, user_id, data, path, edit_message_id=message_id)
            return
        name, kind = entries[index]

        if action == "open":
            self._answer_callback(call)
            self._show_edit_entry_menu(chat_id, user_id, data, path, index, edit_message_id=message_id)
            return
        if action == "go" and kind == "قسم":
            new_path = self.store.set_path(data, chat_id, path + [name])
            self.store.save(data)
            self._answer_callback(call)
            self._send_home(chat_id, user_id, data, new_path)
            return
        if action in {"up", "dn"}:
            before = self.store.entry_position(data, path, name)
            spot = self.store.move_entry_by(data, path, name, -1 if action == "up" else 1)
            self.store.save(data)
            if before is not None and spot == before[1]:
                self._answer_callback(call, "ده آخر موضع في الاتجاه ده.")
            else:
                self._answer_callback(call, f"✅ «{name}» بقى موضعه {spot}.")
            self._send_edit_panel(chat_id, user_id, data, path, edit_message_id=message_id)
            return
        if action == "pos":
            position = self.store.entry_position(data, path, name)
            total = position[2] if position else 1
            self._set_pending(
                data, chat_id,
                {"action": "edit_position", "path": path, "name": name, "from_edit": True},
            )
            self.store.save(data)
            self._answer_callback(call)
            self._send(
                chat_id,
                f"🎯 أرسل رقم الموضع الجديد لـ «{name}» (من 1 إلى {total}):",
                self.keyboard(user_id, path, data, mode="cancel"),
            )
            return
        if action == "ren":
            self._set_pending(
                data, chat_id,
                {"action": "rename_name", "path": path, "name": name, "from_edit": True},
            )
            self.store.save(data)
            self._answer_callback(call)
            self._send(chat_id, f"✏️ أرسل الاسم الجديد لـ «{name}»:", self.keyboard(user_id, path, data, mode="cancel"))
            return
        if action in {"mov", "cpy"}:
            pending_action = "move_dest" if action == "mov" else "copy_dest"
            self._set_pending(
                data, chat_id,
                {"action": pending_action, "path": path, "name": name, "from_edit": True},
            )
            self.store.save(data)
            self._answer_callback(call)
            destinations = [self._path_label(p) for p in self.store.all_folder_paths(data)]
            verb = "نقل" if action == "mov" else "نسخ"
            icon = "📦" if action == "mov" else "📄"
            self._send(
                chat_id,
                f"{icon} اختر وجهة {verb} «{name}»:",
                self.keyboard(user_id, path, data, mode="dest", entries=destinations),
            )
            return
        if action == "add":
            target = path + [name] if kind == "قسم" else path
            self._set_pending(
                data, chat_id,
                {"action": "add_content_name", "path": target, "from_edit": True, "return_path": path},
            )
            self.store.save(data)
            self._answer_callback(call)
            where = f"داخل «{name}»" if kind == "قسم" else "هنا"
            self._send(chat_id, f"✏️ أرسل اسم المحتوى الجديد {where} أولًا:", self.keyboard(user_id, path, data, mode="cancel"))
            return
        if action == "addsub" and kind == "قسم":
            self._set_pending(
                data, chat_id,
                {"action": "add_section", "path": path + [name], "from_edit": True, "return_path": path},
            )
            self.store.save(data)
            self._answer_callback(call)
            self._send(chat_id, f"✏️ أرسل اسم القسم الفرعي الجديد داخل «{name}»:", self.keyboard(user_id, path, data, mode="cancel"))
            return
        if action == "del":
            warning = f"⚠️ هل أنت متأكد من حذف «{name}»؟"
            if kind == "قسم":
                node = self.store.get_node(data, path + [name]) or {}
                sub_sections, sub_items = self.store.subtree_counts(node)
                warning += f"\nهذا قسم سيُحذف بكل شجرته الفرعية: {sub_sections} قسم فرعي و{sub_items} محتوى."
            markup = types.InlineKeyboardMarkup(row_width=2)
            markup.row(
                types.InlineKeyboardButton("✅ تأكيد الحذف", callback_data=f"ed:delok:{index}"),
                types.InlineKeyboardButton("↩️ إلغاء", callback_data=f"ed:open:{index}"),
            )
            self._answer_callback(call)
            self._edit(warning, chat_id, message_id, markup)
            return
        if action == "delok":
            try:
                deleted_kind, deleted_name = self.store.delete_entry(data, path, name)
            except ValueError as exc:
                self.store.save(data)
                self._answer_callback(call, f"⚠️ {exc}")
                self._send_edit_panel(chat_id, user_id, data, path, edit_message_id=message_id)
                return
            self.store.save(data)
            self._answer_callback(call, f"✅ تم حذف ال{deleted_kind} «{deleted_name}».")
            self._send_edit_panel(chat_id, user_id, data, path, edit_message_id=message_id)
            return
        self._answer_callback(call, "⚠️ إجراء غير معروف.")

    def _items_inline_markup(self, entries: List[Tuple[List[str], Dict[str, Any]]]) -> Any:
        # Button names match item names exactly (Fariss, 2026-12-21): no
        # path suffix and no truncation — the list text above the buttons
        # already carries each item's full path.
        markup = types.InlineKeyboardMarkup(row_width=1)
        for path, item in entries:
            label = str(item.get("name") or "محتوى")
            markup.add(types.InlineKeyboardButton(label, callback_data=f"dl:{item.get('id')}"))
        return markup

    def _send_item_list(self, chat_id: int, data: Dict[str, Any], entries: List[Tuple[List[str], Dict[str, Any]]], title: str) -> None:
        if not entries:
            self._send(chat_id, f"{title}\n\nلا يوجد محتوى بعد.")
            return
        self._send(chat_id, title, self._items_inline_markup(entries))

    def _recent_items(self, data: Dict[str, Any], limit: int = 10) -> List[Tuple[List[str], Dict[str, Any]]]:
        entries = list(self.store.iter_items(data))
        entries.sort(key=lambda entry: str(entry[1].get("added_at") or ""), reverse=True)
        return entries[:limit]

    def _top_items(self, data: Dict[str, Any], limit: int = 10) -> List[Tuple[List[str], Dict[str, Any]]]:
        entries = [entry for entry in self.store.iter_items(data) if int(entry[1].get("downloads") or 0) > 0]
        entries.sort(key=lambda entry: int(entry[1].get("downloads") or 0), reverse=True)
        return entries[:limit]

    def _tree_map_page(self, data: Dict[str, Any], page: int) -> Tuple[str, int]:
        lines = self.store.tree_map_lines(data)
        per_page = 40
        total_pages = max(1, (len(lines) + per_page - 1) // per_page)
        page = min(max(0, page), total_pages - 1)
        chunk = lines[page * per_page:(page + 1) * per_page]
        header = f"🌳 خريطة المكتبة (صفحة {page + 1}/{total_pages})"
        return header + "\n" + "\n".join(chunk), total_pages

    def _send_tree_map(self, chat_id: int, data: Dict[str, Any], page: int = 0, edit_message_id: Optional[int] = None) -> None:
        text, total_pages = self._tree_map_page(data, page)
        markup = None
        if total_pages > 1:
            markup = types.InlineKeyboardMarkup(row_width=2)
            buttons = []
            if page > 0:
                buttons.append(types.InlineKeyboardButton("⏮️ السابق", callback_data=f"map:{page - 1}"))
            if page < total_pages - 1:
                buttons.append(types.InlineKeyboardButton("⏭️ التالي", callback_data=f"map:{page + 1}"))
            markup.add(*buttons)
        if edit_message_id is not None:
            self._edit(text, chat_id, edit_message_id, markup)
            return
        self._send(chat_id, text, markup)

    def _send_favorites(self, chat_id: int, user_id: int, data: Dict[str, Any]) -> None:
        favorites = data.get("users", {}).get(str(int(user_id)), {}).get("favorites", [])
        entries: List[Tuple[List[str], Dict[str, Any]]] = []
        for item_id in favorites:
            found = self.store.find_item_by_id(data, str(item_id))
            if found:
                entries.append(found)
        self._send_item_list(chat_id, data, entries, "⭐ مفضلتك:")

    def _send_history(self, chat_id: int, user_id: int, data: Dict[str, Any]) -> None:
        history = data.get("users", {}).get(str(int(user_id)), {}).get("history", [])
        entries: List[Tuple[List[str], Dict[str, Any]]] = []
        for entry in history[:10]:
            found = self.store.find_item_by_id(data, str(entry.get("id") or ""))
            if found:
                entries.append(found)
        self._send_item_list(chat_id, data, entries, "📜 آخر ما حمّلته:")

    def _start_search(self, data: Dict[str, Any], chat_id: int, user_id: int, path: List[str]) -> None:
        self._set_pending(data, chat_id, {"action": "search", "path": path})
        self.store.save(data)
        self._send(chat_id, "🔍 اكتب كلمة البحث (اسم محاضرة، شيت، مادة...):", self.keyboard(user_id, path, data, mode="cancel"))

    def _send_search_results(self, chat_id: int, user_id: int, data: Dict[str, Any], query: str) -> None:
        results = self.store.search(data, query)
        if not results:
            self._send(chat_id, f"🔍 لا توجد نتائج لـ «{query}». جرّب كلمة أخرى.")
            return
        lines = [f"🔍 نتائج البحث عن «{query}» ({len(results)}):"]
        for idx, (path, item) in enumerate(results, start=1):
            full_path = " › ".join(["🏠 الرئيسية"] + list(path))
            lines.append(f"{idx}. {item.get('name')}\n   📍 {full_path}")
        self._send(chat_id, "\n".join(lines), self._items_inline_markup(results))

    def send_content(self, chat_id: int, item: Dict[str, Any], markup: Any = None) -> bool:
        item_type = str(item.get("type") or "text")
        name = str(item.get("name") or "محتوى")
        caption = str(item.get("caption") or "").strip()
        comment = str(item.get("comment") or "").strip()
        full_caption = f"📄 {name}" + (f"\n{caption}" if caption else "") + (f"\n💬 {comment}" if comment else "")

        def deliver() -> None:
            if item_type == "link":
                self._send(chat_id, f"🔗 {name}\n{item.get('url', '')}" + (f"\n💬 {comment}" if comment else ""), markup)
                return
            if item_type == "text":
                self._send(chat_id, f"📄 {name}\n\n{item.get('text', '')}" + (f"\n\n💬 {comment}" if comment else ""), markup)
                return
            file_id = item.get("file_id")
            if not file_id:
                raise ValueError("missing file_id")
            method = getattr(self.bot, f"send_{item_type}", None)
            if method is None:
                raise ValueError(f"unsupported type {item_type}")
            if item_type == "sticker":
                method(chat_id, file_id, reply_markup=markup)
            else:
                method(chat_id, file_id, caption=full_caption[:1024], reply_markup=markup)

        try:
            self._call_with_retry(deliver)
            return True
        except Exception:
            logger.exception("Could not deliver item %s", item.get("id"))
            try:
                self._send(chat_id, f"⚠️ تعذر إرسال «{name}» الآن. جرّب مرة أخرى بعد قليل.")
            except Exception:
                logger.exception("Could not send delivery failure notice")
            return False

    def _call_with_retry(self, fn: Callable[[], None]) -> None:
        delay = 0.5
        for attempt in range(3):
            try:
                fn()
                return
            except Exception as exc:
                if attempt == 2 or not self._is_retryable(exc):
                    raise
                wait = self._retry_after_seconds(exc)
                self.sleep(min(wait if wait is not None else delay, 60))
                delay *= 2

    @staticmethod
    def _is_retryable(exc: Exception) -> bool:
        text = str(exc).lower()
        return any(marker in text for marker in ("429", "500", "502", "503", "timeout", "timed out", "connection"))

    def help_text(self, is_admin: bool) -> str:
        text = (
            "ℹ️ طريقة الاستخدام:\n"
            "• اختر السنة ثم السمستر ثم المادة ثم المحاضرة/الشيت.\n"
            "• اضغط اسم المحتوى وسيظهر لك مباشرة.\n"
            "• 🔍 بحث للوصول السريع، ⭐ المفضلة لحفظ المهم، 🔥 الأكثر تحميلًا لما يطلبه زملاؤك.\n"
            "• 🌳 خريطة المكتبة تعرض الشجرة كاملة: سنة › سمستر › مادة › محاضرات/شيتات/امتحانات/تسجيلات.\n"
            "• يمكنك البحث والمشاركة من أي محادثة بكتابة @Med_23_24_Sennar_bot ثم كلمة البحث.\n"
            f"• 📢 قناة المحاضرات الرسمية: {CHANNEL_URL} — ومنشوراتها الجديدة تتحفظ في المكتبة بالترتيب.\n"
            "• ⬅️ رجوع للعودة خطوة، و🏠 الرئيسية للبداية."
        )
        if is_admin:
            text += (
                "\n\n👑 للمشرف:\n"
                "• ➕ إضافة قسم و📥 إضافة محتوى داخل المسار الحالي، و📥 إضافة جماعية لعدة ملفات دفعة واحدة.\n"
                "• 📥 إضافة بالتوجيه: أعد توجيه أي رسائل (مجموعة كاملة دفعة واحدة) وسيجمعها البوت ثم تختار القسم وتؤكد — المكررات تُتخطى تلقائيًا.\n"
                "• 📢 منشورات قناة المحاضرات: وجّه أي منشور من القناة الرسمية للبوت وسيتحفظ تلقائيًا في قسم القناة بترتيب نشره — بدون حاجة لصلاحية مشرف في القناة.\n"
                "• 💬 تعليق على عنصر يظهر للطلاب تحت عنوانه (أو زر 💬 تعليق في بطاقة العنصر).\n"
                "• ✏️ وضع التحرير: اضغط اسم أي زر لتظهر قائمته (تغيير اسم، نقل، نسخ، حذف، إضافة محتوى) وحرّكه للترتيب بـ ⬆️⬇️ أو 🎯 نقل لموضع — وزر ✏️ تحرير في بطاقة أي محتوى يفتح قائمته مباشرة.\n"
                "• ✏️ إعادة تسمية، 📦 نقل، 📄 نسخ، ↕️ ترتيب (رفع/خفض، 🎯 نقل إلى موضع، 🔤 أبجدي)، 📝 وصف القسم، 🗑️ حذف مع تأكيد.\n"
                "• 📢 إذاعة و🕐 إذاعة مجدولة، 📌 إعلان مثبت، 👥 الطلاب والحظر، 💾 نسخة احتياطية واستعادة."
            )
        return text

    # ---------- admin ----------
    def _require_admin(self, chat_id: int, user_id: int, data: Dict[str, Any], path: List[str]) -> bool:
        if self.store.is_admin(data, user_id):
            return True
        self._send(chat_id, "⛔ هذا الإجراء للمشرفين فقط.", self.keyboard(user_id, path, data))
        return False

    def _admin_menu(self, chat_id: int, user_id: int, data: Dict[str, Any], path: List[str]) -> None:
        if not self._require_admin(chat_id, user_id, data, path):
            return
        self._send(chat_id, "👑 لوحة تحكم المشرف", self.keyboard(user_id, path, data, mode="admin"))

    def _set_pending(self, data: Dict[str, Any], chat_id: int, pending: Dict[str, Any]) -> None:
        data.setdefault("pending", {})[str(chat_id)] = pending

    def _clear_pending(self, data: Dict[str, Any], chat_id: int) -> None:
        data.setdefault("pending", {}).pop(str(chat_id), None)
        timer = self._batch_timers.pop(int(chat_id), None)
        if timer is not None:
            timer.cancel()

    # ---------- batch add by forwarding ----------
    @staticmethod
    def _has_payload(message: Any) -> bool:
        if any(getattr(message, attr, None) for attr, _t in MEDIA_FIELDS):
            return True
        return bool(message_text(message))

    def _batch_item(self, message: Any, index: int, user_id: int) -> Optional[Dict[str, Any]]:
        caption = message_caption(message)
        name: Optional[str] = None
        if caption:
            try:
                name = clean_name(caption.splitlines()[0][:80])
            except ValueError:
                name = None
        if not name:
            try:
                name = bulk_item_name(message, index)
            except ValueError:
                name = f"ملف {index}"
        item = extract_payload(message, name, user_id)
        if item is None:
            return None
        item["_msg_id"] = int(getattr(message, "message_id", 0) or 0)
        return item

    def _batch_add_message(self, message: Any, data: Dict[str, Any], path: List[str]) -> None:
        chat_id = int(message.chat.id)
        pending = data.get("pending", {}).get(str(chat_id))
        if not pending or pending.get("action") != "batch_collect":
            pending = {
                "action": "batch_collect",
                "path": list(path),
                "target": list(path),
                "items": [],
                "comment": "",
            }
            self._set_pending(data, chat_id, pending)
            self._batch_append(message, data, pending, first=True)
            return
        self._batch_append(message, data, pending)

    def _batch_append(
        self, message: Any, data: Dict[str, Any], pending: Dict[str, Any], first: bool = False
    ) -> None:
        chat_id = int(message.chat.id)
        user_id = int(message.from_user.id)
        items = pending.setdefault("items", [])
        item = self._batch_item(message, len(items) + 1, user_id)
        if item is None:
            self.store.save(data)
            self._send(chat_id, "⚠️ لم أتعرف على هذه الرسالة، تخطيتها. تابع التوجيه أو اضغط ✅ إنهاء.", self.keyboard(user_id, self.store.valid_path(data, pending.get("path", [])), data, mode="bulk"))
            return
        items.append(item)
        self._set_pending(data, chat_id, pending)
        self.store.save(data)
        if first:
            markup = types.InlineKeyboardMarkup(row_width=2)
            markup.add(
                types.InlineKeyboardButton("📂 اختيار القسم الآن", callback_data="bt:pick"),
                types.InlineKeyboardButton("❌ إلغاء الدفعة", callback_data="bt:cancel"),
            )
            self._send(
                chat_id,
                "📥 بدأت تجميع دفعة بالتوجيه (عنصر 1). أرسل المزيد — مجموعة كاملة دفعة واحدة مقبولة — "
                "وبعد 3 ثوانٍ من التوقف سأطلب اختيار القسم، أو اضغط «اختيار القسم الآن».",
                markup,
            )
        self._batch_schedule_prompt(chat_id)

    def _batch_schedule_prompt(self, chat_id: int) -> None:
        if self.batch_debounce is None:
            return
        old = self._batch_timers.pop(int(chat_id), None)
        if old is not None:
            old.cancel()

        def fire() -> None:
            with self._lock:
                self._batch_timers.pop(int(chat_id), None)
                data = self.store.load()
                pending = data.get("pending", {}).get(str(chat_id))
                if pending and pending.get("action") == "batch_collect" and pending.get("items"):
                    self._batch_prompt_target(int(chat_id), data)

        timer = threading.Timer(max(0.0, float(self.batch_debounce)), fire)
        timer.daemon = True
        self._batch_timers[int(chat_id)] = timer
        timer.start()

    def _batch_prompt_target(self, chat_id: int, data: Dict[str, Any]) -> None:
        pending = data.get("pending", {}).get(str(chat_id))
        if not pending or not pending.get("items"):
            return
        timer = self._batch_timers.pop(int(chat_id), None)
        if timer is not None:
            timer.cancel()
        pending["action"] = "batch_target"
        pending["target"] = self.store.valid_path(data, pending.get("target", pending.get("path", [])))
        pending["page"] = 0
        self._set_pending(data, chat_id, pending)
        self.store.save(data)
        self._send_batch_picker(chat_id, data, pending)

    def _batch_picker_text(self, data: Dict[str, Any], pending: Dict[str, Any]) -> str:
        target = self.store.valid_path(data, pending.get("target", []))
        breadcrumb = " › ".join(["🏠 الرئيسية"] + list(target))
        count = len(pending.get("items", []))
        return (
            f"📥 دفعة من {count} عنصر بانتظار الإضافة.\n"
            f"📍 القسم الحالي: {breadcrumb}\n\n"
            "تنقّل بالأزرار حتى تصل للقسم المطلوب ثم اضغط «✅ الإضافة هنا»، أو أنشئ قسمًا جديدًا:"
        )

    def _batch_picker_markup(self, data: Dict[str, Any], pending: Dict[str, Any]) -> Any:
        target = self.store.valid_path(data, pending.get("target", []))
        node = self.store.get_node(data, target) or {"sub": {}, "items": []}
        subs = list(node.get("sub", {}).keys())
        page = int(pending.get("page") or 0)
        max_page = max(0, (len(subs) - 1) // PAGE_SIZE) if subs else 0
        page = min(page, max_page)
        markup = types.InlineKeyboardMarkup(row_width=2)
        start = page * PAGE_SIZE
        for offset, name in enumerate(subs[start:start + PAGE_SIZE]):
            markup.add(types.InlineKeyboardButton(f"📁 {name}"[:60], callback_data=f"bt:nav:{start + offset}"))
        nav: List[Any] = []
        if target:
            nav.append(types.InlineKeyboardButton("⬅️ للأعلى", callback_data="bt:up"))
        if page > 0:
            nav.append(types.InlineKeyboardButton("⏮️ السابق", callback_data=f"bt:page:{page - 1}"))
        if page < max_page:
            nav.append(types.InlineKeyboardButton("⏭️ التالي", callback_data=f"bt:page:{page + 1}"))
        if nav:
            markup.add(*nav)
        markup.add(
            types.InlineKeyboardButton("✅ الإضافة هنا", callback_data="bt:here"),
            types.InlineKeyboardButton("➕ قسم جديد", callback_data="bt:new"),
        )
        markup.add(types.InlineKeyboardButton("❌ إلغاء الدفعة", callback_data="bt:cancel"))
        return markup

    def _send_batch_picker(
        self, chat_id: int, data: Dict[str, Any], pending: Dict[str, Any], edit_message_id: Optional[int] = None
    ) -> None:
        text = self._batch_picker_text(data, pending)
        markup = self._batch_picker_markup(data, pending)
        if edit_message_id is not None:
            self._edit(text, chat_id, edit_message_id, markup)
            return
        self._send(chat_id, text, markup)

    def _batch_sorted_items(self, pending: Dict[str, Any]) -> List[Dict[str, Any]]:
        items = [dict(it) for it in pending.get("items", [])]
        items.sort(key=lambda it: int(it.get("_msg_id") or 0))
        comment = str(pending.get("comment") or "").strip()
        for item in items:
            item.pop("_msg_id", None)
            if comment:
                item["comment"] = comment[:COMMENT_MAX_CHARS]
        return items

    def _batch_confirm_prompt(self, chat_id: int, data: Dict[str, Any], pending: Dict[str, Any]) -> None:
        target = self.store.valid_path(data, pending.get("target", []))
        items = self._batch_sorted_items(pending)
        to_add, skipped = self.store.preview_batch(data, target, items)
        breadcrumb = " › ".join(["🏠 الرئيسية"] + list(target))
        lines = [f"أضيف {len(to_add)} عنصرًا إلى «{breadcrumb}»؟"]
        for item in to_add[:10]:
            lines.append(f"• {item.get('name')}")
        if len(to_add) > 10:
            lines.append(f"... و{len(to_add) - 10} عنصر آخر")
        if skipped:
            lines.append(f"\n♻️ مكررات ستُتخطى ({len(skipped)}): " + "، ".join(skipped[:5]))
        comment = str(pending.get("comment") or "").strip()
        if comment:
            lines.append(f"\n💬 تعليق موحد: {comment}")
        pending["action"] = "batch_confirm"
        self._set_pending(data, chat_id, pending)
        self.store.save(data)
        markup = types.InlineKeyboardMarkup(row_width=2)
        markup.add(
            types.InlineKeyboardButton("✅ تأكيد", callback_data="bt:confirm"),
            types.InlineKeyboardButton("❌ إلغاء", callback_data="bt:cancel"),
        )
        self._send(chat_id, "\n".join(lines), markup)

    def _handle_batch_callback(self, call: Any, data: Dict[str, Any], payload: str) -> None:
        user_id = int(call.from_user.id)
        chat_id = int(call.message.chat.id)
        message_id = int(call.message.message_id)
        if not self.store.is_admin(data, user_id):
            self._answer_callback(call, "⛔ الإضافة بالتوجيه للمشرفين فقط.")
            return
        pending = data.get("pending", {}).get(str(chat_id))
        if not pending or not str(pending.get("action", "")).startswith("batch"):
            self._answer_callback(call, "⚠️ لا توجد دفعة نشطة.")
            return
        action = payload[3:]
        if action == "cancel":
            self._clear_pending(data, chat_id)
            self.store.save(data)
            self._answer_callback(call, "❌ أُلغيت الدفعة.")
            self._send_home(chat_id, user_id, data, self.store.valid_path(data, pending.get("path", [])), "❌ أُلغيت الدفعة، لم يُضف شيء.")
            return
        if action == "pick":
            self._answer_callback(call)
            self._batch_prompt_target(chat_id, data)
            return
        target = self.store.valid_path(data, pending.get("target", []))
        if action.startswith("nav:"):
            try:
                index = int(action[4:])
            except Exception:
                index = -1
            node = self.store.get_node(data, target) or {"sub": {}}
            subs = list(node.get("sub", {}).keys())
            if 0 <= index < len(subs):
                pending["target"] = target + [subs[index]]
                pending["page"] = 0
                pending["action"] = "batch_target"
                self._set_pending(data, chat_id, pending)
                self.store.save(data)
            self._answer_callback(call)
            self._send_batch_picker(chat_id, data, pending, edit_message_id=message_id)
            return
        if action == "up":
            pending["target"] = target[:-1]
            pending["page"] = 0
            pending["action"] = "batch_target"
            self._set_pending(data, chat_id, pending)
            self.store.save(data)
            self._answer_callback(call)
            self._send_batch_picker(chat_id, data, pending, edit_message_id=message_id)
            return
        if action.startswith("page:"):
            try:
                pending["page"] = max(0, int(action[5:]))
            except Exception:
                pending["page"] = 0
            self._set_pending(data, chat_id, pending)
            self.store.save(data)
            self._answer_callback(call)
            self._send_batch_picker(chat_id, data, pending, edit_message_id=message_id)
            return
        if action == "new":
            pending["action"] = "batch_new_section"
            self._set_pending(data, chat_id, pending)
            self.store.save(data)
            self._answer_callback(call)
            breadcrumb = " › ".join(["🏠 الرئيسية"] + list(target))
            self._send(
                chat_id,
                f"➕ أرسل اسم القسم الجديد داخل «{breadcrumb}»:",
                self.keyboard(user_id, self.store.valid_path(data, pending.get("path", [])), data, mode="cancel"),
            )
            return
        if action == "here":
            if not target:
                self._answer_callback(call, "⚠️ اختر قسمًا أولًا — الجذر لا يحمل عناصر.")
                return
            self._answer_callback(call)
            markup = types.InlineKeyboardMarkup(row_width=2)
            markup.add(
                types.InlineKeyboardButton("💬 تعليق موحد", callback_data="bt:comment"),
                types.InlineKeyboardButton("⏭️ بدون تعليق", callback_data="bt:skip"),
            )
            markup.add(types.InlineKeyboardButton("❌ إلغاء", callback_data="bt:cancel"))
            self._send(chat_id, "💬 هل تريد تعليقًا موحدًا يظهر تحت كل عناصر الدفعة؟", markup)
            return
        if action == "comment":
            pending["action"] = "batch_comment_text"
            self._set_pending(data, chat_id, pending)
            self.store.save(data)
            self._answer_callback(call)
            self._send(
                chat_id,
                "💬 أرسل نص التعليق الموحد (أو «-» للإلغاء):",
                self.keyboard(user_id, self.store.valid_path(data, pending.get("path", [])), data, mode="cancel"),
            )
            return
        if action == "skip":
            pending["comment"] = ""
            self._set_pending(data, chat_id, pending)
            self.store.save(data)
            self._answer_callback(call)
            self._batch_confirm_prompt(chat_id, data, pending)
            return
        if action == "confirm":
            items = self._batch_sorted_items(pending)
            added, skipped = self.store.add_batch(data, target, items)
            self._clear_pending(data, chat_id)
            self.store.set_path(data, chat_id, target)
            self.store.save(data)
            self._answer_callback(call, "✅ تمت الإضافة.")
            breadcrumb = " › ".join(["🏠 الرئيسية"] + list(target))
            report = f"✅ أُضيف {len(added)} عنصرًا إلى «{breadcrumb}»."
            if skipped:
                report += f"\n♻️ تُخطيت {len(skipped)} مكررة: " + "، ".join(skipped[:10])
            self._send_home(chat_id, user_id, data, target, report)
            return
        self._answer_callback(call, "⚠️ إجراء غير معروف.")

    def _start_comment_edit(
        self, chat_id: int, user_id: int, data: Dict[str, Any], path: List[str], item: Dict[str, Any]
    ) -> None:
        self._set_pending(
            data, chat_id,
            {"action": "comment_set", "path": list(path), "item_id": str(item.get("id"))},
        )
        self.store.save(data)
        current = str(item.get("comment") or "").strip()
        self._send(
            chat_id,
            f"💬 تعليق «{item.get('name')}»\nالحالي: {current or '(لا يوجد)'}\n\n"
            "أرسل التعليق الجديد (يظهر للطلاب تحت العنوان)، أو «-» لحذفه:",
            self.keyboard(user_id, path, data, mode="cancel"),
        )

    def _handle_admin_button(self, message: Any, data: Dict[str, Any], text: str, path: List[str]) -> None:
        chat_id = int(message.chat.id)
        user_id = int(message.from_user.id)
        if not self._require_admin(chat_id, user_id, data, path):
            self.store.save(data)
            return
        node = self.store.get_node(data, path) or {"sub": {}, "items": []}
        entries = self.store.entry_names(node)

        if text == BTN_STATS:
            self.store.save(data)
            self._send(chat_id, self.stats_text(data), self.keyboard(user_id, path, data, mode="admin"))
            return
        if text == BTN_USERS:
            self.store.save(data)
            self._send(chat_id, self.users_text(data), self.keyboard(user_id, path, data, mode="admin"))
            return
        if text == BTN_BACKUP:
            self.store.save(data)
            self._send_backup(chat_id, data)
            return
        if text == BTN_CHECK_TREE:
            issues = self.store.validate_tree(data)
            self.store.save(data)
            if issues:
                report = "🌳 فحص سلامة الشجرة وجد:\n" + "\n".join(f"• {issue}" for issue in issues[:30])
            else:
                report = "🌳 الشجرة سليمة: لا أسماء مكررة، لا محتويات ناقصة، لا عناصر يتيمة."
            self._send(chat_id, report, self.keyboard(user_id, path, data, mode="admin"))
            return
        if text == BTN_ADD_SECTION:
            self._set_pending(data, chat_id, {"action": "add_section", "path": path})
            self.store.save(data)
            self._send(chat_id, "✏️ أرسل اسم القسم الجديد:", self.keyboard(user_id, path, data, mode="cancel"))
            return
        if text == BTN_ADD_CONTENT:
            self._set_pending(data, chat_id, {"action": "add_content_name", "path": path})
            self.store.save(data)
            self._send(chat_id, "✏️ أرسل اسم المحتوى أولًا:", self.keyboard(user_id, path, data, mode="cancel"))
            return
        if text == BTN_BULK:
            self._set_pending(data, chat_id, {"action": "bulk_add", "path": path, "count": 0})
            self.store.save(data)
            self._send(
                chat_id,
                "📥 أرسل الملفات/الصور/الفيديوهات واحدًا تلو الآخر، وسيُحفظ كلٌّ منها باسمه تلقائيًا. اضغط ✅ إنهاء عند الانتهاء.",
                self.keyboard(user_id, path, data, mode="bulk"),
            )
            return
        if text == BTN_BROADCAST:
            self._set_pending(data, chat_id, {"action": "broadcast", "path": path})
            self.store.save(data)
            self._send(chat_id, "📢 أرسل الإعلان الآن (نص أو ملف/صورة/فيديو):", self.keyboard(user_id, path, data, mode="cancel"))
            return
        if text == BTN_SCHEDULE:
            self._set_pending(data, chat_id, {"action": "schedule_time", "path": path})
            self.store.save(data)
            self._send(
                chat_id,
                "🕐 أرسل وقت الإرسال بصيغة: 2026-12-20 18:00 (بتوقيت السودان)",
                self.keyboard(user_id, path, data, mode="cancel"),
            )
            return
        if text in {BTN_DELETE, BTN_RENAME, BTN_MOVE, BTN_COPY}:
            if not entries:
                self.store.save(data)
                self._send(chat_id, "لا توجد عناصر في هذا المسار.", self.keyboard(user_id, path, data, mode="admin"))
                return
            action = {BTN_DELETE: "delete_select", BTN_RENAME: "rename_select", BTN_MOVE: "move_select", BTN_COPY: "copy_select"}[text]
            prompt = {
                "delete_select": "🗑️ اختر العنصر المراد حذفه:",
                "rename_select": "✏️ اختر العنصر المراد إعادة تسميته:",
                "move_select": "📦 اختر العنصر المراد نقله:",
                "copy_select": "📄 اختر العنصر المراد نسخه:",
            }[action]
            self._set_pending(data, chat_id, {"action": action, "path": path})
            self.store.save(data)
            self._send(chat_id, prompt, self.keyboard(user_id, path, data, mode="select", entries=entries))
            return
        if text == BTN_BATCH:
            self._set_pending(
                data, chat_id,
                {"action": "batch_collect", "path": path, "target": list(path), "items": [], "comment": ""},
            )
            self.store.save(data)
            self._send(
                chat_id,
                "📥 وضع الإضافة بالتوجيه: أعد توجيه الرسائل (ملفات/صور/فيديوهات/نصوص) إلى هنا — دفعة واحدة أو تباعًا، "
                "وسأجمعها كلها ثم أطلب منك اختيار القسم. اضغط ❌ إلغاء للإيقاف.",
                self.keyboard(user_id, path, data, mode="cancel"),
            )
            return
        if text == BTN_COMMENT:
            items = [str(i["name"]) for i in node.get("items", [])]
            if not items:
                self.store.save(data)
                self._send(chat_id, "لا توجد عناصر في هذا القسم للتعليق عليها.", self.keyboard(user_id, path, data, mode="admin"))
                return
            self._set_pending(data, chat_id, {"action": "comment_select", "path": path})
            self.store.save(data)
            self._send(chat_id, "💬 اختر العنصر المراد التعليق عليه:", self.keyboard(user_id, path, data, mode="select", entries=items))
            return
        if text == BTN_REORDER:
            items = [str(i["name"]) for i in node.get("items", [])]
            if len(items) < 2:
                self.store.save(data)
                self._send(chat_id, "تحتاج إلى عنصري محتوى على الأقل للترتيب.", self.keyboard(user_id, path, data, mode="admin"))
                return
            self._set_pending(data, chat_id, {"action": "reorder_select", "path": path})
            self.store.save(data)
            self._send(
                chat_id,
                "↕️ اختر المحتوى المراد تحريكه، أو اضغط 🔤 ترتيب أبجدي لترتيب الكل:\n"
                + "\n".join(f"{i}. {name}" for i, name in enumerate(items, start=1)),
                self.keyboard(user_id, path, data, mode="reorder_select", entries=items),
            )
            return
        if text == BTN_DESC:
            self._set_pending(data, chat_id, {"action": "set_desc", "path": path})
            self.store.save(data)
            current = str(node.get("desc") or "")
            self._send(
                chat_id,
                f"📝 أرسل وصف القسم الحالي.\n\nالحالي: {current or '(فارغ)'}\nأرسل «-» لمسح الوصف.",
                self.keyboard(user_id, path, data, mode="cancel"),
            )
            return
        if text == BTN_EDIT_START:
            self._set_pending(data, chat_id, {"action": "set_start_msg", "path": path})
            self.store.save(data)
            self._send(chat_id, f"✏️ أرسل رسالة البداية الجديدة.\n\nالحالية:\n{data['settings']['start_msg']}", self.keyboard(user_id, path, data, mode="cancel"))
            return
        if text == BTN_PIN:
            self._set_pending(data, chat_id, {"action": "set_pin", "path": path})
            self.store.save(data)
            current = str(data["settings"].get("pinned") or "")
            self._send(
                chat_id,
                f"📌 أرسل نص الإعلان المثبت (يظهر عند /start).\n\nالحالي: {current or '(فارغ)'}\nأرسل «-» لمسحه.",
                self.keyboard(user_id, path, data, mode="cancel"),
            )
            return
        if text == BTN_BAN:
            self._set_pending(data, chat_id, {"action": "ban_toggle", "path": path})
            self.store.save(data)
            self._send(chat_id, "🚫 أرسل رقم ID الطالب لحظره، أو لإلغاء حظره إن كان محظورًا:", self.keyboard(user_id, path, data, mode="cancel"))
            return
        if text == BTN_RESTORE:
            self._set_pending(data, chat_id, {"action": "restore_upload", "path": path})
            self.store.save(data)
            self._send(
                chat_id,
                "📥 أرسل ملف النسخة الاحتياطية (data.json) لاستعادته. ستُحفظ نسخة أمان من الحالة الحالية قبل الاستعادة.",
                self.keyboard(user_id, path, data, mode="cancel"),
            )
            return
        if text == BTN_ADMINS:
            self._set_pending(data, chat_id, {"action": "admins_menu", "path": path})
            self.store.save(data)
            self._send(chat_id, "👑 إدارة المشرفين:\n" + self.admins_text(data), self.keyboard(user_id, path, data, mode="admins"))
            return

    def _handle_pending(self, message: Any, data: Dict[str, Any], pending: Dict[str, Any]) -> None:
        chat_id = int(message.chat.id)
        user_id = int(message.from_user.id)
        text = message_text(message)
        action = str(pending.get("action") or "")
        path = self.store.valid_path(data, pending.get("path", []))

        if action == "search":
            self._clear_pending(data, chat_id)
            self.store.save(data)
            if text:
                self._send_search_results(chat_id, user_id, data, text)
            else:
                self._send(chat_id, "اكتب كلمة البحث نصيًا.", self.keyboard(user_id, path, data))
            return

        if not self.store.is_admin(data, user_id):
            self._clear_pending(data, chat_id)
            self.store.save(data)
            self._send(chat_id, "⛔ انتهت صلاحية هذا الإجراء.", self.keyboard(user_id, path, data))
            return

        if action == "batch_collect":
            if text == BTN_DONE:
                self._batch_prompt_target(chat_id, data)
                return
            if self._has_payload(message):
                self._batch_append(message, data, pending)
                return
            self.store.save(data)
            self._send(
                chat_id,
                "📥 أنا في وضع التجميع: أعد توجيه الرسائل، أو اضغط ✅ إنهاء لاختيار القسم.",
                self.keyboard(user_id, path, data, mode="bulk"),
            )
            return

        if action == "batch_new_section":
            target = self.store.valid_path(data, pending.get("target", []))
            try:
                name = clean_name(text)
                self.store.add_section(data, target, name)
            except ValueError as exc:
                self.store.save(data)
                self._send(chat_id, f"⚠️ {exc}\nأرسل اسمًا آخر أو اضغط إلغاء.", self.keyboard(user_id, path, data, mode="cancel"))
                return
            pending["action"] = "batch_target"
            pending["target"] = target + [name]
            pending["page"] = 0
            self._set_pending(data, chat_id, pending)
            self.store.save(data)
            self._send_batch_picker(chat_id, data, pending)
            return

        if action == "batch_comment_text":
            pending["comment"] = "" if text == "-" else text[:COMMENT_MAX_CHARS]
            self._set_pending(data, chat_id, pending)
            self.store.save(data)
            self._batch_confirm_prompt(chat_id, data, pending)
            return

        if action == "comment_select":
            node = self.store.get_node(data, path) or {"items": []}
            item = self.store.find_item(node, text)
            if item is None:
                items = [str(i["name"]) for i in node.get("items", [])]
                self.store.save(data)
                self._send(chat_id, "اختر عنصرًا من الأزرار.", self.keyboard(user_id, path, data, mode="select", entries=items))
                return
            self._start_comment_edit(chat_id, user_id, data, path, item)
            return

        if action == "comment_set":
            item = self.store.set_item_comment(
                data, path, str(pending.get("item_id") or ""), "" if text == "-" else text
            )
            self._clear_pending(data, chat_id)
            self.store.set_path(data, chat_id, path)
            self.store.save(data)
            if item is None:
                self._send_home(chat_id, user_id, data, path, "⚠️ لم يعد العنصر موجودًا.")
            elif str(item.get("comment") or "").strip():
                self._send_home(chat_id, user_id, data, path, f"✅ حُفظ التعليق على «{item.get('name')}».")
            else:
                self._send_home(chat_id, user_id, data, path, f"✅ حُذف تعليق «{item.get('name')}».")
            return

        if action == "reorder_position":
            node = self.store.get_node(data, path) or {"items": []}
            total = len(node.get("items", []))
            try:
                position = int(text)
                if not 1 <= position <= total:
                    raise ValueError
            except Exception:
                self.store.save(data)
                self._send(
                    chat_id,
                    f"⚠️ أرسل رقم موضع بين 1 و{total}.",
                    self.keyboard(user_id, path, data, mode="cancel"),
                )
                return
            self.store.move_item_to_position(data, path, str(pending.get("item_id") or ""), position)
            self._set_pending(
                data, chat_id,
                {"action": "reorder_move", "path": path, "item_id": str(pending.get("item_id") or "")},
            )
            self.store.save(data)
            self._send(chat_id, self._order_text(data, path, str(pending.get("item_id"))), self.keyboard(user_id, path, data, mode="reorder"))
            return

        if action == "add_section":
            try:
                name = clean_name(text)
                self.store.add_section(data, path, name)
            except ValueError as exc:
                self.store.save(data)
                self._send(chat_id, f"⚠️ {exc}\nأرسل اسمًا آخر أو اضغط إلغاء.", self.keyboard(user_id, path, data, mode="cancel"))
                return
            self._clear_pending(data, chat_id)
            return_path = self.store.valid_path(data, pending.get("return_path", path))
            self.store.set_path(data, chat_id, return_path)
            self.store.save(data)
            self._send_home(chat_id, user_id, data, return_path, f"✅ تمت إضافة القسم «{name}».")
            return

        if action == "add_content_name":
            try:
                name = clean_name(text)
                node = self.store.get_node(data, path, create=True)
                if node is not None and name in self.store.entry_names(node):
                    raise ValueError("يوجد قسم أو محتوى بنفس الاسم هنا.")
            except ValueError as exc:
                self.store.save(data)
                self._send(chat_id, f"⚠️ {exc}\nأرسل اسمًا آخر أو اضغط إلغاء.", self.keyboard(user_id, path, data, mode="cancel"))
                return
            self._set_pending(data, chat_id, {
                "action": "add_content_payload", "path": path, "name": name,
                "from_edit": bool(pending.get("from_edit")),
                "return_path": pending.get("return_path", path),
            })
            self.store.save(data)
            self._send(chat_id, f"📥 الآن أرسل محتوى «{name}»: ملف أو صورة أو فيديو أو صوت أو رابط أو نص.", self.keyboard(user_id, path, data, mode="cancel"))
            return

        if action == "add_content_payload":
            name = str(pending.get("name") or "")
            item = extract_payload(message, name, user_id)
            if item is None:
                self.store.save(data)
                self._send(chat_id, "⚠️ لم أتعرف على المحتوى. أرسل ملفًا/صورة/فيديو/صوتًا/رابطًا/نصًا، أو اضغط إلغاء.", self.keyboard(user_id, path, data, mode="cancel"))
                return
            try:
                self.store.add_item(data, path, item)
            except ValueError as exc:
                self.store.save(data)
                self._send(chat_id, f"⚠️ {exc}", self.keyboard(user_id, path, data, mode="cancel"))
                return
            self._clear_pending(data, chat_id)
            return_path = self.store.valid_path(data, pending.get("return_path", path))
            self.store.set_path(data, chat_id, return_path)
            self.store.save(data)
            self._send_home(chat_id, user_id, data, return_path, f"✅ تمت إضافة المحتوى «{name}».")
            return

        if action == "bulk_add":
            if text == BTN_DONE:
                count = int(pending.get("count") or 0)
                self._clear_pending(data, chat_id)
                self.store.set_path(data, chat_id, path)
                self.store.save(data)
                self._send_home(chat_id, user_id, data, path, f"✅ انتهت الإضافة الجماعية: {count} عنصر.")
                return
            count = int(pending.get("count") or 0)
            try:
                name = bulk_item_name(message, count + 1)
            except ValueError:
                name = f"ملف {count + 1}"
            item = extract_payload(message, name, user_id)
            if item is None:
                self.store.save(data)
                self._send(chat_id, "⚠️ لم أتعرف على هذا العنصر، تخطيته. تابع الإرسال أو اضغط ✅ إنهاء.", self.keyboard(user_id, path, data, mode="bulk"))
                return
            node = self.store.get_node(data, path, create=True)
            base_name = name
            suffix = 2
            while node is not None and name in self.store.entry_names(node):
                name = f"{base_name} ({suffix})"
                suffix += 1
            item["name"] = name
            self.store.add_item(data, path, item)
            pending["count"] = count + 1
            self._set_pending(data, chat_id, pending)
            self.store.save(data)
            self._send(chat_id, f"✅ حُفظ «{name}» ({count + 1}). تابع أو اضغط ✅ إنهاء.", self.keyboard(user_id, path, data, mode="bulk"))
            return

        if action == "broadcast":
            self._clear_pending(data, chat_id)
            self.store.save(data)
            sent, failed = self.broadcast(message, data)
            self._send(
                chat_id,
                f"✅ انتهت الإذاعة.\n📨 نجح الإرسال إلى {sent} طالب.\n⚠️ فشل الإرسال إلى {failed} طالب.",
                self.keyboard(user_id, path, data, mode="admin"),
            )
            return

        if action == "schedule_time":
            try:
                when_local = datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=KHARTOUM)
                if when_local <= datetime.now(KHARTOUM):
                    raise ValueError("الوقت في الماضي")
            except Exception:
                self.store.save(data)
                self._send(chat_id, "⚠️ صيغة الوقت غير صحيحة أو الوقت مضى. مثال: 2026-12-20 18:00", self.keyboard(user_id, path, data, mode="cancel"))
                return
            self._set_pending(data, chat_id, {"action": "schedule_payload", "path": path, "at": when_local.astimezone(timezone.utc).isoformat()})
            self.store.save(data)
            self._send(chat_id, "📢 أرسل الآن نص/ملف الإعلان المجدول:", self.keyboard(user_id, path, data, mode="cancel"))
            return

        if action == "schedule_payload":
            item = extract_payload(message, "إعلان مجدول", user_id)
            if item is None:
                self.store.save(data)
                self._send(chat_id, "⚠️ لم أتعرف على الإعلان. أرسل نصًا أو ملفًا أو صورة.", self.keyboard(user_id, path, data, mode="cancel"))
                return
            data.setdefault("scheduled", []).append(
                {"id": new_item_id(), "at": str(pending.get("at")), "payload": item, "created_by": user_id}
            )
            self._clear_pending(data, chat_id)
            self.store.save(data)
            when_local = datetime.fromisoformat(str(pending.get("at"))).astimezone(KHARTOUM)
            self._send(
                chat_id,
                f"🕐 تمت جدولة الإعلان ليُرسل في {when_local.strftime('%Y-%m-%d %H:%M')} بتوقيت السودان.",
                self.keyboard(user_id, path, data, mode="admin"),
            )
            return

        if action in {"delete_select", "rename_select", "move_select", "copy_select"}:
            node = self.store.get_node(data, path) or {"sub": {}, "items": []}
            if text not in self.store.entry_names(node):
                self.store.save(data)
                self._send(chat_id, "اختر عنصرًا من الأزرار أو اضغط إلغاء.", self.keyboard(user_id, path, data, mode="select", entries=self.store.entry_names(node)))
                return
            if action == "delete_select":
                self._set_pending(data, chat_id, {"action": "delete_confirm", "path": path, "name": text})
                self.store.save(data)
                warning = f"⚠️ هل أنت متأكد من حذف «{text}»؟"
                child = node.get("sub", {}).get(text)
                if child is not None:
                    sub_sections, sub_items = self.store.subtree_counts(child)
                    warning += f"\nهذا قسم سيُحذف بكل شجرته الفرعية: {sub_sections} قسم فرعي و{sub_items} محتوى."
                self._send(chat_id, warning, self.keyboard(user_id, path, data, mode="confirm_delete"))
                return
            if action == "rename_select":
                self._set_pending(data, chat_id, {"action": "rename_name", "path": path, "name": text})
                self.store.save(data)
                self._send(chat_id, f"✏️ أرسل الاسم الجديد لـ «{text}»:", self.keyboard(user_id, path, data, mode="cancel"))
                return
            destinations = [self._path_label(p) for p in self.store.all_folder_paths(data)]
            dest_action = "copy_dest" if action == "copy_select" else "move_dest"
            self._set_pending(data, chat_id, {"action": dest_action, "path": path, "name": text})
            self.store.save(data)
            verb = "نسخ" if action == "copy_select" else "نقل"
            icon = "📄" if action == "copy_select" else "📦"
            self._send(chat_id, f"{icon} اختر وجهة {verb} «{text}»:", self.keyboard(user_id, path, data, mode="dest", entries=destinations))
            return

        if action == "rename_name":
            try:
                new_name = clean_name(text)
                self.store.rename_entry(data, path, str(pending.get("name") or ""), new_name)
            except ValueError as exc:
                self.store.save(data)
                self._send(chat_id, f"⚠️ {exc}", self.keyboard(user_id, path, data, mode="cancel"))
                return
            self._clear_pending(data, chat_id)
            self.store.set_path(data, chat_id, path)
            self.store.save(data)
            self._send_home(chat_id, user_id, data, path, f"✅ تمت إعادة التسمية إلى «{new_name}».")
            return

        if action in {"move_dest", "copy_dest"}:
            dest_path = self._parse_path_label(data, text)
            if dest_path is None:
                destinations = [self._path_label(p) for p in self.store.all_folder_paths(data)]
                self.store.save(data)
                self._send(chat_id, "اختر وجهة من الأزرار.", self.keyboard(user_id, path, data, mode="dest", entries=destinations))
                return
            entry_name = str(pending.get("name") or "")
            try:
                if action == "copy_dest":
                    copied_name = self.store.copy_entry(data, path, entry_name, dest_path)
                else:
                    self.store.move_entry(data, path, entry_name, dest_path)
                    copied_name = entry_name
            except ValueError as exc:
                self.store.save(data)
                self._send(chat_id, f"⚠️ {exc}", self.keyboard(user_id, path, data, mode="cancel"))
                return
            self._clear_pending(data, chat_id)
            if pending.get("from_edit"):
                # Stay where Fariss is editing; the panel re-renders here.
                self.store.set_path(data, chat_id, path)
                self.store.save(data)
                verb = "نسخ" if action == "copy_dest" else "نقل"
                note = f"✅ تم {verb} «{entry_name}»"
                if copied_name != entry_name:
                    note += f" باسم «{copied_name}»"
                note += f" إلى {self._path_label(dest_path)}."
                self._send_home(chat_id, user_id, data, path, note)
                return
            self.store.set_path(data, chat_id, dest_path)
            self.store.save(data)
            verb = "نسخ" if action == "copy_dest" else "نقل"
            self._send_home(chat_id, user_id, data, dest_path, f"✅ تم {verb} «{copied_name}» إلى هنا.")
            return

        if action == "edit_position":
            entry_name = str(pending.get("name") or "")
            try:
                position = int(text.strip())
                if position < 1:
                    raise ValueError
            except Exception:
                self.store.save(data)
                self._send(chat_id, "⚠️ أرسل رقم موضع صحيحًا أو اضغط إلغاء.", self.keyboard(user_id, path, data, mode="cancel"))
                return
            spot = self.store.move_entry_to_position(data, path, entry_name, position)
            self._clear_pending(data, chat_id)
            self.store.set_path(data, chat_id, path)
            self.store.save(data)
            if spot is None:
                self._send_home(chat_id, user_id, data, path, "⚠️ لم يعد العنصر موجودًا.")
            else:
                self._send_home(chat_id, user_id, data, path, f"✅ «{entry_name}» بقى موضعه {spot}.")
            return

        if action == "reorder_select":
            node = self.store.get_node(data, path) or {"items": []}
            if text == BTN_SORT_ALPHA:
                self.store.sort_items_alpha(data, path)
                self._clear_pending(data, chat_id)
                self.store.set_path(data, chat_id, path)
                self.store.save(data)
                names = [str(i["name"]) for i in (self.store.get_node(data, path) or {}).get("items", [])]
                self._send_home(
                    chat_id, user_id, data, path,
                    "🔤 تم الترتيب الأبجدي:\n" + "\n".join(f"{i}. {n}" for i, n in enumerate(names, start=1)),
                )
                return
            item = self.store.find_item(node, text)
            if item is None:
                items = [str(i["name"]) for i in node.get("items", [])]
                self.store.save(data)
                self._send(chat_id, "اختر محتوى من الأزرار.", self.keyboard(user_id, path, data, mode="reorder_select", entries=items))
                return
            self._set_pending(data, chat_id, {"action": "reorder_move", "path": path, "item_id": str(item.get("id"))})
            self.store.save(data)
            self._send(chat_id, self._order_text(data, path, str(item.get("id"))), self.keyboard(user_id, path, data, mode="reorder"))
            return

        if action == "reorder_move":
            if text == BTN_DONE:
                self._clear_pending(data, chat_id)
                self.store.set_path(data, chat_id, path)
                self.store.save(data)
                self._send_home(chat_id, user_id, data, path, "✅ تم حفظ الترتيب.")
                return
            if text == BTN_TO_POS:
                node = self.store.get_node(data, path) or {"items": []}
                total = len(node.get("items", []))
                self._set_pending(
                    data, chat_id,
                    {"action": "reorder_position", "path": path, "item_id": str(pending.get("item_id") or "")},
                )
                self.store.save(data)
                self._send(
                    chat_id,
                    f"🎯 أرسل رقم الموضع الجديد (من 1 إلى {total}):",
                    self.keyboard(user_id, path, data, mode="cancel"),
                )
                return
            node = self.store.get_node(data, path) or {"items": []}
            items = node.get("items", [])
            index = next((i for i, it in enumerate(items) if str(it.get("id")) == str(pending.get("item_id"))), None)
            if index is None:
                self._clear_pending(data, chat_id)
                self.store.save(data)
                self._send_home(chat_id, user_id, data, path, "⚠️ لم يعد المحتوى موجودًا.")
                return
            if text == BTN_UP and index > 0:
                items[index - 1], items[index] = items[index], items[index - 1]
                items[index - 1]["manual_order"] = True
            elif text == BTN_DOWN and index < len(items) - 1:
                items[index + 1], items[index] = items[index], items[index + 1]
                items[index + 1]["manual_order"] = True
            self.store.renumber_items(node)
            self.store.save(data)
            self._send(chat_id, self._order_text(data, path, str(pending.get("item_id"))), self.keyboard(user_id, path, data, mode="reorder"))
            return

        if action == "delete_confirm":
            if text != BTN_CONFIRM_DELETE:
                self.store.save(data)
                self._send(chat_id, "اضغط ✅ تأكيد الحذف للمتابعة أو ❌ إلغاء.", self.keyboard(user_id, path, data, mode="confirm_delete"))
                return
            try:
                kind, name = self.store.delete_entry(data, path, str(pending.get("name") or ""))
            except ValueError as exc:
                self._clear_pending(data, chat_id)
                self.store.save(data)
                self._send_home(chat_id, user_id, data, path, f"⚠️ {exc}")
                return
            self._clear_pending(data, chat_id)
            self.store.set_path(data, chat_id, path)
            self.store.save(data)
            self._send_home(chat_id, user_id, data, path, f"✅ تم حذف ال{kind} «{name}».")
            return

        if action == "set_desc":
            node = self.store.get_node(data, path, create=True)
            value = "" if text == "-" else text[:500]
            if path:
                if node is not None:
                    node["desc"] = value
            else:
                data["settings"]["root_desc"] = value
            self._clear_pending(data, chat_id)
            self.store.set_path(data, chat_id, path)
            self.store.save(data)
            self._send_home(chat_id, user_id, data, path, "✅ تم تحديث وصف القسم.")
            return

        if action == "set_start_msg":
            if not text:
                self.store.save(data)
                self._send(chat_id, "أرسل نص رسالة البداية أو اضغط إلغاء.", self.keyboard(user_id, path, data, mode="cancel"))
                return
            data["settings"]["start_msg"] = text[:1000]
            self._clear_pending(data, chat_id)
            self.store.save(data)
            self._send(chat_id, "✅ تم تحديث رسالة البداية.", self.keyboard(user_id, path, data, mode="admin"))
            return

        if action == "set_pin":
            data["settings"]["pinned"] = "" if text == "-" else text[:1000]
            self._clear_pending(data, chat_id)
            self.store.save(data)
            self._send(chat_id, "✅ تم تحديث الإعلان المثبت.", self.keyboard(user_id, path, data, mode="admin"))
            return

        if action == "ban_toggle":
            try:
                target_id = int(text)
                if target_id <= 0:
                    raise ValueError
            except Exception:
                self.store.save(data)
                self._send(chat_id, "⚠️ أرسل رقم ID صحيحًا أو اضغط إلغاء.", self.keyboard(user_id, path, data, mode="cancel"))
                return
            if self.store.is_admin(data, target_id):
                self.store.save(data)
                self._send(chat_id, "⚠️ لا يمكن حظر مشرف.", self.keyboard(user_id, path, data, mode="cancel"))
                return
            record = data.setdefault("users", {}).setdefault(str(target_id), {"name": "", "favorites": [], "history": []})
            record["banned"] = not bool(record.get("banned"))
            self._clear_pending(data, chat_id)
            self.store.save(data)
            self._send(
                chat_id,
                f"{'🚫 تم حظر' if record['banned'] else '✅ تم إلغاء حظر'} الطالب {target_id}.",
                self.keyboard(user_id, path, data, mode="admin"),
            )
            return

        if action == "restore_upload":
            document = getattr(message, "document", None)
            if not document or not getattr(document, "file_id", None):
                self.store.save(data)
                self._send(chat_id, "⚠️ أرسل ملف النسخة الاحتياطية كملف (document).", self.keyboard(user_id, path, data, mode="cancel"))
                return
            try:
                file_info = self.bot.get_file(document.file_id)
                payload = self.bot.download_file(file_info.file_path)
                if isinstance(payload, str):
                    payload = payload.encode("utf-8")
                self.store.restore_from_bytes(payload)
            except Exception as exc:
                logger.exception("Restore failed")
                self.store.save(data)
                self._send(chat_id, f"⚠️ فشلت الاستعادة: {exc}", self.keyboard(user_id, path, data, mode="cancel"))
                return
            self._clear_pending(data, chat_id)
            restored = self.store.load()
            self.store.set_path(restored, chat_id, [])
            self.store.save(restored)
            self._send_home(chat_id, user_id, restored, [], "✅ تمت استعادة النسخة الاحتياطية بنجاح.")
            return

        if action == "admins_menu":
            if text == BTN_LIST_ADMINS:
                self.store.save(data)
                self._send(chat_id, self.admins_text(data), self.keyboard(user_id, path, data, mode="admins"))
                return
            if text == BTN_ADD_ADMIN:
                self._set_pending(data, chat_id, {"action": "add_admin", "path": path})
                self.store.save(data)
                self._send(chat_id, "✏️ أرسل رقم معرف تيليجرام للمشرف الجديد (ID رقمي):", self.keyboard(user_id, path, data, mode="cancel"))
                return
            if text == BTN_REMOVE_ADMIN:
                self._set_pending(data, chat_id, {"action": "remove_admin", "path": path})
                self.store.save(data)
                self._send(chat_id, "✏️ أرسل رقم معرف المشرف المراد حذفه:", self.keyboard(user_id, path, data, mode="cancel"))
                return
            self.store.save(data)
            self._send(chat_id, "اختر إجراءً من أزرار إدارة المشرفين.", self.keyboard(user_id, path, data, mode="admins"))
            return

        if action in {"add_admin", "remove_admin"}:
            try:
                target_id = int(text)
                if target_id <= 0:
                    raise ValueError
            except Exception:
                self.store.save(data)
                self._send(chat_id, "⚠️ أرسل رقم ID صحيحًا أو اضغط إلغاء.", self.keyboard(user_id, path, data, mode="cancel"))
                return
            admins = [int(x) for x in data.get("admins", [])]
            if action == "add_admin":
                if target_id not in admins:
                    admins.append(target_id)
                result = f"✅ أصبح {target_id} مشرفًا."
            else:
                if target_id == PRIMARY_ADMIN_ID:
                    self.store.save(data)
                    self._send(chat_id, "⚠️ لا يمكن حذف المشرف الرئيسي.", self.keyboard(user_id, path, data, mode="cancel"))
                    return
                admins = [x for x in admins if x != target_id]
                result = f"✅ تم حذف المشرف {target_id}."
            data["admins"] = admins
            self._set_pending(data, chat_id, {"action": "admins_menu", "path": path})
            self.store.save(data)
            self._send(chat_id, result + "\n\n" + self.admins_text(data), self.keyboard(user_id, path, data, mode="admins"))
            return

        self._clear_pending(data, chat_id)
        self.store.save(data)
        self._send_home(chat_id, user_id, data, path, "تم إلغاء الإجراء غير المعروف.")

    @staticmethod
    def _path_label(path: List[str]) -> str:
        return BTN_ROOT if not path else " / ".join(path)

    def _parse_path_label(self, data: Dict[str, Any], label: str) -> Optional[List[str]]:
        for path in self.store.all_folder_paths(data):
            if self._path_label(path) == label:
                return path
        return None

    def _order_text(self, data: Dict[str, Any], path: List[str], selected_id: str) -> str:
        node = self.store.get_node(data, path) or {"items": []}
        lines = ["↕️ ترتيب المحتوى (المحدد بسهم):"]
        for idx, item in enumerate(node.get("items", []), start=1):
            marker = "⬅️" if str(item.get("id")) == selected_id else ""
            lines.append(f"{idx}. {item.get('name')} {marker}")
        lines.append("\nاستخدم ⬆️ رفع / ⬇️ خفض ثم ✅ إنهاء.")
        return "\n".join(lines)

    def _send_backup(self, chat_id: int, data: Dict[str, Any]) -> None:
        payload = self.store.export_bytes(data)
        stamp = datetime.now(KHARTOUM).strftime("%Y%m%d-%H%M")
        buffer = io.BytesIO(payload)
        buffer.name = f"apex-backup-{stamp}.json"
        document: Any = buffer
        input_file = getattr(types, "InputFile", None)
        if input_file is not None:
            try:
                document = input_file(buffer)
            except Exception:
                document = buffer
        self.bot.send_document(chat_id, document, caption="💾 نسخة احتياطية من بيانات البوت")

    def admins_text(self, data: Dict[str, Any]) -> str:
        lines = ["👑 المشرفون الحاليون:"]
        for admin_id in data.get("admins", []):
            suffix = " (الرئيسي)" if int(admin_id) == PRIMARY_ADMIN_ID else ""
            lines.append(f"• {admin_id}{suffix}")
        return "\n".join(lines)

    def users_text(self, data: Dict[str, Any]) -> str:
        admin_ids = {int(x) for x in data.get("admins", [])}
        students = [
            (uid, rec) for uid, rec in data.get("users", {}).items() if int(uid) not in admin_ids
        ]
        students.sort(key=lambda kv: str(kv[1].get("first_seen") or ""))
        lines = [f"👥 الطلاب المسجلون: {len(students)}"]
        for user_id, record in students[:30]:
            name = record.get("name") or "بدون اسم"
            username = f" @{record['username']}" if record.get("username") else ""
            joined = str(record.get("first_seen") or "")[:10]
            banned = " 🚫" if record.get("banned") else ""
            lines.append(f"• {name}{username} — {user_id} — انضم {joined} — تحميلات {len(record.get('history', []))}{banned}")
        if len(students) > 30:
            lines.append(f"... و{len(students) - 30} طالب آخر")
        return "\n".join(lines)

    def stats_text(self, data: Dict[str, Any]) -> str:
        sections, items = self.store.counts(data)
        admin_ids = {int(x) for x in data.get("admins", [])}
        users = {
            user_id: record
            for user_id, record in data.get("users", {}).items()
            if int(user_id) not in admin_ids
        }
        stats = data.get("stats", {})
        downloads_today = int(stats.get("downloads_by_day", {}).get(today_khartoum()) or 0)
        week_ago = datetime.now(timezone.utc).timestamp() - 7 * 86400
        joined_week = 0
        for record in users.values():
            try:
                if datetime.fromisoformat(str(record.get("first_seen"))).timestamp() >= week_ago:
                    joined_week += 1
            except Exception:
                continue
        banned = sum(1 for record in users.values() if record.get("banned"))
        lines = [
            "📊 إحصائيات البوت",
            f"👥 الطلاب المسجلون: {len(users)} (جدد هذا الأسبوع: {joined_week})",
            f"📁 الأقسام: {sections}",
            f"📄 عناصر المحتوى: {items}",
            f"⬇️ التحميلات اليوم: {downloads_today} | الكلي: {int(stats.get('downloads_total') or 0)}",
            f"👑 المشرفون: {len(data.get('admins', []))} | 🚫 المحظورون: {banned}",
            f"🕐 إذاعات مجدولة قادمة: {len(data.get('scheduled', []))}",
        ]
        top = self._top_items(data, limit=5)
        if top:
            lines.append("\n🔥 الأعلى تحميلًا:")
            for _path, item in top:
                lines.append(f"• {item.get('name')} — {int(item.get('downloads') or 0)}")
        recent = sorted(users.items(), key=lambda kv: str(kv[1].get("last_seen") or ""), reverse=True)[:5]
        if recent:
            lines.append("\n🕘 أحدث الطلاب نشاطًا:")
            for user_id, record in recent:
                name = record.get("name") or "بدون اسم"
                username = f" @{record['username']}" if record.get("username") else ""
                lines.append(f"• {name}{username} — {user_id} — {record.get('last_seen', '')}")
        return "\n".join(lines)

    def broadcast(self, message: Any, data: Dict[str, Any]) -> Tuple[int, int]:
        item = extract_payload(message, "إعلان", int(message.from_user.id))
        if item is None:
            return 0, 0
        return self.broadcast_item(item, data)

    def broadcast_item(self, item: Dict[str, Any], data: Dict[str, Any]) -> Tuple[int, int]:
        admin_ids = {int(x) for x in data.get("admins", [])}
        recipients: List[int] = []
        for user_id, record in data.get("users", {}).items():
            try:
                if int(user_id) in admin_ids or record.get("banned"):
                    continue
                recipients.append(int(record.get("last_chat_id") or user_id))
            except Exception:
                continue
        if self.send_queue is not None:
            # Broadcasts ride the queue at low priority so interactive
            # replies to browsing students always go first.
            futures = [
                self.send_queue.submit(
                    (lambda cid=chat_id: self._send_broadcast_item(cid, item)),
                    priority=SendQueue.PRIORITY_BROADCAST,
                )
                for chat_id in recipients
            ]
            sent = 0
            failed = 0
            for future in futures:
                try:
                    future.result()
                    sent += 1
                except Exception:
                    failed += 1
            return sent, failed
        sent = 0
        failed = 0
        for chat_id in recipients:
            if self._broadcast_one(chat_id, item):
                sent += 1
            else:
                failed += 1
            # Telegram allows roughly 30 messages/second to different chats;
            # 20/second leaves headroom and avoids most flood limits.
            self.sleep(0.05)
        return sent, failed

    def _broadcast_one(self, chat_id: int, item: Dict[str, Any]) -> bool:
        for attempt in range(2):
            try:
                self._send_broadcast_item(chat_id, item)
                return True
            except Exception as exc:
                retry_after = self._retry_after_seconds(exc)
                if retry_after is not None and attempt == 0:
                    logger.warning("Telegram flood limit; waiting %s seconds", retry_after)
                    self.sleep(min(retry_after, 60))
                    continue
                logger.warning("Broadcast to %s failed: %s", chat_id, exc)
                return False
        return False

    def _send_broadcast_item(self, chat_id: int, item: Dict[str, Any]) -> None:
        if item["type"] == "text":
            self._send(chat_id, f"📢 إعلان مهم:\n\n{item['text']}")
            return
        if item["type"] == "link":
            self._send(chat_id, f"📢 إعلان مهم:\n\n{item['url']}")
            return
        caption = "📢 إعلان مهم" + (f"\n{item['caption']}" if item.get("caption") else "")
        method = getattr(self.bot, f"send_{item['type']}")
        if item["type"] == "sticker":
            method(chat_id, item["file_id"])
        else:
            method(chat_id, item["file_id"], caption=caption[:1024])

    def run_due_broadcasts(self, now: Optional[datetime] = None) -> int:
        with self._lock:
            return self._run_due_broadcasts_locked(now)

    def _run_due_broadcasts_locked(self, now: Optional[datetime] = None) -> int:
        self.store.flush()
        data = self.store.load()
        now = now or datetime.now(timezone.utc)
        due: List[Dict[str, Any]] = []
        remaining: List[Dict[str, Any]] = []
        for entry in data.get("scheduled", []):
            try:
                at = datetime.fromisoformat(str(entry.get("at")))
                if at.tzinfo is None:
                    at = at.replace(tzinfo=timezone.utc)
            except Exception:
                continue
            (due if at <= now else remaining).append(entry)
        if not due:
            return 0
        data["scheduled"] = remaining
        self.store.save(data)
        for entry in due:
            sent, failed = self.broadcast_item(entry["payload"], data)
            logger.info("Scheduled broadcast %s sent=%s failed=%s", entry.get("id"), sent, failed)
        return len(due)

    @staticmethod
    def _retry_after_seconds(exc: Exception) -> Optional[float]:
        return retry_after_seconds(exc)

    # ---------- inline mode ----------
    def build_inline_results(self, data: Dict[str, Any], query: str, limit: int = 20) -> List[Dict[str, Any]]:
        entries = self.store.search(data, query, limit=limit) if query.strip() else self._recent_items(data, limit=limit)
        results: List[Dict[str, Any]] = []
        for path, item in entries:
            results.append(
                {
                    "id": str(item.get("id")),
                    "title": str(item.get("name") or "محتوى"),
                    "description": " / ".join(path) if path else "مكتبة الدفعة",
                    "type": str(item.get("type") or "text"),
                    "file_id": item.get("file_id"),
                    "url": item.get("url"),
                    "text": item.get("text"),
                    "caption": item.get("caption") or "",
                    "comment": item.get("comment") or "",
                }
            )
        return results

    def handle_inline_query(self, query: Any) -> None:
        try:
            data = self.store.load()
            descriptors = self.build_inline_results(data, str(getattr(query, "query", "") or ""))
            results = [self._to_inline_result(d) for d in descriptors]
            self.bot.answer_inline_query(query.id, results, cache_time=30)
        except Exception:
            logger.exception("Inline query failed")

    def _to_inline_result(self, descriptor: Dict[str, Any]) -> Any:
        item_id = descriptor["id"]
        title = descriptor["title"]
        caption = (
            f"📄 {title}"
            + (f"\n{descriptor['caption']}" if descriptor.get("caption") else "")
            + (f"\n💬 {descriptor['comment']}" if descriptor.get("comment") else "")
        )[:1024]
        item_type = descriptor["type"]
        file_id = descriptor.get("file_id")
        if file_id and item_type == "document":
            return types.InlineQueryResultCachedDocument(item_id, title, file_id, caption=caption, description=descriptor["description"])
        if file_id and item_type == "photo":
            return types.InlineQueryResultCachedPhoto(item_id, file_id, title=title, caption=caption, description=descriptor["description"])
        if file_id and item_type == "video":
            return types.InlineQueryResultCachedVideo(item_id, title, file_id, caption=caption, description=descriptor["description"])
        if file_id and item_type == "audio":
            return types.InlineQueryResultCachedAudio(item_id, title, file_id, caption=caption)
        if file_id and item_type == "voice":
            return types.InlineQueryResultCachedVoice(item_id, title, file_id, caption=caption)
        if file_id and item_type in {"animation", "sticker", "video_note"}:
            return types.InlineQueryResultCachedDocument(item_id, title, file_id, caption=caption, description=descriptor["description"])
        text = descriptor.get("url") or descriptor.get("text") or title
        return types.InlineQueryResultArticle(
            item_id,
            title,
            types.InputTextMessageContent(f"📄 {title}\n{text}"),
            description=descriptor["description"],
        )


# ---------- TeleBot / Flask wiring ----------
_store = DataStore(DATA_FILE)
_bot: Any = None
_service: Optional[BotService] = None
_scheduler_started = False


def create_bot(token: Optional[str] = TOKEN) -> Tuple[Any, BotService]:
    if telebot is None:
        raise RuntimeError("pyTelegramBotAPI is not installed")
    if not token:
        raise RuntimeError("TOKEN environment variable is missing")
    bot = telebot.TeleBot(token, threaded=True, num_threads=BOT_THREADS, parse_mode=None)
    _store.write_debounce = WRITE_DEBOUNCE_SECONDS
    service = BotService(bot, _store, send_queue=SendQueue(rate_per_sec=SEND_RATE_PER_SEC))

    @bot.message_handler(content_types=ALL_CONTENT_TYPES)
    def _dispatch(message: Any) -> None:
        service.handle_message(message)

    @bot.callback_query_handler(func=lambda call: True)
    def _dispatch_callback(call: Any) -> None:
        service.handle_callback(call)

    @bot.inline_handler(func=lambda query: True)
    def _dispatch_inline(query: Any) -> None:
        service.handle_inline_query(query)

    @bot.channel_post_handler(func=lambda message: True)
    def _dispatch_channel_post(message: Any) -> None:
        service.handle_channel_post(message)

    return bot, service


def get_bot() -> Tuple[Any, BotService]:
    global _bot, _service
    if _bot is None or _service is None:
        _bot, _service = create_bot()
    return _bot, _service


def setup_webhook() -> str:
    bot, _ = get_bot()
    if not APP_URL:
        raise RuntimeError("APP_URL environment variable is missing")
    clean_url = APP_URL.replace("https://", "").replace("http://", "").rstrip("/")
    secret = WEBHOOK_SECRET or TOKEN
    bot.remove_webhook()
    time.sleep(0.5)
    bot.set_webhook(url=f"https://{clean_url}/webhook/{secret}")
    return f"https://{clean_url}/webhook/{secret}"


def start_scheduler(service: BotService) -> None:
    global _scheduler_started
    if _scheduler_started:
        return
    _scheduler_started = True

    def loop() -> None:
        while True:
            try:
                service.run_due_broadcasts()
            except Exception:
                logger.exception("Scheduled broadcast check failed")
            time.sleep(30)

    threading.Thread(target=loop, name="apex-bot-scheduler", daemon=True).start()


if Flask is not None:
    app = Flask(__name__)

    @app.get("/")
    def health_root():
        return jsonify({"ok": True, "service": "apex-telegram-bot", "mode": BOT_MODE})

    @app.get("/health")
    def health():
        return jsonify({"ok": True, "service": "apex-telegram-bot", "mode": BOT_MODE})

    def _process_webhook(secret: str):
        expected = WEBHOOK_SECRET or TOKEN
        if not expected or secret != expected:
            return "forbidden", 403
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return "forbidden", 403
        bot, service = get_bot()
        update = telebot.types.Update.de_json(request.get_data().decode("utf-8"))
        bot.process_new_updates([update])
        try:
            service.run_due_broadcasts()
        except Exception:
            logger.exception("Scheduled broadcast check failed")
        return "ok", 200

    @app.post("/webhook/<secret>")
    def receive_update(secret: str):
        return _process_webhook(secret)

    @app.post("/<secret>")
    def receive_update_legacy(secret: str):
        return _process_webhook(secret)
else:  # pragma: no cover
    app = None


def main() -> None:
    if BOT_MODE == "webhook":
        if app is None:
            raise RuntimeError("Flask is not installed")
        try:
            url = setup_webhook()
            logger.info("Webhook configured: %s", url)
        except Exception:
            logger.exception("Webhook setup failed; the web server will still start")
        _bot_instance, service = get_bot()
        start_scheduler(service)
        app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
        return

    bot, service = get_bot()
    bot.remove_webhook()
    start_scheduler(service)
    logger.info("Starting APEX Telegram bot in polling mode; data file: %s", DATA_FILE)
    while True:
        try:
            bot.infinity_polling(
                timeout=30,
                long_polling_timeout=30,
                skip_pending=True,
                allowed_updates=["message", "callback_query", "inline_query", "channel_post"],
            )
        except Exception:
            # Network/proxy drops must not kill the bot: back off and resume
            # polling; skip_pending drops the stale backlog safely.
            logger.exception("Polling interrupted; resuming in 5 seconds")
            time.sleep(5)


if BOT_MODE == "webhook":
    # Under gunicorn, main() is not called. Configure the webhook once at
    # import time when the host provides APP_URL/RENDER_EXTERNAL_URL.
    try:
        setup_webhook()
        _bot_instance, _service_instance = get_bot()
        start_scheduler(_service_instance)
        logger.info("Webhook configured at import time")
    except Exception:
        logger.exception("Webhook setup at import time failed")


if __name__ == "__main__":
    main()
