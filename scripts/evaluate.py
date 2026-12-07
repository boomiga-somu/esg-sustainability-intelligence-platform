"""Ground-truth evaluation. Runs the real pipeline on the generated sample pack and reports:
extraction accuracy (recall/precision/F1), auto-fill accuracy, evidence coverage, validation pass rate,
plus stress test (N-question questionnaire throughput + mapping accuracy) and resilience scenarios.
Usage: python scripts/evaluate.py [--stress 500]"""
import sys, json, time, tempfile, pathlib, argparse
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import pipeline as P

def close(a, b, tol=0.005):
    return abs(a - b) <= tol * max(abs(a), abs(b), 1e-9) + 1e-9

def evaluate(db, wid, gt):
    ms = db.q("SELECT key, year, facility, norm_value, location, document_id FROM metrics WHERE workflow_id=? AND norm_value IS NOT NULL", (wid,))
    pool = list(ms); hit = 0; missed = []
    for e in gt["metrics"]:
        m = next((m for m in pool if m["key"] == e["key"] and m["year"] == e["year"] and m["facility"] == e["facility"] and close(m["norm_value"], e["norm_value"])), None)
        if m: pool.remove(m); hit += 1
        else: missed.append(e)
    n_exp, n_ext = len(gt["metrics"]), len(ms)
    rec, prec = hit / n_exp, hit / max(1, n_ext)
    qs = db.q("SELECT * FROM questions WHERE workflow_id=?", (wid,)); by = {q["qid"]: q for q in qs}
    ok, wrong = 0, []
    for ref, exp in gt["answers"].items():
        q = by.get(ref); good = False
        if q and q["status"] == exp["status"]:
            good = True
            if "value" in exp: good = q["value"] is not None and close(q["value"], exp["value"], exp.get("tol", 0.005))
            if "contains" in exp: good = exp["contains"].lower() in (q["answer"] or "").lower()
        ok += good
        if not good: wrong.append(dict(qid=ref, expected=exp, got=dict(status=q and q["status"], value=q and q["value"], answer=q and (q["answer"] or "")[:90])))
    answered = [q for q in qs if q["status"] != "not_disclosed"]
    covered = [q for q in answered if json.loads(q["evidence"] or "[]")]
    cj = json.loads(db.q1("SELECT config FROM workflows WHERE id=?", (wid,))["config"])
    conflicts = {(c["metric_key"], c["facility"]) for c in db.q("SELECT * FROM conflicts WHERE workflow_id=?", (wid,))}
    exp_c = {tuple(x) for x in gt["expected_conflicts"]}
    return dict(extraction=dict(recall=round(rec, 4), precision=round(prec, 4), f1=round(2 * rec * prec / max(1e-9, rec + prec), 4), expected=n_exp, extracted=n_ext, matched=hit, missed=missed[:10]),
                autofill_accuracy=dict(value=round(ok / len(gt["answers"]), 4), correct=ok, total=len(gt["answers"]), wrong=wrong),
                evidence_coverage=dict(value=round(len(covered) / max(1, len(answered)), 4), with_evidence=len(covered), answered_or_escalated=len(answered),
                                       metric_source_reference_rate=round(sum(1 for m in ms if m["location"] and m["document_id"]) / max(1, n_ext), 4)),
                validation_pass_rate=cj.get("validation", {}).get("pass_rate"), validation_checks=cj.get("validation", {}).get("checks"),
                conflict_detection=dict(expected=sorted(exp_c), found=sorted(conflicts & exp_c), recall=round(len(conflicts & exp_c) / len(exp_c), 4)))

