"""Graph analytics computed in Python (AuraDB Free has no GDS plugin).

Results are written back as tables that load_neo4j.py stores as node
properties / relationships, so they can be queried with Cypher.

1. Company <-> investigational drug bipartite graph, rolled up to the
   company that owns the asset today (Genentech -> Roche, Seagen -> Pfizer).
   Projected to a company-company graph (shared drugs). On it:
     - weighted PageRank and degree: who sits at the centre of NSCLC
       drug development (combination partners, platform owners)
     - Louvain communities: development ecosystems
2. Drug <-> drug co-testing graph (drugs in the same trial):
     - PageRank and betweenness: "backbone" drugs that many regimens use
3. Spillover: for each SEC-announced trial readout, the same-day abnormal
   return of peer companies (sharing a drug, or same community), to test
   whether news on one company moves connected companies.
"""
import sys
from collections import defaultdict
from itertools import combinations
from pathlib import Path

import networkx as nx
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from event_study import log_returns, run_event  # noqa: E402
from fetch_prices import fetch, market_index  # noqa: E402

G = Path("data/graph")
SEED = 72


def pagerank(g, alpha=0.85, weight="weight", tol=1e-10, max_iter=200):
    """Weighted PageRank by power iteration (networkx's needs scipy)."""
    nodes = list(g)
    if not nodes:
        return {}
    a = nx.to_numpy_array(g, nodelist=nodes, weight=weight)
    out = a.sum(axis=1)
    n = len(nodes)
    p = np.full(n, 1 / n)
    for _ in range(max_iter):
        spread = np.where(out > 0, p / np.where(out > 0, out, 1), 0) @ a
        dangling = p[out == 0].sum() / n
        new = (1 - alpha) / n + alpha * (spread + dangling)
        if np.abs(new - p).sum() < tol:
            p = new
            break
        p = new
    return dict(zip(nodes, p))


def read(name):
    return pd.read_csv(G / f"{name}.csv", dtype=str)


def owner_map():
    """company_id -> company that owns it today (follows chains)."""
    up = {}
    for _, r in read("SUBSIDIARY_OF").iterrows():
        up[r.child] = r.parent
    for _, r in read("ACQUIRED_BY").iterrows():
        up[r.target] = r.acquirer

    def top(c, seen=()):
        return top(up[c], seen + (c,)) if c in up and c not in seen else c
    return top


def company_drug_edges():
    top = owner_map()
    resolves = read("RESOLVES_TO").set_index("sponsor").company_id
    sponsor_of = read("SPONSORS").set_index("nct_id").sponsor
    drugs = read("Drug").set_index("drug_id")
    inv = set(drugs.index[drugs.is_comparator == "False"])
    w = defaultdict(int)
    for _, r in read("TESTS").iterrows():
        if r.drug_id in inv:
            w[(top(resolves[sponsor_of[r.nct_id]]), r.drug_id)] += 1
    return w


def company_graph(cd):
    by_drug = defaultdict(set)
    by_co = defaultdict(set)
    for (c, d), _ in cd.items():
        by_drug[d].add(c)
        by_co[c].add(d)
    g = nx.Graph()
    g.add_nodes_from(by_co)
    # resource-allocation weighting: sharing a niche drug is a strong tie,
    # sharing pembrolizumab (combined with by 100+ sponsors) a weak one
    for d, cos in by_drug.items():
        w = 1 / (len(cos) - 1) if len(cos) > 1 else 0
        for a, b in combinations(sorted(cos), 2):
            if g.has_edge(a, b):
                g[a][b]["weight"] += w
                g[a][b]["n_shared"] += 1
                g[a][b]["drugs"].append(d)
            else:
                g.add_edge(a, b, weight=w, n_shared=1, drugs=[d])
    for a, b, e in g.edges(data=True):
        e["jaccard"] = e["n_shared"] / len(by_co[a] | by_co[b])
    return g, by_co


def drug_graph():
    drugs = read("Drug").set_index("drug_id")
    inv = set(drugs.index[drugs.is_comparator == "False"])
    per_trial = read("TESTS").groupby("nct_id").drug_id.apply(set)
    g = nx.Graph()
    for ds in per_trial:
        ds = sorted(ds & inv)
        g.add_nodes_from(ds)
        for a, b in combinations(ds, 2):
            w = g.get_edge_data(a, b, {"weight": 0})["weight"]
            g.add_edge(a, b, weight=w + 1)
    return g


