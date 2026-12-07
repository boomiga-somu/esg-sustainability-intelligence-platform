import json, shutil, pathlib, threading, math, re
from typing import List, Optional, Literal
from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from . import db, registry, config
from .agents.orchestrator import run_in_background
from .engines import calculation as K
from .engines.extraction import file_hash
from .engines.catalog import FRAMEWORKS, EF_SEED, find_years

app = FastAPI(title="ESG Sustainability Intelligence Platform", version="1.0")
FRONTEND = config.ROOT / "frontend"

@app.on_event("startup")
def startup():
    db.init_db(); registry.discover(); K.seed_emission_factors()

def J(rows, *cols):
    for r in rows:
        for c in cols:
            if c in r: r[c] = db.jl(r[c], r[c])
    return rows

def need(wid):
    wf = db.q1("SELECT * FROM workflows WHERE id=?", (wid,))
    if not wf: raise HTTPException(404, "workflow not found")
    return wf

# ---------------------------------------------------------------- workflows
class WfIn(BaseModel):
    objective: str = "Complete the ESG questionnaire and compute GHG emissions with full evidence lineage"
    company: str = ""
    period: str = ""
    workspace_type: Literal["real", "demo"] = "real"
    identifier_type: Optional[Literal["CIN", "LEI", "Other"]] = None
    identifier_value: str = ""
    config: dict = {}

@app.post("/api/workflows")
def create_wf(b: WfIn):
    company = b.company.strip()
    period = b.period.strip()
    if b.workspace_type == "demo":
        company = "DEMO"
    elif len(re.sub(r"[^A-Za-z]", "", company)) < 3 or company.lower() in {"demo", "test", "sample", "company", "unknown", "n/a"}:
        raise HTTPException(422, "enter a meaningful real-company name, or explicitly select the DEMO workspace")
    years = find_years(period)
    if len(years) != 1:
        raise HTTPException(422, "reporting period must identify exactly one fiscal/calendar year, for example FY 2023-24")
    if bool(b.identifier_type) != bool(b.identifier_value.strip()):
        raise HTTPException(422, "provide both identifier type and value, or leave both blank")
    wid = db.new_id("wf_")
    cfg = {"listed": True, "web_enabled": False, "frameworks": list(FRAMEWORKS), **b.config,
           "workspace_type": b.workspace_type, "synthetic_data": b.workspace_type == "demo",
           "identifier_type": b.identifier_type, "identifier_value": b.identifier_value.strip() or None}
    db.insert("workflows", id=wid, objective=b.objective, company=company, period=period, status="created", config=cfg, created_at=db.now(), updated_at=db.now())
    payload = b.model_dump(); payload["company"] = company
    db.audit(wid, "user", "workflow_created", payload=payload)
    return {"id": wid}

@app.get("/api/workflows")
def list_wf():
    rows = db.q("SELECT id, objective, company, period, status, current_agent, error, config, created_at, updated_at FROM workflows ORDER BY created_at DESC")
    for r in rows:
        cfg = db.jl(r.pop("config"), {})
        r["workspace_type"] = cfg.get("workspace_type", "unclassified")
        r["synthetic_data"] = bool(cfg.get("synthetic_data", False))
        r["tasks_done"] = db.q1("SELECT COUNT(*) c FROM tasks WHERE workflow_id=? AND status IN ('completed','skipped')", (r["id"],))["c"]
    return rows

@app.get("/api/workflows/{wid}")
def get_wf(wid: str):
    wf = need(wid); wf["config"] = db.jl(wf["config"], {}); wf["plan"] = db.jl(wf["plan"])
    wf["documents"] = db.q("SELECT id, filename, role, kind, source_class, url, status, notes, pages, retrieved_at, uploaded_at FROM documents WHERE workflow_id=?", (wid,))
    steps = (wf["plan"] or {}).get("steps", [])
    latest = {t["step"]: t for t in db.q("SELECT step, status, attempts FROM tasks WHERE workflow_id=? ORDER BY id", (wid,))}
    wf["progress"] = [{"step": s["id"], "agent": s["agent"], "status": latest.get(s["id"], {}).get("status", "pending"), "attempts": latest.get(s["id"], {}).get("attempts", 0)} for s in steps]
    return wf

