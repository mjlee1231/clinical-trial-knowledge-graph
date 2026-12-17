"""Download daily prices from Yahoo Finance's chart API (no extra package).

Prices are cached as data/prices/<symbol>.csv with columns date, adjclose.
"""
import time
from pathlib import Path

import pandas as pd
import requests

PRICES = Path("data/prices")
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}"
HEADERS = {"User-Agent": "Mozilla/5.0"}

# local market index used as the benchmark for each exchange suffix
MARKET_INDEX = {
    "": "^GSPC", ".HK": "^HSI", ".SS": "000001.SS", ".SZ": "399001.SZ",
    ".T": "^N225", ".KS": "^KS11", ".KQ": "^KQ11", ".L": "^FTSE",
    ".SW": "^SSMI", ".PA": "^FCHI", ".DE": "^GDAXI", ".CO": "^OMXC25",
    ".ST": "^OMX", ".OL": "OBX.OL", ".MI": "FTSEMIB.MI", ".BR": "^BFX",
    ".AX": "^AXJO", ".HE": "^OMXH25", ".MC": "^IBEX", ".NS": "^NSEI",
    ".TW": "^TWII", ".TWO": "^TWII",
}


def suffix(symbol: str) -> str:
    return "." + symbol.rsplit(".", 1)[1] if "." in symbol else ""


def market_index(symbol: str):
    return MARKET_INDEX.get(suffix(symbol))


def fetch(symbol: str, refresh=False):
    """Return a Series of adjusted close indexed by date, or None."""
    PRICES.mkdir(parents=True, exist_ok=True)
    path = PRICES / (symbol.replace("^", "_") + ".csv")
    if path.exists() and not refresh:
        df = pd.read_csv(path, parse_dates=["date"])
        return None if df.empty else df.set_index("date")["adjclose"]
    params = {"period1": 946684800, "period2": int(time.time()),
              "interval": "1d", "events": "div,splits"}
    try:
        r = requests.get(URL.format(symbol), params=params,
                         headers=HEADERS, timeout=30)
        res = r.json()["chart"]["result"][0]
        ts = pd.to_datetime(res["timestamp"], unit="s").normalize()
        adj = res["indicators"]["adjclose"][0]["adjclose"]
        s = pd.Series(adj, index=ts, name="adjclose").dropna()
        s = s[~s.index.duplicated(keep="last")]
    except Exception:
        s = pd.Series(dtype=float, name="adjclose")
    s.rename_axis("date").reset_index().to_csv(path, index=False)
    time.sleep(0.3)
    return None if s.empty else s
