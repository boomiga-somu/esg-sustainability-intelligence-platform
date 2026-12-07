"""Programmatic pipeline runner used by evaluate.py and the tests (same code path as the API)."""
import os, sys, pathlib, shutil, json
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

def setup(data_dir=None):
    if data_dir:
        os.environ["ESG_DATA_DIR"] = str(data_dir); os.environ["ESG_DB_PATH"] = str(pathlib.Path(data_dir) / "esg.db")
    from backend.app import db, registry
    from backend.app.engines import calculation as K
    from backend.app.engines.extraction import file_hash
    db.init_db(); registry.discover(); K.seed_emission_factors()
    return db, registry, file_hash

def create_and_run(db, registry, file_hash, evidence, questionnaire=None, period="FY 2023-24", company="Demo Industries Ltd", config=None, start=True):
    from backend.app import config as C
    wid = db.new_id("wf_")
    cfg = {"listed": True, "web_enabled": False, "max_retries": 2, "workspace_type": "demo", "synthetic_data": True, **(config or {})}
    db.insert("workflows", id=wid, objective="Complete the questionnaire", company=company, period=period, status="created", config=cfg, created_at=db.now(), updated_at=db.now())
    d = C.UPLOAD_DIR / wid; d.mkdir(parents=True, exist_ok=True)
    for role, files in (("evidence", evidence), ("questionnaire", [questionnaire] if questionnaire else [])):
        for f in files:
            f = pathlib.Path(f); dst = d / f.name; shutil.copy(f, dst)
            db.insert("documents", id=db.new_id("doc_"), workflow_id=wid, filename=f.name, path=str(dst), role=role, kind=f.suffix.lstrip("."), source_class="primary",
                      content_hash=file_hash(dst), status="pending" if role == "evidence" else "ready", uploaded_at=db.now())
    if start:
        registry.get("orchestrator").execute(wid)
    return wid

SAMPLES = ROOT / "samples"
def sample_evidence():
    return [SAMPLES / n for n in ("Demo_Sustainability_Report_FY2023-24.pdf", "Energy_Data_FY2023-24.xlsx", "Governance_Workforce_FY2023-24.docx")]
