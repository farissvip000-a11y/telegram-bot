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

RESERVED_NAMES = {
    BTN_BACK, BTN_HOME, BTN_REFRESH, BTN_HELP, BTN_SEARCH, BTN_FAVORITES,
    BTN_RECENT, BTN_TOP, BTN_HISTORY, BTN_NEXT_PAGE, BTN_PREV_PAGE,
    BTN_ADD_SECTION, BTN_ADD_CONTENT, BTN_BULK, BTN_ADMIN, BTN_STATS,
    BTN_BROADCAST, BTN_SCHEDULE, BTN_DELETE, BTN_RENAME, BTN_MOVE,
    BTN_REORDER, BTN_DESC, BTN_EDIT_START, BTN_PIN, BTN_USERS, BTN_BAN,
    BTN_BACKUP, BTN_RESTORE, BTN_ADMINS, BTN_ADD_ADMIN, BTN_REMOVE_ADMIN, BTN_MAP, BTN_CHECK_TREE,
    BTN_LIST_ADMINS, BTN_CANCEL, BTN_CONFIRM_DELETE, BTN_DONE, BTN_UP,
    BTN_DOWN, BTN_ROOT,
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
    "📚 شيتات ومحاضرات المقررات الدراسية في مكان واحد 💙\n\n"
    "اختر السنة الدراسية للبدء، أو استخدم 🔍 بحث للوصول السريع."
)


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
    """Empty Sennar medicine curriculum skeleton: year -> semester -> subject."""
    years: Dict[str, Dict[str, List[str]]] = {
        "السنة الأولى": {
            "السمستر الأول": ["التشريح", "علم الأنسجة", "علم الأجنة", "الكيمياء الحيوية", "الفسيولوجي", "مهارات الاتصال"],
            "السمستر الثاني": ["التشريح", "الفسيولوجي", "الكيمياء الحيوية", "علم الأنسجة", "الوراثة", "الإحصاء الطبي"],
        },
        "السنة الثانية": {
            "السمستر الأول": ["الجهاز العضلي الهيكلي (Musculoskeletal)", "الجهاز العصبي", "الباثولوجي", "الفارماكولوجي", "المايكروبيولوجي", "الطب المجتمعي"],
            "السمستر الثاني": ["الجهاز القلبي الوعائي", "الجهاز التنفسي", "الجهاز الهضمي", "الباثولوجي", "الفارماكولوجي", "الطفيليات"],
        },
        "السنة الثالثة": {
            "السمستر الأول": ["الجهاز البولي", "الغدد الصماء", "الدم والمناعة", "الباثولوجي", "الفارماكولوجي", "المايكروبيولوجي"],
            "السمستر الثاني": ["الباطنية", "الجراحة", "طب المجتمع", "الفارماكولوجي السريري", "الأشعة", "التخدير"],
        },
        "السنة الرابعة": {
            "السمستر الأول": ["الباطنية", "الجراحة", "النساء والتوليد", "طب الأطفال", "الطب النفسي", "طب العيون"],
            "السمستر الثاني": ["الباطنية", "الجراحة", "النساء والتوليد", "طب الأطفال", "الأنف والأذن والحنجرة", "الأمراض الجلدية"],
        },
        "السنة الخامسة": {
            "السمستر الأول": ["الباطنية", "الجراحة العامة", "النساء والتوليد", "طب الأطفال", "طب الطوارئ", "الطب الشرعي"],
            "السمستر الثاني": ["الباطنية", "الجراحة", "النساء والتوليد", "طب الأطفال", "طب الأسرة", "الصحة العامة"],
        },
        "السنة السادسة": {
            "السمستر الأول": ["الامتياز - الباطنية", "الامتياز - الجراحة", "الامتياز - النساء والتوليد", "الامتياز - طب الأطفال", "الامتياز - الطوارئ"],
            "السمستر الثاني": ["الامتياز - طب الأسرة", "الامتياز - الطب النفسي", "الامتياز - الأشعة", "الامتياز - التخدير", "مشروع التخرج"],
        },
    }
    structure: Dict[str, Any] = {}
    for year, semesters in years.items():
        year_node: Dict[str, Any] = {"desc": "", "sub": {}, "items": []}
        for semester, subjects in semesters.items():
            semester_node: Dict[str, Any] = {"desc": "", "sub": {}, "items": []}
            for subject in subjects:
                semester_node["sub"][subject] = _subject_node()
            year_node["sub"][semester] = semester_node
        structure[year] = year_node
    return structure