def resilience(db, reg, fh):
    out = {}
    # 1. failure recovery: calculation agent fails more times than retries -> workflow fails -> resume completes from the failed step
    wid = P.create_and_run(db, reg, fh, P.sample_evidence(), P.SAMPLES / "Customer_ESG_Questionnaire.xlsx", start=False)
    reg.inject_fault(wid, "calculation", 3)
    reg.get("orchestrator").execute(wid)
    st1 = db.q1("SELECT status, error FROM workflows WHERE id=?", (wid,))
    before = {t["step"] for t in db.q("SELECT step FROM tasks WHERE workflow_id=? AND status='completed'", (wid,))}
    reg.get("orchestrator").execute(wid, resume=True)
    st2 = db.q1("SELECT status FROM workflows WHERE id=?", (wid,))
    runs_extract = db.q1("SELECT COUNT(*) c FROM tasks WHERE workflow_id=? AND step='extract_uploaded'", (wid,))["c"]
    out["failure_recovery"] = dict(failed_as_expected=st1["status"] == "failed", error=st1["error"], resumed_status=st2["status"], completed_steps_not_rerun=runs_extract == 1,
                                   passed=st1["status"] == "failed" and st2["status"] == "completed" and runs_extract == 1)
    # 2. retry succeeds: single transient failure
    wid2 = P.create_and_run(db, reg, fh, P.sample_evidence(), P.SAMPLES / "Customer_ESG_Questionnaire.xlsx", start=False)
    reg.inject_fault(wid2, "document_extraction", 1); reg.get("orchestrator").execute(wid2)
    t = db.q1("SELECT attempts, status FROM tasks WHERE workflow_id=? AND step='extract_uploaded'", (wid2,))
    out["transient_failure_retry"] = dict(attempts=t["attempts"], status=t["status"], passed=t["attempts"] == 2 and t["status"] == "completed")
    # 3. conflict resolution then recompute
    qa = {q["qid"]: q for q in db.q("SELECT * FROM questions WHERE workflow_id=?", (wid,))}
    c = next(c for c in db.q("SELECT * FROM conflicts WHERE workflow_id=?", (wid,)) if c["metric_key"] == "diesel_consumption")
    cands = json.loads(c["candidates"]); idx = next(i for i, x in enumerate(cands) if abs(x["value"] - 40000) < 1)
    res = dict(value=cands[idx]["value"], unit=cands[idx]["unit"], document_id=cands[idx]["evidence"][0]["document_id"], actor="eval", comment="metered invoices confirm 40 kL", at=db.now())
    db.update("conflicts", "id", c["id"], status="resolved", resolution=json.dumps(res))
    reg.get("orchestrator").execute(wid, resume=True, from_step="calculate")
    q3 = db.q1("SELECT * FROM questions WHERE workflow_id=? AND qid='A.3'", (wid,))
    q19 = db.q1("SELECT * FROM questions WHERE workflow_id=? AND qid='A.19'", (wid,))
    out["conflict_resolution_recompute"] = dict(scope1=q3["status"], scope1_value=q3["value"], intensity_revenue=q19["value"],
                                                passed=q3["status"] == "calculated" and close(q3["value"], 160.8, 0.001) and q19["value"] is not None and close(q19["value"], 2.248, 0.002))
    return out

def stress(db, reg, fh, n):
    f = P.SAMPLES / f"Stress_Questionnaire_{n}.xlsx"
    if not f.exists():
        import subprocess; subprocess.run([sys.executable, str(P.ROOT / "scripts" / "generate_samples.py"), "--stress", str(n)], check=True)
    truth = json.load(open(P.SAMPLES / f"stress_truth_{n}.json"))
    t0 = time.time(); wid = P.create_and_run(db, reg, fh, P.sample_evidence(), f); dt = time.time() - t0
    qs = db.q("SELECT qid, metric_key, qtype, status FROM questions WHERE workflow_id=?", (wid,))
    ok = 0
    for q in qs:
        exp = truth.get(q["qid"])
        ok += (q["qtype"] != "numeric") if exp == "narrative" else (q["metric_key"] == exp)
    return dict(questions=len(qs), seconds=round(dt, 2), questions_per_second=round(len(qs) / dt, 1), mapping_accuracy=round(ok / len(qs), 4),
                workflow_status=db.q1("SELECT status FROM workflows WHERE id=?", (wid,))["status"])

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--stress", type=int, default=500); a = ap.parse_args()
    tmp = tempfile.mkdtemp(); db, reg, fh = P.setup(tmp)
    gt = json.load(open(P.SAMPLES / "ground_truth.json"))
    t0 = time.time(); wid = P.create_and_run(db, reg, fh, P.sample_evidence(), P.SAMPLES / "Customer_ESG_Questionnaire.xlsx")
    res = evaluate(db, wid, gt); res["pipeline_seconds"] = round(time.time() - t0, 2)
    res["resilience"] = resilience(db, reg, fh)
    res["stress_test"] = stress(db, reg, fh, a.stress)
    res["dataset"] = "synthetic evidence pack (fictional company) generated by scripts/generate_samples.py; 3 documents (PDF, XLSX, DOCX), 31-question questionnaire with planted traps"
    out = pathlib.Path(P.ROOT / "docs" / "accuracy_report.json"); out.write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(json.dumps(res, indent=1))
