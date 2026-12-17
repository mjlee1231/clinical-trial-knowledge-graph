"""Check the loaded graph: counts, orphans, and that every query in
queries/investment_questions.cypher runs. Prints a few rows of each."""
import os
import re
from pathlib import Path

from dotenv import load_dotenv
from neo4j import GraphDatabase

QUERIES = Path("queries/investment_questions.cypher")


def main():
    load_dotenv()
    drv = GraphDatabase.driver(os.environ["NEO4J_URI"], auth=(
        os.environ.get("NEO4J_USERNAME", "neo4j"),
        os.environ["NEO4J_PASSWORD"]))
    with drv.session() as s:
        n = s.run("MATCH (n) RETURN count(n) AS c").single()["c"]
        r = s.run("MATCH ()-[r]->() RETURN count(r) AS c").single()["c"]
        print(f"nodes={n} relationships={r}")
        for q in ["MATCH (t:Trial) WHERE NOT ()-[:SPONSORS]->(t) "
                  "RETURN count(t) AS trials_without_sponsor",
                  "MATCH (s:Sponsor) WHERE NOT (s)-[:RESOLVES_TO]->() "
                  "RETURN count(s) AS unresolved_sponsors",
                  "MATCH (e:Event) WHERE NOT (e)-[:PRICE_REACTION]->() "
                  "RETURN count(e) AS events_without_price"]:
            print(s.run(q).single().items())
        text = re.sub(r"//[^\n]*", "", QUERIES.read_text())
        for i, q in enumerate(x.strip() for x in text.split(";")):
            if not q:
                continue
            rows = list(s.run(q))
            print(f"\n--- query {i}: {len(rows)} rows")
            for row in rows[:4]:
                print("  ", {k: (str(v)[:70]) for k, v in row.items()})
    drv.close()


if __name__ == "__main__":
    main()
