// Investment-relevant questions over the NSCLC trial knowledge graph.
// Run in Neo4j Browser / Aura Query. Each query is independent.

// ---------------------------------------------------------------------
// 0. Schema overview
CALL db.schema.visualization();

// ---------------------------------------------------------------------
// 1. NSCLC pipeline exposure by stock today.
//    Walks Sponsor -> Company -> (subsidiary / acquired chain) -> owner
//    that trades today, so Genentech trials count for Roche and Seagen
//    trials for Pfizer. Smaller companies with many active trials are the
//    most "pure-play" exposed to NSCLC readouts.
MATCH (s:Sponsor)-[:SPONSORS]->(t:Trial)
WHERE t.status IN ['RECRUITING', 'ACTIVE_NOT_RECRUITING',
                   'NOT_YET_RECRUITING', 'ENROLLING_BY_INVITATION']
MATCH (s)-[:RESOLVES_TO]->(c:Company)
MATCH (c)-[:SUBSIDIARY_OF|ACQUIRED_BY*0..3]->(owner:Company)
WHERE NOT (owner)-[:SUBSIDIARY_OF|ACQUIRED_BY]->()
MATCH (owner)-[:LISTED_AS {current: true}]->(sec:Security)
RETURN sec.symbol AS symbol, owner.name AS company,
       owner.is_big_pharma AS big_pharma,
       count(DISTINCT t) AS active_nsclc_trials,
       collect(DISTINCT c.name)[..5] AS via
ORDER BY big_pharma, active_nsclc_trials DESC
LIMIT 25;

// ---------------------------------------------------------------------
// 2. Catalyst calendar: smaller listed companies whose Phase 2/3 trials
//    are expected to reach primary completion in the next 9 months.
//    (Primary completion is an estimate; topline usually follows.)
MATCH (s:Sponsor)-[:SPONSORS]->(t:Trial)
WHERE t.primary_completion_type = 'ESTIMATED'
  AND toString(t.primary_completion) >= toString(date())
  AND toString(t.primary_completion) <= toString(date() + duration('P9M'))
MATCH (s)-[:RESOLVES_TO]->(c:Company)
      -[:SUBSIDIARY_OF|ACQUIRED_BY*0..3]->(owner:Company)
WHERE NOT (owner)-[:SUBSIDIARY_OF|ACQUIRED_BY]->()
  AND NOT owner:BigPharma
MATCH (owner)-[:LISTED_AS {current: true}]->(sec:Security)
OPTIONAL MATCH (t)-[:TESTS]->(d:Drug {is_comparator: false})
RETURN toString(t.primary_completion) AS expected, sec.symbol, owner.name,
       t.nct_id, coalesce(t.acronym, '') AS trial, t.phases,
       collect(d.name) AS drugs
ORDER BY expected;

// ---------------------------------------------------------------------
// 3. Largest market reactions to SEC-announced readouts, with the
//    filing as provenance.
MATCH (t:Trial)-[:HAS_EVENT]->(e:Event {type: 'sec_announcement'})
      -[r:PRICE_REACTION]->(sec:Security)
OPTIONAL MATCH (e)-[:REPORTED_IN]->(f:Filing)
RETURN e.date AS date, sec.symbol, t.nct_id, t.acronym,
       round(r.car_m1_p1 * 100, 1) AS car_pct, round(r.t_m1_p1, 1) AS t,
       f.form, f.url
ORDER BY abs(r.t_m1_p1) DESC
LIMIT 20;

// ---------------------------------------------------------------------
// 4. Does diversification dilute trial news? Average absolute t-stat of
//    the 3-day abnormal return, by event type and company size.
//    |t| around 0.8 is what pure noise gives.
MATCH (e:Event)-[r:PRICE_REACTION]->(sec:Security)<-[:LISTED_AS]-(c:Company)
RETURN e.type AS event_type, c.is_big_pharma AS big_pharma,
       count(*) AS n,
       round(avg(abs(r.t_m1_p1)), 2) AS mean_abs_t,
       round(100.0 * sum(CASE WHEN abs(r.t_m1_p1) > 1.96 THEN 1 ELSE 0 END)
             / count(*), 1) AS pct_significant
ORDER BY event_type, big_pharma;

// ---------------------------------------------------------------------
// 5. Point-in-time ownership: which stock carried a trial's news on the
//    event date? (Seagen before 2023-12-14 -> SGEN, after -> Pfizer)
MATCH (s:Sponsor {name: 'Seagen Inc.'})-[:RESOLVES_TO]->(c:Company)
OPTIONAL MATCH (c)-[own:LISTED_AS]->(old:Security)
OPTIONAL MATCH (c)-[acq:ACQUIRED_BY]->(parent:Company)
              -[:LISTED_AS {current: true}]->(now:Security)
