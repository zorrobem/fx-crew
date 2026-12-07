"""Historical 1-minute data from Dukascopy's public datafeed, cached on disk.

Downloads are throttled and back off when the server rate-limits (HTTP 429).
"""
from __future__ import annotations

import http.client
import lzma
import struct
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from .config import ROOT, Instrument

RAW_DIR = ROOT / "data" / "raw"
M1_DIR = ROOT / "data" / "m1"
BASE_URL = "https://datafeed.dukascopy.com/datafeed"
USER_AGENT = "fx-crew-backtester/0.1 (personal research)"
RECORD = struct.Struct(">5if")  # seconds, open, close, low, high, volume


def _day_url(inst: Instrument, d: date) -> str:
    # Dukascopy months are 0-based
    return f"{BASE_URL}/{inst.dukascopy}/{d.year}/{d.month - 1:02d}/{d.day:02d}/BID_candles_min_1.bi5"


def _fetch(url: str, delay: float, max_tries: int = 10) -> bytes:
    wait = max(delay, 5.0)
    for attempt in range(max_tries):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read()
            time.sleep(delay)
            return body
        except urllib.error.HTTPError as e:
            if e.code == 404:
                time.sleep(delay)
                return b""
            if e.code in (429, 500, 502, 503):
                retry_after = e.headers.get("Retry-After")
                pause = float(retry_after) if retry_after and retry_after.isdigit() else wait
                time.sleep(pause)
                wait = min(wait * 2, 300)
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException):
            time.sleep(wait)
            wait = min(wait * 2, 120)
    raise RuntimeError(f"gave up on {url} after {max_tries} tries")


def _decode(raw: bytes, d: date, divisor: int) -> pd.DataFrame:
    if not raw:
        return pd.DataFrame()
    buf = lzma.decompress(raw, format=lzma.FORMAT_ALONE)
    rows = np.array(list(RECORD.iter_unpack(buf)), dtype=float)
    if rows.size == 0:
        return pd.DataFrame()
    t0 = datetime(d.year, d.month, d.day)
    idx = pd.to_datetime(t0) + pd.to_timedelta(rows[:, 0], unit="s")
    df = pd.DataFrame(
        {
            "open": rows[:, 1] / divisor,
            "high": rows[:, 4] / divisor,
            "low": rows[:, 3] / divisor,
            "close": rows[:, 2] / divisor,
            "volume": rows[:, 5],
        },
        index=idx,
    )
    # Dukascopy fills closed-market minutes with flat zero-volume candles
    return df[df["volume"] > 0]


def download(inst: Instrument, start: date, end: date, delay: float = 1.5, log=print) -> pd.DataFrame:
    """Download (or load from cache) 1-minute BID candles for [start, end]."""
    cache = RAW_DIR / inst.symbol
    cache.mkdir(parents=True, exist_ok=True)
    frames = []
    d = start
    fetched = 0
    missing: list[date] = []
    while d <= end:
        if d.weekday() != 5:  # no trading on Saturdays
            f = cache / f"{d.isoformat()}.bi5"
            if not f.exists():
                try:
                    f.write_bytes(_fetch(_day_url(inst, d), delay))
                except RuntimeError as e:
                    missing.append(d)
                    log(f"  {inst.symbol}: skipped {d} ({e}); rerun download to retry")
                    d += timedelta(days=1)
                    continue
                fetched += 1
                if fetched % 50 == 0:
                    log(f"  {inst.symbol}: downloaded up to {d}")
            if f.exists():
                frames.append(_decode(f.read_bytes(), d, inst.price_divisor))
        d += timedelta(days=1)
    frames = [f for f in frames if not f.empty]
    df = pd.concat(frames).sort_index() if frames else pd.DataFrame()
    df = df[~df.index.duplicated()]
    if missing:
        log(f"  {inst.symbol}: {len(missing)} days missing - rerun download to fill them")
    M1_DIR.mkdir(parents=True, exist_ok=True)
    if not df.empty:
        df.to_pickle(M1_DIR / f"{inst.symbol}.pkl")
    return df


def load_m1(symbol: str) -> pd.DataFrame:
    path = M1_DIR / f"{symbol}.pkl"
    if not path.exists():
        raise FileNotFoundError(f"No data for {symbol}. Run: python -m fxcrew download --symbols {symbol}")
    return pd.read_pickle(path)


def resample(m1: pd.DataFrame, tf: str) -> pd.DataFrame:
    """Resample 1-minute candles to e.g. '5min', '15min', '1h', '4h', '1D'.

    Bars are labelled by their OPEN time; a bar is only known once its close time passes.
    """
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    out = m1.resample(tf, label="left", closed="left").agg(agg)
    return out.dropna(subset=["open"])
