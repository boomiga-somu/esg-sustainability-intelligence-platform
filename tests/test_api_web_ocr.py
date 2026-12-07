import threading, http.server, socketserver, pathlib, time, io, shutil, json, uuid
import pytest
import pipeline as P

def test_workflow_creation_persists_company_and_audits(env):
    from fastapi.testclient import TestClient
    from backend.app.main import app
    db, *_ = env
    with TestClient(app) as c:
        frontend = c.get("/").text
        assert 'name="company" required' in frontend and "document.getElementById('co').value.trim()" in frontend
        assert c.post("/api/workflows", json={"company": "   "}).status_code == 422
        response = c.post("/api/workflows", json={"company": "  Northstar Manufacturing Ltd  ", "period": "FY 2023-24"})
        assert response.status_code == 200
        wid = response.json()["id"]
        assert c.get(f"/api/workflows/{wid}").json()["company"] == "Northstar Manufacturing Ltd"
        assert next(w["company"] for w in c.get("/api/workflows").json() if w["id"] == wid) == "Northstar Manufacturing Ltd"
        payload = json.loads(db.q1("SELECT payload FROM audit WHERE workflow_id=? AND event=?", (wid, "workflow_created"))["payload"])
        assert payload["company"] == "Northstar Manufacturing Ltd"
        assert c.post("/api/workflows", json={"company": "Demo", "period": "FY 2023-24"}).status_code == 422
        assert c.post("/api/workflows", json={"company": "Unknown", "period": "FY 2023-24"}).status_code == 422
        assert c.post("/api/workflows", json={"company": "Northstar Ltd", "period": "FY 2023-24 and FY 2024-25"}).status_code == 422
        demo = c.post("/api/workflows", json={"workspace_type": "demo", "period": "FY 2023-24"})
        assert demo.status_code == 200
        demo_wf = c.get(f"/api/workflows/{demo.json()['id']}").json()
        assert demo_wf["company"] == "DEMO" and demo_wf["config"]["synthetic_data"] is True

def test_emission_factor_api_validates_and_preserves_immutable_versions(env):
    from fastapi.testclient import TestClient
    from backend.app.main import app
    with TestClient(app) as c:
        factor_id = f"EF_TEST_API_{uuid.uuid4().hex[:10]}".upper()
        body = {"ef_id": factor_id, "name": "Test grid factor", "value": 0.5, "unit": "kgCO2e/kWh",
                "version": "test-2026", "source": "QA fixture", "url": "", "notes": "test only"}
        assert c.post("/api/emission-factors", json={**body, "value": -1}).status_code == 422
        assert c.post("/api/emission-factors", json={**body, "unit": "tCO2e/MWh"}).status_code == 422
        assert c.post("/api/emission-factors", json={**body, "ef_id": "EF_GRID_IN", "unit": "kgCO2e/L"}).status_code == 422
        assert c.post("/api/emission-factors", json=body).status_code == 200
        assert c.post("/api/emission-factors", json=body).status_code == 409
        stored = [row for row in c.get("/api/emission-factors").json() if row["ef_id"] == factor_id]
        assert len(stored) == 1 and stored[0]["value"] == 0.5

def test_llm_disabled_and_failed_calls_are_tracked_honestly(env, monkeypatch):
    from backend.app import config, llm
    from backend.app.registry import Ctx
    db, reg, fh = env
    wid = P.create_and_run(db, reg, fh, [], start=False)
    ctx = Ctx(wid, "esg_mapping", "map", None, {})
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    assert llm.complete(ctx, "system", "prompt") is None
    assert not db.q("SELECT id FROM llm_calls WHERE workflow_id=?", (wid,))

    class Unauthorized:
        status_code = 401
        text = "unauthorized"
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "test-key-not-used")
    monkeypatch.setattr(llm.requests, "post", lambda *args, **kwargs: Unauthorized())
    monkeypatch.setattr(llm.time, "sleep", lambda _: None)
    assert llm.complete(ctx, "system", "prompt") is None
    call = db.q1("SELECT * FROM llm_calls WHERE workflow_id=?", (wid,))
    assert call["tokens_in"] == call["tokens_out"] == 0 and call["cost_usd"] == 0
    assert call["retries"] == 3 and "HTTP 401" in call["error"]

