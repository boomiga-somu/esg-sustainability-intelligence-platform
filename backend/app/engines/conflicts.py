"""Conflict resolution: never silently picks a value. Groups evidence by (metric, year, facility), de-duplicates identical
evidence, clusters values after unit normalisation and flags mismatches with likely causes."""
from collections import defaultdict
TOL = 0.005  # 0.5% relative tolerance after normalisation

def _close(a, b):
    return abs(a - b) <= TOL * max(abs(a), abs(b), 1e-9)

def cluster(metrics):
    cl = []
    for m in sorted(metrics, key=lambda m: m["norm_value"]):
        for c in cl:
            if _close(c["value"], m["norm_value"]):
                c["members"].append(m); break
        else:
            cl.append({"value": m["norm_value"], "members": [m]})
    return cl

def independent(members):
    """Evidence from distinct documents with identical raw text counts once (duplicate evidence != confirmation)."""
    seen, out = set(), []
    for m in members:
        k = (" ".join((m.get("raw") or "").lower().split()), round(m["norm_value"], 6))
        if k in seen:
            continue
        seen.add(k); out.append(m)
    return out

def reasons_for(cls):
    r = set()
    allm = [m for c in cls for m in c["members"]]
    if len({m.get("basis") for m in allm} - {"unknown"}) > 1:
        r.add("actual_vs_estimated")
    vals = sorted(c["value"] for c in cls)
    for i in range(len(vals) - 1):
        ratio = vals[i + 1] / vals[i] if vals[i] else 0
        if any(abs(ratio - f) / f < 0.02 for f in (10, 100, 1000, 3.6, 1e6)):
            r.add("unit_mismatch_suspected")
    if len({m.get("source_class") for m in allm}) > 1:
        r.add("primary_vs_secondary_source")
    if len({m["document_id"] for m in allm}) > 1 and not (r - {"primary_vs_secondary_source"}):
        r.add("different_values_across_documents")
    if len(cls) > 1 and not r:
        r.add("different_values_in_same_document")
    return sorted(r)

def detect(metrics, tolerance_sum=0.02):
    """metrics: rows with norm_value. Returns (resolved, conflicts)
    resolved[(key,year,facility)] = {value, unit, members, corroboration}
    conflicts = list of dicts (metric_key, year, facility, candidates, reasons)"""
    groups = defaultdict(list)
    for m in metrics:
        if m.get("norm_value") is None or m.get("duplicate_of"):
            continue
        groups[(m["key"], m["year"], m["facility"])].append(m)
    resolved, conflicts = {}, []
    for (key, year, fac), ms in groups.items():
        cl = cluster(ms)
        if len(cl) == 1:
            ind = independent(cl[0]["members"])
            best = max(ind, key=lambda m: (m["source_class"] == "primary", m["confidence"]))
            resolved[(key, year, fac)] = dict(value=cl[0]["value"], unit=best["norm_unit"], best=best, members=cl[0]["members"],
                                              independent_sources=len({m["document_id"] for m in ind}), duplicates=len(cl[0]["members"]) - len(ind))
        else:
            conflicts.append(dict(metric_key=key, year=year, facility=fac, reasons=reasons_for(cl),
                                  candidates=[dict(value=c["value"], unit=c["members"][0]["norm_unit"],
                                                   evidence=[dict(metric_id=m["id"], document_id=m["document_id"], location=m["location"], raw_value=m["value"],
                                                                  raw_unit=m["unit"], basis=m["basis"], source_class=m["source_class"]) for m in c["members"]]) for c in cl]))
    # boundary check: company total ("ALL") vs sum of facility values for summable metrics
    from .catalog import METRICS
    by = defaultdict(dict)
    for (key, year, fac), r in resolved.items():
        by[(key, year)][fac] = r
    for (key, year), facs in by.items():
        if METRICS[key]["aggregate"] != "sum" or "ALL" not in facs:
            continue
        parts = [r["value"] for f, r in facs.items() if f != "ALL"]
        if len(parts) >= 2:
            tot = facs["ALL"]["value"]; s = sum(parts)
            if abs(tot - s) > tolerance_sum * max(tot, s, 1e-9):
                conflicts.append(dict(metric_key=key, year=year, facility="ALL", reasons=["boundary_mismatch_total_vs_facility_sum"],
                                      candidates=[dict(value=tot, unit=facs["ALL"]["unit"], label="reported company total",
                                                       evidence=[dict(metric_id=facs["ALL"]["best"]["id"], document_id=facs["ALL"]["best"]["document_id"], location=facs["ALL"]["best"]["location"])]),
                                                  dict(value=s, unit=facs["ALL"]["unit"], label=f"sum of {len(parts)} facilities",
                                                       evidence=[dict(metric_id=r["best"]["id"], document_id=r["best"]["document_id"], location=r["best"]["location"]) for f, r in facs.items() if f != "ALL"])]))
    # period check: same metric/facility where some records have no year while others do
    unk = defaultdict(list)
    for m in metrics:
        if m.get("norm_value") is not None and not m.get("year") and not m.get("duplicate_of"):
            unk[(m["key"], m["facility"])].append(m)
    for (key, fac), ms in unk.items():
        known = [k for k in resolved if k[0] == key and k[2] == fac and k[1]]
        for m in ms:
            if known and all(not _close(resolved[k]["value"], m["norm_value"]) for k in known):
                conflicts.append(dict(metric_key=key, year=None, facility=fac, reasons=["period_unspecified"],
                                      candidates=[dict(value=m["norm_value"], unit=m["norm_unit"], evidence=[dict(metric_id=m["id"], document_id=m["document_id"], location=m["location"])])]))
    return resolved, conflicts
