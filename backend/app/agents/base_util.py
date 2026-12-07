from .. import db
from ..engines.catalog import find_years

def cfg(workflow_id):
    wf = db.q1("SELECT * FROM workflows WHERE id=?", (workflow_id,))
    c = db.jl(wf["config"], {}) if wf else {}
    c["_company"], c["_objective"], c["_period"] = wf["company"], wf["objective"], wf["period"]
    ys = find_years(wf["period"] or "")
    c["_year"] = ys[0] if ys else None
    return c

def load_metrics(workflow_id):
    return db.q("SELECT * FROM metrics WHERE workflow_id=? AND duplicate_of IS NULL", (workflow_id,))

def get_resolved(wid):
    """Resolved evidence map with human conflict resolutions overlaid. Returns (resolved, conflict_rows_by_key)."""
    from ..engines import conflicts as C
    resolved, _ = C.detect(load_metrics(wid))
    crow = {}
    for c in db.q("SELECT * FROM conflicts WHERE workflow_id=?", (wid,)):
        key = (c["metric_key"], c["year"], c["facility"]); crow[key] = c
        if c["status"] == "resolved" and c["resolution"]:
            res = db.jl(c["resolution"], {})
            resolved[key] = dict(value=res["value"], unit=res["unit"], best={"id": None, "document_id": res.get("document_id"), "location": f"human resolution by {res.get('actor')}",
                                 "confidence": 1.0, "source_class": "primary", "norm_unit": res["unit"], "raw": res.get("comment", "")}, members=[], independent_sources=1, duplicates=0)
    return resolved, crow

def question_counts(questions, open_conflicts):
    statuses = {}
    for q in questions:
        statuses[q["status"]] = statuses.get(q["status"], 0) + 1
    return dict(total=len(questions),
                answered=sum(statuses.get(s, 0) for s in ("answered", "calculated", "narrative_evidence", "overridden")),
                conflicts=sum(statuses.get(s, 0) for s in ("conflict_escalated", "blocked_by_conflict")),
                not_disclosed=statuses.get("not_disclosed", 0), open_conflicts=open_conflicts, statuses=statuses)
