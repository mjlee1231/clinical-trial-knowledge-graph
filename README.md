# Clinical-Trial Knowledge Graph → Equity Event Study

A financial knowledge graph that connects **clinical trials** to the
**companies and stocks** that carry their risk, and measures **how trial news
moves those stocks**. Built on public data only (ClinicalTrials.gov, SEC
EDGAR, Yahoo Finance) and loaded into **Neo4j**.

The first disease loaded is **non-small cell lung cancer (NSCLC)**. The model
is disease-agnostic: conditions are MeSH-keyed `Condition` nodes, so adding a
disease means adding it to `CONDITIONS` in `src/fetch_trials.py` and rerunning
the pipeline. Trials that study several diseases link to each of them, which
is where cross-indication questions (shared drugs, shared sponsors) come from.

The point is the modeling, not just the joins: sponsors as registered are not
companies, companies are not stocks, and the stock that reacts to a trial
readout depends on *who owned the asset on that date*.

## Questions it answers

- Which listed stocks are most exposed to NSCLC readouts today, counting
  trials run by subsidiaries and acquired companies? (`queries/` #1)
- Which smaller listed companies have readouts coming in the next 9 months? (#2)
- Did the market react to a readout, and how strongly versus normal noise? (#3, #4)
- Which stock carried a trial's news on a given date (pre/post acquisition)? (#5)
- Who are a company's closest peers by shared investigational drugs, and
  which development ecosystems exist? (#6–#8)
- When one company announces, do connected companies move too? (#9)

## Graph model

```mermaid
graph LR
  Sponsor -- SPONSORS --> Trial
  Sponsor -- "RESOLVES_TO {method, confidence}" --> Company
  Company -- "SUBSIDIARY_OF {since}" --> Company
  Company -- "ACQUIRED_BY {date}" --> Company
  Company -- "LISTED_AS {current, valid_to}" --> Security
  Trial -- TESTS --> Drug
  Trial -- STUDIES --> Condition
  Trial -- HAS_EVENT --> Event
  Event -- "PRICE_REACTION {car, t, beta}" --> Security
  Event -- REPORTED_IN --> Filing
  Company -. "DEVELOPS (derived)" .-> Drug
  Company -. "SHARES_DRUG {strength} (derived)" .-> Company
  Event -. "PEER_REACTION (derived)" .-> Security
```

| Node | Key | Notes |
|---|---|---|
| `Sponsor` | `name` | Organization exactly as registered on ClinicalTrials.gov |
| `Company` | `company_id` | Resolved legal/economic entity; `:BigPharma` label for diversified majors; `pagerank`, `community` from analytics |
| `Security` | `symbol` | Yahoo symbol on the primary listing (e.g. `ROP.SW`, `600276.SS`); `benchmark` index |
| `Trial` | `nct_id` | Status, phases, start / primary completion (with ACTUAL vs ESTIMATED) |
| `Drug` | MeSH id or `local:<key>` | Resolved from free-text interventions; `aliases`, `is_comparator` |
| `Condition` | MeSH id | From ClinicalTrials.gov's MeSH mapping |
| `Event` | `type\|nct\|date` | `registered`, `primary_completion`, `results_posted`, `sec_announcement` |
| `Filing` | accession | SEC 8-K / 6-K used as evidence for an announcement |

### Modeling decisions

1. **Sponsor ≠ Company ≠ Security.** "Genentech, Inc.", "Hoffmann-La Roche"
   and the stock `ROP.SW` are three different things. Keeping `Sponsor` as
   its own node preserves the raw registry string, and `RESOLVES_TO` records
   *how* it was resolved (`manual`, `sec_exact`) and with what confidence, so
   entity resolution is auditable and reversible.
2. **Time lives on relationships.** `ACQUIRED_BY {date}` and
   `LISTED_AS {valid_to}` make the graph point-in-time correct: a Seagen trial
   readout in 2020 is a `SGEN` event; after 2023-12-14 it is a Pfizer event.
   Event studies use only stocks that still trade (Yahoo has no delisted
   history), so pre-acquisition events of acquired companies are excluded
   rather than mapped to the acquirer.
3. **Measurements are relationship properties.** An abnormal return is a fact
   about *this event* and *this security*, so it sits on `PRICE_REACTION`.
4. **Ontologies over strings.** Conditions and, where possible, drugs are
   keyed by MeSH ids that ClinicalTrials.gov already assigns. Drug names
   without MeSH ids are clustered by union-find over registry aliases
   (`otherNames`, parentheses: "Ivonescimab (SMT 112 or AK112)"), with a
   guard that never merges two clusters carrying different MeSH ids.
5. **Derived edges are materialized and labeled as such.** `DEVELOPS`,
   `SHARES_DRUG` and `PEER_REACTION` are computed by `src/kg/analytics.py`
   and can be dropped and rebuilt without touching source facts.
6. **Idempotent loads.** Every node is `MERGE`d on a uniqueness constraint,
   every relationship on its endpoints; reruns update instead of duplicating.

## Pipeline

```
fetch_trials.py        ClinicalTrials.gov API v2 → data/raw/*.json
map_tickers.py         sponsors → companies → tickers (overrides + SEC list)
event_study.py         Yahoo prices, market-model abnormal returns
fetch_announcements.py SEC EDGAR full-text search → announcement dates
kg/build_tables.py     → data/graph/<Label>.csv, <REL>.csv  (load contract)
kg/analytics.py        networkx: PageRank, Louvain, spillover
kg/load_neo4j.py       → Neo4j (AuraDB Free or local)
```

```bash
python -m venv .venv && .venv/bin/pip install requests pandas numpy networkx neo4j python-dotenv
bash run_pipeline.sh          # steps 1–6
.venv/bin/python src/kg/load_neo4j.py --reset   # needs .env, see below
```

`.env` (git-ignored):
```
NEO4J_URI=neo4j+s://<id>.databases.neo4j.io
NEO4J_USERNAME=neo4j
NEO4J_PASSWORD=...
```

Graph algorithms run in Python because AuraDB Free has no Graph Data
Science plugin; results are written back as properties. On a database with
GDS the same steps map to `gds.pageRank`, `gds.louvain` and
`gds.nodeSimilarity`.

### What's in the repo

| Path | Contents |
|---|---|
| `src/` | Fetchers, ticker mapping, event study |
| `src/kg/` | Entity resolution, graph tables, analytics, Neo4j loader |
| `queries/investment_questions.cypher` | The investment questions above as Cypher |
| `data/reference/` | Hand-curated sponsor overrides, SEC ticker list |
| `data/processed/`, `data/graph/` | Pipeline outputs (the graph's load contract as CSV) |

Raw ClinicalTrials.gov pulls (`data/raw/`) and cached Yahoo prices
(`data/prices/`) are not committed; `run_pipeline.sh` fetches them again.

## Scope and size

2,077 Phase 2/3 industry-sponsored NSCLC trials, 585 sponsors resolved to 571
companies and 242 securities across 20+ exchanges; 1,600+ resolved drugs;
~2,500 trial events with abnormal returns.

## Findings so far

- **Registry dates carry no price signal.** Around registration, actual primary
  completion and results posting, mean abnormal returns are indistinguishable
  from zero for both big pharma and smaller companies; only 7–10% of events
  exceed |t| > 1.96 (5% expected from noise, more with fat tails).
- **Company announcements do.** For SEC-filed readouts of smaller companies,
  the 3-day abnormal return averages 16% in absolute size and 32% of events
  are significant (n = 22). Big pharma shows no reaction (n = 38), consistent
  with dilution across a large portfolio.
- **Ecosystems are recognizable.** Louvain communities on the shared-drug
  company graph recover a PD-1 combination cluster (pembrolizumab/nivolumab
  partners), an EGFR-TKI cluster (osimertinib, furmonertinib), a biosimilar
  cluster (bevacizumab, Keytruda biosimilars), and a PD-1×VEGF bispecific
  cluster (ivonescimab). Peer search surfaces real partnerships, e.g.
  ArriVent ↔ Allist via furmonertinib.
- **No measurable contagion yet.** Peers' same-day abnormal returns around
  big moves are at noise level (mean |t| ≈ 0.6–0.9).

## Limitations

- SEC full-text search finds announcement dates for only 77 of 591
  searchable trials: big US pharma rarely files 8-Ks for single readouts, and
  Roche and most Asian sponsors do not file with the SEC.
- Ticker overrides for ~265 sponsors are hand-curated; rows marked
  `confidence=verify` need checking. Drug alias clustering can still merge
  combination partners listed in `otherNames`.
- No positive/negative classification of readouts yet, so mean returns
  cancel; absolute size and significance share are used instead.

## Next steps

- More announcement sources (company press-release feeds, news) to grow the
  sample, then classify readouts as positive/negative.
- Enrich `Drug` with targets and mechanisms (ChEMBL / DrugBank) to build
  competitor edges by target (EGFR, KRAS G12C, PD-1) instead of shared drugs.
- Add deal edges (licensing, co-development) from 8-K item 1.01 filings.
