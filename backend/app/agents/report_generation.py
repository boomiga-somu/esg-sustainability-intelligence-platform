import json, html, pathlib
from pydantic import BaseModel
from .. import db, config
from ..registry import Agent, register, AgentIO
from .base_util import cfg, question_counts

class In(BaseModel):
    workflow_id: str
class Out(AgentIO):
    html_path: str = ""
    xlsx_path: str = ""
    summary: str = ""

@register
class ReportGenerationAgent(Agent):
    name = "report_generation"
    description = "Builds the deliverables: an evidence-linked HTML ESG report (answers, calculations with emission-factor references, conflicts, compliance, validation) and the filled questionnaire as Excel."
    capabilities = ["report"]; tools = ["html_renderer", "openpyxl", "llm(optional)"]
    Input, Output = In, Out

    def run(self, ctx, inp):
        wid = inp["workflow_id"]; wf = db.q1("SELECT * FROM workflows WHERE id=?", (wid,)); cj = db.jl(wf["config"], {})
        workspace_type = cj.get("workspace_type", "unclassified")
        workspace_label = "DEMO · SYNTHETIC DATA" if cj.get("synthetic_data") else "REAL COMPANY · NOT VERIFIED" if workspace_type == "real" else "LEGACY WORKSPACE · IDENTITY UNCLASSIFIED"
        qs = db.q("SELECT * FROM questions WHERE workflow_id=? ORDER BY id", (wid,))
        calcs = db.q("SELECT * FROM calculations WHERE workflow_id=?", (wid,)); conf = db.q("SELECT * FROM conflicts WHERE workflow_id=?", (wid,))
        finds = db.q("SELECT * FROM findings WHERE workflow_id=?", (wid,)); val = cj.get("validation", {})
        cnt = {}
        for q in qs: cnt[q["status"]] = cnt.get(q["status"], 0) + 1
        open_c = sum(1 for c in conf if c["status"] == "open")
        counts = question_counts(qs, open_c)
        summary = (f"{len(qs)} questions processed: " + ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in sorted(cnt.items())) +
                   f". {open_c} open conflict(s) require reviewer evidence. Validation pass rate {val.get('pass_rate', 0):.1%} over {val.get('checks', 0)} checks.")
        llm_s = ctx.llm("You write 3-sentence executive summaries for ESG reports. Use only the facts given; do not invent numbers.", summary, 220)
        if llm_s: summary = llm_s.strip() + " " + summary
        E = html.escape
        def ev_html(q):
            out = []
            for e in db.jl(q["evidence"], []):
                if e.get("calculation_id"): out.append(f"calc#{e['calculation_id']}: {E(str(e.get('formula','')))}")
                else: out.append(f"{E(str(e.get('filename') or e.get('document_id') or ''))} @ {E(str(e.get('location') or ''))}" + (f" ({E(e['url'])})" if e.get("url") else ""))
            return "<br>".join(out)
        rows = "".join(f"<tr><td>{E(q['qid'])}</td><td>{E(q['question'])}</td><td><b>{E(q['answer'] or '')}</b></td><td>{q['status']}</td><td>{q['confidence']:.2f}</td><td>{q['approval_status']}</td><td class=s>{ev_html(q)}</td></tr>" for q in qs)
        def calculation_details(c):
            details = [E(c["formula"]), E(c["notes"] or "")]
            for factor in db.jl(c["ef_refs"], []):
                details.append(f"{E(factor['ef_id'])} v{E(factor['version'])}: {factor['value']} {E(factor['unit'])} ({E(factor.get('quality', 'specified'))}; {E(factor.get('source', ''))})")
            input_ids = list(dict.fromkeys(mid for item in db.jl(c["inputs"], [])
                                           for mid in item.get("metric_ids", []) + ([item["metric_id"]] if item.get("metric_id") else [])))
            for metric_id in input_ids:
                source = db.q1("SELECT d.filename,m.location FROM metrics m LEFT JOIN documents d ON d.id=m.document_id WHERE m.id=?", (metric_id,))
                if source:
                    details.append(f"{E(source['filename'] or '')} @ {E(source['location'] or '')}")
            for ref in (ref for item in db.jl(c["inputs"], []) for ref in item.get("source_refs", [])):
                if ref.get("metric_id"):
                    continue
                doc = db.q1("SELECT filename FROM documents WHERE id=? AND workflow_id=?", (ref.get("document_id"), wid)) if ref.get("document_id") else None
                details.append(f"{E((doc or {}).get('filename') or '')} @ {E(ref.get('location') or '')}")
            return "<br>".join(part for part in details if part)
        crow = "".join(f"<tr><td>{E(c['name'])}</td><td>{c['year']}</td><td>{E(c['facility'])}</td><td>{'' if c['result'] is None else format(c['result'], ',.2f')} {c['unit']}</td><td class=s>{calculation_details(c)}</td></tr>" for c in calcs)
        def conflict_evidence(c):
            refs = []
            for candidate in db.jl(c["candidates"], []):
                for e in candidate.get("evidence", []):
                    doc = db.q1("SELECT filename FROM documents WHERE id=?", (e.get("document_id"),)) if e.get("document_id") else None
                    refs.append(f"{E(str(candidate.get('label') or candidate.get('value')))}: {E(str((doc or {}).get('filename') or e.get('document_id') or ''))} @ {E(str(e.get('location') or ''))}")
            return "<br>".join(refs)
        conrow = "".join(f"<tr><td>{E(c['metric_key'])}</td><td>{c['year']}</td><td>{E(c['facility'])}</td><td>{E(', '.join(db.jl(c['reasons'], [])))}</td><td>{c['status']}</td><td class=s>{conflict_evidence(c)}</td></tr>" for c in conf)
        frow = "".join(f"<tr><td>{E(f['framework'])}</td><td>{E(f['requirement_id'])}</td><td>{E(f['title'])}</td><td><b>{f['status']}</b></td><td class=s>{E(f['detail'])}</td></tr>" for f in finds)
        page = f"""<!doctype html><meta charset=utf-8><title>ESG Report - {E(wf['company'] or '')}</title><style>
body{{font:14px/1.5 Georgia,serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#1c2b22}}h1{{font-size:28px}}h2{{margin-top:2rem;border-bottom:2px solid #2f6b4f}}
table{{border-collapse:collapse;width:100%;font:13px system-ui}}td,th{{border:1px solid #cfd9d2;padding:5px 8px;vertical-align:top;text-align:left}}th{{background:#e8f0ea}}.s{{font-size:11px;color:#455}}</style>
    <h1>ESG Sustainability Report: {E(wf['company'] or '')}</h1><p><b>{E(workspace_label)}</b></p><p>Period: {E(wf['period'] or 'n/a')} &middot; Objective: {E(wf['objective'] or '')} &middot; Generated {db.now()}</p>
<h2>Summary</h2><p>{E(summary)}</p><div class=kpis data-count-total={counts['total']} data-count-answered={counts['answered']} data-count-conflicts={counts['conflicts']} data-count-not_disclosed={counts['not_disclosed']} data-count-open_conflicts={counts['open_conflicts']}><div><b>{counts['total']}</b> questions</div><div><b>{counts['answered']}</b> answered</div><div><b>{counts['conflicts']}</b> conflicted</div><div><b>{counts['not_disclosed']}</b> not disclosed</div><div><b>{counts['open_conflicts']}</b> open conflicts</div></div><h2>Questionnaire answers with evidence</h2><table><tr><th>ID<th>Question<th>Answer<th>Status<th>Conf.<th>Approval<th>Source references</tr>{rows}</table>
<h2>Calculations (deterministic, versioned emission factors)</h2><table><tr><th>Name<th>Year<th>Facility<th>Result<th>Method</tr>{crow}</table>
<h2>Conflicts</h2><table><tr><th>Metric<th>Year<th>Facility<th>Reasons<th>Status<th>Source references</tr>{conrow or '<tr><td colspan=6>None</td></tr>'}</table>
<h2>Compliance</h2><table><tr><th>Framework<th>Requirement<th>Title<th>Status<th>Detail</tr>{frow}</table>"""
        rd = config.REPORT_DIR / wid; rd.mkdir(parents=True, exist_ok=True)
        hp = rd / "esg_report.html"; hp.write_text(page, encoding="utf-8")
        import openpyxl
        wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Filled questionnaire"
        ws.append(["ID", "Section", "Question", "Answer", "Unit", "Status", "Confidence", "Approval", "Source references", "Derivation"])
        for q in qs:
            ref = " | ".join(f"{e.get('filename') or e.get('calculation') or ''} @ {e.get('location') or e.get('formula') or ''}" for e in db.jl(q["evidence"], []))
            ws.append([q["qid"], q["section"], q["question"], q["answer"], q["unit"], q["status"], q["confidence"], q["approval_status"], ref,
                       " > ".join(db.jl(q["derivation"], {}).get("steps", []))])
        for col, w in zip("ABCDEFGHIJ", (10, 18, 60, 40, 10, 20, 11, 11, 60, 80)): ws.column_dimensions[col].width = w
        summary_ws = wb.create_sheet("Summary")
        summary_ws.append(["Metric", "Count"])
        summary_ws.append(["Questions", counts["total"]]); summary_ws.append(["Answered", counts["answered"]])
        summary_ws.append(["Conflicted", counts["conflicts"]]); summary_ws.append(["Not disclosed", counts["not_disclosed"]])
        summary_ws.append(["Open conflicts", counts["open_conflicts"]])
        summary_ws.append(["Workspace", workspace_label])
        summary_ws.append(["Company identifier", f"{cj.get('identifier_type') or ''} {cj.get('identifier_value') or ''}".strip() or "Not provided; not externally verified"])
        summary_ws.append(["Status", "Count"])
        for status, value in sorted(counts["statuses"].items()): summary_ws.append([status, value])

        calc_ws = wb.create_sheet("Calculations")
        calc_ws.append(["Name", "Scope", "Method", "Year", "Facility", "Result", "Unit", "Formula", "Emission factors", "Source references"])
        for calc in calcs:
            factor_refs = "; ".join(f"{e['ef_id']} v{e['version']}={e['value']} {e['unit']} ({e.get('quality', 'specified')}; {e.get('source', '')})" for e in db.jl(calc["ef_refs"], []))
            source_refs = []
            for item in db.jl(calc["inputs"], []):
                for ref in item.get("source_refs", []):
                    doc = db.q1("SELECT filename FROM documents WHERE id=? AND workflow_id=?", (ref.get("document_id"), wid)) if ref.get("document_id") else None
                    source_refs.append(f"{(doc or {}).get('filename') or ''} @ {ref.get('location') or ''}")
            source_refs = " | ".join(source_refs)
            if not source_refs:
                metric_ids = list(dict.fromkeys(mid for item in db.jl(calc["inputs"], [])
                                                for mid in item.get("metric_ids", []) + ([item["metric_id"]] if item.get("metric_id") else [])))
                source_rows = [db.q1("SELECT d.filename,m.location FROM metrics m LEFT JOIN documents d ON d.id=m.document_id WHERE m.id=?", (mid,)) for mid in metric_ids]
                source_refs = " | ".join(f"{e['filename'] or ''} @ {e['location'] or ''}" for e in source_rows if e)
            calc_ws.append([calc["name"], calc["scope"], calc["method"], calc["year"], calc["facility"], calc["result"], calc["unit"],
                            calc["formula"] + (f"; {calc['notes']}" if calc["notes"] else ""), factor_refs, source_refs])

        compliance_ws = wb.create_sheet("Compliance")
        compliance_ws.append(["Framework", "Requirement", "Title", "Status", "Detail", "Evidence references"])
        for finding in finds:
            refs = " | ".join(f"{e.get('filename') or e.get('document_id') or e.get('calculation_id') or ''} @ {e.get('location') or e.get('calculation') or ''}"
                              for e in db.jl(finding["evidence"], []))
            compliance_ws.append([finding["framework"], finding["requirement_id"], finding["title"], finding["status"], finding["detail"], refs])
        xp = rd / "filled_questionnaire.xlsx"; wb.save(xp)
        db.insert("reports", workflow_id=wid, path=str(hp), xlsx_path=str(xp), summary=summary, counts=counts, created_at=db.now())
        ctx.audit("report_generated", payload={"html": str(hp)})
        return {"html_path": str(hp), "xlsx_path": str(xp), "summary": summary}
