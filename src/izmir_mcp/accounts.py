"""Kullanıcı hesapları: girdi doğrulama, oturum/veri deposu ve Supabase Auth istemcisi.

Şifreyi biz saklamayız (Supabase Auth). Supabase'in jetonlarını da saklamayız: başarılı girişten sonra kendi
oturumumuzu açarız; çerezde rastgele bir jeton, veritabanında yalnız onun sha256'sı durur.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

FAV_KINDS = ("stops", "lines", "pharmacies", "weather")
FAV_MAX = 30
FAV_TEXT_MAX = 200
CHAT_MAX = 20
CHAT_MSGS = 40
CHAT_TITLE_MAX = 60
MAX_CHAT_BYTES = 256_000
MAX_BODY_BYTES = 300_000
EMAIL_MAX = 254
PASSWORD_MIN, PASSWORD_MAX = 8, 72
CHAT_ID_RE = re.compile(r"^[a-z0-9]{1,40}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def clean_email(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    email = raw.strip().lower()
    if len(email) > EMAIL_MAX or not _EMAIL_RE.match(email):
        return None
    return email


def valid_password(raw: Any) -> bool:
    return isinstance(raw, str) and PASSWORD_MIN <= len(raw) <= PASSWORD_MAX


def _text(v: Any) -> str | None:
    return v[:FAV_TEXT_MAX] if isinstance(v, str) else None


def _coord(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def clean_favs(raw: Any) -> dict[str, list[dict[str, Any]]] | None:
    """Sayfadaki loadFavs ile aynı kurallar: bilinen türler, geçerli `key`, tekrar yok, tür başına en fazla 30."""
    if not isinstance(raw, dict):
        return None
    out: dict[str, list[dict[str, Any]]] = {}
    for kind in FAV_KINDS:
        items = raw.get(kind)
        seen: set[str] = set()
        clean: list[dict[str, Any]] = []
        for f in items if isinstance(items, list) else []:
            if not isinstance(f, dict) or not isinstance(f.get("key"), str) or not f["key"].strip():
                continue
            key = f["key"][:FAV_TEXT_MAX]
            if key in seen:
                continue
            seen.add(key)
            clean.append({"key": key, "name": _text(f.get("name")), "address": _text(f.get("address")),
                          "phone": _text(f.get("phone")), "lat": _coord(f.get("lat")), "lon": _coord(f.get("lon"))})
            if len(clean) == FAV_MAX:
                break
        out[kind] = clean
    return out


def clean_chat(chat_id: Any, raw: Any) -> dict[str, Any] | None:
    """Sayfadaki loadChats kuralları + boyut sınırı. Asistan mesajının ek alanları (places, trip...) korunur."""
    if not isinstance(chat_id, str) or not CHAT_ID_RE.match(chat_id) or not isinstance(raw, dict):
        return None
    title, at, msgs = raw.get("title"), raw.get("at"), raw.get("msgs")
    if not isinstance(title, str) or not isinstance(msgs, list):
        return None
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
        return None
    for m in msgs:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant") or not isinstance(m.get("content"), str):
            return None
    chat = {"id": chat_id, "title": title[:CHAT_TITLE_MAX], "at": int(at), "msgs": msgs[-CHAT_MSGS:]}
    if len(json.dumps(chat, ensure_ascii=False).encode()) > MAX_CHAT_BYTES:
        return None
    return chat
