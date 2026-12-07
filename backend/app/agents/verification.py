import json
from decimal import Decimal as D
from pydantic import BaseModel
from .. import db
from ..registry import Agent, register, AgentIO
from ..engines import units as U
from ..engines.catalog import METRICS
from ..engines.rag import tokens
from .base_util import cfg

class In(BaseModel):
    workflow_id: str
class Out(AgentIO):
    checks: int = 0
    passed: int = 0
    pass_rate: float = 0.0
    failed_items: list = []

@register
class VerificationAgent(Agent):
    name = "verification"
    description = "Independent validator: confirms every citation really exists (no fabricated sources), re-derives numeric answers from raw evidence, recomputes every calculation and its emission-factor reference, checks unit consistency, and blocks unresolved conflicts from appearing as final answers. Produces the validation pass rate."
    capabilities = ["verify"]; tools = ["citation_checker", "recalculator", "unit_checker"]
    Input, Output = In, Out

    def run(self, ctx, inp):
        wid = inp["workflow_id"]
        checks, failed = [], []
        questions = {q["qid"]: q for q in db.q("SELECT * FROM questions WHERE workflow_id=?", (wid,))}
        question_failures = {}
        def chk(item, name, ok, detail=""):
            checks.append(dict(item=item, check=name, passed=bool(ok), detail=detail))
            if not ok:
                failed.append(dict(item=item, check=name, detail=detail))
                if item in questions:
                    question_failures.setdefault(item, []).append(f"{name}: {detail}")
        for item, q in questions.items():
            ev = db.jl(q["evidence"], []); st = q["status"]; item = q["qid"]
            derivation = db.jl(q["derivation"], {})
            if st in ("answered", "calculated", "narrative_evidence"):
                chk(item, "has_evidence", len(ev) > 0, "answer without evidence")
                if "WARNING: ambiguous mapping" in derivation.get("steps", []):
                    chk(item, "mapping_unambiguous", False, "top metric mappings are too close to select automatically")
                for e in ev:
                    if e.get("metric_id"):
                        m = db.q1("SELECT * FROM metrics WHERE id=? AND workflow_id=?", (e["metric_id"], wid))
                        chk(item, "citation_exists", m is not None and bool(m["location"]), f"metric {e['metric_id']}")
                        if m and st == "answered":
                            chk(item, "metric_matches_mapping", m["key"] == q["metric_key"], f"question maps to {q['metric_key']}; cited metric is {m['key']}")
                    elif e.get("chunk_id"):
                        ch = db.q1("SELECT * FROM chunks WHERE id=? AND workflow_id=?", (e["chunk_id"], wid))
                        chk(item, "citation_exists", ch is not None and (e.get("raw") or "")[:60] in ch["text"], f"chunk {e['chunk_id']}")
                    elif e.get("calculation_id"):
                        chk(item, "citation_exists", db.q1("SELECT id FROM calculations WHERE id=? AND workflow_id=?", (e["calculation_id"], wid)) is not None, "calculation")
                    elif e.get("document_id"):
                        source_doc = db.q1("SELECT id FROM documents WHERE id=? AND workflow_id=?", (e["document_id"], wid))
                        chk(item, "document_citation_exists", source_doc is not None and bool(e.get("location")), f"document {e['document_id']} @ {e.get('location')}")
            if st == "answered" and q["metric_key"] in METRICS and q["value"] is not None:
                dim = METRICS[q["metric_key"]]["dimension"]
                ev0 = [e for e in ev if e.get("metric_id")]
                chk(item, "has_metric_evidence", bool(ev0), "numeric direct answer has no metric source")
                if ev0 and "summed" not in derivation.get("steps", []) and not any("human reviewer" in s for s in derivation.get("steps", [])):
                    m = db.q1("SELECT * FROM metrics WHERE id=?", (ev0[0]["metric_id"],))
                    if m and m["norm_value"] is not None:
                        exp_v = m["norm_value"]
                        back = U.from_canonical(exp_v, q["unit"], dim) if q["unit"] not in (None, "count", U.CANON[dim]) else exp_v
                        ok = back is not None and abs(back - q["value"]) <= 0.005 * max(abs(back), 1e-9) + 1e-3
                        chk(item, "value_matches_evidence", ok, f"answer {q['value']} vs evidence {back}")
                        chk(item, "unit_consistent", q["unit"] in (U.CANON[dim], None) or U.from_canonical(1, q["unit"], dim) is not None, q["unit"] or "")
                em = db.q1("SELECT year, facility FROM metrics WHERE id=? AND workflow_id=?", (ev0[0]["metric_id"], wid)) if ev0 else None
                open_c = db.q("SELECT id FROM conflicts WHERE workflow_id=? AND metric_key=? AND status='open' AND year=?",
                              (wid, q["metric_key"], em["year"])) if em else []
                chk(item, "no_open_conflict_as_final", not open_c, f"open conflicts: {[c['id'] for c in open_c]}")
            if st == "calculated":
                calc_id = derivation.get("calculation_id")
                calc = db.q1("SELECT * FROM calculations WHERE id=? AND workflow_id=?", (calc_id, wid)) if calc_id else None
                chk(item, "calculation_exists", calc is not None, f"calculation {calc_id}")
                if calc:
                    chk(item, "answer_matches_calculation", q["value"] is not None and abs(q["value"] - calc["result"]) <= 1e-8 * max(abs(calc["result"] or 0), 1),
                        f"answer {q['value']} vs calculation {calc['result']}")
                    expected_ids = {mid for source in db.jl(calc["inputs"], [])
                                    for mid in source.get("metric_ids", []) + ([source["metric_id"]] if source.get("metric_id") else [])}
                    cited_ids = {e["metric_id"] for e in ev if e.get("metric_id")}
                    chk(item, "calculation_inputs_cited", cited_ids == expected_ids,
                        f"calculation source IDs {sorted(expected_ids)} vs answer citations {sorted(cited_ids)}")
            if st == "narrative_evidence" and q["answer"] and ev:
                nums = set(__import__("re").findall(r"\d[\d,.]*", q["answer"]))
                src = " ".join(e.get("raw") or "" for e in ev)
                chk(item, "numbers_grounded_in_evidence", all(n in src for n in nums), "number in answer not found in cited text")
            if st in ("conflict_escalated", "blocked_by_conflict"):
                chk(item, "conflict_not_auto_answered", q["value"] is None, "value present for conflicted question")
        for c in db.q("SELECT * FROM calculations WHERE workflow_id=? AND result IS NOT NULL", (wid,)):
            item = f"calc#{c['id']}"
            inputs = db.jl(c["inputs"], [])
            if c["scope"] in ("1", "3") or (c["scope"] == "2" and c["method"] == "location-based"):
                tot = sum(D(str(i["quantity"])) * D(str(i["ef"]["value"])) for i in inputs if i.get("ef"))
                chk(item, "recomputed_matches", abs(float(tot / 1000) - c["result"]) <= 1e-3 + 1e-6 * abs(c["result"]), f"recomputed {float(tot/1000)} vs {c['result']}")
            for r in db.jl(c["ef_refs"], []):
                row = db.q1("SELECT * FROM emission_factors WHERE ef_id=? AND version=?", (r["ef_id"], r["version"]))
                chk(item, "emission_factor_referenced", row is not None and abs(row["value"] - r["value"]) < 1e-12, f"{r['ef_id']} v{r['version']}")
        for m in db.q("SELECT id, location, document_id FROM metrics WHERE workflow_id=? AND norm_value IS NOT NULL", (wid,)):
            chk(f"metric#{m['id']}", "source_reference_present", bool(m["location"]) and bool(m["document_id"]), "")
        for qid, reasons in question_failures.items():
            q = questions[qid]
            if q["status"] in ("answered", "calculated", "narrative_evidence"):
                derivation = db.jl(q["derivation"], {})
                derivation.setdefault("steps", []).append("Answer withheld because evidence verification failed.")
                db.x("UPDATE questions SET status='not_disclosed', answer=?, value=NULL, confidence=0, derivation=? WHERE workflow_id=? AND qid=?",
                     ("Not disclosed: " + "; ".join(reasons), json.dumps(derivation), wid, qid))
        n = len(checks); p = sum(c["passed"] for c in checks)
        rate = round(p / n, 4) if n else 0.0
        db.audit(wid, "verification", "verification_done", payload=dict(checks=n, passed=p, pass_rate=rate, failed=failed[:20]))
        wf = db.q1("SELECT config FROM workflows WHERE id=?", (wid,)); cj = db.jl(wf["config"], {}); cj["validation"] = dict(checks=n, passed=p, pass_rate=rate, failed=failed[:50])
        db.update("workflows", "id", wid, config=json.dumps(cj))
        return {"checks": n, "passed": p, "pass_rate": rate, "failed_items": failed[:20]}