@app.post("/api/workflows/{wid}/documents")
async def upload(wid: str, files: List[UploadFile] = File(...), role: str = Form("evidence")):
    need(wid)
    out = []
    d = config.UPLOAD_DIR / wid; d.mkdir(parents=True, exist_ok=True)
    for f in files:
        did = db.new_id("doc_"); path = d / f"{did}_{pathlib.Path(f.filename).name}"
        with open(path, "wb") as o: shutil.copyfileobj(f.file, o)
        r = role
        if role == "auto":
            r = "questionnaire" if "questionnaire" in f.filename.lower() else "evidence"
        db.insert("documents", id=did, workflow_id=wid, filename=f.filename, path=str(path), role=r, kind=path.suffix.lstrip("."), source_class="primary",
                  content_hash=file_hash(path), status="pending", uploaded_at=db.now())
        db.audit(wid, "user", "document_uploaded", did, {"file": f.filename, "role": r})
        out.append({"id": did, "filename": f.filename, "role": r})
    return out

class StartIn(BaseModel):
    inject_failure: Optional[dict] = None   # {"agent": "calculation", "times": 3}

@app.post("/api/workflows/{wid}/start")
def start(wid: str, b: StartIn = StartIn()):
    wf = need(wid)
    if wf["status"] == "running": raise HTTPException(409, "already running")
    if b.inject_failure:
        registry.inject_fault(wid, b.inject_failure["agent"], int(b.inject_failure.get("times", 1)))
        db.audit(wid, "user", "fault_injected", payload=b.inject_failure)
    db.update("workflows", "id", wid, plan=None) if wf["status"] == "created" else None
    run_in_background(wid)
    return {"status": "started"}

@app.post("/api/workflows/{wid}/resume")
def resume(wid: str, from_step: Optional[str] = None):
    wf = need(wid)
    if wf["status"] == "running": raise HTTPException(409, "already running")
    run_in_background(wid, resume=True, from_step=from_step)
    return {"status": "resumed", "from_step": from_step}

@app.post("/api/workflows/{wid}/recompute")
def recompute(wid: str):
    wf = need(wid)
    if wf["status"] == "running":
        raise HTTPException(409, "workflow is already running; wait for its current step to finish")
    plan = db.jl(wf["plan"], {})
    steps = plan.get("steps", [])
    if not any(step.get("id") == "calculate" for step in steps):
        raise HTTPException(409, "workflow has not been planned yet; start it before recomputing")
    target_years = find_years(wf["period"] or "")
    target_year = target_years[0] if len(target_years) == 1 else None
    open_conflicts = db.q("SELECT metric_key,year,facility,reasons FROM conflicts WHERE workflow_id=? AND status='open' ORDER BY id", (wid,))
    blocking = [c for c in open_conflicts if c["year"] == target_year]
    historical = [c for c in open_conflicts if c["year"] != target_year]
    payload = {"target_period": target_year, "blocking_conflicts": blocking, "historical_conflicts_excluded": historical}
    db.audit(wid, "user", "recompute_requested", payload=payload)
    run_in_background(wid, resume=True, from_step="calculate")
    return {"status": "started", "from_step": "calculate", "target_period": target_year,
            "blocked_by_conflicts": blocking, "historical_conflicts_excluded": historical}

@app.post("/api/workflows/{wid}/inject-failure")
def inject(wid: str, b: dict):
    need(wid); registry.inject_fault(wid, b["agent"], int(b.get("times", 1))); db.audit(wid, "user", "fault_injected", payload=b)
    return {"ok": True}

# ---------------------------------------------------------------- results
@app.get("/api/workflows/{wid}/questions")
def questions(wid: str):
    return J(db.q("SELECT * FROM questions WHERE workflow_id=? ORDER BY id", (wid,)), "evidence", "derivation")

@app.get("/api/workflows/{wid}/calculations")
def calculations(wid: str):
    rows = J(db.q("SELECT * FROM calculations WHERE workflow_id=? ORDER BY id", (wid,)), "inputs", "ef_refs")
    for row in rows:
        ids = list(dict.fromkeys(mid for item in row["inputs"] for mid in item.get("metric_ids", []) + ([item["metric_id"]] if item.get("metric_id") else [])))
        row["sources"] = [db.q1("SELECT m.id AS metric_id,d.filename,m.location FROM metrics m LEFT JOIN documents d ON d.id=m.document_id WHERE m.id=?", (mid,)) for mid in ids]
        row["sources"] = [source for source in row["sources"] if source]
        seen = {(source.get("document_id"), source.get("location")) for source in row["sources"]}
        for ref in (ref for item in row["inputs"] for ref in item.get("source_refs", [])):
            key = (ref.get("document_id"), ref.get("location"))
            if key in seen:
                continue
            doc = db.q1("SELECT filename FROM documents WHERE id=? AND workflow_id=?", (ref.get("document_id"), wid)) if ref.get("document_id") else None
            row["sources"].append(dict(metric_id=ref.get("metric_id"), document_id=ref.get("document_id"), filename=(doc or {}).get("filename"),
                                       location=ref.get("location")))
            seen.add(key)
    return rows

