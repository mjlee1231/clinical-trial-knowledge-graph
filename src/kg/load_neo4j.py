"""Load data/graph/*.csv into Neo4j (AuraDB Free or local).

Idempotent: every node is MERGEd on a uniqueness-constrained key and every
relationship on its endpoints, so re-running after a pipeline refresh
updates properties instead of creating duplicates. `--reset` wipes the
database first (use when the model itself changes).

Connection comes from .env (never commit it):
  NEO4J_URI=neo4j+s://<id>.databases.neo4j.io
  NEO4J_USERNAME=neo4j
  NEO4J_PASSWORD=...
"""
import argparse
import math
import os
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from neo4j import GraphDatabase

G = Path("data/graph")
BATCH = 1000

# label -> (key property, csv)
NODES = {
    "Company": "company_id", "Sponsor": "name", "Security": "symbol",
    "Trial": "nct_id", "Drug": "drug_id", "Condition": "mesh_id",
    "Event": "event_id", "Filing": "accession",
}
DATE_PROPS = {"start_date", "primary_completion", "first_posted",
              "results_posted", "date", "event_day", "file_date",
              "valid_to", "since"}
BOOL_PROPS = {"is_big_pharma", "has_prices", "is_comparator", "current"}
FLOAT_PROPS = {"car_m1_p1", "t_m1_p1", "car_0_p5", "t_0_p5", "beta",
               "resid_sd", "pagerank", "betweenness", "strength", "jaccard",
               "source_t_m1_p1"}
INT_PROPS = {"n_trials_same_day", "n_trials", "degree", "community",
             "n_investigational_drugs", "n_shared_drugs"}

# rel type -> (csv, (from label, from key, csv col), (to label, ...), props)
RELS = {
    "RESOLVES_TO": (("Sponsor", "name", "sponsor"),
                    ("Company", "company_id", "company_id")),
    "SPONSORS": (("Sponsor", "name", "sponsor"),
                 ("Trial", "nct_id", "nct_id")),
    "LISTED_AS": (("Company", "company_id", "company_id"),
                  ("Security", "symbol", "symbol")),
    "SUBSIDIARY_OF": (("Company", "company_id", "child"),
                      ("Company", "company_id", "parent")),
    "ACQUIRED_BY": (("Company", "company_id", "target"),
                    ("Company", "company_id", "acquirer")),
    "TESTS": (("Trial", "nct_id", "nct_id"), ("Drug", "drug_id", "drug_id")),
    "STUDIES": (("Trial", "nct_id", "nct_id"),
                ("Condition", "mesh_id", "mesh_id")),
    "HAS_EVENT": (("Trial", "nct_id", "nct_id"),
                  ("Event", "event_id", "event_id")),
    "PRICE_REACTION": (("Event", "event_id", "event_id"),
                       ("Security", "symbol", "symbol")),
    "REPORTED_IN": (("Event", "event_id", "event_id"),
                    ("Filing", "accession", "accession")),
    # derived by src/kg/analytics.py
    "DEVELOPS": (("Company", "company_id", "company_id"),
                 ("Drug", "drug_id", "drug_id")),
    "SHARES_DRUG": (("Company", "company_id", "a"),
                    ("Company", "company_id", "b")),
    "PEER_REACTION": (("Event", "event_id", "event_id"),
                      ("Security", "symbol", "symbol")),
}
# node properties computed by analytics.py
ANALYTICS = {"Company": ("analytics_company.csv", "company_id"),
             "Drug": ("analytics_drug.csv", "drug_id")}


def records(df):
    out = []
    for row in df.to_dict("records"):
        rec = {}
        for k, v in row.items():
            if v is None or (isinstance(v, float) and math.isnan(v)):
                continue
            if k in BOOL_PROPS:
                v = str(v) == "True"
            elif k in FLOAT_PROPS:
                v = float(v)
            elif k in INT_PROPS:
                v = int(float(v))
            elif k == "aliases" or k == "raw_names" \
                    or k == "shared_drug_ids":
                v = [x for x in str(v).split("|") if x]
            rec[k] = v
        out.append(rec)
    return out


