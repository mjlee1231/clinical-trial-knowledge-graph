"""Turn the pipeline outputs into graph node / relationship tables.

Inputs (made by the earlier steps):
  data/raw/non-small_cell_lung_cancer.json      trials (fetch_trials.py)
  data/processed/sponsor_tickers.csv            sponsor -> company/ticker
  data/processed/event_car.csv                  abnormal returns
  data/processed/announcements.csv              SEC filing per trial
Outputs: data/graph/<Label>.csv and data/graph/<REL_TYPE>.csv
These CSVs are the contract between "transform" and "load": they can be
loaded with src/kg/load_neo4j.py, LOAD CSV, or neo4j-admin import.
"""
import json
import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from event_study import BIG_PHARMA  # noqa: E402
from fetch_prices import market_index, suffix  # noqa: E402
from kg.resolve import resolve_drugs  # noqa: E402

RAW = Path("data/raw/non-small_cell_lung_cancer.json")
MAP = Path("data/processed/sponsor_tickers.csv")
CAR = Path("data/processed/event_car.csv")
ANN = Path("data/processed/announcements.csv")
PRICES = Path("data/prices")
OUT = Path("data/graph")


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")


def s(x):
    """NaN -> None, everything else -> str."""
    return None if pd.isna(x) or x == "" else str(x)


def has_prices(sym):
    p = PRICES / (sym.replace("^", "_") + ".csv")
    return p.exists() and p.stat().st_size > 20


def companies_and_securities(mp):
    companies, sponsors, resolves = {}, [], []
    subsidiary, acquired, listed = [], [], {}

    def company(name, status=None):
        cid = slug(name)
        c = companies.setdefault(cid, dict(company_id=cid, name=name,
                                           status=status))
        if status and not c["status"]:
            c["status"] = status
        return cid

    # pass 1: each company's own listing
    for _, r in mp.iterrows():
        name = s(r.company) or r.sponsor
        cid = company(name, r.status)
        sponsors.append(dict(name=r.sponsor, n_trials=int(r.n_trials)))
        resolves.append(dict(sponsor=r.sponsor, company_id=cid,
                             method=s(r.match_method) or "self",
                             confidence=s(r.confidence)))
        own = s(r.yahoo_symbol)
        if own and r.status in ("listed", "acquired", "delisted"):
            listed[(cid, own)] = dict(
                company_id=cid, symbol=own, current=r.status == "listed",
                valid_to=None if r.status == "listed" else s(r.event_date))
    # pass 2: parents (only add a parent listing if not already known)
    for _, r in mp.iterrows():
        parent, psym = s(r.parent_company), s(r.parent_yahoo)
        if not parent:
            continue
        cid, pid = slug(s(r.company) or r.sponsor), company(parent, "listed")
        if r.status == "subsidiary":
            subsidiary.append(dict(child=cid, parent=pid,
                                   since=s(r.event_date)))
        elif r.status == "acquired":
            acquired.append(dict(target=cid, acquirer=pid,
                                 date=s(r.event_date)))
        if psym and not any(k[0] == pid for k in listed):
            listed[(pid, psym)] = dict(company_id=pid, symbol=psym,
                                       current=True, valid_to=None)
    for c in companies.values():
        c["is_big_pharma"] = any(v["symbol"] in BIG_PHARMA and v["current"]
                                 for k, v in listed.items()
                                 if k[0] == c["company_id"])
    securities = {}
    for v in listed.values():
        sym = v["symbol"]
        securities[sym] = dict(symbol=sym, market=suffix(sym) or "US",
                               benchmark=market_index(sym),
                               has_prices=has_prices(sym))
    sponsors = pd.DataFrame(sponsors).drop_duplicates("name")
    resolves = pd.DataFrame(resolves).drop_duplicates("sponsor")
    return (pd.DataFrame(companies.values()), sponsors, resolves,
            pd.DataFrame(securities.values()),
            pd.DataFrame(listed.values()).drop_duplicates(
                ["company_id", "symbol"]),
            pd.DataFrame(subsidiary).drop_duplicates(),
            pd.DataFrame(acquired).drop_duplicates())


