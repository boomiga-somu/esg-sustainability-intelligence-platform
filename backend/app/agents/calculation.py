import json
from pydantic import BaseModel
from .. import db
from ..registry import Agent, register, AgentIO
from ..engines import conflicts as C, calculation as K
from ..engines.catalog import METRICS
from .base_util import load_metrics

class In(BaseModel):
    workflow_id: str
class Out(AgentIO):
    resolved_metrics: int = 0
    conflicts: int = 0
    calculations: int = 0
    blocked: int = 0

def resolved_conflict_override(wid):
    out = {}
    for c in db.q("SELECT * FROM conflicts WHERE workflow_id=? AND status='resolved'", (wid,)):
        out[(c["metric_key"], c["year"], c["facility"])] = c
    return out

@register
class CalculationAgent(Agent):
    name = "calculation"
    description = "Deterministic engine (no LLM arithmetic): resolves evidence, detects conflicts (period/boundary/unit/actual-vs-estimated/duplicates), then computes Scope 1, Scope 2 (location & market), partial Scope 3 and intensity KPIs with versioned, referenced emission factors. Never computes from conflicted inputs."
    capabilities = ["calculate"]; tools = ["unit_normaliser", "conflict_detector", "emission_factor_register", "decimal_math"]
    Input, Output = In, Out

    def run(self, ctx, inp):
        wid = inp["workflow_id"]
        K.seed_emission_factors()
        metrics = load_metrics(wid)
        with ctx.tool("conflict.detect"):
            resolved, conflicts = C.detect(metrics)
        prior = resolved_conflict_override(wid)
        db.x("DELETE FROM calculations WHERE workflow_id=?", (wid,)); db.x("DELETE FROM conflicts WHERE workflow_id=?", (wid,))
        open_set = set()
        for c in conflicts:   # 1) persist conflicts; honour earlier human resolutions (audited), never silently re-pick
            key = (c["metric_key"], c["year"], c["facility"]); p = prior.get(key)
            if p:
                res = json.loads(p["resolution"])
                best = {"id": None, "document_id": res.get("document_id"), "location": f"human resolution by {res.get('actor')}", "confidence": 1.0,
                        "source_class": "primary", "norm_unit": res["unit"]}
                resolved[key] = dict(value=res["value"], unit=res["unit"], best=best, members=[], independent_sources=1, duplicates=0)
                db.insert("conflicts", workflow_id=wid, metric_key=c["metric_key"], year=c["year"], facility=c["facility"], candidates=c["candidates"],
                          reasons=c["reasons"], status="resolved", resolution=p["resolution"], created_at=db.now())
            else:
                open_set.add(key)
                db.insert("conflicts", workflow_id=wid, metric_key=c["metric_key"], year=c["year"], facility=c["facility"], candidates=c["candidates"],
                          reasons=c["reasons"], status="open", created_at=db.now())
        # 2) company-level (ALL) totals: aggregate facility values only when no facility feeding the total is in open conflict
        keys_years = {(k[0], k[1]) for k in resolved if k[2] != "ALL"} | {(k[0], k[1]) for k in open_set if k[2] != "ALL"}
        for (mk, yr) in keys_years:
            if mk in METRICS and (mk, yr, "ALL") not in resolved:
                if any(k[0] == mk and k[1] == yr for k in open_set):
                    open_set.add((mk, yr, "ALL")); continue
                parts = [v for (k2, y2, f2), v in resolved.items() if k2 == mk and y2 == yr and f2 != "ALL"]
                if parts:
                    resolved[(mk, yr, "ALL")] = dict(value=sum(p["value"] for p in parts), unit=parts[0]["unit"], best=parts[0]["best"],
                                                     members=[m for p in parts for m in p["members"]], independent_sources=len(parts), duplicates=0, aggregated=True)
        with ctx.tool("calc.ghg"):
            calcs = K.run_all(resolved, frozenset(open_set))
        # reported vs calculated cross-check (never silently preferring one)
        for c in calcs:
            rk = {"1": "scope1_reported", "2": "scope2_reported"}.get(c["scope"])
            if rk and c["result"] is not None and (c["scope"] == "1" or c["method"] == "location-based"):
                rep = resolved.get((rk, c["year"], c["facility"]))
                if rep and abs(rep["value"] - c["result"]) > 0.05 * max(rep["value"], c["result"], 1e-9):
                    cand = [dict(value=rep["value"], unit="tCO2e", label="reported by company", evidence=[dict(metric_id=rep["best"]["id"], document_id=rep["best"]["document_id"], location=rep["best"]["location"])]),
                            dict(value=c["result"], unit="tCO2e", label=f"calculated ({c['method']})", evidence=[dict(calculation=c["name"])])]
                    p = prior.get((rk, c["year"], c["facility"]))
                    db.insert("conflicts", workflow_id=wid, metric_key=rk, year=c["year"], facility=c["facility"], candidates=cand,
                              reasons=["reported_vs_calculated"], status="resolved" if p else "open", resolution=p["resolution"] if p else None, created_at=db.now())
                    if not p:
                        open_set.add((rk, c["year"], c["facility"]))
        blocked = 0
        for c in calcs:
            blocked += c["result"] is None
            db.insert("calculations", workflow_id=wid, name=c["name"], scope=c["scope"], method=c["method"], year=c["year"], facility=c["facility"],
                      formula=c["formula"], inputs=c["inputs"], ef_refs=c["ef_refs"], result=c["result"], unit=c["unit"], task_id=ctx.task_id, notes=c.get("notes"))
        n_conf = db.q1("SELECT COUNT(*) c FROM conflicts WHERE workflow_id=?", (wid,))["c"]
        ctx.audit("calculations_done", payload={"calculations": len(calcs), "conflicts": n_conf, "blocked": blocked})
        return {"resolved_metrics": len(resolved), "conflicts": n_conf, "calculations": len(calcs), "blocked": blocked}