def test_api_full_flow(env, tmp_path):
    from fastapi.testclient import TestClient
    from backend.app.main import app
    with TestClient(app) as c:
        wid = c.post("/api/workflows", json={"company": "Northstar Manufacturing Ltd", "period": "FY 2023-24"}).json()["id"]
        for f in P.sample_evidence():
            assert c.post(f"/api/workflows/{wid}/documents", files={"files": (f.name, open(f, "rb"))}, data={"role": "evidence"}).status_code == 200
        q = P.SAMPLES / "Customer_ESG_Questionnaire.xlsx"
        c.post(f"/api/workflows/{wid}/documents", files={"files": (q.name, open(q, "rb"))}, data={"role": "questionnaire"})
        c.post(f"/api/workflows/{wid}/start", json={"inject_failure": {"agent": "calculation", "times": 3}})
        for _ in range(100):
            time.sleep(0.2)
            if c.get(f"/api/workflows/{wid}").json()["status"] in ("failed", "completed"): break
        assert c.get(f"/api/workflows/{wid}").json()["status"] == "failed"
        calc_stats = next(a for a in c.get("/api/agents", params={"workflow_id": wid}).json() if a["name"] == "calculation")
        assert calc_stats["runs"] == 1 and calc_stats["errors"] == 0 and calc_stats["injected_failures"] == 3
        c.post(f"/api/workflows/{wid}/resume")
        for _ in range(100):
            time.sleep(0.2)
            if c.get(f"/api/workflows/{wid}").json()["status"] == "completed": break
        assert c.get(f"/api/workflows/{wid}").json()["status"] == "completed"
        qs = c.get(f"/api/workflows/{wid}/questions").json()
        assert len(qs) == 31
        conf = c.get(f"/api/workflows/{wid}/conflicts").json()
        assert c.post(f"/api/workflows/{wid}/questions/A.3/approval", json={"action": "approve"}).status_code == 409   # cannot approve conflicted answer
        assert c.post(f"/api/workflows/{wid}/questions/A.6/approval", json={"action": "approve", "actor": "qa"}).status_code == 200
        assert c.get(f"/api/workflows/{wid}/lineage/A.6").json()["sources"]
        d = next(x for x in conf if x["metric_key"] == "diesel_consumption")
        idx = next(i for i, x in enumerate(d["candidates"]) if x["value"] == 40000)
        selected_source = d["candidates"][idx]["evidence"][0]
        assert c.post(f"/api/workflows/{wid}/conflicts/{d['id']}/resolve", json={"candidate_index": idx, "comment": "invoices"}).status_code == 200
        recompute = c.post(f"/api/workflows/{wid}/recompute")
        assert recompute.status_code == 200 and recompute.json()["target_period"] == "2023-24"
        for _ in range(100):
            time.sleep(0.2)
            if c.get(f"/api/workflows/{wid}").json()["status"] == "completed": break
        a3 = next(x for x in c.get(f"/api/workflows/{wid}/questions").json() if x["qid"] == "A.3")
        assert a3["status"] == "calculated" and abs(a3["value"] - 160.8) < 0.01
        assert any(e.get("document_id") == selected_source["document_id"] and e.get("location") == selected_source["location"] for e in a3["evidence"])
        calc1 = next(x for x in c.get(f"/api/workflows/{wid}/calculations").json() if x["name"] == "Scope 1 GHG emissions" and x["facility"] == "ALL" and x["year"] == "2023-24")
        assert any(s.get("document_id") == selected_source["document_id"] and s.get("location") == selected_source["location"] for s in calc1["sources"])
        a19 = next(x for x in c.get(f"/api/workflows/{wid}/questions").json() if x["qid"] == "A.19")
        calc19 = next(x for x in c.get(f"/api/workflows/{wid}/calculations").json() if x["id"] == a19["derivation"]["calculation_id"])
        source_ids = {mid for item in calc19["inputs"] for mid in item.get("metric_ids", []) + ([item["metric_id"]] if item.get("metric_id") else [])}
        cited_ids = {e["metric_id"] for e in a19["evidence"] if e.get("metric_id")}
        assert a19["status"] == "calculated" and cited_ids == source_ids
        a6 = next(x for x in c.get(f"/api/workflows/{wid}/questions").json() if x["qid"] == "A.6")
        assert a6["approval_status"] == "approved"      # approval survives recompute
        m = c.get(f"/api/workflows/{wid}/monitoring").json()
        assert m["totals"]["retries"] >= 2 and m["per_agent"]
        assert m["totals"]["injected_failures"] == 3 and m["totals"]["agent_errors"] == 0 and m["totals"]["errors"] == 0
        assert c.get(f"/api/workflows/{wid}/report/html").status_code == 200 and c.get(f"/api/workflows/{wid}/report/xlsx").status_code == 200
        assert db.q1("SELECT id FROM audit WHERE workflow_id=? AND event='recompute_requested'", (wid,))
        assert len(c.get("/api/agents").json()) == 12