def trials_tables(trials):
    rows, studies, conditions = [], [], {}
    for t in trials:
        rows.append(dict(
            nct_id=t["nct_id"], title=t["title"], acronym=t.get("acronym"),
            status=t["status"], phases="/".join(t["phases"] or []),
            start_date=t.get("start_date"),
            primary_completion=t.get("completion_date"),
            primary_completion_type=t.get("completion_date_type"),
            first_posted=t.get("study_first_post_date"),
            results_posted=t.get("results_first_post_date"),
            why_stopped=t.get("why_stopped"), sponsor=t["sponsor"]))
        for m in t.get("condition_mesh") or []:
            conditions[m["id"]] = dict(mesh_id=m["id"], name=m["term"])
            studies.append(dict(nct_id=t["nct_id"], mesh_id=m["id"]))
    return (pd.DataFrame(rows), pd.DataFrame(conditions.values()),
            pd.DataFrame(studies).drop_duplicates())


def event_tables(car, ann):
    """One Event per trial milestone; PRICE_REACTION to the security.
    event_car.csv groups same-day trials of one company into one stock
    event, so its CAR is shared by those trials' Event nodes."""
    events, has_event, reaction, filings, reported = [], [], [], [], []
    ann_by_key = {}
    if ann is not None:
        for _, a in ann.iterrows():
            ann_by_key[(a.nct_id, a.announce_date)] = a
    for _, e in car.iterrows():
        for nct in e.nct_ids.split(","):
            eid = f"{e.event_type}|{nct}|{e.date}"
            events.append(dict(event_id=eid, type=e.event_type,
                               date=e.date, nct_id=nct))
            has_event.append(dict(nct_id=nct, event_id=eid))
            reaction.append(dict(
                event_id=eid, symbol=e.symbol, event_day=e.event_day,
                car_m1_p1=e.car_m1_p1, t_m1_p1=e.t_m1_p1,
                car_0_p5=e.car_0_p5, t_0_p5=e.t_0_p5, beta=e.beta,
                resid_sd=e.resid_sd, n_trials_same_day=int(e.n_trials)))
            a = ann_by_key.get((nct, e.date))
            if e.event_type == "sec_announcement" and a is not None:
                acc = a.url.split("/")[-2]
                filings.append(dict(accession=acc, url=a.url, form=a.form,
                                    items=s(a["items"]),
                                    file_date=a.announce_date))
                reported.append(dict(event_id=eid, accession=acc,
                                     matched_term=a.matched_term))
    return (pd.DataFrame(events).drop_duplicates("event_id"),
            pd.DataFrame(has_event).drop_duplicates(),
            pd.DataFrame(reaction).drop_duplicates(["event_id", "symbol"]),
            pd.DataFrame(filings).drop_duplicates("accession"),
            pd.DataFrame(reported).drop_duplicates())


def main():
    trials = json.loads(RAW.read_text())
    mp = pd.read_csv(MAP, dtype=str)
    car = pd.read_csv(CAR)
    ann = pd.read_csv(ANN, dtype=str) if ANN.exists() else None

    (company, sponsor, resolves_to, security, listed_as, subsidiary_of,
     acquired_by) = companies_and_securities(mp)
    trial, condition, studies = trials_tables(trials)
    sponsors_rel = trial[["sponsor", "nct_id"]]
    trial = trial.drop(columns="sponsor")

    drugs, trial_drug = resolve_drugs(trials)
    drug = pd.DataFrame([dict(drug_id=k, name=v["name"], mesh_id=v["mesh_id"],
                              is_comparator=v["is_comparator"],
                              aliases="|".join(v["aliases"]))
                         for k, v in drugs.items()])
    tests = (pd.DataFrame(trial_drug, columns=["nct_id", "drug_id",
                                               "raw_name"])
               .groupby(["nct_id", "drug_id"], as_index=False)
               .agg(raw_names=("raw_name", lambda x: "|".join(sorted(x)))))

    event, has_event, price_reaction, filing, reported_in = \
        event_tables(car, ann)

    tables = {
        "Company": company, "Sponsor": sponsor, "Security": security,
        "Trial": trial, "Drug": drug, "Condition": condition,
        "Event": event, "Filing": filing,
        "RESOLVES_TO": resolves_to, "SPONSORS": sponsors_rel,
        "LISTED_AS": listed_as, "SUBSIDIARY_OF": subsidiary_of,
        "ACQUIRED_BY": acquired_by, "TESTS": tests, "STUDIES": studies,
        "HAS_EVENT": has_event, "PRICE_REACTION": price_reaction,
        "REPORTED_IN": reported_in,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    for name, df in tables.items():
        df.to_csv(OUT / f"{name}.csv", index=False)
        print(f"{name:15s} {len(df):6d}")


if __name__ == "__main__":
    main()
