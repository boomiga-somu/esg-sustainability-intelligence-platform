import json
from pydantic import BaseModel
from .. import db
from ..registry import Agent, register, AgentIO
from .. import registry
from ..engines import extraction as X
from ..engines.catalog import norm_facility
from .base_util import cfg

class In(BaseModel):
    workflow_id: str
class Out(AgentIO):
    documents: int = 0
    metrics: int = 0
    chunks: int = 0
    failed_documents: int = 0
    notes: list = []
    skipped: bool = False

@register
class DocumentExtractionAgent(Agent):
    name = "document_extraction"
    description = "Universal extractor for scanned/digital PDF (OCR fallback), multi-sheet Excel (merged cells, hidden sheets, formulas), Word, CSV, HTML and images. Normalises each metric to value, unit, year, facility, page/cell reference, basis and confidence."
    capabilities = ["extract"]; tools = ["pypdf", "openpyxl", "python-docx", "tesseract-ocr(optional)", "unit_normaliser"]
    Input, Output = In, Out

    def run(self, ctx, inp):
        wid = inp["workflow_id"]; workflow_cfg = cfg(wid); year = workflow_cfg["_year"]
        allow_demo_year_assumption = workflow_cfg.get("workspace_type") == "demo"
        docs = db.q("SELECT * FROM documents WHERE workflow_id=? AND role IN ('evidence','questionnaire') AND status IN ('pending','ready')", (wid,))
        if not docs:
            return {"skipped": True}
        nm = nc = failed = 0; notes = []
        for d in docs:
            dup = db.q1("SELECT id FROM documents WHERE workflow_id=? AND content_hash=? AND id<>? AND status<>'pending' ORDER BY uploaded_at LIMIT 1", (wid, d["content_hash"], d["id"]))
            if dup:
                notes.append(f"{d['filename']}: exact duplicate of {dup['id']}; retained as a separate source reference")
            try:
                kind, content = X.read_document(d["path"], ctx.tool)
                recs, chunks = X.extract_all(content)
            except Exception as e:
                message = f"{type(e).__name__}: {e}"
                db.update("documents", "id", d["id"], status="error", notes=message[:300])
                registry.record_error(self.name, message)
                ctx.audit("document_extraction_failed", d["id"], {"file": d["filename"], "error": message[:300], "task_id": ctx.task_id})
                failed += 1; notes.append(f"{d['filename']}: {message}"); continue
            if d["role"] == "evidence":
                for r in recs:
                    flags = r["flags"]
                    if not r["year"] and year and allow_demo_year_assumption:
                        r["year"] = year; flags = flags + ["year_assumed_from_period"]
                    db.insert("metrics", workflow_id=wid, document_id=d["id"], key=r["key"], label=r["label"], value=r["value"], unit=r["unit"],
                              norm_value=r["norm_value"], norm_unit=r["norm_unit"], year=r["year"], facility=r["facility"], location=r["location"],
                              confidence=r["confidence"], basis=r["basis"], raw=r["raw"], source_class=d["source_class"], flags=json.dumps(flags))
            for c in chunks:
                chunk_year = c["year"] or (year if allow_demo_year_assumption else None)
                db.insert("chunks", workflow_id=wid, document_id=d["id"], text=c["text"], location=c["location"], year=chunk_year,
                          facility=c["facility"], source_class=d["source_class"], text_hash=X.text_hash(c["text"]))
            doc_notes = ([f"exact duplicate of {dup['id']}; retained as a separate source reference"] if dup else []) + content["notes"]
            db.update("documents", "id", d["id"], status="extracted", kind=kind, pages=content["pages"], duplicate_of=dup["id"] if dup else None,
                      notes="; ".join(doc_notes) or None)
            nm += len(recs) if d["role"] == "evidence" else 0; nc += len(chunks); notes += [f"{d['filename']}: {n}" for n in content["notes"]]
            ctx.audit("document_extracted", d["id"], {"file": d["filename"], "metrics": len(recs), "chunks": len(chunks)})
        return {"documents": len(docs), "metrics": nm, "chunks": nc, "failed_documents": failed, "notes": notes}