@app.get("/api/workflows/{wid}/metrics")
def metrics(wid: str):
    return J(db.q("SELECT m.*, d.filename FROM metrics m LEFT JOIN documents d ON d.id=m.document_id WHERE m.workflow_id=? ORDER BY m.id", (wid,)), "flags")

@app.get("/api/workflows/{wid}/conflicts")
def conflicts(wid: str):
    return J(db.q("SELECT * FROM conflicts WHERE workflow_id=? ORDER BY id", (wid,)), "candidates", "reasons", "resolution")

@app.get("/api/workflows/{wid}/compliance")
def compliance(wid: str):
    return J(db.q("SELECT * FROM findings WHERE workflow_id=? ORDER BY id", (wid,)), "evidence")

@app.get("/api/workflows/{wid}/search")
def search(wid: str, q: str, year: str = "", facility: str = "", source_class: str = "", k: int = 5):
    from .engines.rag import HybridIndex
    return HybridIndex(wid).search(q, k=k, year=year or None, facility=facility or None, source_class=source_class or None)

# ---------------------------------------------------------------- approvals / conflict resolution
class ApprovalIn(BaseModel):
    action: str            # approve | reject | override
    actor: str = "reviewer"
    value: Optional[str] = None
    comment: str = ""

@app.post("/api/workflows/{wid}/questions/{qid}/approval")
def approve(wid: str, qid: str, b: ApprovalIn):
    need(wid)
    q = db.q1("SELECT * FROM questions WHERE workflow_id=? AND qid=?", (wid, qid))
    if not q: raise HTTPException(404, "question not found")
    if b.action not in ("approve", "reject", "override"): raise HTTPException(400, "bad action")
    if b.action == "approve" and q["status"] in ("conflict_escalated", "blocked_by_conflict"):
        raise HTTPException(409, "cannot approve a conflicted answer: resolve the conflict first")
    if b.action == "override" and not (b.value and b.comment):
        raise HTTPException(400, "override requires a value and a justification comment")
    db.insert("approvals", workflow_id=wid, ref_type="question", ref=qid, action=b.action, actor=b.actor, value=b.value, comment=b.comment, ts=db.now())
    if b.action == "override":
        db.x("UPDATE questions SET answer=?, status='overridden', approval_status='overridden' WHERE workflow_id=? AND qid=?", (b.value, wid, qid))
    else:
        db.x("UPDATE questions SET approval_status=? WHERE workflow_id=? AND qid=?", ("approved" if b.action == "approve" else "rejected", wid, qid))
    db.audit(wid, b.actor, f"answer_{b.action}", qid, b.model_dump())
    return {"ok": True}

class ResolveIn(BaseModel):
    candidate_index: Optional[int] = None
    value: Optional[float] = None
    unit: Optional[str] = None
    evidence_reference: Optional[str] = None
    actor: str = "reviewer"
    comment: str

@app.post("/api/workflows/{wid}/conflicts/{cid}/resolve")
def resolve(wid: str, cid: int, b: ResolveIn):
    need(wid)
    c = db.q1("SELECT * FROM conflicts WHERE id=? AND workflow_id=?", (cid, wid))
    if not c: raise HTTPException(404, "conflict not found")
    cands = db.jl(c["candidates"], [])
    if b.candidate_index is not None:
        if not 0 <= b.candidate_index < len(cands): raise HTTPException(400, "bad candidate index")
        cd = cands[b.candidate_index]; value, unit = cd["value"], cd.get("unit")
        source = cd["evidence"][0] if cd.get("evidence") else {}
        doc, location = source.get("document_id"), source.get("location")
    elif b.value is not None and b.unit:
        value, unit, doc = b.value, b.unit, None
        location = b.evidence_reference or b.comment
    else:
        raise HTTPException(400, "choose a candidate_index or supply value+unit with new evidence")
    res = dict(value=value, unit=unit, document_id=doc, location=location, evidence_reference=b.evidence_reference,
               actor=b.actor, comment=b.comment, at=db.now())
    db.update("conflicts", "id", cid, status="resolved", resolution=json.dumps(res))
    db.insert("approvals", workflow_id=wid, ref_type="conflict", ref=str(cid), action="resolve", actor=b.actor, value=json.dumps(res), comment=b.comment, ts=db.now())
    db.audit(wid, b.actor, "conflict_resolved", str(cid), res)
    db.audit(wid, b.actor, "recompute_available", str(cid), {"next": "POST /api/workflows/{id}/recompute"})
    return {"ok": True, "next": "POST /api/workflows/{id}/recompute to refresh calculations, verification, compliance, and reports"}