def test_scraper_respects_robots_and_paginates(tmp_path, env):
    from backend.app.engines import web
    site = tmp_path / "site"; site.mkdir()
    (site / "robots.txt").write_text("User-agent: *\nDisallow: /private/\n")
    (site / "p1.html").write_text('<html><title>One</title><body>Water withdrawal 100 kL <a rel="next" href="p2.html">Next</a></body></html>')
    (site / "p2.html").write_text("<html><title>Two</title><body>Waste generated 5 tonnes</body></html>")
    (site / "private").mkdir(); (site / "private" / "x.html").write_text("secret")
    class H(http.server.SimpleHTTPRequestHandler):
        def __init__(s, *a, **k): super().__init__(*a, directory=str(site), **k)
        def log_message(s, *a): pass
    srv = socketserver.TCPServer(("127.0.0.1", 0), H); port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    web._robots.clear()
    saved, skipped = web.scrape(f"http://127.0.0.1:{port}/p1.html", tmp_path / "out", max_pages=3)
    assert len(saved) == 2 and all(s["retrieved_at"] and s["url"] for s in saved)
    saved, skipped = web.scrape(f"http://127.0.0.1:{port}/private/x.html", tmp_path / "out2")
    assert not saved and skipped[0]["reason"] == "blocked_by_robots_txt"
    from backend.app.registry import Ctx
    db, reg, fh = env
    wid = P.create_and_run(db, reg, fh, [], start=False)
    seed = f"http://127.0.0.1:{port}/p1.html"
    db.insert("tasks", workflow_id=wid, step="web_search", agent="web_search", status="completed", input="{}",
              output={"results": [dict(url=seed, title="local source", retrieved_at=db.now())]}, attempts=1, started_at=db.now(), finished_at=db.now())
    scraped = reg.get("web_scraping").run(Ctx(wid, "web_scraping", "web_scrape", None, {}), {"workflow_id": wid})
    doc = db.q1("SELECT * FROM documents WHERE workflow_id=?", (wid,))
    assert scraped["documents"] and doc["source_class"] == "secondary" and doc["url"] == seed and doc["retrieved_at"]
    srv.shutdown()

def test_web_search_agent_records_url_and_retrieval_time(env, monkeypatch):
    from backend.app.registry import Ctx
    from backend.app.engines import web
    db, reg, fh = env
    wid = P.create_and_run(db, reg, fh, [], start=False)
    db.insert("tasks", workflow_id=wid, step="research", agent="research", status="completed", input="{}",
              output={"queries": ["Demo Industries sustainability"], "seed_urls": []}, attempts=1, started_at=db.now(), finished_at=db.now())
    monkeypatch.setattr(web, "search", lambda query, max_results: [dict(title="ESG report", url="https://example.test/report", snippet="Sustainability report")])
    result = reg.get("web_search").run(Ctx(wid, "web_search", "web_search", None, {}), {"workflow_id": wid})
    assert result["results"][0]["url"] == "https://example.test/report"
    assert result["results"][0]["retrieved_at"] and result["results"][0]["query"] == "Demo Industries sustainability"

def test_web_enabled_workflow_executes_all_agents_locally(tmp_path, env, monkeypatch):
    from backend.app.engines import web
    from backend.app import registry
    db, reg, fh = env
    site = tmp_path / "site"; site.mkdir()
    (site / "index.html").write_text("<html><title>Local evidence</title><body>Employee grievance process reviewed annually.</body></html>", encoding="utf-8")
    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs): super().__init__(*args, directory=str(site), **kwargs)
        def log_message(self, *args): pass
    server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    web._robots.clear()
    monkeypatch.setattr(web, "search", lambda query, max_results: [])
    seed = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        wid = P.create_and_run(db, reg, fh, P.sample_evidence(), P.SAMPLES / "Customer_ESG_Questionnaire.xlsx",
                               config={"web_enabled": True, "seed_urls": [seed]})
        executed = {row["agent"] for row in db.q("SELECT DISTINCT agent FROM tasks WHERE workflow_id=?", (wid,))}
        lifecycle = {row["event"] for row in db.q("SELECT event FROM audit WHERE workflow_id=? AND actor='orchestrator'", (wid,))}
        stats = {row["name"]: row for row in __import__("backend.app.main", fromlist=["agents"]).agents(wid)}
        assert executed == set(registry.REGISTRY) - {"orchestrator"}
        assert {"workflow_started", "workflow_completed"} <= lifecycle
        assert stats["orchestrator"]["runs"] == 1
        assert all(stats[name]["runs"] > 0 for name in executed)
        secondary = db.q1("SELECT * FROM documents WHERE workflow_id=? AND source_class='secondary'", (wid,))
        assert secondary and secondary["url"] == seed and secondary["retrieved_at"]
    finally:
        server.shutdown(); server.server_close()

def test_ocr_on_scanned_pdf(tmp_path):
    pytest.importorskip("pytesseract")
    if not shutil.which("tesseract"): pytest.skip("tesseract not installed")
    from PIL import Image, ImageDraw, ImageFont
    from backend.app.engines import extraction as X
    img = Image.new("RGB", (1400, 300), "white"); d = ImageDraw.Draw(img)
    try: font = ImageFont.truetype("DejaVuSans.ttf", 44)
    except Exception: font = ImageFont.load_default()
    d.text((30, 100), "Water withdrawal 4,200 kL FY 2023-24", fill="black", font=font)
    p = tmp_path / "scan.pdf"; img.save(p, "PDF")
    kind, content = X.read_document(p, lambda n: __import__("contextlib").nullcontext())
    recs, _ = X.extract_all(content)
    assert any(r["key"] == "water_withdrawal" and r["norm_value"] == 4200 and "ocr" in r["flags"] for r in recs)
