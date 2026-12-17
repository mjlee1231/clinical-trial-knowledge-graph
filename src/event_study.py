"""Event study: do ClinicalTrials.gov events move sponsor stock prices?

Only stocks that trade today are used (Jin's decision, 2026-12-11):
  listed sponsor          -> its own symbol
  subsidiary / acquired   -> parent symbol, only for events after the
                             acquisition date (pre-acquisition tickers such
                             as SGEN or CELG are skipped)
  delisted/private/unknown -> skipped

Events (day-precise dates only):
  primary_completion  primary completion date marked ACTUAL
  results_posted      first posting of results on ClinicalTrials.gov
  registered          first posting of the trial on ClinicalTrials.gov

Model: market model, local index per exchange, OLS on days [-250, -31];
abnormal returns on [-5, +10]; CARs on [-1, +1] and [0, +5].
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

from fetch_prices import fetch, market_index

RAW = Path("data/raw/non-small_cell_lung_cancer.json")
MAP = Path("data/processed/sponsor_tickers.csv")
ANN = Path("data/processed/announcements.csv")
OUT = Path("data/processed")

EST = (-250, -31)
MIN_EST_DAYS = 120
WIN = (-5, 10)
CARS = {"car_m1_p1": (-1, 1), "car_0_p5": (0, 5)}

# diversified large pharma: one NSCLC trial is a small part of their value
BIG_PHARMA = {
    "LLY", "AZN", "ROP.SW", "MRK", "BMY", "PFE", "NOVN.SW", "GSK.L",
    "SAN.PA", "AMGN", "JNJ", "ABBV", "ABT", "BAYN.DE", "GILD", "REGN",
    "MRK.DE", "4568.T", "4502.T", "4503.T", "4523.T", "4578.T", "4528.T",
    "4151.T", "4506.T", "4507.T", "4901.T", "UCB.BR", "CSL.AX", "SHL.DE",
    "VTRS", "SDZ.SW", "600276.SS", "1177.HK", "1093.HK", "600196.SS",
    "051910.KS", "SOBI.ST", "CIPLA.NS", "SUNPHARMA.NS",
}
EVENT_FIELDS = {
    "primary_completion": "completion_date",
    "results_posted": "results_first_post_date",
    "registered": "study_first_post_date",
}


def current_symbol(row, date):
    st, ev = row["status"], row["event_date"]
    after = (not isinstance(ev, str)) or date >= ev
    if st == "listed":
        return row["yahoo_symbol"]
    if st == "subsidiary" and after:
        return row["parent_yahoo"]
    if st == "acquired" and isinstance(ev, str) and date >= ev:
        return row["parent_yahoo"]
    return None


def build_events(trials, mapping):
    ev = []
    for t in trials:
        m = mapping.get(t["sponsor"])
        if m is None:
            continue
        for etype, field in EVENT_FIELDS.items():
            d = t.get(field)
            if not d or len(d) != 10:  # need an exact day
                continue
            if etype == "primary_completion" and \
                    t.get("completion_date_type") != "ACTUAL":
                continue
            sym = current_symbol(m, d)
            if isinstance(sym, str) and sym:
                ev.append(dict(nct_id=t["nct_id"], sponsor=t["sponsor"],
                               symbol=sym, event_type=etype, date=d,
                               trial_status=t["status"],
                               phases="/".join(t["phases"] or [])))
    # announcement dates found in SEC 8-K/6-K filings
    # (src/fetch_announcements.py)
    if ANN.exists():
        phases = {t["nct_id"]: "/".join(t["phases"] or []) for t in trials}
        for _, a in pd.read_csv(ANN, dtype=str).iterrows():
            ev.append(dict(nct_id=a.nct_id, sponsor=a.sponsor,
                           symbol=a.symbol, event_type="sec_announcement",
                           date=a.announce_date,
                           trial_status=a.trial_status,
                           phases=phases.get(a.nct_id, "")))
    df = pd.DataFrame(ev)
    # several trials of one company on the same day = one stock event
    return (df.groupby(["symbol", "event_type", "date"], as_index=False)
              .agg(nct_ids=("nct_id", ",".join),
                   sponsor=("sponsor", "first"),
                   trial_status=("trial_status", "first"),
                   phases=("phases", "first"),
                   n_trials=("nct_id", "size")))


def log_returns(series):
    return np.log(series[series > 0]).diff().dropna()


def run_event(r_stock, r_mkt, date):
    df = pd.concat([r_stock.rename("r"), r_mkt.rename("m")],
                   axis=1, join="inner").dropna()
    if df.empty:
        return None
    idx = df.index.searchsorted(pd.Timestamp(date))  # first day >= date
    if idx + WIN[1] >= len(df) or idx + EST[0] < 0:
        return None
    est = df.iloc[idx + EST[0]: idx + EST[1] + 1]
    if len(est) < MIN_EST_DAYS:
        return None
    beta, alpha = np.polyfit(est["m"], est["r"], 1)
    resid_sd = (est["r"] - alpha - beta * est["m"]).std(ddof=2)
    win = df.iloc[idx + WIN[0]: idx + WIN[1] + 1]
    ar = win["r"] - alpha - beta * win["m"]
    ar.index = range(WIN[0], WIN[1] + 1)
    out = {"beta": beta, "resid_sd": resid_sd,
           "event_day": df.index[idx].date().isoformat()}
    for name, (a, b) in CARS.items():
        car = ar.loc[a:b].sum()
        out[name] = car
        out[name.replace("car", "t")] = car / (resid_sd * np.sqrt(b - a + 1))
    out.update({f"ar_{k}": v for k, v in ar.items()})
    return out


def main():
    trials = json.loads(RAW.read_text())
    mp = pd.read_csv(MAP, dtype=str)
    mapping = {r["sponsor"]: r for _, r in mp.iterrows()}
    events = build_events(trials, mapping)
    print(f"events with a currently listed symbol: {len(events)} "
          f"({events.symbol.nunique()} symbols)")

    cache, rows = {}, []
    for sym in sorted(events.symbol.unique()):
        idx_sym = market_index(sym)
        if idx_sym is None:
            continue
        for s in (sym, idx_sym):
            if s not in cache:
                p = fetch(s)
                cache[s] = None if p is None else log_returns(p)
    for _, e in events.iterrows():
        rs, rm = cache.get(e.symbol), cache.get(market_index(e.symbol))
        if rs is None or rm is None:
            continue
        res = run_event(rs, rm, e.date)
        if res:
            rows.append({**e.to_dict(), **res,
                         "big_pharma": e.symbol in BIG_PHARMA})
    car = pd.DataFrame(rows)
    car.to_csv(OUT / "event_car.csv", index=False)
    missing = sorted(s for s, v in cache.items() if v is None)
    print(f"events with prices: {len(car)}; no Yahoo data for: {missing}")

    def summarize(g):
        out = {"n": len(g)}
        for c in CARS:
            x = g[c]
            out[f"mean_{c}"] = x.mean()
            out[f"median_{c}"] = x.median()
            out[f"t_{c}"] = x.mean() / (x.std(ddof=1) / np.sqrt(len(x))) \
                if len(x) > 2 else np.nan
            out[f"abs_mean_{c}"] = x.abs().mean()
            # direction of news is unknown, so also measure size: share of
            # events moving more than normal noise (5% expected if none)
            tcol = c.replace("car", "t")
            out[f"share_sig_{c}"] = (g[tcol].abs() > 1.96).mean()
            out[f"mean_abs_t_{c}"] = g[tcol].abs().mean()
        return pd.Series(out)

    car["group"] = np.where(car.big_pharma, "big_pharma", "smaller")
    car["outcome"] = np.where(car.trial_status == "TERMINATED",
                              "terminated", "other")
    summ = (car.groupby(["event_type", "group", "outcome"])
               .apply(summarize, include_groups=False).reset_index())
    summ.to_csv(OUT / "event_summary.csv", index=False)
    with pd.option_context("display.width", 200, "display.precision", 4):
        print(summ[["event_type", "group", "outcome", "n",
                    "mean_car_m1_p1", "t_car_m1_p1", "abs_mean_car_m1_p1",
                    "share_sig_car_m1_p1", "mean_abs_t_car_m1_p1",
                    "mean_car_0_p5", "t_car_0_p5"]].to_string(index=False))


if __name__ == "__main__":
    main()
