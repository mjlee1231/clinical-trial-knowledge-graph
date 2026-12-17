import requests, json, time
from pathlib import Path

CONDITIONS = ["non-small cell lung cancer"]
URL = "https://clinicaltrials.gov/api/v2/studies"
OUT = Path("data/raw")
OUT.mkdir(parents=True, exist_ok=True)


def parse(study):
    p = study["protocolSection"]

    def get(mod, key, default=None):
        return p.get(mod, {}).get(key, default)

    lead = get("sponsorCollaboratorsModule", "leadSponsor", {})
    status = p.get("statusModule", {})
    arms = get("armsInterventionsModule", "interventions", [])
    return {
        "nct_id": get("identificationModule", "nctId"),
        "title": get("identificationModule", "briefTitle"),
        "acronym": get("identificationModule", "acronym"),
        "sponsor": lead.get("name"),
        "sponsor_class": lead.get("class"),
        "status": status.get("overallStatus"),
        "phases": get("designModule", "phases", []),
        "start_date": status.get("startDateStruct", {}).get("date"),
        "completion_date": status.get(
            "primaryCompletionDateStruct", {}).get("date"),
        "completion_date_type": status.get(
            "primaryCompletionDateStruct", {}).get("type"),
        "study_first_post_date": status.get(
            "studyFirstPostDateStruct", {}).get("date"),
        "results_first_post_date": status.get(
            "resultsFirstPostDateStruct", {}).get("date"),
        "last_update_post_date": status.get(
            "lastUpdatePostDateStruct", {}).get("date"),
        "why_stopped": status.get("whyStopped"),
        "conditions": get("conditionsModule", "conditions", []),
        "interventions": [i.get("name") for i in arms],
        "intervention_details": [
            {"name": i.get("name"), "type": i.get("type"),
             "other_names": i.get("otherNames", [])} for i in arms],
        # MeSH-normalized terms from ClinicalTrials.gov (used as ontology ids)
        "condition_mesh": study.get("derivedSection", {}).get(
            "conditionBrowseModule", {}).get("meshes", []),
        "intervention_mesh": study.get("derivedSection", {}).get(
            "interventionBrowseModule", {}).get("meshes", []),
    }


TERM = ("AREA[LeadSponsorClass]INDUSTRY "
        "AND AREA[Phase](PHASE2 OR PHASE3)")

for cond in CONDITIONS:
    rows, token = [], None
    while True:
        params = {"query.cond": cond, "query.term": TERM,
                  "pageSize": 100}
        if token:
            params["pageToken"] = token
        r = requests.get(URL, params=params, timeout=30)
        r.raise_for_status()
        data = r.json()
        rows += [parse(s) for s in data.get("studies", [])]
        token = data.get("nextPageToken")
        if not token:
            break
        time.sleep(0.3)
    fname = cond.replace(" ", "_") + ".json"
    (OUT / fname).write_text(json.dumps(rows, indent=2))
    sponsors = {row["sponsor"] for row in rows}
    print(f"{cond}: {len(rows)} trials, {len(sponsors)} sponsors")