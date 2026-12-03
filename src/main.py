#!/usr/bin/env python3
"""gamewatch - Telegram-бот, который раз в день проверяет:

  * скидки в Steam (уведомляет только если цена <= порога, заданного для игры);
  * изменения даты выхода / момент релиза;
  * новости о неофициальных портах (Google News RSS) и патчноуты Steam.

Рассчитан на запуск по cron (GitHub Actions): каждый запуск обрабатывает
команды бота из Telegram, а раз в сутки (daily_time) делает полную проверку.
Состояние хранится в data/*.json и коммитится обратно в репозиторий.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
GAMES_PATH = DATA_DIR / "games.json"
STATE_PATH = DATA_DIR / "state.json"
CONFIG_PATH = ROOT / "config.json"

TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
DRY_RUN = os.environ.get("GAMEWATCH_DRY_RUN") == "1"

HTTP = {"User-Agent": "Mozilla/5.0 (gamewatch; +https://github.com)"}

DEFAULT_CONFIG = {
    "region": "ru",
    "language": "russian",
    "daily_time": "09:00",
    "utc_offset": 3,
    "news_window_days": 7,
    "max_items_per_game": 5,
    "request_delay": 2.0,
    "port_keywords": [
        "port", "ports", "porting", "source port", "remaster", "remastered",
        "android", "apk", "nintendo switch", "native",
        "порт*", "ремастер*", "неофициальн*", "фанатск*", "эмулятор*", "натив*",
    ],
    "compat_keywords": ["mediatek", "dimensity", "mali", "helio"],
    "telegram_channels": ["Mobsik"],
    "telegram_ignore": [
        "дайджест",
        "скачай игру по ссылке",
        "обновлений на сайте",
        "media is not supported",
    ],
    "fourpda_forums": [1273],
    "price_news_patterns": [
        r"скидк",
        r"распродаж",
        r"подешев",
        r"цена\s+(?:снизил|упала|выросла)",
        r"\bprice\s+(?:drop|cut)\b",
        r"\bon\s+sale\b",
        r"\bdiscount",
    ],
}

CFG: dict = dict(DEFAULT_CONFIG)
GAMES: dict = {"games": []}
STATE: dict = {"update_offset": 0, "games": {}}
TG_POSTS: list = []
FOURPDA_TOPICS: list = []
FOURPDA_CURRENT_IDS: list = []
PORT_RE = re.compile(r"$^")
COMPAT_RE = re.compile(r"$^")
PRICE_NEWS_RE = re.compile(r"$^")

STOPWORDS = {
    "the", "and", "for", "of", "with", "from", "a", "an", "in", "on", "to",
    "game", "игра", "игры",
}

SYMBOLS = {
    "RUB": "₽", "USD": "$", "EUR": "€", "UAH": "₴", "KZT": "₸",
    "GBP": "£", "BYN": "Br", "TRY": "₺", "PLN": "zł",
}

HELP = (
    "<b>gamewatch</b> — скидки и новости о нативных портах.\n\n"
    "<b>Игры со Steam</b>\n"
    "/find &lt;название&gt; — поиск в Steam, чтобы узнать appid\n"
    "/add &lt;appid&gt; [макс. цена] — добавить игру и следить за ценой\n"
    "/price &lt;appid&gt; &lt;макс. цена|off&gt; — порог цены\n\n"
    "<b>Порты (без Steam)</b>\n"
    "/addport &lt;название&gt; — следить за новостями о порте\n"
    "/remove &lt;appid или ключ&gt; — удалить игру\n"
    "/list — список игр\n\n"
    "<b>Проверка</b>\n"
    "/check — проверить прямо сейчас\n"
    "/id — показать chat id\n\n"
    "Раз в сутки бот сам проверяет скидки и новости о неофициальных "
    "портах (Android/PC). Присылает только то, чего ещё не было. "
    "⚙️ в начале новости = в ней упоминается MediaTek/MediaTek GPU."
)


# --------------------------------------------------------------------------- #
# утилиты
# --------------------------------------------------------------------------- #
def load_json(path: Path, default):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default
    except json.JSONDecodeError as exc:
        print(f"[json] {path}: {exc}", file=sys.stderr)
        return default


def save_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    tmp.replace(path)


def sha1(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8", "ignore")).hexdigest()


def esc(value) -> str:
    return html.escape(str(value), quote=False)


def esc_attr(value) -> str:
    return html.escape(str(value), quote=True)


def local_now() -> datetime:
    try:
        offset = float(CFG.get("utc_offset", 0))
    except (TypeError, ValueError):
        offset = 0
    return datetime.now(timezone.utc) + timedelta(hours=offset)


def fmt_money(value, currency: str = "") -> str:
    if value is None:
        return "—"
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return str(value)
    cur = (currency or "").upper()
    if cur in ("RUB", "UAH", "KZT"):
        return f"{amount:,.0f}".replace(",", " ") + f" {SYMBOLS[cur]}"
    if cur in SYMBOLS:
        return f"{SYMBOLS[cur]}{amount:,.2f}"
    text = f"{amount:,.2f}".rstrip("0").rstrip(".")
    return f"{text} {cur}".strip()


def get_with_retry(url: str, params=None, timeout: int = 30, attempts: int = 3, headers=None):
    delay = float(CFG.get("request_delay", 2.0))
    last = None
    for attempt in range(attempts):
        try:
            resp = requests.get(url, params=params, headers=headers or HTTP, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(delay)
            continue
        if resp.status_code in (429, 503):
            last = requests.HTTPError(f"{resp.status_code} for {resp.url}")
            time.sleep(delay * (attempt + 2))
            continue
        resp.raise_for_status()
        return resp
    if last:
        raise last
    raise RuntimeError(f"failed to fetch {url}")


def split_text(text: str, limit: int = 3900):
    chunks, current = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


# --------------------------------------------------------------------------- #
# Telegram
# --------------------------------------------------------------------------- #
def owner_chat():
    return CHAT_ID or STATE.get("owner_chat_id")


def tg(method: str, **params):
    if not TOKEN:
        print(f"[tg] TELEGRAM_TOKEN не задан, пропуск {method}", file=sys.stderr)
        return {"ok": False}
    if DRY_RUN:
        preview = json.dumps(params, ensure_ascii=False)
        print(f"[dry] {method} {preview[:400]}")
        return {"ok": True, "result": []}
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/{method}",
            json=params,
            timeout=40,
        )
        data = resp.json()
    except Exception as exc:  # noqa: BLE001 - сеть может падать как угодно
        print(f"[tg] {method}: {exc}", file=sys.stderr)
        return {"ok": False}
    if not data.get("ok"):
        print(f"[tg] {method}: {data}", file=sys.stderr)
    return data


def send(text: str) -> None:
    chat = owner_chat()
    if not chat and not DRY_RUN:
        print("[tg] нет chat_id: отправьте боту /start", file=sys.stderr)
        return
    for chunk in split_text(text):
        tg(
            "sendMessage",
            chat_id=chat,
            text=chunk,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )


# --------------------------------------------------------------------------- #
# Steam
# --------------------------------------------------------------------------- #
def steam_appdetails(appid):
    resp = get_with_retry(
        "https://store.steampowered.com/api/appdetails",
        params={"appids": str(appid), "cc": CFG["region"], "l": CFG["language"]},
    )
    payload = resp.json() or {}
    entry = payload.get(str(appid)) or {}
    return entry.get("data") if entry.get("success") else None


def steam_search(term: str):
    resp = get_with_retry(
        "https://store.steampowered.com/api/storesearch/",
        params={"term": term, "l": CFG["language"], "cc": CFG["region"]},
    )
    return resp.json().get("items") or []


# --------------------------------------------------------------------------- #
# Новости
# --------------------------------------------------------------------------- #
def parse_rss(content: bytes):
    items = []
    try:
        root = ET.fromstring(content)
    except ET.ParseError as exc:
        print(f"[rss] {exc}", file=sys.stderr)
        return items
    for node in root.iter("item"):
        def text(tag: str) -> str:
            el = node.find(tag)
            return (el.text or "").strip() if el is not None and el.text else ""

        source = node.find("source")
        items.append(
            {
                "title": text("title"),
                "link": text("link"),
                "guid": text("guid") or text("link") or text("title"),
                "published": text("pubDate"),
                "source": (source.text or "").strip() if source is not None and source.text else "",
            }
        )
    return items


def google_news(title: str, extra_queries=None):
    base = "(android OR apk OR порт OR native OR port OR remaster OR switch OR эмулятор)"
    queries = extra_queries or [f'"{title}" {base}']
    window = f"when:{int(CFG.get('news_window_days', 3))}d"
    seen_urls, out = set(), []
    for query in queries:
        query = str(query).replace("{title}", title)
        for hl, gl, ceid in (("ru", "RU", "RU:ru"), ("en", "US", "US:en")):
            try:
                resp = get_with_retry(
                    "https://news.google.com/rss/search",
                    params={"q": f"{query} {window}", "hl": hl, "gl": gl, "ceid": ceid},
                )
            except Exception as exc:  # noqa: BLE001
                print(f"[news] {hl}: {exc}", file=sys.stderr)
                continue
            time.sleep(float(CFG.get("request_delay", 2.0)))
            for item in parse_rss(resp.content):
                if not item["link"] or item["link"] in seen_urls:
                    continue
                seen_urls.add(item["link"])
                out.append(item)
    return out


def telegram_channel_posts(channel: str):
    """Последние посты публичного канала через веб-превью t.me/s/<channel>."""
    channel = channel.strip().lstrip("@")
    resp = get_with_retry(f"https://t.me/s/{channel}")
    items = []
    for block in re.split(r'<div class="tgme_widget_message_wrap', resp.text)[1:]:
        post = re.search(r'data-post="([^"/]+)/(\d+)"', block)
        body = re.search(
            r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
            block,
            re.S,
        )
        if not post or not body:
            continue
        raw = body.group(1)
        text = re.sub(r"<br\s*/?>", "\n", raw)
        text = re.sub(r"<[^>]+>", "", text)
        text = html.unescape(text).strip()
        if not text:
            continue
        date = re.search(r'<time[^>]*datetime="([^"]+)"', block)
        flat = " ".join(text.split())
        items.append({
            "origin": "telegram",
            "title": (flat[:140] + ("…" if len(flat) > 140 else "")) or f"Пост {post.group(2)}",
            "text": text,
            "link": f"https://t.me/{post.group(1)}/{post.group(2)}",
            "guid": f"tg:{post.group(1)}:{post.group(2)}",
            "published": date.group(1) if date else "",
            "source": f"@{post.group(1)}",
        })
    return items


def load_telegram_posts() -> None:
    global TG_POSTS
    TG_POSTS = []
    for channel in CFG.get("telegram_channels") or []:
        channel = str(channel).strip()
        if not channel:
            continue
        try:
            posts = telegram_channel_posts(channel)
            TG_POSTS.extend(posts)
            print(f"[tg] @{channel.lstrip('@')}: {len(posts)} posts")
        except Exception as exc:  # noqa: BLE001
            print(f"[tg] @{channel}: {exc}", file=sys.stderr)


def is_ignored(item) -> bool:
    text = (item.get("text") or item.get("title") or "").lower()
    return any(str(p).lower() in text for p in CFG.get("telegram_ignore") or [])


FOURPDA_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}


def parse_fourpda_topics(page: str):
    topics = {}
    pattern = re.compile(r'href="([^"]*showtopic=(\d+)[^"]*)"[^>]*>(.*?)</a>', re.S)
    for match in pattern.finditer(page):
        topic_id = match.group(2)
        title = re.sub(r"<[^>]+>", "", match.group(3))
        title = re.sub(r"\s+", " ", html.unescape(title)).strip()
        if len(title) < 4 or title.lower().startswith("обновите"):
            continue
        if topic_id in topics and len(topics[topic_id]["title"]) >= len(title):
            continue
        topics[topic_id] = {
            "origin": "4pda",
            "id": topic_id,
            "title": title[:160],
            "text": title,
            "link": f"https://4pda.to/forum/index.php?showtopic={topic_id}",
            "guid": f"4pda:{topic_id}",
            "published": "",
            "source": "4PDA",
        }
    return list(topics.values())


def load_fourpda_topics() -> None:
    global FOURPDA_TOPICS, FOURPDA_CURRENT_IDS
    FOURPDA_TOPICS = []
    FOURPDA_CURRENT_IDS = []
    forums = CFG.get("fourpda_forums") or []
    if not forums:
        return

    all_topics = []
    for forum in forums:
        try:
            resp = get_with_retry(
                f"https://4pda.to/forum/index.php?showforum={forum}",
                headers=FOURPDA_HEADERS,
            )
            resp.encoding = "windows-1251"
            parsed = parse_fourpda_topics(resp.text)
            all_topics.extend(parsed)
            print(f"[4pda] forum {forum}: {len(parsed)} topics")
        except Exception as exc:  # noqa: BLE001
            print(f"[4pda] forum {forum}: {exc}", file=sys.stderr)

    ids = [t["id"] for t in all_topics]
    FOURPDA_CURRENT_IDS = ids
    numeric = [int(i) for i in ids if str(i).isdigit()]
    current_max = max(numeric) if numeric else 0
    seen = {str(x) for x in STATE.get("4pda_seen") or []}

    if not STATE.get("4pda_baseline"):
        STATE["4pda_seen"] = ids[-3000:]
        STATE["4pda_baseline"] = True
        STATE["4pda_max_id"] = current_max
        print(f"[4pda] baseline: {len(ids)} тем, max id {current_max}")
        return

    # Только реально новые темы: id больше всех, что мы уже видели.
    # Старые темы, поднятые новым сообщением, имеют меньший id — их игнорируем.
    limit = int(STATE.get("4pda_max_id") or 0)
    FOURPDA_TOPICS = [
        t for t in all_topics
        if t["id"] not in seen
        and str(t["id"]).isdigit()
        and int(t["id"]) > limit
    ]
    print(f"[4pda] новых тем: {len(FOURPDA_TOPICS)} (id > {limit})")


def mark_fourpda_seen() -> None:
    if not FOURPDA_CURRENT_IDS:
        return
    seen = [str(x) for x in STATE.get("4pda_seen") or []]
    seen_set = set(seen)
    for topic_id in FOURPDA_CURRENT_IDS:
        if topic_id not in seen_set:
            seen.append(topic_id)
            seen_set.add(topic_id)
    STATE["4pda_seen"] = seen[-3000:]

    numeric = [int(i) for i in FOURPDA_CURRENT_IDS if str(i).isdigit()]
    if numeric:
        STATE["4pda_max_id"] = max(int(STATE.get("4pda_max_id") or 0), max(numeric))


def build_port_re():
    parts = []
    for word in CFG.get("port_keywords") or []:
        word = str(word).strip()
        if not word:
            continue
        stem = word.endswith("*")
        core = word[:-1] if stem else word
        parts.append(r"(?<!\w)" + re.escape(core) + ("" if stem else r"(?!\w)"))
    if not parts:
        return re.compile(r"$^")
    return re.compile("|".join(parts), re.IGNORECASE)


def build_compat_re():
    words = CFG.get("compat_keywords") or []
    parts = [r"(?<!\w)" + re.escape(str(w)) + r"(?!\w)" for w in words if str(w).strip()]
    if not parts:
        return re.compile(r"$^")
    return re.compile("|".join(parts), re.IGNORECASE)


def build_price_news_re():
    parts = [str(p) for p in CFG.get("price_news_patterns") or [] if str(p).strip()]
    if not parts:
        return re.compile(r"$^")
    return re.compile("|".join(parts), re.IGNORECASE)


def looks_like_price_news(item) -> bool:
    text = f'{item.get("title") or ""} {item.get("text") or ""}'
    return bool(PRICE_NEWS_RE.search(text))


def slug(text: str) -> str:
    value = re.sub(r"[^\w]+", "-", str(text).lower(), flags=re.UNICODE).strip("-")
    return value or "game"


def game_key(game) -> str:
    appid = game.get("appid")
    return str(appid) if appid else slug(game.get("title", "game"))


def matches_game(game, item_title: str) -> bool:
    """Проверяет, что новость действительно про эту игру.

    Приоритет: patterns (регэкспы) -> aliases (подстроки) -> слова из title.
    Так «DiRT 2» не ловится заголовком про «DiRT 3» и т.п.
    """
    low = (item_title or "").lower()

    for pattern in game.get("patterns") or []:
        try:
            if re.search(str(pattern), low, re.IGNORECASE):
                return True
        except re.error as exc:
            print(f"[pattern] {pattern}: {exc}", file=sys.stderr)

    for alias in game.get("aliases") or []:
        alias = str(alias).lower().strip()
        if alias and re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", low):
            return True

    if game.get("patterns") or game.get("aliases"):
        return False

    words = [
        w for w in re.findall(r"[0-9a-zа-яё]+", str(game.get("title", "")).lower())
        if len(w) > 2 and w not in STOPWORDS
    ]
    if not words:
        return True
    hits = sum(1 for w in words if w in low)
    return hits >= min(2, len(words))


def is_relevant(game, item_title: str) -> bool:
    low = (item_title or "").lower()
    if not PORT_RE.search(low):
        return False
    return matches_game(game, item_title)


def news_ts(item) -> float:
    raw = str(item.get("published") or "").strip()
    if not raw:
        return 0.0
    try:
        return parsedate_to_datetime(raw).timestamp()
    except Exception:  # noqa: BLE001
        pass
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except Exception:  # noqa: BLE001
        return 0.0


def is_fresh(item) -> bool:
    ts = news_ts(item)
    if not ts:
        return True
    window = float(CFG.get("news_window_days", 7))
    cutoff = datetime.now(timezone.utc).timestamp() - window * 86400
    return ts >= cutoff


# --------------------------------------------------------------------------- #
# Проверки
# --------------------------------------------------------------------------- #
def check_price(game, data, gs):
    out = []
    price = data.get("price_overview") or {}
    max_price = game.get("max_price")
    if not price or max_price is None:
        return out
    final = price.get("final", 0) / 100
    initial = price.get("initial", 0) / 100
    currency = price.get("currency", "")
    discount = int(price.get("discount_percent") or 0)
    notified = gs.get("notified_price")
    gs["last_price"] = final

    if final > float(max_price):
        if notified is not None:
            gs["notified_price"] = None
        return out
    if notified is not None and final >= float(notified):
        return out

    line = f"#скидка 💰 <b>Steam: {fmt_money(final, currency)}</b>"
    if discount:
        line += f" (−{discount}%, обычно {fmt_money(initial, currency)})"
    line += (
        f", порог {fmt_money(max_price, currency)}\n"
        f'<a href="https://store.steampowered.com/app/{game["appid"]}/">Открыть в Steam</a>'
    )
    out.append(line)
    gs["notified_price"] = final
    return out


def check_release(game, data, gs):
    out = []
    release = data.get("release_date") or {}
    date = (release.get("date") or "").strip()
    coming = bool(release.get("coming_soon"))
    prev_date = gs.get("release_date")
    prev_coming = gs.get("coming_soon")

    if prev_date and date and date != prev_date:
        out.append(
            f"📅 <b>Дата выхода изменилась</b>: было «{esc(prev_date)}», "
            f"стало «{esc(date)}»"
        )
    if prev_coming is True and coming is False:
        out.append("🎉 <b>Игра вышла</b> — статус «coming soon» снят.")

    if date:
        gs["release_date"] = date
    gs["coming_soon"] = coming
    return out


def check_news(game, gs):
    seen = list(gs.get("seen_news") or [])
    seen_set = set(seen)
    found = []

    candidates = list(google_news(game["title"], game.get("queries")))
    candidates += TG_POSTS
    candidates += FOURPDA_TOPICS

    for item in candidates:
        digest = sha1(item["guid"])
        if digest in seen_set:
            continue
        seen.append(digest)
        seen_set.add(digest)

        if not is_fresh(item):
            continue
        if looks_like_price_news(item):
            continue
        if item.get("origin") == "telegram":
            text = item.get("text") or ""
            if is_ignored(item):
                continue
            if not matches_game(game, text):
                continue
            if not PORT_RE.search(text.lower()):
                continue
        elif item.get("origin") == "4pda":
            if not matches_game(game, item["title"]):
                continue
        else:
            if not is_relevant(game, item["title"]):
                continue

        item["hash"] = digest
        found.append(item)

    gs["seen_news"] = seen[-800:]

    found.sort(key=news_ts, reverse=True)
    limit = int(CFG.get("max_items_per_game", 5))
    out = []
    seen_titles = set()
    for item in found[:limit]:
        title = item["title"]
        if title in seen_titles:
            continue
        seen_titles.add(title)
        marker = "⚙️ " if COMPAT_RE.search(title or "") else ""
        line = f'#порт 🧩 {marker}<a href="{esc_attr(item["link"])}">{esc(title)}</a>'
        if item.get("source"):
            line += f' <i>({esc(item["source"])})</i>'
        out.append(line)
    if len(found) > limit:
        out.append(f"…и ещё {len(found) - limit}")
    return out


def run_check() -> int:
    if not GAMES.get("games"):
        return 0
    load_telegram_posts()
    load_fourpda_topics()
    sent = 0
    store = STATE.setdefault("games", {})
    for game in GAMES["games"]:
        if not game.get("enabled", True):
            continue
        key = game_key(game)
        gs = store.setdefault(key, {})
        lines = []
        appid = game.get("appid")
        watch_price = bool(game.get("watch_price", bool(appid)))
        watch_ports = bool(game.get("watch_ports", not appid))

        if appid and (watch_price or game.get("watch_release")):
            try:
                data = steam_appdetails(appid)
            except Exception as exc:  # noqa: BLE001
                print(f"[steam] {appid}: {exc}", file=sys.stderr)
                data = None
            if data:
                if watch_price:
                    lines += check_price(game, data, gs)
                if game.get("watch_release"):
                    lines += check_release(game, data, gs)

        if watch_ports:
            try:
                lines += check_news(game, gs)
            except Exception as exc:  # noqa: BLE001
                print(f"[news] {key}: {exc}", file=sys.stderr)

        if lines:
            send(f'<b>{esc(game.get("title") or key)}</b>\n' + "\n".join(lines))
            sent += 1

    STATE["last_run"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    mark_fourpda_seen()
    return sent


# --------------------------------------------------------------------------- #
# Команды
# --------------------------------------------------------------------------- #
def cmd_find(args):
    if not args:
        return "Использование: /find &lt;название игры&gt;"
    try:
        items = steam_search(" ".join(args))
    except Exception as exc:  # noqa: BLE001
        return f"Ошибка поиска: {esc(exc)}"
    if not items:
        return "Ничего не найдено в Steam."
    lines = ["<b>Результаты:</b>"]
    for item in items[:8]:
        price = item.get("price") or {}
        suffix = ""
        if price.get("final") is not None:
            suffix = " — " + fmt_money(price["final"] / 100, price.get("currency", ""))
        lines.append(f'<code>{item.get("id")}</code> — {esc(item.get("name", "?"))}{suffix}')
    lines.append("\nДобавить: <code>/add &lt;appid&gt; [макс. цена]</code>")
    return "\n".join(lines)


def cmd_add(args):
    if not args or not str(args[0]).isdigit():
        return ("Использование: /add &lt;appid&gt; [макс. цена]\n"
                "Сначала найдите игру: /find &lt;название&gt;")
    appid = int(args[0])
    if any(str(g.get("appid")) == str(appid) for g in GAMES["games"]):
        return "Эта игра уже в списке."

    max_price = None
    if len(args) > 1:
        try:
            max_price = float(str(args[1]).replace(",", "."))
        except ValueError:
            return "Макс. цена должна быть числом, например /add 292030 500"

    try:
        data = steam_appdetails(appid)
    except Exception as exc:  # noqa: BLE001
        return f"Ошибка Steam API: {esc(exc)}"
    if not data:
        return "Не нашёл appid в Steam. Проверьте номер через /find."

    price = data.get("price_overview") or {}
    entry = {
        "appid": appid,
        "title": data.get("name") or str(appid),
        "max_price": max_price,
        "currency": price.get("currency", ""),
        "watch_price": True,
        "watch_ports": False,
        "watch_release": False,
        "enabled": True,
        "added_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    GAMES["games"].append(entry)

    gs = STATE.setdefault("games", {}).setdefault(str(appid), {})
    release = data.get("release_date") or {}
    if release.get("date"):
        gs["release_date"] = release["date"]
    gs["coming_soon"] = bool(release.get("coming_soon"))
    if price:
        gs["last_price"] = price.get("final", 0) / 100

    if entry["watch_ports"]:
        try:
            seen = list(gs.get("seen_news") or [])
            for item in google_news(entry["title"], entry.get("queries")):
                seen.append(sha1(item["guid"]))
            gs["seen_news"] = seen[-800:]
        except Exception as exc:  # noqa: BLE001
            print(f"[add] news: {exc}", file=sys.stderr)

    reply = [f'Добавлено: <b>{esc(entry["title"])}</b> (<code>{appid}</code>)']
    if max_price is not None:
        reply.append(
            "Порог цены: "
            f"{fmt_money(max_price, entry['currency'])} — уведомлю, когда станет дешевле."
        )
    else:
        reply.append(f"Порог цены не задан: /price {appid} &lt;сумма&gt;")
    if release.get("date"):
        reply.append(f"Дата выхода: {esc(release['date'])}")
    return "\n".join(reply)


def cmd_addport(args):
    title = " ".join(args).strip()
    if not title:
        return "Использование: /addport &lt;название игры&gt;"
    key = slug(title)
    if any(game_key(g) == key for g in GAMES["games"]):
        return "Уже в списке."
    entry = {
        "appid": None,
        "title": title,
        "max_price": None,
        "currency": "",
        "watch_price": False,
        "watch_ports": True,
        "watch_release": False,
        "enabled": True,
        "added_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    GAMES["games"].append(entry)
    gs = STATE.setdefault("games", {}).setdefault(key, {})
    try:
        seen = list(gs.get("seen_news") or [])
        for item in google_news(title, entry.get("queries")):
            seen.append(sha1(item["guid"]))
        gs["seen_news"] = seen[-800:]
    except Exception as exc:  # noqa: BLE001
        print(f"[addport] news: {exc}", file=sys.stderr)
    return (
        f'Добавлен порт-трекер: <b>{esc(title)}</b> (<code>{key}</code>)\n'
        "Буду присылать новости о нативных портах (Android/PC)."
    )


def cmd_remove(args):
    if not args:
        return "Использование: /remove &lt;appid или ключ&gt; (виден в /list)"
    key = str(args[0]).lstrip("#")
    target = next((g for g in GAMES["games"] if game_key(g) == key), None)
    if not target:
        return "Такой игры нет в списке."
    GAMES["games"].remove(target)
    STATE.get("games", {}).pop(key, None)
    return f'Удалено: {esc(target["title"])}'


def cmd_list():
    if not GAMES["games"]:
        return ("Список пуст.\n/find название → /add appid [цена]\n"
                "/addport название → следить за портами")
    price_lines, port_lines = [], []
    for game in GAMES["games"]:
        key = game_key(game)
        gs = STATE.get("games", {}).get(key, {})
        bits = [f'<code>{key}</code> — <b>{esc(game["title"])}</b>']
        if game.get("max_price") is not None:
            bits.append(f'до {fmt_money(game["max_price"], game.get("currency", ""))}')
        if game.get("watch_ports"):
            bits.append("порты")
        if gs.get("release_date") and game.get("watch_release"):
            bits.append(f'выход: {esc(gs["release_date"])}')
        if not game.get("enabled", True):
            bits.append("выключена")
        line = "• " + " · ".join(bits)
        (port_lines if game.get("watch_ports") else price_lines).append(line)
    out = ["<b>Цены:</b>"] + (price_lines or ["—"])
    out += ["", "<b>Порты:</b>"] + (port_lines or ["—"])
    return "\n".join(out)


def cmd_price(args):
    if len(args) < 2:
        return "Использование: /price &lt;appid&gt; &lt;сумма|off&gt;"
    key = str(args[0])
    game = next((g for g in GAMES["games"] if game_key(g) == key), None)
    if not game:
        return "Игры нет в списке."
    if not game.get("appid"):
        return "У этой записи нет Steam-цены — только новости о портах."
    game["watch_price"] = True
    gs = STATE.setdefault("games", {}).setdefault(key, {})
    if str(args[1]).lower() in ("off", "0", "нет", "стоп"):
        game["max_price"] = None
        gs.pop("notified_price", None)
        return "Порог цены отключён."
    try:
        game["max_price"] = float(str(args[1]).replace(",", "."))
    except ValueError:
        return "Нужно число, например /price 292030 500"
    gs.pop("notified_price", None)
    return f'Порог установлен: {fmt_money(game["max_price"], game.get("currency", ""))}'


def dispatch(text: str, chat: str) -> str:
    parts = text.split()
    command = parts[0].split("@")[0].lower()
    args = parts[1:]

    if command in ("/start", "/help"):
        extra = "" if CHAT_ID else f"\n\nchat id: <code>{chat}</code>"
        return HELP + extra
    if command == "/id":
        return f"chat id: <code>{chat}</code>"
    if command == "/find":
        return cmd_find(args)
    if command == "/add":
        return cmd_add(args)
    if command == "/addport":
        return cmd_addport(args)
    if command == "/remove":
        return cmd_remove(args)
    if command == "/list":
        return cmd_list()
    if command == "/price":
        return cmd_price(args)
    if command == "/check":
        if not GAMES.get("games"):
            return "Список игр пуст. Добавьте: /find ... → /add ..."
        count = run_check()
        STATE["last_daily"] = local_now().date().isoformat()
        return f"Проверка завершена. Отправлено сообщений: {count}"
    return "Неизвестная команда. /help"


# --------------------------------------------------------------------------- #
# Обработка Telegram-очереди
# --------------------------------------------------------------------------- #
def handle_updates() -> None:
    offset = int(STATE.get("update_offset") or 0)
    data = tg("getUpdates", offset=offset, timeout=0, allowed_updates=["message"])
    if not data.get("ok"):
        print(f"[tg] getUpdates failed: {data}", file=sys.stderr)
        return

    updates = data.get("result") or []
    print(f"[tg] updates: {len(updates)}")

    for update in updates:
        try:
            STATE["update_offset"] = int(update["update_id"]) + 1
        except (KeyError, TypeError, ValueError):
            continue

        message = update.get("message") or {}
        text = (message.get("text") or "").strip()
        chat = str((message.get("chat") or {}).get("id", ""))
        if not chat or not text.startswith("/"):
            continue

        owner = owner_chat()
        if not owner:
            STATE["owner_chat_id"] = chat
            owner = chat
        if chat != owner:
            print(f"[tg] чужой чат {chat}, пропуск", file=sys.stderr)
            continue

        try:
            reply = dispatch(text, chat)
        except Exception as exc:  # noqa: BLE001
            reply = f"Ошибка: <code>{esc(exc)}</code>"
            print(f"[cmd] {text}: {exc}", file=sys.stderr)
        print(f"[cmd] {text.split()[0]} from {chat}")
        if reply:
            tg(
                "sendMessage",
                chat_id=chat,
                text=reply,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )


def is_daily_due() -> bool:
    now = local_now()
    if STATE.get("last_daily") == now.date().isoformat():
        return False
    try:
        hour, minute = (int(x) for x in str(CFG.get("daily_time", "09:00")).split(":")[:2])
    except (TypeError, ValueError):
        hour, minute = 9, 0
    return (now.hour, now.minute) >= (hour, minute)


# --------------------------------------------------------------------------- #
def main() -> None:
    global CFG, GAMES, STATE, PORT_RE, COMPAT_RE, PRICE_NEWS_RE

    CFG = {**DEFAULT_CONFIG, **load_json(CONFIG_PATH, {})}
    GAMES = load_json(GAMES_PATH, {"games": []})
    STATE = load_json(STATE_PATH, {"update_offset": 0, "games": {}})
    GAMES.setdefault("games", [])
    STATE.setdefault("games", {})
    PORT_RE = build_port_re()
    COMPAT_RE = build_compat_re()
    PRICE_NEWS_RE = build_price_news_re()

    print(
        f"[cfg] token: {'set' if TOKEN else 'MISSING'}"
        f" | chat: {'set' if CHAT_ID else 'auto'}"
        f" | games: {len(GAMES['games'])}"
        f" | offset: {STATE.get('update_offset') or 0}"
        f" | last_daily: {STATE.get('last_daily')}"
    )

    try:
        handle_updates()

        force = (
            "--check" in sys.argv
            or os.environ.get("GAMEWATCH_FORCE") == "true"
        )
        if (force or is_daily_due()) and GAMES["games"]:
            count = run_check()
            STATE["last_daily"] = local_now().date().isoformat()
            print(f"daily check done, messages: {count}")
    finally:
        save_json(GAMES_PATH, GAMES)
        save_json(STATE_PATH, STATE)


if __name__ == "__main__":
    main()
