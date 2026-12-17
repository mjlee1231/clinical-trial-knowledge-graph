"""Find the date a trial's results were first announced, from SEC filings.

For each trial of a currently listed SEC filer whose primary completion
date has passed, search EDGAR full-text search for 8-K / 6-K filings by
that company that mention the trial (NCT id or trial acronym such as
KEYNOTE-189) from 30 days before to 365 days after primary completion.
Earnings releases (8-K item 2.02) are skipped because they list many trials.
The earliest remaining filing is taken as the announcement date.

Limits (see README notes in the reply):
- only companies that file with the SEC (US companies and ADRs such as
  AZN, NVS, GSK, SNY, TAK); Roche, most Chinese/Japanese/Korean firms are
  not covered
- big US pharma (MRK, PFE, BMY, LLY...) rarely file 8-Ks for single trial
  results, so few of their trials get a date
- 6-K filings have no item codes, so results-of-the-quarter 6-Ks can slip in

Output: data/processed/announcements.csv
"""
import json
import re
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).parent))
from event_study import BIG_PHARMA, current_symbol  # noqa: E402

RAW = Path("data/raw/non-small_cell_lung_cancer.json")
MAP = Path("data/processed/sponsor_tickers.csv")
SEC = Path("data/reference/sec_company_tickers_exchange.json")
CACHE = Path("data/raw/sec_fts")
OUT = Path("data/processed/announcements.csv")
FTS = "https://efts.sec.gov/LATEST/search-index"
FAILED = []
HEADERS = {"User-Agent": "biotech-kg research script contact@example.com"}

# Yahoo symbol of a foreign listing -> its US ticker that files with SEC
ADR = {"NOVN.SW": "NVS", "GSK.L": "GSK", "SAN.PA": "SNY", "4502.T": "TAK",
       "GMAB.CO": "GMAB", "0013.HK": "HCM", "IPH.PA": "IPHA",
       "IMM.AX": "IMMP", "TLX.AX": "TLX"}
GENERIC = {"NSCLC", "TARGET", "START", "SMART", "ORION", "FOCAL", "LUNG",
           "CANCER", "TRIAL", "STUDY", "ATTENTION", "SELECT", "SUMMIT",
           "IMPACT", "BEYOND", "FIRST", "SOLAR", "MAGIC", "EVEREST"}
TITLE_NAME = re.compile(
    r"\b([A-Z][A-Za-z]{3,}(?:-[A-Za-z]+)?[- ]?\d{1,4}[A-Z]?)\b")
NOT_NAME = re.compile(r"^(Study|Phase|Trial|Part|Cohort|Stage|Arm|Day|Week|"
                      r"Cycle|Version|Protocol|Group|Year|Covid)", re.I)


COMMON_DRUGS = re.compile(
    r"placebo|docetaxel|cisplatin|carboplatin|pemetrexed|paclitaxel|"
    r"gemcitabine|vinorelbine|etoposide|chemotherapy|standard|best "
    r"supportive|radiation|radiotherapy|saline|dexamethasone|"
    r"pembrolizumab|nivolumab|atezolizumab|durvalumab|bevacizumab|"
    r"erlotinib|gefitinib|osimertinib|control", re.I)


def search_terms(t, small_company=False):
    """Exact phrases that identify this trial in a press release.

    For smaller companies (few drugs, every readout gets an 8-K) the
    sponsor's own drug name + "non-small cell" is also used."""
    terms = {f'"{t["nct_id"]}"'}
    if small_company:
        for drug in t.get("interventions") or []:
            drug = re.sub(r"\s*\(.*?\)", "", drug or "").strip()
            if 3 <= len(drug) <= 40 and not COMMON_DRUGS.search(drug) \
                    and '"' not in drug:
                terms.add(f'"{drug}" "non-small cell"')
    names = set()
    if t.get("acronym"):
        names.add(t["acronym"].strip())
    for m in TITLE_NAME.findall(t.get("title") or ""):
        if not NOT_NAME.match(m) and not re.match(r"^[A-Z]{2,5}-?\d{3,}$", m):
            names.add(m)  # skip drug codes like MK-3475, AZD9291
    for n in names:
        if len(n) < 4 or n.upper() in GENERIC:
            continue
        if any(c.isdigit() for c in n):
            terms.add(f'"{n}"')
        else:  # a plain word like POSEIDON: also require "lung"
            terms.add(f'"{n}" "lung"')
    return sorted(terms)


def window(pcd):
    d = date.fromisoformat(pcd if len(pcd) == 10 else pcd + "-01")
    return (d - timedelta(days=30)).isoformat(), \
        (d + timedelta(days=365)).isoformat()


def fts(q, cik, start, end):
    CACHE.mkdir(parents=True, exist_ok=True)
    key = re.sub(r"[^A-Za-z0-9]+", "_", f"{q}_{cik}_{start}_{end}")[:200]
    path = CACHE / f"{key}.json"
    if path.exists():
        return json.loads(path.read_text())
    params = {"q": q, "forms": "8-K,6-K", "ciks": cik,
              "dateRange": "custom", "startdt": start, "enddt": end}
    for attempt in range(4):
        r = requests.get(FTS, params=params, headers=HEADERS, timeout=30)
        if r.status_code == 200:
            break
        time.sleep(2 ** attempt)
    else:
        FAILED.append(q)  # EDGAR sometimes returns 500; skip, don't cache
        return []
    hits = [h["_source"] | {"_id": h["_id"]}
            for h in r.json()["hits"]["hits"]]
    path.write_text(json.dumps(hits))
    time.sleep(0.15)  # SEC allows 10 requests/second
    return hits


def main():
    trials = json.loads(RAW.read_text())
    mp = {r["sponsor"]: r for _, r in
          pd.read_csv(MAP, dtype=str).iterrows()}
    sec = json.loads(SEC.read_text())
    cik_of = {row[2]: str(row[0]).zfill(10) for row in sec["data"]}
    today = date.today().isoformat()

    out, searched = [], 0
    for t in trials:
        pcd = t.get("completion_date")
        if not pcd or t.get("completion_date_type") != "ACTUAL" \
                or pcd > today or t["sponsor"] not in mp:
            continue
        sym = current_symbol(mp[t["sponsor"]], pcd)
        if not isinstance(sym, str):
            continue
        cik = cik_of.get(ADR.get(sym, sym))
        if not cik:
            continue
        searched += 1
        start, end = window(pcd)
        best = None
        for q in search_terms(t, small_company=sym not in BIG_PHARMA):
            for h in fts(q, cik, start, end):
                if "2.02" in (h.get("items") or []):
                    continue  # earnings release
                if best is None or h["file_date"] < best[1]["file_date"]:
                    best = (q, h)
        if best:
            q, h = best
            adsh, fname = h["_id"].split(":")
            out.append(dict(
                nct_id=t["nct_id"], sponsor=t["sponsor"], symbol=sym,
                cik=cik, primary_completion=pcd, trial_status=t["status"],
                matched_term=q, announce_date=h["file_date"],
                form=h["form"], items=",".join(h.get("items") or []),
                url=f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
                    f"{adsh.replace('-', '')}/{fname}"))
    df = pd.DataFrame(out)
    df.to_csv(OUT, index=False)
    print(f"searched {searched} trials, found an announcement for {len(df)}"
          f"; {len(FAILED)} searches failed on the SEC side")
    if len(df):
        kind = df.matched_term.map(lambda q: "nct" if q.startswith('"NCT')
                                   else "drug" if "non-small" in q
                                   else "trial name")
        print(kind.value_counts())
        print(df.symbol.value_counts().head(15))


if __name__ == "__main__":
    main()