# ---------------------------------------------------------------- observability & audit
@app.get("/api/agents")
def agents(workflow_id: Optional[str] = None):
    rows = J(db.q("SELECT * FROM agents ORDER BY name"), "capabilities", "tools", "input_schema", "output_schema")
    if workflow_id:
        wf = need(workflow_id)
        tasks = db.q("SELECT agent,status FROM tasks WHERE workflow_id=? ORDER BY id", (workflow_id,))
        events = db.q("SELECT actor AS agent,event,payload FROM audit WHERE workflow_id=? AND event IN ('attempt_failed','document_extraction_failed') ORDER BY id", (workflow_id,))
        orchestrator_runs = db.q("SELECT event FROM audit WHERE workflow_id=? AND actor='orchestrator' AND event IN ('workflow_started','workflow_resumed')", (workflow_id,))
    else:
        wf = None
        tasks = db.q("SELECT agent,status FROM tasks ORDER BY id")
        events = db.q("SELECT actor AS agent,event,payload FROM audit WHERE event IN ('attempt_failed','document_extraction_failed') ORDER BY id")
        orchestrator_runs = db.q("SELECT event FROM audit WHERE actor='orchestrator' AND event IN ('workflow_started','workflow_resumed')")
    by_agent = {}
    for event in events:
        payload = db.jl(event["payload"], {})
        message = payload.get("error", "")
        injected = event["event"] == "attempt_failed" and payload.get("injected", "injected fault in agent" in message)
        item = by_agent.setdefault(event["agent"], {"errors": 0, "injected_failures": 0, "last_error": None})
        item["injected_failures" if injected else "errors"] += 1
        if not injected:
            item["last_error"] = message
    task_groups = {}
    for task in tasks:
        task_groups.setdefault(task["agent"], []).append(task["status"])
    for row in rows:
        if row["name"] == "orchestrator":
            row["runs"] = len(orchestrator_runs)
            if workflow_id:
                row["status"] = "running" if wf["status"] == "running" else "error" if wf["status"] == "failed" else "idle"
            continue
        statuses = task_groups.get(row["name"], [])
        failures = by_agent.get(row["name"], {})
        row["runs"] = len(statuses)
        row["errors"] = failures.get("errors", 0)
        row["injected_failures"] = failures.get("injected_failures", 0)
        row["last_error"] = failures.get("last_error")
        if statuses and statuses[-1] == "running":
            row["status"] = "running"
        elif statuses and statuses[-1] == "failed":
            row["status"] = "injected failure" if row["injected_failures"] and not row["errors"] else "error"
        else:
            row["status"] = "idle"
    return rows

@app.get("/api/workflows/{wid}/tasks")
def tasks(wid: str):
    return J(db.q("SELECT * FROM tasks WHERE workflow_id=? ORDER BY id", (wid,)), "input", "output")