RETURN c.name, old.symbol AS own_ticker, own.valid_to AS traded_until,
       parent.name AS acquirer, acq.date AS acquired_on,
       now.symbol AS ticker_after;

// ---------------------------------------------------------------------
// 6. Closest peers of a company by shared investigational drugs
//    (strength down-weights drugs that everyone combines with).
MATCH (c:Company {name: 'ArriVent'})-[r:SHARES_DRUG]-(peer:Company)
UNWIND r.shared_drug_ids AS did
MATCH (d:Drug {drug_id: did})
RETURN peer.name, round(r.strength, 3) AS strength,
       collect(d.name) AS shared_drugs
ORDER BY strength DESC
LIMIT 15;

// ---------------------------------------------------------------------
// 7. Backbone drugs: highest PageRank in the drug co-testing network and
//    how many distinct companies build regimens around them.
MATCH (d:Drug)
WHERE d.pagerank IS NOT NULL
MATCH (c:Company)-[:DEVELOPS]->(d)
RETURN d.name, round(d.pagerank, 4) AS pagerank,
       round(d.betweenness, 3) AS betweenness,
       count(DISTINCT c) AS companies
ORDER BY pagerank DESC
LIMIT 15;

// ---------------------------------------------------------------------
// 8. Development ecosystems (Louvain communities on the company graph):
//    members and the drugs that define each community.
MATCH (c:Company)
WHERE c.community IS NOT NULL
WITH c.community AS community, collect(c) AS members
WHERE size(members) >= 5
UNWIND members AS m
MATCH (m)-[dv:DEVELOPS]->(d:Drug)
WITH community, members, d, count(DISTINCT m) AS users
ORDER BY users DESC
WITH community, members, collect(d.name + ' (' + users + ')')[..6] AS top_drugs
RETURN community, size(members) AS n_companies,
       [m IN members | m.name][..10] AS sample_members, top_drugs
ORDER BY n_companies DESC;

// ---------------------------------------------------------------------
// 9. Contagion check: when one company announced, did connected
//    companies move the same day?
MATCH (e:Event {type: 'sec_announcement'})-[r:PRICE_REACTION]->(src:Security)
WHERE abs(r.t_m1_p1) > 1.96
MATCH (e)-[p:PEER_REACTION]->(peer:Security)
RETURN e.date, src.symbol, round(r.car_m1_p1 * 100, 1) AS source_car_pct,
       p.link, peer.symbol, round(p.car_m1_p1 * 100, 1) AS peer_car_pct,
       round(p.t_m1_p1, 1) AS peer_t
ORDER BY e.date, abs(p.t_m1_p1) DESC;

// ---------------------------------------------------------------------
// 10. Dilution, company by company: how many NSCLC trials hang under
//     each listed owner, versus how far its stock moved on SEC-announced
//     readouts. Few trials -> big moves; ~100 trials -> ~2%, i.e. noise.
MATCH (owner:Company)-[:LISTED_AS {current: true}]->(sec:Security)
MATCH (e:Event {type: 'sec_announcement'})-[r:PRICE_REACTION]->(sec)
CALL (owner) {
  MATCH (owner)<-[:SUBSIDIARY_OF|ACQUIRED_BY*0..3]-(c:Company)
        <-[:RESOLVES_TO]-(:Sponsor)-[:SPONSORS]->(t:Trial)
  RETURN count(DISTINCT t) AS nsclc_trials
}
RETURN owner.name AS company, sec.symbol AS symbol,
       owner.is_big_pharma AS big_pharma, nsclc_trials,
       count(DISTINCT e) AS announcements,
       round(avg(abs(r.car_m1_p1)) * 100, 1) AS avg_move_pct,
       round(avg(abs(r.t_m1_p1)), 1) AS avg_abs_t
ORDER BY nsclc_trials DESC;

// ---------------------------------------------------------------------
// 11. The same idea as a picture (switch the result to Graph view):
//     ArriVent's stock hangs on 2 trials, AstraZeneca's on 107.
MATCH p = (sec:Security)<-[:LISTED_AS {current: true}]-(owner:Company)
          <-[:SUBSIDIARY_OF|ACQUIRED_BY*0..3]-(c:Company)
          <-[:RESOLVES_TO]-(s:Sponsor)-[:SPONSORS]->(t:Trial)
WHERE owner.name IN ['ArriVent', 'AstraZeneca']
RETURN p;
