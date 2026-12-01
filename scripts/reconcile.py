"""Reconcile names and places against controlled vocabularies (PLAN.md 3.8, PREREGISTRATION.md section 4).

  python scripts/reconcile.py --probe                 one known input per endpoint (phase 4 gate)
  python scripts/reconcile.py --scores results/test_<strong>_scores.csv   writes results/reconcile_*.csv

Every response is cached under results/vocab_cache/<service>/ (keyed by URL), so a rerun makes no requests.
- GBIF backbone: species/match on a name; reconciled = accepted key equals the curated acceptedTaxonKey.
- Getty TGN: one SPARQL query lists every TGN place whose preferred parent is Virginia (tgn:7007919, found by
  probe 2026-11-06: label 'Virginia', type states aat:300000776, parent 'United States'); a county string
  resolves when exactly one TGN place of type counties (aat:300000771) has that label after county
  normalization.
- LC Name Authority File: each collector string is split into people (collector_persons), and suggest2 is
  searched on each person's normalized name. A plausible hit is a personal-name heading 'Surname, Forename'
  that normalizes to the same initials and surname. A heading with no forename part ('JR.', 'Greg') and a
  query with no initial can never match. Corrected 2026-11-30: the first version split names with the
  scorer's splitter (score.split_people), which turned 'Harvill, Alton M., Jr.' into 'harvill', 'a m' and
  'jr', and 'jr', 'greg', 'stan', 'patrick' each matched a one-word LC heading.
  forename_conflict (post hoc) flags a hit whose spelled-out forename disagrees with the heading's
  ('Lena' vs 'Artz, Lillian'); date_conflict (post hoc, added 2026-11-30) flags a hit whose LC life or
  'active' dates rule out the catalog's collection year for that string. A plausible hit is never an identity check.
"""
import argparse
import re
from collections import defaultdict

from common import RESULTS, get_json_cached, load_manifest, qs, read_csv, write_csv
from score import _person, collapse, norm_county

CACHE = RESULTS / "vocab_cache"
VIRGINIA_TGN = "7007919"
COUNTIES_AAT = "300000771"
TGN_QUERY = ("select ?place ?label ?type where { ?place skos:inScheme tgn: ; gvp:broaderPreferred tgn:%s ; "
             "gvp:prefLabelGVP/xl:literalForm ?label ; gvp:placeTypePreferred ?type . }" % VIRGINIA_TGN)


def gbif_match(name):
    d = get_json_cached("https://api.gbif.org/v1/species/match?" + qs(name=name), CACHE / "gbif")
    return {"usageKey": d.get("usageKey"), "acceptedUsageKey": d.get("acceptedUsageKey") or d.get("usageKey"),
            "matchType": d.get("matchType"), "confidence": d.get("confidence"), "status": d.get("status"),
            "matched_name": d.get("scientificName")}


def tgn_counties():
    """{normalized county label: [TGN ids]} for TGN counties under Virginia (one request, cached)."""
    url = "https://vocab.getty.edu/sparql.json?" + qs(query=TGN_QUERY)
    d = get_json_cached(url, CACHE / "tgn", headers={"Accept": "application/sparql-results+json"})
    out = defaultdict(list)
    for b in d["results"]["bindings"]:
        if b["type"]["value"].endswith(COUNTIES_AAT):
            out[norm_county(b["label"]["value"])].append(b["place"]["value"].rsplit("/", 1)[-1])
    return out


def tgn_resolve(county, table):
    ids = table.get(norm_county(county), [])
    return ids[0] if len(ids) == 1 else None, len(ids)


SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}