def set_clause(var, props):
    parts = []
    for p in props:
        if p in DATE_PROPS:
            # dates like '2020-05' (month only) are kept as strings
            parts.append(f"{var}.{p} = CASE WHEN size(row.{p}) = 10 "
                         f"THEN date(row.{p}) ELSE row.{p} END")
        else:
            parts.append(f"{var}.{p} = row.{p}")
    return ("SET " + ", ".join(parts)) if parts else ""


def run_batches(session, query, rows):
    for i in range(0, len(rows), BATCH):
        session.run(query, rows=rows[i:i + BATCH]).consume()


def load(driver, reset=False):
    with driver.session() as s:
        if reset:
            s.run("MATCH (n) CALL (n) { DETACH DELETE n } "
                  "IN TRANSACTIONS OF 5000 ROWS").consume()
        for label, key in NODES.items():
            s.run(f"CREATE CONSTRAINT {label.lower()}_key IF NOT EXISTS "
                  f"FOR (n:{label}) REQUIRE n.{key} IS UNIQUE").consume()

        for label, key in NODES.items():
            df = pd.read_csv(G / f"{label}.csv", dtype=str)
            props = [c for c in df.columns if c != key]
            q = (f"UNWIND $rows AS row MERGE (n:{label} {{{key}: row.{key}}}) "
                 + set_clause("n", props))
            run_batches(s, q, records(df))
            print(f"(:{label}) {len(df)}")

        for label, (csv, key) in ANALYTICS.items():
            df = pd.read_csv(G / csv, dtype=str)
            props = [c for c in df.columns if c != key]
            q = (f"UNWIND $rows AS row MATCH (n:{label} {{{key}: row.{key}}}) "
                 + ", ".join(["SET " + ", ".join(
                     f"n.{p} = row.{p}" for p in props)]))
            run_batches(s, q, records(df))

        # Big pharma flag is a label too, so it shows in the browser legend
        s.run("MATCH (c:Company) WHERE c.is_big_pharma SET c:BigPharma")\
            .consume()

        # Every node gets a `name`, which Neo4j's graph view uses as the
        # caption. Without it the view may pick another property, e.g. a
        # Security shown as its benchmark index ^GSPC instead of MRK.
        for q in [
            "MATCH (n:Security) SET n.name = n.symbol",
            "MATCH (n:Trial) SET n.name = coalesce(n.acronym, n.nct_id)",
            "MATCH (n:Event) SET n.name = n.type + ' ' + toString(n.date)",
            "MATCH (n:Filing) SET n.name = n.form + ' ' + "
            "toString(n.file_date)",
        ]:
            s.run(q).consume()

        for rel, (frm, to) in RELS.items():
            path = G / f"{rel}.csv"
            if not path.exists():
                continue
            df = pd.read_csv(path, dtype=str)
            props = [c for c in df.columns if c not in (frm[2], to[2])]
            q = (f"UNWIND $rows AS row "
                 f"MATCH (a:{frm[0]} {{{frm[1]}: row.{frm[2]}}}) "
                 f"MATCH (b:{to[0]} {{{to[1]}: row.{to[2]}}}) "
                 f"MERGE (a)-[r:{rel}]->(b) " + set_clause("r", props))
            run_batches(s, q, records(df))
            print(f"[:{rel}] {len(df)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true",
                    help="delete everything before loading")
    args = ap.parse_args()
    load_dotenv()
    driver = GraphDatabase.driver(
        os.environ["NEO4J_URI"],
        auth=(os.environ.get("NEO4J_USERNAME", "neo4j"),
              os.environ["NEO4J_PASSWORD"]))
    driver.verify_connectivity()
    try:
        load(driver, reset=args.reset)
    finally:
        driver.close()


if __name__ == "__main__":
    main()
