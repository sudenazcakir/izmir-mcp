"""Kullanıcı hesapları: girdi doğrulama, oturum/veri deposu ve Supabase Auth istemcisi.

Şifreyi biz saklamayız (Supabase Auth). Supabase'in jetonlarını da saklamayız: başarılı girişten sonra kendi
oturumumuzu açarız; çerezde rastgele bir jeton, veritabanında yalnız onun sha256'sı durur.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import httpx

from .breaker import breakers

log = logging.getLogger(__name__)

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
    # Üst sınır bayt: Supabase (bcrypt) 72 baytı kabul eder; ş, ğ, ı gibi harfler 2 bayt sayılır.
    return isinstance(raw, str) and len(raw) >= PASSWORD_MIN and len(raw.encode()) <= PASSWORD_MAX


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


# ---- oturum ve veri deposu ----

SESSION_CACHE_SECONDS = 60
Wipe = Literal["chats", "favs", "all"]


@dataclass(frozen=True)
class Session:
    user_id: str
    email: str


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


class SessionCache:
    """Doğrulanmış oturumlar 60 sn bellekte: her istekte veritabanına bağlanmamak için.

    Render tek örnek çalışır; çıkışta bu süreçteki kayıt silinir, böylece eski çerez hemen işe yaramaz.
    """

    def __init__(self, ttl: float = SESSION_CACHE_SECONDS, max_items: int = 10_000):
        self.ttl, self.max_items = ttl, max_items
        self.items: dict[bytes, tuple[Session, float]] = {}

    def get(self, token: str) -> Session | None:
        hit = self.items.get(token_hash(token))
        if hit is None:
            return None
        if time.monotonic() >= hit[1]:
            self.items.pop(token_hash(token), None)
            return None
        return hit[0]

    def put(self, token: str, session: Session, until: float) -> None:
        """`until`: oturumun bitişi (time.time); önbellek bundan uzun tutmaz."""
        if len(self.items) >= self.max_items:
            self.items.clear()
        left = min(self.ttl, until - time.time())
        if left > 0:
            self.items[token_hash(token)] = (session, time.monotonic() + left)

    def drop(self, token: str) -> None:
        self.items.pop(token_hash(token), None)


class AccountStore(Protocol):
    cache: SessionCache

    async def create_session(self, user_id: str, email: str, days: float) -> str: ...
    async def get_session(self, token: str) -> Session | None: ...
    async def delete_session(self, token: str) -> None: ...
    async def get_data(self, user_id: str) -> dict[str, Any]: ...
    async def put_favs(self, user_id: str, favs: dict[str, Any]) -> None: ...
    async def put_chat(self, user_id: str, chat: dict[str, Any]) -> None: ...
    async def delete_chat(self, user_id: str, chat_id: str) -> None: ...
    async def wipe(self, user_id: str, what: Wipe) -> None: ...


def new_token() -> str:
    return secrets.token_urlsafe(32)


class MemoryAccountStore:
    """Testler ve yerel deneme için bellekte depo. PgAccountStore ile aynı davranış."""

    def __init__(self) -> None:
        self.cache = SessionCache()
        self.sessions: dict[bytes, tuple[Session, float]] = {}  # hash -> (oturum, bitiş time.time)
        self.favs: dict[str, dict[str, Any]] = {}
        self.chats: dict[str, dict[str, dict[str, Any]]] = {}

    async def create_session(self, user_id: str, email: str, days: float) -> str:
        now = time.time()
        for h, (s, until) in list(self.sessions.items()):
            if s.user_id == user_id and until <= now:
                del self.sessions[h]
        token = new_token()
        self.sessions[token_hash(token)] = (Session(user_id, email), now + days * 86400)
        return token

    async def get_session(self, token: str) -> Session | None:
        if not token:
            return None
        cached = self.cache.get(token)
        if cached:
            return cached
        row = self.sessions.get(token_hash(token))
        if row is None or row[1] <= time.time():
            return None
        self.cache.put(token, row[0], row[1])
        return row[0]

    async def delete_session(self, token: str) -> None:
        self.cache.drop(token)
        self.sessions.pop(token_hash(token), None)

    async def get_data(self, user_id: str) -> dict[str, Any]:
        chats = sorted(self.chats.get(user_id, {}).values(), key=lambda c: c["at"], reverse=True)
        return {"favs": self.favs.get(user_id), "chats": [dict(c) for c in chats[:CHAT_MAX]]}

    async def put_favs(self, user_id: str, favs: dict[str, Any]) -> None:
        self.favs[user_id] = favs

    async def put_chat(self, user_id: str, chat: dict[str, Any]) -> None:
        mine = self.chats.setdefault(user_id, {})
        mine[chat["id"]] = dict(chat)
        for old in sorted(mine.values(), key=lambda c: c["at"], reverse=True)[CHAT_MAX:]:
            del mine[old["id"]]

    async def delete_chat(self, user_id: str, chat_id: str) -> None:
        self.chats.get(user_id, {}).pop(chat_id, None)

    async def wipe(self, user_id: str, what: Wipe) -> None:
        if what in ("chats", "all"):
            self.chats.pop(user_id, None)
        if what in ("favs", "all"):
            self.favs.pop(user_id, None)


# Postgres sorguları (psql ile de denenebilsin diye ayrı sabitler). user_id her zaman oturumdan gelir.
SQL_CREATE_SESSION = (
    "delete from app_sessions where user_id = %(user_id)s and expires_at <= now();"
    "insert into app_sessions (token_hash, user_id, email, expires_at) "
    "values (%(hash)s, %(user_id)s, %(email)s, now() + make_interval(secs => %(secs)s))"
)
SQL_GET_SESSION = (
    "select user_id::text as user_id, email, extract(epoch from expires_at)::float8 as until "
    "from app_sessions where token_hash = %(hash)s and expires_at > now()"
)
SQL_DELETE_SESSION = "delete from app_sessions where token_hash = %(hash)s"
SQL_GET_FAVS = "select data from user_favorites where user_id = %(user_id)s"
SQL_GET_CHATS = (
    "select id, title, at, msgs from user_chats where user_id = %(user_id)s order by at desc limit %(limit)s"
)
SQL_PUT_FAVS = (
    "insert into user_favorites (user_id, data) values (%(user_id)s, %(data)s::jsonb) "
    "on conflict (user_id) do update set data = excluded.data, updated_at = now()"
)
SQL_PUT_CHAT = (
    "insert into user_chats (user_id, id, title, at, msgs) "
    "values (%(user_id)s, %(id)s, %(title)s, %(at)s, %(msgs)s::jsonb) "
    "on conflict (user_id, id) do update set title = excluded.title, at = excluded.at, msgs = excluded.msgs, "
    "updated_at = now();"
    "delete from user_chats where user_id = %(user_id)s and id not in "
    "(select id from user_chats where user_id = %(user_id)s order by at desc limit %(limit)s)"
)
SQL_DELETE_CHAT = "delete from user_chats where user_id = %(user_id)s and id = %(id)s"
SQL_WIPE_CHATS = "delete from user_chats where user_id = %(user_id)s"
SQL_WIPE_FAVS = "delete from user_favorites where user_id = %(user_id)s"


class PgAccountStore:
    """Supabase Postgres (DATABASE_URL). db.py gibi her çağrıda kısa bir bağlantı açar."""

    def __init__(self, database_url: str):
        self.database_url = database_url
        self.cache = SessionCache()

    async def _run(self, *steps: tuple[str, dict[str, Any]], fetch: bool = False) -> list[list[dict[str, Any]]]:
        import psycopg
        from psycopg.rows import dict_row

        results: list[list[dict[str, Any]]] = []
        async with await psycopg.AsyncConnection.connect(self.database_url, row_factory=dict_row,
                                                         connect_timeout=5) as conn:
            for sql, params in steps:
                for part in sql.split(";"):
                    cur = await conn.execute(part, params)
                    if fetch and cur.description is not None:
                        results.append(list(await cur.fetchall()))
        return results

    async def create_session(self, user_id: str, email: str, days: float) -> str:
        token = new_token()
        await self._run((SQL_CREATE_SESSION, {"user_id": user_id, "email": email,
                                              "hash": token_hash(token), "secs": days * 86400}))
        return token

    async def get_session(self, token: str) -> Session | None:
        if not token:
            return None
        cached = self.cache.get(token)
        if cached:
            return cached
        rows = (await self._run((SQL_GET_SESSION, {"hash": token_hash(token)}), fetch=True))[0]
        if not rows:
            return None
        session = Session(rows[0]["user_id"], rows[0]["email"])
        self.cache.put(token, session, rows[0]["until"])
        return session

    async def delete_session(self, token: str) -> None:
        self.cache.drop(token)
        await self._run((SQL_DELETE_SESSION, {"hash": token_hash(token)}))

    async def get_data(self, user_id: str) -> dict[str, Any]:
        favs, chats = await self._run((SQL_GET_FAVS, {"user_id": user_id}),
                                      (SQL_GET_CHATS, {"user_id": user_id, "limit": CHAT_MAX}), fetch=True)
        return {"favs": favs[0]["data"] if favs else None, "chats": chats}

    async def put_favs(self, user_id: str, favs: dict[str, Any]) -> None:
        await self._run((SQL_PUT_FAVS, {"user_id": user_id, "data": json.dumps(favs, ensure_ascii=False)}))

    async def put_chat(self, user_id: str, chat: dict[str, Any]) -> None:
        await self._run((SQL_PUT_CHAT, {"user_id": user_id, "id": chat["id"], "title": chat["title"], "at": chat["at"],
                                        "msgs": json.dumps(chat["msgs"], ensure_ascii=False), "limit": CHAT_MAX}))

    async def delete_chat(self, user_id: str, chat_id: str) -> None:
        await self._run((SQL_DELETE_CHAT, {"user_id": user_id, "id": chat_id}))

    async def wipe(self, user_id: str, what: Wipe) -> None:
        steps = []
        if what in ("chats", "all"):
            steps.append((SQL_WIPE_CHATS, {"user_id": user_id}))
        if what in ("favs", "all"):
            steps.append((SQL_WIPE_FAVS, {"user_id": user_id}))
        await self._run(*steps)


# ---- Supabase Auth ----

SOURCE_AUTH = "Supabase Auth"
AUTH_TIMEOUT_SECONDS = 8.0
SignUp = tuple[str, str] | Literal["confirm", "exists", "rejected"]


class AuthUnavailable(Exception):
    """Supabase Auth'a şu an ulaşılamıyor ya da sınıra takıldık. Kullanıcıya 503 gösterilir."""