def collector_persons(s):
    """A recordedBy string -> sorted list of the people in it, each lowercased, forenames first, as written:
    'Wieboldt, Thomas F.; Croy, S. Q.' -> ['s. q. croy', 'thomas f. wieboldt'].
    People are separated by ; & 'and' 'with', and by a comma between two full names ('L. Mattingly,
    J. Harrison'). A one-word part before a comma is a surname written first ('Harvill, Alton M.').
    'et al.' and the suffixes Jr., Sr., II, III, IV are dropped, so no suffix or one-word fragment from this sample
    is counted as a person. Not handled: a surname of more than one word written first ('Van Dyke, John' ->
    'john', 'van dyke'); no string in this sample has that shape.
    In a mixed-case string, 2 or 3 capitals before another word are initials without dots ('DW Ogle').
    Not handled: initials that spell a suffix ('JR Smith' -> ['smith'], the initials read as Jr.); no string in
    this sample has that shape."""
    s = collapse(s)
    if not s.isupper():
        s = re.sub(r"\b[A-Z]{2,3}\b(?= \w)",
                   lambda m: m.group() if m.group().lower() in SUFFIXES else " ".join(m.group()), s)
    s = re.sub(r"\bet\.? ?al\b\.?", "", s.lower())
    out = set()
    for seg in re.split(r";|&|\band\b|\bwith\b", s):
        parts = []
        for p in seg.split(","):
            p = " ".join(t for t in p.split() if t.replace(".", "") not in SUFFIXES)
            if p:
                parts.append(p)
        i = 0
        while i < len(parts):
            if i + 1 < len(parts) and len(parts[i].replace(".", " ").split()) == 1:
                out.add(f"{parts[i + 1]} {parts[i]}")
                i += 2
            else:
                out.add(parts[i])
                i += 1
    return sorted(out)


def lc_heading_person(label):
    """'Massey, A. B. (Arthur Ballard), 1889-1982' -> 'a b massey'. A heading without a 'Surname, Forename'
    part ('JR.', 'Greg', 'Patrick') -> '', so it can never be a plausible hit."""
    parts = [p.strip() for p in label.split("(")[0].split(",")]
    if len(parts) < 2 or not parts[1] or parts[1][0].isdigit():
        return ""
    return _person(f"{parts[1]} {parts[0]}".lower())


def forename_conflict(person, label):
    """Post hoc. 1 when a forename spelled out on both sides disagrees, position by position, with the heading's
    fullest form (the parenthesis if present): 'lena artz' vs 'Artz, Lillian' -> 1. A name that starts the
    other ('fred' / 'Frederick') and a bare initial on either side are compatible -> 0.
    Not handled: a parenthesis that is a qualifier, not a fuller name ('Smith, John (Botanist)' -> 1); no
    heading in this sample has that shape."""
    m = re.search(r"\(([^)]*)\)", label)
    given = m.group(1) if m else label.split(",")[1] if "," in label else ""
    a = person.replace(".", " ").split()[:-1]
    b = given.lower().replace(".", " ").split()
    return int(any(len(x) > 1 and len(y) > 1 and not (x.startswith(y) or y.startswith(x)) for x, y in zip(a, b)))


MIN_AGE, MAX_AGE, ACTIVE_SLACK = 10, 100, 60


def heading_years(label):
    """LC heading dates -> (born, died, active_from, active_to), None where absent.
    'Mason, George C. (George Champlin), 1820-1894' -> (1820, 1894, None, None);
    'Harrison, J. (John), active 1822-1832' -> (None, None, 1822, 1832); 'Davenport, A. B., 1817-' -> born 1817.
    Not handled: a date with month and day ('Smith, John, 1938 June 4-' reads as undated); no heading in this
    sample has that shape."""
    s = re.sub(r"\([^)]*\)", "", label)
    m = re.search(r"\b(?:active|fl\.)\s*(\d{4})\??(?:-(\d{4}))?", s)
    if m:
        return None, None, int(m.group(1)), int(m.group(2) or m.group(1))
    m = re.search(r"\b(\d{4})\??-(\d{4})?|-(\d{4})\b", s)
    if m:
        born, died = m.group(1), m.group(2) or m.group(3)
        return (int(born) if born else None), (int(died) if died else None), None, None
    return None, None, None, None


def date_conflict(label, years):
    """Post hoc. 1 when the heading's dates rule out any of the collection years: collected before age MIN_AGE,
    after age MAX_AGE or after death, or more than ACTIVE_SLACK years outside an 'active' range. 0 when the dates
    allow every year. '' when the heading has no dates, so it cannot be checked."""
    born, died, a0, a1 = heading_years(label)
    if not any((born, died, a0)):
        return ""
    bad = lambda y: ((born and not born + MIN_AGE <= y <= born + MAX_AGE) or (died and y > died)
                     or (a0 and not a0 - ACTIVE_SLACK <= y <= a1 + ACTIVE_SLACK))
    return int(any(bad(y) for y in years))


def lc_lookup(person):
    """person: one normalized name like 'a b massey'. -> (hit count, plausible hit label, uri)."""
    url = "https://id.loc.gov/authorities/names/suggest2?" + qs(q=person, count=10, searchtype="keyword")
    d = get_json_cached(url, CACHE / "lcnaf")
    for h in d.get("hits", []):
        if lc_heading_person(h.get("aLabel") or h.get("suggestLabel", "")) == person:
            return len(d.get("hits", [])), h.get("aLabel"), h.get("uri")
    return len(d.get("hits", [])), "", ""