def spillover(cg, community):
    """Same-day CAR of peer companies around SEC-announced readouts."""
    top = owner_map()
    listed = read("LISTED_AS")
    current = listed[listed.current == "True"].set_index(
        "company_id").symbol.to_dict()
    sec = read("Security").set_index("symbol")
    ev = read("Event")
    ev = ev[ev.type == "sec_announcement"]
    react = read("PRICE_REACTION").set_index("event_id")
    resolves = read("RESOLVES_TO").set_index("sponsor").company_id
    sponsor_of = read("SPONSORS").set_index("nct_id").sponsor
    cache, rows = {}, []

    def returns(sym):
        if sym not in cache:
            ok = sym.startswith("^") or sym not in sec.index \
                or sec.has_prices.get(sym) == "True"
            p = fetch(sym) if ok else None
            cache[sym] = None if p is None else log_returns(p)
        return cache[sym]

    for _, e in ev.iterrows():
        if e.event_id not in react.index:
            continue
        own = top(resolves[sponsor_of[e.nct_id]])
        own_sym = react.loc[e.event_id].symbol
        peers = {}
        if own in cg:
            for p in cg.neighbors(own):
                peers[p] = "shares_drug"
        for p, c in community.items():
            if c == community.get(own) and p != own:
                peers.setdefault(p, "same_community")
        for p, link in peers.items():
            sym = current.get(p)
            if not sym or sym == own_sym or not market_index(sym):
                continue
            rs, rm = returns(sym), returns(market_index(sym))
            if rs is None or rm is None:
                continue
            r = run_event(rs, rm, e.date)
            if r:
                rows.append(dict(event_id=e.event_id, symbol=sym,
                                 peer_company=p, link=link,
                                 car_m1_p1=r["car_m1_p1"],
                                 t_m1_p1=r["t_m1_p1"],
                                 source_t_m1_p1=float(
                                     react.loc[e.event_id].t_m1_p1)))
    return pd.DataFrame(rows)


def main():
    cd = company_drug_edges()
    cg, by_co = company_graph(cd)
    pr = pagerank(cg)
    comms = nx.community.louvain_communities(cg, weight="weight", seed=SEED)
    community = {c: i for i, cs in enumerate(
        sorted(comms, key=len, reverse=True)) for c in cs}
    names = read("Company").set_index("company_id").name
    comp = pd.DataFrame([dict(
        company_id=c, pagerank=pr.get(c, 0.0), degree=cg.degree(c),
        n_investigational_drugs=len(by_co[c]),
        community=community.get(c)) for c in cg.nodes])
    comp.to_csv(G / "analytics_company.csv", index=False)
    pd.DataFrame([dict(a=a, b=b, n_shared_drugs=e["n_shared"],
                       strength=round(e["weight"], 4),
                       jaccard=round(e["jaccard"], 4),
                       shared_drug_ids="|".join(e["drugs"]))
                  for a, b, e in cg.edges(data=True)]).to_csv(
        G / "SHARES_DRUG.csv", index=False)
    pd.DataFrame([dict(company_id=c, drug_id=d, n_trials=n)
                  for (c, d), n in cd.items()]).to_csv(
        G / "DEVELOPS.csv", index=False)

    dg = drug_graph()
    dpr = pagerank(dg)
    dbt = nx.betweenness_centrality(dg, k=min(500, len(dg)), seed=SEED)
    pd.DataFrame([dict(drug_id=d, pagerank=dpr[d], betweenness=dbt[d],
                       degree=dg.degree(d)) for d in dg.nodes]).to_csv(
        G / "analytics_drug.csv", index=False)

    print(f"company graph: {cg.number_of_nodes()} companies, "
          f"{cg.number_of_edges()} shared-drug links, "
          f"{len(comms)} communities")
    top = comp.sort_values("pagerank", ascending=False).head(10)
    print(top.assign(name=top.company_id.map(names)).to_string(index=False))
    for i, cs in enumerate(sorted(comms, key=len, reverse=True)[:6]):
        print(i, len(cs), sorted(names.get(c, c) for c in cs)[:12])
    dn = read("Drug").set_index("drug_id").name
    for d, v in sorted(dpr.items(), key=lambda kv: -kv[1])[:10]:
        print(f"  drug {dn[d]:30s} pagerank={v:.4f} "
              f"betweenness={dbt[d]:.3f}")

    sp = spillover(cg, community)
    sp.to_csv(G / "PEER_REACTION.csv", index=False)
    if len(sp):
        big = sp.source_t_m1_p1.abs() > 1.96
        print("peer reactions:", len(sp))
        print(sp.assign(source_big_move=big).groupby(
            ["link", "source_big_move"]).apply(
            lambda x: pd.Series({
                "n": len(x),
                "mean_abs_t": x.t_m1_p1.abs().mean(),
                "share_sig": (x.t_m1_p1.abs() > 1.96).mean()}),
            include_groups=False))


if __name__ == "__main__":
    main()