@app.get("/api/workflows/{wid}/monitoring")
def monitoring(wid: str):
    need(wid)
    llm = db.q("SELECT * FROM llm_calls WHERE workflow_id=? ORDER BY id", (wid,))
    tools = db.q("SELECT * FROM tool_calls WHERE workflow_id=? ORDER BY id", (wid,))
    tk = db.q("SELECT * FROM tasks WHERE workflow_id=? ORDER BY id", (wid,))
    failure_events = db.q("SELECT actor,event,payload FROM audit WHERE workflow_id=? AND event IN ('attempt_failed','document_extraction_failed')", (wid,))
    attempts = [(e["actor"], e["event"], db.jl(e["payload"], {})) for e in failure_events]
    injected_events = [(agent, payload) for agent, event, payload in attempts if event == "attempt_failed" and payload.get("injected", "injected fault in agent" in payload.get("error", ""))]
    genuine_events = [(agent, event, payload) for agent, event, payload in attempts if not (event == "attempt_failed" and payload.get("injected", "injected fault in agent" in payload.get("error", "")))]
    failed_task_ids = {payload.get("task_id") for _, _, payload in genuine_events if payload.get("task_id") is not None}
    tool_errors = [t for t in tools if t["status"] == "error"]
    llm_errors = [l for l in llm if l["error"]]
    uncaught_tool_errors = [t for t in tool_errors if t["task_id"] not in failed_task_ids]
    per_agent = {}
    for t in tk:
        a = per_agent.setdefault(t["agent"], dict(agent=t["agent"], runs=0, failures=0, injected_failures=0, errors=0, retries=0, total_ms=0, tool_calls=0, llm_calls=0, tokens=0, cost=0.0))
        a["runs"] += 1; a["failures"] += t["status"] == "failed" and t["id"] in failed_task_ids
        a["retries"] += max(0, (t["attempts"] or 1) - 1); a["total_ms"] += t["latency_ms"] or 0
    for agent, _, _ in genuine_events:
        per_agent.setdefault(agent, dict(agent=agent, runs=0, failures=0, injected_failures=0, errors=0, retries=0, total_ms=0, tool_calls=0, llm_calls=0, tokens=0, cost=0.0))["errors"] += 1
    for agent, _ in injected_events:
        per_agent.setdefault(agent, dict(agent=agent, runs=0, failures=0, injected_failures=0, errors=0, retries=0, total_ms=0, tool_calls=0, llm_calls=0, tokens=0, cost=0.0))["injected_failures"] += 1
    for t in tools:
        if t["agent"] in per_agent: per_agent[t["agent"]]["tool_calls"] += 1
    for l in llm:
        if l["agent"] in per_agent:
            p = per_agent[l["agent"]]; p["llm_calls"] += 1; p["tokens"] += (l["tokens_in"] or 0) + (l["tokens_out"] or 0); p["cost"] += l["cost_usd"] or 0
    for t in uncaught_tool_errors:
        agent = next((row["agent"] for row in tk if row["id"] == t["task_id"]), "unknown")
        per_agent.setdefault(agent, dict(agent=agent, runs=0, failures=0, injected_failures=0, errors=0, retries=0, total_ms=0, tool_calls=0, llm_calls=0, tokens=0, cost=0.0))["errors"] += 1
    for l in llm_errors:
        if l["agent"] in per_agent:
            per_agent[l["agent"]]["errors"] += 1
    orchestrator_runs = db.q("SELECT event FROM audit WHERE workflow_id=? AND actor='orchestrator' AND event IN ('workflow_started','workflow_resumed')", (wid,))
    if orchestrator_runs:
        per_agent["orchestrator"] = dict(agent="orchestrator", runs=len(orchestrator_runs), failures=0, injected_failures=0, errors=0,
                                         retries=0, total_ms=0, tool_calls=0, llm_calls=0, tokens=0, cost=0.0)
    return dict(tasks=tk and J(tk, "input", "output"), llm_calls=llm, tool_calls=tools, per_agent=list(per_agent.values()),
                totals=dict(tokens_in=sum(l["tokens_in"] or 0 for l in llm), tokens_out=sum(l["tokens_out"] or 0 for l in llm), cost_usd=round(sum(l["cost_usd"] or 0 for l in llm), 6),
                            llm_calls=len(llm), tool_calls=len(tools), errors=len(genuine_events) + len(uncaught_tool_errors) + len(llm_errors),
                            agent_errors=len(genuine_events), tool_errors=len(tool_errors), llm_errors=len(llm_errors), injected_failures=len(injected_events),
                            retries=sum(max(0, (t["attempts"] or 1) - 1) for t in tk), llm_enabled=bool(config.ANTHROPIC_API_KEY)))

@app.get("/api/workflows/{wid}/audit")
def audit(wid: str):
    return J(db.q("SELECT * FROM audit WHERE workflow_id=? ORDER BY id", (wid,)), "payload")

@app.get("/api/workflows/{wid}/approvals")
def approvals(wid: str):
    return db.q("SELECT * FROM approvals WHERE workflow_id=? ORDER BY id", (wid,))