def default_data() -> Dict[str, Any]:
    return {
        "structure": sennar_skeleton(),
        "settings": {
            "start_msg": START_MSG_DEFAULT,
            "pinned": "",
            "root_desc": "",
            "seeded_skeleton": True,
        },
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
    """JSON storage with atomic writes, daily backups, and normalization."""

    def __init__(self, path: Path | str = DATA_FILE):
        self.path = Path(path)
        self.backup_dir = self.path.parent / "backups"

    def load(self) -> Dict[str, Any]:
        if not self.path.exists():
            return default_data()
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if not isinstance(raw, dict):
                raise ValueError("data root is not an object")
            return self.normalize(raw)
        except Exception:
            logger.exception("Could not read %s; starting from a safe default", self.path)
            self._backup_corrupt_file()
            return default_data()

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
        data = self.normalize(copy.deepcopy(data))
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
        base = default_data()
        if not isinstance(data, dict):
            return base
        for key, value in base.items():
            data.setdefault(key, copy.deepcopy(value))
        if not isinstance(data.get("structure"), dict):
            data["structure"] = {}
        if not isinstance(data.get("settings"), dict):
            data["settings"] = {}
        data["settings"].setdefault("start_msg", base["settings"]["start_msg"])
        data["settings"].setdefault("pinned", "")
        data["settings"].setdefault("root_desc", "")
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
        if not data["structure"] and not data["settings"].get("seeded_skeleton"):
            data["structure"] = sennar_skeleton()
            data["settings"]["seeded_skeleton"] = True

        data["chat_paths"] = {
            str(chat_id): [str(part) for part in path]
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
        for item in items:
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
            clean_items.append(clean)
        return {
            "desc": str(node.get("desc") or ""),
            "sub": self._normalize_structure(sub),
            "items": clean_items,
        }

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
        node.setdefault("items", []).append(item)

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
                " ".join([str(item.get("name") or ""), str(item.get("caption") or ""), " ".join(path)])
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
    ):
        self.bot = bot
        self.store = store
        self.sleep = sleep
        self.rate_limiter = rate_limiter or RateLimiter()

    # ---------- entry points ----------
    def handle_message(self, message: Any) -> None:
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
        try:
            self._handle_callback(call)
        except Exception:
            logger.exception("Unhandled error while processing a callback query")
            self._answer_callback(call, "⚠️ حدث خطأ، جرّب مرة أخرى.")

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

        if text.startswith("/start"):
            self.store.set_path(data, chat_id, [])
            self.store.save(data)
            self._send_home(chat_id, user_id, data, [], data["settings"]["start_msg"])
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
        if text == BTN_MAP or text.startswith("/map"):
            self.store.save(data)
            self._send_tree_map(chat_id, data, page=0)
            return

        if text in {
            BTN_ADD_SECTION, BTN_ADD_CONTENT, BTN_BULK, BTN_STATS, BTN_BROADCAST,
            BTN_SCHEDULE, BTN_DELETE, BTN_RENAME, BTN_MOVE, BTN_REORDER,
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
            self.store.save(data)
            self._send_item_card(chat_id, user_id, data, path, item)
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
            if self.send_content(chat_id, item):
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
            markup.add(types.KeyboardButton(BTN_DONE), types.KeyboardButton(BTN_CANCEL))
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
            markup.add(types.KeyboardButton(BTN_BULK), types.KeyboardButton(BTN_DELETE))
            markup.add(types.KeyboardButton(BTN_RENAME), types.KeyboardButton(BTN_MOVE))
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

        if is_admin:
            markup.add(types.KeyboardButton(BTN_ADD_SECTION), types.KeyboardButton(BTN_ADD_CONTENT))
            markup.add(types.KeyboardButton(BTN_ADMIN))
        return markup

    def _chat_id_for_page(self, data: Dict[str, Any], user_id: int) -> int:
        record = data.get("users", {}).get(str(int(user_id)), {})
        return int(record.get("last_chat_id") or user_id)

    def _send(self, chat_id: int, text: str, markup: Any = None, **kwargs: Any) -> Any:
        return self.bot.send_message(chat_id, text, reply_markup=markup, **kwargs)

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
                lines.append("\nاختر من الأزرار:")
            text = "\n".join(lines)
        self._send(chat_id, text, self.keyboard(user_id, path, data))

    def _item_card(self, user_id: int, data: Dict[str, Any], path: List[str], item: Dict[str, Any]) -> Tuple[str, Any]:
        item_id = str(item.get("id"))
        favorites = data.get("users", {}).get(str(int(user_id)), {}).get("favorites", [])
        is_favorite = item_id in favorites
        location = " › ".join(["🏠 الرئيسية"] + list(path))
        lines = [
            f"{TYPE_LABELS.get(str(item.get('type')), '📄')} {item.get('name')}",
            f"📍 {location}",
            f"⬇️ التحميلات: {int(item.get('downloads') or 0)}",
        ]
        if item.get("caption"):
            lines.append(str(item["caption"]))
        markup = types.InlineKeyboardMarkup(row_width=3)
        markup.add(
            types.InlineKeyboardButton("⬇️ تحميل", callback_data=f"dl:{item_id}"),
            types.InlineKeyboardButton("💔 إزالة من المفضلة" if is_favorite else "⭐ مفضلة", callback_data=f"fav:{item_id}"),
            types.InlineKeyboardButton("🔗 مشاركة", switch_inline_query=str(item.get("name") or "")),
        )
        return "\n".join(lines), markup

    def _send_item_card(self, chat_id: int, user_id: int, data: Dict[str, Any], path: List[str], item: Dict[str, Any]) -> None:
        text, markup = self._item_card(user_id, data, path, item)
        self._send(chat_id, text, markup)

    def _refresh_item_card(self, call: Any, user_id: int, data: Dict[str, Any], path: List[str], item: Dict[str, Any]) -> None:
        text, markup = self._item_card(user_id, data, path, item)
        try:
            self.bot.edit_message_text(
                text,
                chat_id=int(call.message.chat.id),
                message_id=int(call.message.message_id),
                reply_markup=markup,
            )
        except Exception:
            logger.exception("Could not refresh item card")

    def _items_inline_markup(self, entries: List[Tuple[List[str], Dict[str, Any]]]) -> Any:
        markup = types.InlineKeyboardMarkup(row_width=1)
        for path, item in entries:
            label = str(item.get("name") or "محتوى")
            if path:
                label += " — " + " › ".join(path[-2:])
            markup.add(types.InlineKeyboardButton(label[:60], callback_data=f"dl:{item.get('id')}"))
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
            try:
                self.bot.edit_message_text(text, chat_id=chat_id, message_id=edit_message_id, reply_markup=markup)
                return
            except Exception:
                logger.exception("Could not edit tree map message")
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

    def send_content(self, chat_id: int, item: Dict[str, Any]) -> bool:
        item_type = str(item.get("type") or "text")
        name = str(item.get("name") or "محتوى")
        caption = str(item.get("caption") or "").strip()
        full_caption = f"📄 {name}" + (f"\n{caption}" if caption else "")

        def deliver() -> None:
            if item_type == "link":
                self._send(chat_id, f"🔗 {name}\n{item.get('url', '')}")
                return
            if item_type == "text":
                self._send(chat_id, f"📄 {name}\n\n{item.get('text', '')}")
                return
            file_id = item.get("file_id")
            if not file_id:
                raise ValueError("missing file_id")
            method = getattr(self.bot, f"send_{item_type}", None)
            if method is None:
                raise ValueError(f"unsupported type {item_type}")
            if item_type == "sticker":
                method(chat_id, file_id)
            else:
                method(chat_id, file_id, caption=full_caption[:1024])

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
            "• اضغط اسم المحتوى ثم ⬇️ تحميل لاستلامه.\n"
            "• 🔍 بحث للوصول السريع، ⭐ المفضلة لحفظ المهم، 🔥 الأكثر تحميلًا لما يطلبه زملاؤك.\n"
            "• 🌳 خريطة المكتبة تعرض الشجرة كاملة: سنة › سمستر › مادة › محاضرات/شيتات/امتحانات/تسجيلات.\n"
            "• يمكنك البحث والمشاركة من أي محادثة بكتابة @Med_23_24_Sennar_bot ثم كلمة البحث.\n"
            "• ⬅️ رجوع للعودة خطوة، و🏠 الرئيسية للبداية."
        )
        if is_admin:
            text += (
                "\n\n👑 للمشرف:\n"
                "• ➕ إضافة قسم و📥 إضافة محتوى داخل المسار الحالي، و📥 إضافة جماعية لعدة ملفات دفعة واحدة.\n"
                "• ✏️ إعادة تسمية، 📦 نقل، ↕️ ترتيب، 📝 وصف القسم، 🗑️ حذف مع تأكيد.\n"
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
        if text in {BTN_DELETE, BTN_RENAME, BTN_MOVE}:
            if not entries:
                self.store.save(data)
                self._send(chat_id, "لا توجد عناصر في هذا المسار.", self.keyboard(user_id, path, data, mode="admin"))
                return
            action = {BTN_DELETE: "delete_select", BTN_RENAME: "rename_select", BTN_MOVE: "move_select"}[text]
            prompt = {
                "delete_select": "🗑️ اختر العنصر المراد حذفه:",
                "rename_select": "✏️ اختر العنصر المراد إعادة تسميته:",
                "move_select": "📦 اختر العنصر المراد نقله:",
            }[action]
            self._set_pending(data, chat_id, {"action": action, "path": path})
            self.store.save(data)
            self._send(chat_id, prompt, self.keyboard(user_id, path, data, mode="select", entries=entries))
            return
        if text == BTN_REORDER:
            items = [str(i["name"]) for i in node.get("items", [])]
            if len(items) < 2:
                self.store.save(data)
                self._send(chat_id, "تحتاج إلى عنصري محتوى على الأقل للترتيب.", self.keyboard(user_id, path, data, mode="admin"))
                return
            self._set_pending(data, chat_id, {"action": "reorder_select", "path": path})
            self.store.save(data)
            self._send(chat_id, "↕️ اختر المحتوى المراد تحريكه:", self.keyboard(user_id, path, data, mode="select", entries=items))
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

        if action == "add_section":
            try:
                name = clean_name(text)
                self.store.add_section(data, path, name)
            except ValueError as exc:
                self.store.save(data)
                self._send(chat_id, f"⚠️ {exc}\nأرسل اسمًا آخر أو اضغط إلغاء.", self.keyboard(user_id, path, data, mode="cancel"))
                return
            self._clear_pending(data, chat_id)
            self.store.set_path(data, chat_id, path)
            self.store.save(data)
            self._send_home(chat_id, user_id, data, path, f"✅ تمت إضافة القسم «{name}».")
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
            self._set_pending(data, chat_id, {"action": "add_content_payload", "path": path, "name": name})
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
            self.store.set_path(data, chat_id, path)
            self.store.save(data)
            self._send_home(chat_id, user_id, data, path, f"✅ تمت إضافة المحتوى «{name}».")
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

        if action in {"delete_select", "rename_select", "move_select"}:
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
            self._set_pending(data, chat_id, {"action": "move_dest", "path": path, "name": text})
            self.store.save(data)
            self._send(chat_id, f"📦 اختر وجهة نقل «{text}»:", self.keyboard(user_id, path, data, mode="dest", entries=destinations))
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

        if action == "move_dest":
            dest_path = self._parse_path_label(data, text)
            if dest_path is None:
                destinations = [self._path_label(p) for p in self.store.all_folder_paths(data)]
                self.store.save(data)
                self._send(chat_id, "اختر وجهة من الأزرار.", self.keyboard(user_id, path, data, mode="dest", entries=destinations))
                return
            try:
                self.store.move_entry(data, path, str(pending.get("name") or ""), dest_path)
            except ValueError as exc:
                self.store.save(data)
                self._send(chat_id, f"⚠️ {exc}", self.keyboard(user_id, path, data, mode="cancel"))
                return
            self._clear_pending(data, chat_id)
            self.store.set_path(data, chat_id, dest_path)
            self.store.save(data)
            self._send_home(chat_id, user_id, data, dest_path, f"✅ تم نقل «{pending.get('name')}» إلى هنا.")
            return

        if action == "reorder_select":
            node = self.store.get_node(data, path) or {"items": []}
            item = self.store.find_item(node, text)
            if item is None:
                items = [str(i["name"]) for i in node.get("items", [])]
                self.store.save(data)
                self._send(chat_id, "اختر محتوى من الأزرار.", self.keyboard(user_id, path, data, mode="select", entries=items))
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
            elif text == BTN_DOWN and index < len(items) - 1:
                items[index + 1], items[index] = items[index], items[index + 1]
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
        caption = (f"📄 {title}" + (f"\n{descriptor['caption']}" if descriptor.get("caption") else ""))[:1024]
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
    bot = telebot.TeleBot(token, threaded=False, parse_mode=None)
    service = BotService(bot, _store)

    @bot.message_handler(content_types=ALL_CONTENT_TYPES)
    def _dispatch(message: Any) -> None:
        service.handle_message(message)

    @bot.callback_query_handler(func=lambda call: True)
    def _dispatch_callback(call: Any) -> None:
        service.handle_callback(call)

    @bot.inline_handler(func=lambda query: True)
    def _dispatch_inline(query: Any) -> None:
        service.handle_inline_query(query)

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
    bot.infinity_polling(timeout=30, long_polling_timeout=30, skip_pending=False)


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
