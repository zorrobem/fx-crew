"""High-impact news calendar -> trade blackouts.

Source: the public weekly calendar feed at nfs.faireconomy.media (this week only).
Refresh it at the start of each week / day with `python -m fxcrew news`.
"""
from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timedelta, timezone

from .config import ROOT, load_risk

FEED = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
CACHE = ROOT / "state" / "calendar.json"
USER_AGENT = "fx-crew/0.1 (personal research)"

SYMBOL_CURRENCIES = {
    "EURUSD": {"EUR", "USD"},
    "GBPUSD": {"GBP", "USD"},
    "GBPJPY": {"GBP", "JPY"},
    "XAUUSD": {"USD"},
    "XTIUSD": {"USD"},
}
ALL_CURRENCIES = set().union(*SYMBOL_CURRENCIES.values())
# Events that matter for a market even if not tagged "High"
EXTRA_EVENTS = {"XTIUSD": ("crude oil inventories", "opec")}
# Major releases: wider blackout and the bot's open trades are closed before them.
# (currency, words that must all appear in the event title, lower case)
MAJOR_EVENTS = [
    ("USD", ("non-farm",)), ("USD", ("cpi",)), ("USD", ("fomc",)), ("USD", ("federal funds rate",)),
    ("EUR", ("main refinancing rate",)), ("EUR", ("ecb press conference",)),
    ("GBP", ("official bank rate",)), ("JPY", ("boj policy rate",)),
]


def is_major(currency: str, title: str) -> bool:
    t = title.lower()
    return any(c == currency and all(w in t for w in words) for c, words in MAJOR_EVENTS)


def refresh() -> list[dict]:
    req = urllib.request.Request(FEED, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as r:
        events = json.loads(r.read())
    CACHE.parent.mkdir(exist_ok=True)
    CACHE.write_text(json.dumps(events, indent=1))
    return events


def load() -> list[dict]:
    return json.loads(CACHE.read_text()) if CACHE.exists() else []


def _utc(ts: str) -> datetime:
    return datetime.fromisoformat(ts).astimezone(timezone.utc).replace(tzinfo=None)


class Blackouts:
    """Callable used by RiskManager: returns the event name if inside a blackout."""

    def __init__(self, events: list[dict] | None = None):
        cfg = load_risk()
        self.before = timedelta(minutes=cfg.news_blackout_minutes_before)
        self.after = timedelta(minutes=cfg.news_blackout_minutes_after)
        self.major_before = timedelta(minutes=cfg.major_news_minutes_before)
        self.major_after = timedelta(minutes=cfg.major_news_minutes_after)
        self.close_before = timedelta(minutes=cfg.close_before_major_news_minutes)
        self.events = []
        for e in events if events is not None else load():
            try:
                t = _utc(e["date"])
            except (KeyError, ValueError):
                continue
            self.events.append((t, e.get("country", ""), e.get("impact", ""), e.get("title", "")))

    def __call__(self, symbol: str, t: datetime):
        curs = SYMBOL_CURRENCIES.get(symbol, set())
        extras = EXTRA_EVENTS.get(symbol, ())
        for et, cur, impact, title in self.events:
            major = cur in curs and is_major(cur, title)
            relevant = major or (cur in curs and impact == "High") or any(x in title.lower() for x in extras)
            before, after = (self.major_before, self.major_after) if major else (self.before, self.after)
            if relevant and et - before <= t <= et + after:
                return f"{cur} {title} at {et:%H:%M} UTC" + (" (major)" if major else "")
        return None

    def major_soon(self, symbol: str, t: datetime):
        """A major release for this market within the close-before window (open trades get closed)."""
        curs = SYMBOL_CURRENCIES.get(symbol, set())
        for et, cur, impact, title in self.events:
            if cur in curs and is_major(cur, title) and et - self.close_before <= t <= et:
                return f"{cur} {title} at {et:%H:%M} UTC"
        return None

    def upcoming(self, now: datetime, hours: int = 24) -> list[str]:
        out = []
        for et, cur, impact, title in sorted(self.events):
            relevant = (cur in ALL_CURRENCIES and impact == "High") or "crude oil" in title.lower()
            if now <= et <= now + timedelta(hours=hours) and relevant:
                tag = "MAJOR - trades closed before" if is_major(cur, title) else impact
                out.append(f"{et:%a %H:%M} UTC  {cur}  {title} ({tag})")
        return out