@app.get("/api/workflows/{wid}/lineage/{qid}")
def lineage(wid: str, qid: str):
    q = db.q1("SELECT * FROM questions WHERE workflow_id=? AND qid=?", (wid, qid))
    if not q: raise HTTPException(404, "question not found")
    q["evidence"] = db.jl(q["evidence"], []); q["derivation"] = db.jl(q["derivation"], {})
    task = db.q1("SELECT id, step, agent, status, attempts, started_at, finished_at FROM tasks WHERE id=?", (q["task_id"],))
    sources, metrics_ = [], []
    for e in q["evidence"]:
        if e.get("metric_id"):
            m = db.q1("SELECT * FROM metrics WHERE id=?", (e["metric_id"],)); metrics_.append(m)
        if e.get("document_id"):
            d = db.q1("SELECT id, filename, source_class, url, retrieved_at, content_hash FROM documents WHERE id=?", (e["document_id"],))
            if d and d not in sources: sources.append(d)
    calc = db.q1("SELECT * FROM calculations WHERE id=?", (q["derivation"].get("calculation_id"),)) if q["derivation"].get("calculation_id") else None
    if calc: J([calc], "inputs", "ef_refs")
    conflict = db.q1("SELECT * FROM conflicts WHERE id=?", (q["derivation"].get("conflict_id"),)) if q["derivation"].get("conflict_id") else None
    if conflict: J([conflict], "candidates", "reasons", "resolution")
    appr = db.q("SELECT * FROM approvals WHERE workflow_id=? AND ref=? ORDER BY id", (wid, qid))
    return dict(question=q, agent_task=task, sources=sources, evidence_records=metrics_, calculation=calc, conflict=conflict, approvals=appr)

@app.get("/api/workflows/{wid}/report")
def report_info(wid: str):
    r = db.q1("SELECT * FROM reports WHERE workflow_id=? ORDER BY id DESC LIMIT 1", (wid,))
    if r:
        r["counts"] = db.jl(r.get("counts"), {})
    return r or {}

@app.get("/api/workflows/{wid}/report/html")
def report_html(wid: str):
    r = db.q1("SELECT * FROM reports WHERE workflow_id=? ORDER BY id DESC LIMIT 1", (wid,))
    if not r: raise HTTPException(404, "report not generated yet")
    return FileResponse(r["path"], media_type="text/html")

@app.get("/api/workflows/{wid}/report/xlsx")
def report_xlsx(wid: str):
    r = db.q1("SELECT * FROM reports WHERE workflow_id=? ORDER BY id DESC LIMIT 1", (wid,))
    if not r: raise HTTPException(404, "report not generated yet")
    return FileResponse(r["xlsx_path"], filename="filled_questionnaire.xlsx")

# ---------------------------------------------------------------- emission factors
class EfIn(BaseModel):
    ef_id: str
    name: str
    value: float
    unit: str
    version: str
    source: str
    url: str = ""
    notes: str = ""

@app.get("/api/emission-factors")
def efs():
    return db.q("SELECT * FROM emission_factors ORDER BY ef_id, id DESC")

@app.post("/api/emission-factors")
def add_ef(b: EfIn):
    ef_id, version = b.ef_id.strip().upper(), b.version.strip()
    if not math.isfinite(b.value) or b.value <= 0:
        raise HTTPException(422, "emission factor value must be a positive finite number")
    if not re.fullmatch(r"kg\s*CO2e?\s*/\s*(?:kWh|L|m3|t|km)", b.unit.strip(), re.IGNORECASE):
        raise HTTPException(422, "unit must use a supported canonical basis: kgCO2e/kWh, kgCO2e/L, kgCO2e/m3, kgCO2e/t, or kgCO2e/km")
    expected_unit = next((factor["unit"] for factor in EF_SEED if factor["ef_id"] == ef_id), None)
    if expected_unit and re.sub(r"\s+", "", b.unit).lower() != re.sub(r"\s+", "", expected_unit).lower():
        raise HTTPException(422, f"{ef_id} requires unit {expected_unit}")
    if not all(value.strip() for value in (b.name, ef_id, version, b.source)):
        raise HTTPException(422, "factor name, ID, version, and source are required")
    if db.q1("SELECT id FROM emission_factors WHERE ef_id=? AND version=?", (ef_id, version)):
        raise HTTPException(409, "that version already exists; versions are immutable, add a new version")
    factor = b.model_dump(); factor["ef_id"], factor["version"], factor["unit"] = ef_id, version, b.unit.strip()
    db.insert("emission_factors", created_at=db.now(), **factor)
    return {"ok": True}

@app.get("/api/health")
def health():
    return {"ok": True, "agents": len(registry.REGISTRY), "llm_enabled": bool(config.ANTHROPIC_API_KEY)}

app.mount("/", StaticFiles(directory=str(FRONTEND), html=True), name="frontend")