class SupabaseAuth:
    """Supabase Auth REST API'si (GoTrue). Yalnız kimlik doğrulamak için; dönen jetonlar saklanmaz.

    Yanlış şifre, var olan e-posta gibi 4xx cevaplar kaynağın hatası değildir: devre kesiciye sayılmaz.
    """

    def __init__(self, url: str, anon_key: str, client: httpx.AsyncClient | None = None):
        self.base = url.rstrip("/") + "/auth/v1"
        self.headers = {"apikey": anon_key, "Content-Type": "application/json"}
        self.client = client

    def _http(self) -> httpx.AsyncClient:
        if self.client is None:
            self.client = httpx.AsyncClient(timeout=AUTH_TIMEOUT_SECONDS)
        return self.client

    async def _post(self, path: str, body: dict[str, str], params: dict[str, str] | None = None) -> httpx.Response:
        if not breakers.allow(SOURCE_AUTH):
            raise AuthUnavailable("circuit open")
        try:
            r = await self._http().post(self.base + path, json=body, params=params, headers=self.headers)
        except httpx.HTTPError as e:
            log.warning("supabase auth unreachable: %s", type(e).__name__)
            breakers.record_failure(SOURCE_AUTH, f"Supabase Auth cevap vermedi ({type(e).__name__}).")
            raise AuthUnavailable(type(e).__name__) from None
        except BaseException:
            breakers.release(SOURCE_AUTH)
            raise
        if r.status_code == 429:
            log.warning("supabase auth rate limited")
            breakers.record_rate_limited(SOURCE_AUTH, "Supabase Auth istek sınırına takıldı (429).")
            raise AuthUnavailable("rate limited")
        if r.status_code >= 500:
            log.warning("supabase auth error: %s", r.status_code)
            breakers.record_failure(SOURCE_AUTH, f"Supabase Auth hata verdi ({r.status_code}).")
            raise AuthUnavailable(str(r.status_code))
        breakers.record_success(SOURCE_AUTH)
        return r

    @staticmethod
    def _json(r: httpx.Response) -> dict[str, Any]:
        try:
            data = r.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _user(data: dict[str, Any]) -> tuple[str, str] | None:
        user = data.get("user")
        if isinstance(user, dict) and isinstance(user.get("id"), str) and isinstance(user.get("email"), str):
            return user["id"], user["email"]
        return None

    async def sign_in(self, email: str, password: str) -> tuple[str, str] | None:
        r = await self._post("/token", {"email": email, "password": password}, params={"grant_type": "password"})
        if r.status_code != 200:
            log.info("sign in refused: %s", r.status_code)
            return None
        return self._user(self._json(r))

    async def sign_up(self, email: str, password: str) -> SignUp:
        r = await self._post("/signup", {"email": email, "password": password})
        data = self._json(r)
        if r.status_code == 200:
            user = self._user(data) if data.get("access_token") else None
            return user or "confirm"
        if data.get("code") in ("user_already_exists", "email_exists"):
            return "exists"
        log.info("sign up refused: %s %s", r.status_code, data.get("code"))
        return "rejected"
