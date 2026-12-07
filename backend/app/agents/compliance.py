import json
from pydantic import BaseModel
from .. import db
from ..registry import Agent, register, AgentIO
from ..engines import compliance as CE
from ..engines.catalog import METRICS
from .base_util import cfg, get_resolved

def map_conflicts_to_calculations(conflicted):
    dependencies = {
        "scope1_reported": ("scope1_calc",), "scope2_reported": ("scope2_location_calc",),
        "diesel_consumption": ("scope1_calc",), "petrol_consumption": ("scope1_calc",),
        "natural_gas_consumption": ("scope1_calc",), "coal_consumption": ("scope1_calc",),
        "electricity_consumption": ("scope2_location_calc", "scope2_market_calc"),
        "renewable_electricity": ("scope2_market_calc",), "waste_generated": ("scope3_calc",),
        "business_travel_air": ("scope3_calc",),
    }
    mapped = set(conflicted)
    for metric in conflicted:
        mapped.update(dependencies.get(metric, ()))
    return mapped

class In(BaseModel):
    workflow_id: str
class Out(AgentIO):
    findings: int = 0
    by_status: dict = {}

@register
class ComplianceAgent(Agent):
    name = "compliance"
    description = "Configurable framework engine (BRSR, GRI, IFRS S2, ESRS): applies applicability and materiality checks first, then separates a missing disclosure (evidence gap) from a true non-compliance (a disclosed value that breaks a rule). Conflicted data yields 'pending_conflict_resolution', never a verdict."
    capabilities = ["comply"]; tools = ["framework_mapping_json", "rule_engine"]
    Input, Output = In, Out

    def run(self, ctx, inp):
        wid = inp["workflow_id"]; c = cfg(wid); year = c["_year"]
        resolved, crow = get_resolved(wid)
        years = sorted({k[1] for k in resolved if k[1]})
        y = year or (years[-1] if years else None)
        avail = {}
        def ev_of(r):
            return [dict(metric_id=m.get("id"), document_id=m.get("document_id"), location=m.get("location")) for m in (r["members"] or [r["best"]])[:3]]
        for (k, yy, f), r in resolved.items():
            if yy == y and f == "ALL":
                avail[k] = dict(value=r["value"], evidence=ev_of(r))
        for k in {k for (k, yy, f) in resolved if yy == y and f != "ALL"} - set(avail):  # facility-only data: sum
            if METRICS.get(k, {}).get("aggregate") != "sum":
                continue
            parts = [r for (kk, yy, f), r in resolved.items() if kk == k and yy == y and f != "ALL"]
            avail[k] = dict(value=sum(p["value"] for p in parts), evidence=[e for p in parts for e in ev_of(p)][:4])
        for cc in db.q("SELECT * FROM calculations WHERE workflow_id=? AND year=? AND facility='ALL' AND result IS NOT NULL", (wid, y)):
            nm = {("1", "activity-based"): "scope1_calc", ("2", "location-based"): "scope2_location_calc",
                  ("2", "market-based"): "scope2_market_calc", ("3", "activity-based"): "scope3_calc"}.get((cc["scope"], cc["method"]))
            if nm:
                avail[nm] = dict(value=cc["result"], evidence=[dict(calculation_id=cc["id"], calculation=cc["name"])])
        conflicted = frozenset({k[0] for k, v in crow.items() if v["status"] == "open" and k[1] == y})
        conflicted = map_conflicts_to_calculations(conflicted)
        other_period_keys = {k[0] for k in resolved if k[1] and k[1] != y}
        other_period_keys.update(k[0] for k in crow if k[1] and k[1] != y)
        period_mismatch = map_conflicts_to_calculations(other_period_keys)
        cfgc = dict(c); cfgc.setdefault("listed", True)
        validation = c.get("validation") or {}
        failed_refs = set()
        for failure in validation.get("failed", []):
            item = str(failure.get("item", ""))
            if item.startswith("metric#"):
                failed_refs.add(("metric", int(item[7:])))
            elif item.startswith("calc#"):
                failed_refs.add(("calculation", int(item[5:])))
            else:
                failed_question = db.q1("SELECT evidence FROM questions WHERE workflow_id=? AND qid=?", (wid, item))
                for ref in db.jl((failed_question or {}).get("evidence"), []):
                    if ref.get("metric_id") is not None:
                        failed_refs.add(("metric", ref["metric_id"]))
                    if ref.get("calculation_id") is not None:
                        failed_refs.add(("calculation", ref["calculation_id"]))
        unverified = set()
        approved_refs = set()
        for question in db.q("SELECT approval_status,evidence FROM questions WHERE workflow_id=?", (wid,)):
            if question["approval_status"] != "approved":
                continue
            for ref in db.jl(question["evidence"], []):
                if ref.get("metric_id") is not None:
                    approved_refs.add(("metric", ref["metric_id"]))
                if ref.get("calculation_id") is not None:
                    approved_refs.add(("calculation", ref["calculation_id"]))
        unapproved = set()
        for metric, record in avail.items():
            refs = []
            for ref in record.get("evidence", []):
                if ref.get("metric_id") is not None:
                    refs.append(("metric", ref["metric_id"]))
                if ref.get("calculation_id") is not None:
                    refs.append(("calculation", ref["calculation_id"]))
            if not validation or (validation.get("pass_rate", 0) < 1 and not failed_refs) or any(ref in failed_refs for ref in refs):
                unverified.add(metric)
            if not refs or not all(ref in approved_refs for ref in refs):
                unapproved.add(metric)
        with ctx.tool("compliance.evaluate"):
            fs = CE.evaluate(avail, cfgc, c.get("frameworks"), conflicted, unverified, unapproved, period_mismatch)
        db.x("DELETE FROM findings WHERE workflow_id=?", (wid,))
        by = {}
        for f in fs:
            by[f["status"]] = by.get(f["status"], 0) + 1
            db.insert("findings", workflow_id=wid, framework=f["framework"], requirement_id=f["requirement_id"], title=f["title"], status=f["status"], detail=f["detail"], evidence=f["evidence"])
        ctx.audit("compliance_evaluated", payload=by)
        return {"findings": len(fs), "by_status": by}
