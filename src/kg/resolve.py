"""Entity resolution for drugs.

ClinicalTrials.gov intervention names are free text: "Pembrolizumab",
"pembrolizumab (MK-3475)", "MK-3475", "Pembrolizumab 200 mg",
"Pembrolizumab (KEYTRUDA®)". We cluster names that refer to the same drug:

1. clean each name: drop doses, dosage forms, salts and trademarks
2. collect aliases from the registry itself: the `otherNames` field and
   text in parentheses/brackets ("erlotinib [Tarceva]")
3. union-find over (name, alias) pairs -> one cluster per drug
4. attach a MeSH id when a cluster member matches one of the trial's
   MeSH intervention terms

No external drug dictionary is used, so codes that never appear next to
their generic name stay separate (documented as a known gap).
"""
import re
from collections import Counter, defaultdict

DRUG_TYPES = {"DRUG", "BIOLOGICAL", "COMBINATION_PRODUCT"}

# standard-of-care backbones and controls: kept in the graph but flagged,
# so analytics can focus on investigational assets
COMPARATOR = re.compile(
    r"^(.*placebo.*|.*sodium chloride.*|.*sourced keytruda|docetaxel|cisplatin|carboplatin|pemetrexed|paclitaxel|"
    r"nab.?paclitaxel|albumin.bound paclitaxel|abraxane|gemcitabine|"
    r"vinorelbine|etoposide|irinotecan|chemotherapy|platinum.*|"
    r"best supportive care|standard of care|investigator.?s choice.*|"
    r"dexamethasone|folic acid|vitamin b12|saline|"
    r"5.fluorouracil|fluorouracil|cyclophosphamide|carboplatin.*|"
    r"cisplatin.*|pemetrexed.*)$")

GENERIC_ALIAS = {"chemotherapy", "chemo", "soc", "bsc", "placebo", "control",
                 "standard of care", "iv", "po", "oral", "injection",
                 "monotherapy", "combination", "maintenance", "induction",
                 "il-2", "sg"}

_DOSE = re.compile(r"\s+\d[\d.,]*\s*(mg|mcg|µg|μg|ug|g|ml|mg/kg|mg/m2|"
                   r"mg/m²|auc|iu|units?)\b.*$", re.I)
_FORM = re.compile(r"\b(injection|injectable|for injection|tablets?|"
                   r"capsules?|oral|solution|infusion|iv|hydrochloride|hcl|"
                   r"mesylate|dimaleate|maleate|sodium|monohydrate|"
                   r"monotherapy|treatment group [a-z0-9]+|phase i+|"
                   r"phase [0-9]+)\b", re.I)
_TM = re.compile(r"[®™©]")


def split_aliases(raw):
    """'Ivonescimab (SMT 112 or AK112)' -> ('Ivonescimab', ['SMT 112', 'AK112'])"""
    raw = _TM.sub("", raw or "")
    inner = re.findall(r"[\(\[]([^\)\]]*)[\)\]]", raw)
    base = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", raw)
    base = re.sub(r"^phase [i0-9]+:\s*", "", base.strip(), flags=re.I)
    aliases = []
    for s in inner:
        for part in re.split(r"[;,]| or |/", s):
            part = part.strip()
            if part:
                aliases.append(part)
    return base.strip(), aliases


def clean(name):
    s = _TM.sub("", name or "")
    s = _DOSE.sub("", s)
    s = _FORM.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" -:,.").strip()
    return s


def key(name):
    """Matching key: lowercase alphanumerics only (MK-3475 == mk3475)."""
    return re.sub(r"[^a-z0-9]", "", clean(name).lower())


class UnionFind:
    def __init__(self):
        self.parent = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


_BAD_ALIAS = re.compile(
    r"\d\s*(mg|%|mcg|µg)|\bauc\b|comparator|\barm\b|cohort|group|"
    r"treatment|inhibitor|\banti|equivalent|saline|dextrose|investigational|"
    r"product|blank|biosimilar|daily|year|pre-|post-|medication|\+|\bonly\b|"
    r"intravenous|subcutaneous|regimen|therapy", re.I)


def usable_alias(a):
    k = key(a)
    return (len(k) >= 3 and clean(a).lower() not in GENERIC_ALIAS
            and not re.fullmatch(r"\d+", k) and not _BAD_ALIAS.search(a)
            and len(a.split()) <= 4)


def alias_list(other_names):
    """otherNames entries sometimes pack several names: 'BPI-2009, Conmana'"""
    out = []
    for o in other_names or []:
        out += [p.strip() for p in re.split(r"[;,]", o) if p.strip()]
    return out


def resolve_drugs(trials):
    """Return (drugs, trial_drug) where
    drugs: {drug_id: {name, aliases, mesh_id, mesh_term, is_comparator}}
    trial_drug: list of (nct_id, drug_id, raw_name)
    """
    uf = UnionFind()
    display = defaultdict(Counter)   # key -> Counter of cleaned names
    mentions = []                    # (nct, key, raw)
    mesh_by_key = {}
    for t in trials:
        for m in t.get("intervention_mesh") or []:
            mesh_by_key[key(m["term"])] = (m["id"], m["term"])
    # each union-find root remembers the MeSH id of its cluster, so two
    # different known drugs (e.g. sotorasib and adagrasib listed together
    # in one otherNames field) are never merged
    root_mesh = {}

    def mesh_of(k):
        return root_mesh.get(uf.find(k), mesh_by_key.get(k, (None,))[0])

    def safe_union(a, b):
        ma, mb = mesh_of(a), mesh_of(b)
        if ma and mb and ma != mb:
            return
        uf.union(a, b)
        root_mesh[uf.find(a)] = ma or mb

    for t in trials:
        for i in t.get("intervention_details") or []:
            if i.get("type") not in DRUG_TYPES:
                continue
            base, aliases = split_aliases(i.get("name"))
            k = key(base)
            if len(k) < 2:
                continue
            uf.find(k)
            display[k][clean(base)] += 1
            mentions.append((t["nct_id"], k, i.get("name")))
            is_comp = bool(COMPARATOR.match(clean(base).lower()))
            for a in aliases + alias_list(i.get("other_names")):
                if usable_alias(a) and not is_comp \
                        and not COMPARATOR.match(clean(a).lower()):
                    ka = key(a)
                    safe_union(k, ka)
                    display[ka][clean(a)] += 0  # alias, not a primary name

    clusters = defaultdict(set)
    for k in list(uf.parent):
        clusters[uf.find(k)].add(k)

    drugs, key_to_id = {}, {}
    for root, members in clusters.items():
        names = Counter()
        for k in members:
            names.update(display[k])
        # prefer the most used primary name; ties -> longest (generic name)
        best = max(names.items(), key=lambda kv: (kv[1], len(kv[0])))[0]
        mesh = next((mesh_by_key[k] for k in members if k in mesh_by_key),
                    (None, None))
        drug_id = mesh[0] or "local:" + key(best)
        if drug_id in drugs:   # two clusters hitting one MeSH id: merge
            drugs[drug_id]["aliases"] |= {n for n in names}
        else:
            drugs[drug_id] = dict(
                name=(mesh[1] or best), aliases={n for n in names},
                mesh_id=mesh[0], mesh_term=mesh[1],
                is_comparator=bool(COMPARATOR.match(best.lower())))
        for k in members:
            key_to_id[k] = drug_id

    trial_drug = sorted({(n, key_to_id[k], raw) for n, k, raw in mentions})
    for d in drugs.values():
        d["aliases"] = sorted(a for a in d["aliases"]
                              if a and a.lower() != d["name"].lower())
    return drugs, trial_drug