def probe():
    m = gbif_match("Arabis lyrata L.")
    print("GBIF match 'Arabis lyrata L.':", m)
    table = tgn_counties()
    print(f"TGN: {sum(len(v) for v in table.values())} counties under Virginia; 'Montgomery County' ->",
          tgn_resolve("Montgomery County", table))
    print("LC NAF 'a b massey':", lc_lookup("a b massey"))


def run(scores_path):
    rows = read_csv(scores_path)
    model = rows[0]["model"]
    curated = {r["gbifID"]: r for r in load_manifest(rows[0]["split"])}
    ai = defaultdict(dict)
    for r in rows:
        ai[r["gbifID"]][r["field"]] = r["ai_value"]
    tag = f"{rows[0]['split']}_{model}"
    gb = []
    for g, fields in ai.items():
        cur = curated[g]
        out = {"gbifID": g, "model": model, "curated_acceptedTaxonKey": cur["acceptedTaxonKey"],
               "curated_scientificName": cur["scientificName"], "ai_scientificName": fields["scientificName"],
               "string_category": next(r["category"] for r in rows
                                       if r["gbifID"] == g and r["field"] == "scientificName")}
        for who in ("ai", "curated"):
            name = fields["scientificName"] if who == "ai" else cur["scientificName"]
            m = gbif_match(name) if name else {}
            out[f"{who}_acceptedUsageKey"] = m.get("acceptedUsageKey")
            out[f"{who}_matchType"] = m.get("matchType")
            out[f"{who}_reconciled"] = int(bool(name) and str(m.get("acceptedUsageKey")) == cur["acceptedTaxonKey"])
        gb.append(out)
    write_csv(RESULTS / f"reconcile_gbif_{tag}.csv", gb, list(gb[0]))
    table = tgn_counties()
    tg = []
    for who in ("ai", "curated"):
        values = {(fields["county"] if who == "ai" else curated[g]["county"]) for g, fields in ai.items()}
        for v in sorted(x for x in values if x):
            tid, n = tgn_resolve(v, table)
            tg.append({"source": who, "county": v, "tgn_id": tid or "", "n_candidates": n, "resolved": int(bool(tid))})
    write_csv(RESULTS / f"reconcile_tgn_{tag}.csv", tg, list(tg[0]))
    lc = []
    for who in ("ai", "curated"):
        years = defaultdict(set)  # collector string -> the catalog's collection years of the records carrying it
        for g, fields in ai.items():
            v = fields["recordedBy"] if who == "ai" else curated[g]["recordedBy"]
            if v:
                years[v].update([int(curated[g]["year"])] if curated[g]["year"] else [])
        for v in sorted(years):
            for written in collector_persons(v):
                person = _person(written)
                n, label, uri = lc_lookup(person)
                lc.append({"source": who, "recordedBy": v, "collection_years": ";".join(map(str, sorted(years[v]))),
                           "person": person, "person_as_written": written,
                           "n_hits": n, "plausible_label": label, "uri": uri, "covered": int(bool(uri)),
                           "forename_conflict": forename_conflict(written, label) if uri else "",
                           "date_conflict": date_conflict(label, years[v]) if uri else ""})
    write_csv(RESULTS / f"reconcile_lcnaf_{tag}.csv", lc, list(lc[0]))
    for name, rs, col in (("gbif ai", gb, "ai_reconciled"), ("gbif curated", gb, "curated_reconciled")):
        print(name, sum(int(r[col]) for r in rs), "/", len(rs))
    for who in ("ai", "curated"):
        t = [r for r in tg if r["source"] == who]
        l = [r for r in lc if r["source"] == who]
        strings = {r["recordedBy"] for r in l}
        covered = {r["recordedBy"] for r in l if r["covered"]}
        people = {r["person"] for r in l}
        pcov = {r["person"] for r in l if r["covered"]}
        print(f"tgn {who}: {sum(r['resolved'] for r in t)}/{len(t)} distinct counties resolved | lcnaf {who}: "
              f"{len(covered)}/{len(strings)} distinct collector strings, {len(pcov)}/{len(people)} distinct collector "
              f"names (initials + surname) with a plausible hit")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--scores")
    a = ap.parse_args()
    if a.probe:
        probe()
    if a.scores:
        run(a.scores)


if __name__ == "__main__":
    main()
