"""Map clinical-trial sponsors to stock tickers.

Two sources, in this order:
1. data/reference/sponsor_overrides.csv  (hand-curated: subsidiaries,
   acquired companies, non-US listings, private firms)
2. SEC company_tickers_exchange.json      (current US-listed companies,
   matched by normalized name; exact = medium confidence,
   fuzzy = needs review)

Output: data/processed/sponsor_tickers.csv
Use `symbol_on(row, date)` to get the right Yahoo symbol for an event date
(e.g. a Seagen trial in 2020 -> SGEN, in 2024 -> PFE).
"""
import csv
import difflib
import json
import re
from collections import Counter
from pathlib import Path

import pandas as pd
import requests

RAW = Path("data/raw/non-small_cell_lung_cancer.json")
REF = Path("data/reference")
OUT = Path("data/processed")
SEC_FILE = REF / "sec_company_tickers_exchange.json"
SEC_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
OVERRIDES = REF / "sponsor_overrides.csv"

STOP = {"inc", "incorporated", "corp", "corporation", "co", "company",
        "ltd", "limited", "llc", "plc", "sa", "ag", "gmbh", "se", "nv",
        "bv", "as", "asa", "ab", "the", "holdings", "holding", "group",
        "sarl", "pty", "lp", "spa", "kgaa"}


def norm(name: str) -> str:
    s = name.lower().replace("&", " and ")
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return " ".join(w for w in s.split() if w not in STOP)


def load_sec():
    if not SEC_FILE.exists():
        # SEC asks automated clients to send a descriptive User-Agent
        r = requests.get(SEC_URL, timeout=30, headers={
            "User-Agent": "biotech-kg research script contact@example.com"})
        r.raise_for_status()
        SEC_FILE.write_bytes(r.content)
    d = json.loads(SEC_FILE.read_text())
    rows = [dict(zip(d["fields"], x)) for x in d["data"]]
    by_norm = {}
    for r in rows:
        by_norm.setdefault(norm(r["name"]), r)  # first = largest cap
    tickers = {r["ticker"] for r in rows}
    return by_norm, tickers


def symbol_on(row, date):
    """Yahoo symbol whose price should react to an event on `date`
    (ISO string 'YYYY-MM-DD' or 'YYYY-MM'). None if not tradable."""
    st, own, parent, ev = (row["status"], row["yahoo_symbol"] or None,
                           row["parent_yahoo"] or None,
                           row["event_date"] or None)
    before = ev is not None and str(date) < ev
    if st == "listed":
        return own
    if st == "subsidiary":
        return own if before else parent
    if st == "acquired":
        return own if (ev is None or before) else parent
    if st == "delisted":
        return own if (ev is None or before) else None
    return None


def main():
    trials = json.loads(RAW.read_text())
    counts = Counter(t["sponsor"] for t in trials)
    with OVERRIDES.open(newline="", encoding="utf-8") as f:
        over = {r["sponsor"]: r for r in csv.DictReader(f)}
    sec_by_norm, sec_tickers = load_sec()
    sec_names = list(sec_by_norm)

    out = []
    for sponsor, n in counts.most_common():
        base = dict(sponsor=sponsor, n_trials=n, company="", status="",
                    yahoo_symbol="", parent_company="", parent_yahoo="",
                    event_date="", match_method="", confidence="",
                    sec_check="", note="")
        if sponsor in over:
            o = over[sponsor]
            base.update({k: o[k] for k in o if k in base and k != "sponsor"})
            base["match_method"] = "manual"
            # sanity check: a US-style ticker said to be listed today
            # should still be in the SEC list
            sym = (o["parent_yahoo"] if o["status"] == "subsidiary"
                   else o["yahoo_symbol"]) if o["status"] in (
                       "listed", "subsidiary") else ""
            if sym and "." not in sym and not sym[0].isdigit():
                base["sec_check"] = "ok" if sym in sec_tickers else "MISSING"
        else:
            key = norm(sponsor)
            hit = sec_by_norm.get(key)
            if hit:
                method, conf = "sec_exact", "medium"
                base.update(company=hit["name"], status="listed",
                            yahoo_symbol=hit["ticker"],
                            note=f"SEC: {hit['name']} ({hit['exchange']})")
            else:
                # fuzzy name matches are mostly different companies
                # (e.g. "Vion" -> Ionis), so they are only a hint
                close = difflib.get_close_matches(key, sec_names, n=1,
                                                  cutoff=0.88)
                method, conf = "unmatched", ""
                note = ("no current US listing found; likely private, "
                        "delisted or non-US")
                if close:
                    c = sec_by_norm[close[0]]
                    method = "unmatched_fuzzy_hint"
                    note += f"; similar SEC name: {c['name']} ({c['ticker']})"
                base.update(status="unknown", note=note)
            base.update(match_method=method, confidence=conf)
        out.append(base)

    df = pd.DataFrame(out)
    OUT.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT / "sponsor_tickers.csv", index=False)

    # coverage summary: trials whose sponsor is tradable at completion date
    rows = {r["sponsor"]: r for r in out}
    tradable = sum(
        1 for t in trials
        if symbol_on(rows[t["sponsor"]], t.get("completion_date") or
                     t.get("start_date") or "9999"))
    print(df.groupby("status")["n_trials"].agg(["count", "sum"]))
    print(df["match_method"].value_counts())
    print(f"trials with a tradable symbol at completion date: "
          f"{tradable}/{len(trials)}")
    print("sec_check MISSING:",
          df.loc[df.sec_check == "MISSING", ["sponsor", "yahoo_symbol",
                                              "parent_yahoo"]].to_string())


if __name__ == "__main__":
    main()
