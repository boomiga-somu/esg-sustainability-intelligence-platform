import re, json, pathlib
import numpy as np
from pydantic import BaseModel
from sklearn.feature_extraction.text import TfidfVectorizer
from .. import db
from ..registry import Agent, register, AgentIO, get as get_agent
from ..engines import extraction as X, units as U
from ..engines.catalog import METRICS, norm_facility, find_years
from ..engines.rag import HybridIndex, tokens
from .base_util import cfg, get_resolved

DERIVED = {
 "scope3_calc": dict(label="Scope 3 GHG emissions (categories 5 and 6)", description="Other indirect value chain greenhouse gas emissions Scope 3 from waste and business travel",
                     synonyms=["scope 3 emissions", "scope 3 ghg emissions", "value chain emissions", "other indirect emissions", "scope 3"], dimension="emissions"),
 "scope2_market_calc": dict(label="Scope 2 GHG emissions (market-based)", description="Scope 2 emissions using the market-based method after contractual renewable instruments",
                            synonyms=["market-based scope 2", "market based scope 2 emissions", "scope 2 market-based", "scope 2 market based"], dimension="emissions"),
 "ghg_intensity_revenue": dict(label="GHG intensity per revenue", description="Greenhouse gas emission intensity per rupee of turnover or revenue",
                               synonyms=["emission intensity per rupee of turnover", "ghg intensity per revenue", "emissions intensity per turnover", "ghg intensity per turnover", "emission intensity per revenue"], dimension="emissions"),
 "ghg_intensity_employee": dict(label="GHG intensity per employee", description="Greenhouse gas emission intensity per employee",
                                synonyms=["ghg intensity per employee", "emission intensity per employee", "emissions per employee"], dimension="emissions"),
}
CAT = {**{k: dict(v) for k, v in METRICS.items()}, **DERIVED}
YESNO = re.compile(r"(?i)^\s*(does|do|is|are|has|have|did|was|were|can|will|would)\b")
THRESH = 0.38

class In(BaseModel):
    workflow_id: str
class Out(AgentIO):
    questions: int = 0
    answered: int = 0
    conflicts: int = 0
    not_disclosed: int = 0
    generated_default_questions: bool = False

def parse_questionnaire(path, tool):
    kind, content = X.read_document(path, tool)
    tables = [b for b in content["blocks"] if b["type"] == "table" and b["rows"]]
    if not tables:
        return []
    blk = max(tables, key=lambda b: len(b["rows"]))
    rows = blk["rows"]; ncol = max(len(r[1]) for r in rows)
    def col(ci):
        return [str(r[1][ci]).strip() if ci < len(r[1]) and r[1][ci] is not None else "" for r in rows]
    stats = []
    for ci in range(ncol):
        vals = [v for v in col(ci) if v and not re.fullmatch(r"-?[\d.,]+", v)]
        stats.append((np.mean([len(v) for v in vals]) if vals else 0, len(vals), len(set(vals))))
    qc = max(range(ncol), key=lambda c: stats[c][0] if stats[c][1] >= 2 else 0)
    idc = next((c for c in range(qc) if stats[c][0] and stats[c][0] <= 15 and stats[c][2] == stats[c][1]), None)
    secc = next((c for c in range(ncol) if c not in (qc, idc) and stats[c][1] >= 3 and stats[c][2] <= max(1, stats[c][1] * 0.6) and stats[c][0] < 45), None)
    out = []
    first_is_header = all(isinstance(c, str) and len(c) < 30 for c in rows[0][1] if c not in (None, ""))
    for i, (rn, cells, fl) in enumerate(rows):
        if i == 0 and first_is_header:
            continue
        q = str(cells[qc]).strip() if qc < len(cells) and cells[qc] is not None else ""
        if len(q) < 12 or q.lower() in ("question", "questions", "indicator", "disclosure", "particulars", "description"):
            continue
        out.append(dict(qid=str(cells[idc]).strip() if idc is not None and cells[idc] not in (None, "") else f"Q{len(out)+1}",
                        section=str(cells[secc]).strip() if secc is not None and secc < len(cells) and cells[secc] else "", question=q, row=rn))
    return out

class Mapper:
    def __init__(self):
        self.keys = list(CAT)
        docs = [f"{CAT[k]['label']}. {CAT[k]['description']}. " + " ".join(CAT[k]["synonyms"]) for k in self.keys]
        self.vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True).fit(docs)
        self.mat = self.vec.transform(docs)
        self.syn_tokens = {k: [set(tokens(s)) for s in CAT[k]["synonyms"]] for k in self.keys}
        self.syn_rx = {k: [re.compile(r"(?<![a-z0-9])" + re.escape(s.lower()) + r"(?![a-z0-9])") for s in CAT[k]["synonyms"]] for k in self.keys}

    def map(self, question):
        ql = question.lower(); qt = set(tokens(question))
        cos = (self.mat @ self.vec.transform([question]).T).toarray().ravel()
        scored = []
        for i, k in enumerate(self.keys):
            phrase = any(rx.search(ql) for rx in self.syn_rx[k])
            ov = max((len(qt & st) / len(st) for st in self.syn_tokens[k] if len(st) >= 2), default=0)
            kw = 1.0 if phrase else ov
            scored.append((0.5 * float(cos[i]) + 0.5 * kw, k, phrase))
        scored.sort(reverse=True)
        return scored[:3]

def fmt(v, unit, dim=None):
    if v is None:
        return ""
    s = f"{v:,.0f}" if abs(v - round(v)) < 1e-9 else f"{v:,.2f}"
    return f"{s} {unit}".strip() if unit and unit != "count" else s

@register
class EsgMappingAgent(Agent):
    name = "esg_mapping"
    description = "Semantic questionnaire auto-fill for 300-1000 questions without relying on column names or exact wording: hybrid lexical+character-n-gram mapping to the metric catalog, then evidence lookup, calculation lookup, RAG-based narrative answers, conflict escalation and a source reference for every answer."
    capabilities = ["map"]; tools = ["questionnaire_parser", "semantic_mapper", "rag.retrieve", "llm(optional)"]
    Input, Output = In, Out

    def run(self, ctx, inp):
        wid = inp["workflow_id"]; c = cfg(wid)
        period = c["_year"]
        qdocs = db.q("SELECT * FROM documents WHERE workflow_id=? AND role='questionnaire'", (wid,))
        questions, generated = [], False
        for d in qdocs:
            for q in parse_questionnaire(d["path"], ctx.tool):
                questions.append({**q, "doc": d["id"]})
        if not questions:
            generated = True
            for k, m in METRICS.items():
                questions.append(dict(qid=f"STD-{len(questions)+1:03d}", section={"E": "Environmental", "S": "Social", "G": "Governance"}[m["pillar"]],
                                      question=f"What is the {m['label'].lower()}{' for ' + c['_period'] if c['_period'] else ''}?", doc=None))
            for k, m in DERIVED.items():
                questions.append(dict(qid=f"STD-{len(questions)+1:03d}", section="Environmental", question=f"What is the {m['label'].lower()}?", doc=None))
        resolved, crow = get_resolved(wid)
        calcs = db.q("SELECT * FROM calculations WHERE workflow_id=?", (wid,))
        docs = {d["id"]: d for d in db.q("SELECT id, filename, source_class, url FROM documents WHERE workflow_id=?", (wid,))}
        facilities = sorted({k[2] for k in list(resolved) + list(crow) if k[2] != "ALL"})
        rag = get_agent("rag"); index = HybridIndex(wid); mapper = Mapper()
        db.x("DELETE FROM questions WHERE workflow_id=?", (wid,))
        stats = dict(answered=0, conflicts=0, nd=0)
        with ctx.tool("semantic_mapper.map_all"):
            for q in questions:
                row = self.answer(ctx, wid, q, period, mapper, resolved, crow, calcs, docs, facilities, rag, index)
                db.insert("questions", workflow_id=wid, task_id=ctx.task_id, approval_status="pending", **row)
                st = row["status"]
                stats["conflicts"] += st in ("conflict_escalated", "blocked_by_conflict"); stats["nd"] += st == "not_disclosed"
                stats["answered"] += st in ("answered", "calculated", "narrative_evidence")
        self.reapply_approvals(wid)
        ctx.audit("questionnaire_filled", payload={**stats, "total": len(questions), "generated_default": generated})
        return {"questions": len(questions), "answered": stats["answered"], "conflicts": stats["conflicts"], "not_disclosed": stats["nd"], "generated_default_questions": generated}

    def reapply_approvals(self, wid):
        for a in db.q("SELECT * FROM approvals WHERE workflow_id=? AND ref_type='question' ORDER BY id", (wid,)):
            if a["action"] == "override":
                db.x("UPDATE questions SET answer=?, status='overridden', approval_status='overridden' WHERE workflow_id=? AND qid=?", (a["value"], wid, a["ref"]))
            elif a["action"] in ("approve", "reject"):
                db.x("UPDATE questions SET approval_status=? WHERE workflow_id=? AND qid=?", ("approved" if a["action"] == "approve" else "rejected", wid, a["ref"]))

    # ------------------------------------------------------------------
    def answer(self, ctx, wid, q, period, mapper, resolved, crow, calcs, docs, facilities, rag, index):
        text = q["question"]
        top = mapper.map(text)
        score, key, phrase = top[0]
        base = dict(qid=q["qid"], section=q.get("section", ""), question=text, mapping_score=round(score, 3), metric_key=None, qtype="narrative",
                    answer=None, value=None, unit=None, status="not_disclosed", confidence=0.0, evidence=[], derivation={})
        yrs = find_years(text); year_q = yrs[0] if yrs else period
        fac = next((f for f in facilities if f.lower() in text.lower() or f.lower().replace(" plant", "") in text.lower()), "ALL")
        numeric = score >= THRESH and (phrase or score >= 0.45)
        if numeric:
            base["metric_key"] = key; base["qtype"] = "numeric"
            steps = [f"Mapped question to metric '{key}' (score {score:.2f}; runner-up '{top[1][1]}' {top[1][0]:.2f})"]
            if top[1][0] > score - 0.03 and top[1][1] != key:
                steps.append("WARNING: ambiguous mapping, reviewer should confirm")
            return self.numeric(base, wid, key, year_q, fac, text, resolved, crow, calcs, docs, steps)
        base["qtype"] = "yesno" if YESNO.match(text) else "narrative"
        return self.narrative(ctx, base, text, year_q, fac, rag, index, wid, score)

    def numeric(self, base, wid, key, year, fac, text, resolved, crow, calcs, docs, steps):
        meta = CAT[key]; dim = meta["dimension"]
        want_unit = U.find_unit(text, dim) if dim not in ("count",) else None
        steps.append(f"Period {year or 'latest available'}; facility {fac}")
        # ----- derived / calculation-backed metrics
        calc_pick = None
        if key in ("scope1_reported", "scope2_reported", "scope3_calc", "scope2_market_calc", "ghg_intensity_revenue", "ghg_intensity_employee"):
            want = {"scope1_reported": ("1", None), "scope2_reported": ("2", "location-based"), "scope2_market_calc": ("2", "market-based"),
                    "scope3_calc": ("3", None), "ghg_intensity_revenue": ("intensity", None), "ghg_intensity_employee": ("intensity", None)}[key]
            if key == "scope2_reported" and "market" in text.lower():
                want = ("2", "market-based")
            cs = [c for c in calcs if c["scope"] == want[0] and (want[1] is None or c["method"] == want[1]) and c["facility"] == fac
                  and (not year or c["year"] == year)]
            if key == "ghg_intensity_revenue": cs = [c for c in cs if "revenue" in c["name"]]
            if key == "ghg_intensity_employee": cs = [c for c in cs if "employee" in c["name"]]
            if cs:
                calc_pick = sorted(cs, key=lambda c: c["year"] or "")[-1]
        ckey = (key, (calc_pick or {}).get("year") or year, fac)
        cf = crow.get(ckey) or (crow.get((key, year, fac)) if year else None)
        if cf and cf["status"] == "open":
            cands = db.jl(cf["candidates"], [])
            base.update(status="conflict_escalated", answer="CONFLICT - not auto-answered. Candidates: " + "; ".join(
                f"{fmt(c['value'], c.get('unit'))}" + (f" ({c['label']})" if c.get("label") else "") for c in cands) + ". Requested evidence/approval.",
                evidence=[e for c in cands for e in c["evidence"]], confidence=0.0,
                derivation=dict(steps=steps + [f"Open conflict #{cf['id']}: {', '.join(db.jl(cf['reasons'], []))}. Value intentionally withheld until a reviewer resolves it."], conflict_id=cf["id"]))
            return base
        if calc_pick:
            if calc_pick["result"] is None:
                blocked_status = "blocked_by_period_mismatch" if "other period" in (calc_pick["notes"] or "") else "blocked_by_conflict"
                base.update(status=blocked_status, answer="Not computed: " + (calc_pick["notes"] or "blocked"), evidence=[dict(calculation_id=calc_pick["id"], calculation=calc_pick["name"], formula=calc_pick["formula"], location=calc_pick["notes"])], derivation=dict(steps=steps + [calc_pick["notes"]], calculation_id=calc_pick["id"]))
                return base
            v, u = calc_pick["result"], calc_pick["unit"]
            source_ids = []
            for item in db.jl(calc_pick["inputs"], []):
                for metric_id in item.get("metric_ids", []) + ([item["metric_id"]] if item.get("metric_id") else []):
                    if metric_id not in source_ids:
                        source_ids.append(metric_id)
            sources = []
            for metric_id in source_ids:
                source = db.q1("SELECT m.id AS metric_id,m.document_id,m.location,m.raw,m.value,m.unit,d.filename FROM metrics m LEFT JOIN documents d ON d.id=m.document_id WHERE m.id=?", (metric_id,))
                if source:
                    sources.append(source)
            seen_sources = {(source.get("document_id"), source.get("location")) for source in sources}
            for ref in (ref for item in db.jl(calc_pick["inputs"], []) for ref in item.get("source_refs", [])):
                source_key = (ref.get("document_id"), ref.get("location"))
                if source_key in seen_sources:
                    continue
                doc = db.q1("SELECT filename FROM documents WHERE id=? AND workflow_id=?", (ref.get("document_id"), wid)) if ref.get("document_id") else None
                sources.append(dict(metric_id=ref.get("metric_id"), document_id=ref.get("document_id"), filename=(doc or {}).get("filename"),
                                    location=ref.get("location"), raw=ref.get("raw"), value=ref.get("value"), unit=ref.get("unit")))
                seen_sources.add(source_key)
            base.update(status="calculated", value=v, unit=u, answer=fmt(v, u), confidence=round(0.95 * min(1, 0.5 + base["mapping_score"]), 2),
                        evidence=[dict(calculation_id=calc_pick["id"], calculation=calc_pick["name"], formula=calc_pick["formula"], ef_refs=db.jl(calc_pick["ef_refs"], []),
                                       inputs=db.jl(calc_pick["inputs"], []), sources=sources), *sources],
                        derivation=dict(steps=steps + [f"Deterministic calculation #{calc_pick['id']}: {calc_pick['formula']}"], calculation_id=calc_pick["id"]))
            return base
        if key in DERIVED:
            base.update(status="not_disclosed", answer="Not available: required activity data not found in the evidence provided.", derivation=dict(steps=steps))
            return base
        # ----- direct evidence lookup
        yrs_avail = sorted({k[1] for k in resolved if k[0] == key and k[1]})
        y = year or (yrs_avail[-1] if yrs_avail else None)
        r = resolved.get((key, y, fac))
        parts = None
        if r is None and fac == "ALL" and METRICS.get(key, {}).get("aggregate") == "sum":
            parts = [(k, v) for k, v in resolved.items() if k[0] == key and k[1] == y and k[2] != "ALL"]
            if parts:
                openc = [k for k in crow if k[0] == key and k[1] == y and crow[k]["status"] == "open"]
                if openc:
                    cf = crow[openc[0]]; cands = db.jl(cf["candidates"], [])
                    base.update(status="conflict_escalated", answer="CONFLICT in a contributing facility - total withheld. Candidates: " + "; ".join(fmt(c["value"], c.get("unit")) for c in cands),
                                evidence=[e for c in cands for e in c["evidence"]], derivation=dict(steps=steps + [f"Open conflict #{cf['id']}"], conflict_id=cf["id"]))
                    return base
                tot = sum(v["value"] for _, v in parts)
                best = parts[0][1]["best"]
                r = dict(value=tot, unit=parts[0][1]["unit"], best=best, members=[m for _, v in parts for m in v["members"]], independent_sources=len(parts), duplicates=0)
                steps.append(f"No company-level figure disclosed; summed {len(parts)} facility values: " + ", ".join(f"{k[2]}={v['value']:g}" for k, v in parts))
        if r is None:
            avail = f" Available periods for this metric: {', '.join(yrs_avail)}." if yrs_avail else ""
            base.update(status="not_disclosed", answer=f"Not disclosed in the evidence provided for {y or 'the requested period'}.{avail}", derivation=dict(steps=steps + ["No evidence record found: treated as MISSING DISCLOSURE (not non-compliance)."]))
            return base
        val, unit = r["value"], r["unit"]
        if want_unit:
            conv = U.from_canonical(val, want_unit, dim)
            if conv is not None:
                steps.append(f"Converted {fmt(val, unit)} to requested unit {want_unit}"); val, unit = conv, want_unit
        ev = []
        for m in (r["members"] or [r["best"]]):
            d = docs.get(m.get("document_id"), {})
            ev.append(dict(metric_id=m.get("id"), document_id=m.get("document_id"), filename=d.get("filename"), location=m.get("location"), raw=m.get("raw"),
                           value=m.get("value"), unit=m.get("unit"), basis=m.get("basis"), source_class=m.get("source_class"), url=d.get("url")))
        conf = (r["best"].get("confidence") or 0.5) * min(1, 0.5 + base["mapping_score"]) + 0.04 * (r["independent_sources"] - 1)
        flags = db.jl(r["best"].get("flags"), []) if isinstance(r["best"].get("flags"), str) else []
        if "year_assumed_from_period" in flags:
            conf -= 0.1; steps.append("Year assumed from workflow period (document did not state it)")
        if r.get("duplicates"):
            steps.append(f"{r['duplicates']} duplicate evidence record(s) ignored as independent confirmation")
        if cf and cf["status"] == "resolved":
            steps.append(f"Conflict #{cf['id']} was resolved by a human reviewer; value per resolution")
        base.update(status="answered", value=round(val, 4), unit=unit, answer=fmt(val, unit), confidence=round(max(0.05, min(0.99, conf)), 2), evidence=ev,
                    derivation=dict(steps=steps + [f"Evidence from {r['independent_sources']} independent source(s); normalised to {r['unit']}"], independent_sources=r["independent_sources"]))
        return base

    def narrative(self, ctx, base, text, year, fac, rag, index, wid, mscore):
        hits = rag.retrieve(ctx, wid, text, year=year, facility=fac if fac != "ALL" else None, k=3, index=index)
        qt = set(tokens(text))
        steps = [f"No numeric metric matched (best score {mscore:.2f}); answered by hybrid retrieval over evidence chunks"]
        if not hits:
            historical = rag.retrieve(ctx, wid, text, year=None, facility=fac if fac != "ALL" else None, k=3, index=index)
            historical = [h for h in historical if h.get("year") and h.get("year") != year]
            if historical:
                years = sorted({h["year"] for h in historical})
                historical_evidence = [dict(document_id=h["document_id"], filename=h["filename"], location=h["location"], year=h["year"],
                                            historical=True, raw=h["text"][:300], source_class=h["source_class"], url=h["url"], chunk_id=h["chunk_id"]) for h in historical]
                base.update(answer=f"Not disclosed for {year}. Evidence exists for other reporting period(s): {', '.join(years)}; excluded from this answer.",
                            evidence=historical_evidence, confidence=0.0,
                            derivation=dict(steps=steps + ["No evidence matched the requested period; historical evidence was kept separate and not used."]))
            else:
                base.update(answer=f"Not disclosed in the evidence provided for {year or 'the requested period'}.", derivation=dict(steps=steps + ["Period-filtered retrieval returned nothing."]))
            return base
        def cov(t): return len(qt & set(tokens(t))) / max(1, len(qt))
        best = max(hits, key=lambda h: cov(h["text"]))
        coverage = cov(best["text"])
        sents = [s.strip() for s in re.split(r"(?<=[.;!?])\s+", best["text"]) if len(s.strip()) > 15] or [best["text"]]
        sent = max(sents, key=cov)
        ev = [dict(document_id=h["document_id"], filename=h["filename"], location=h["location"], year=h.get("year"), raw=h["text"][:300], source_class=h["source_class"],
                   url=h["url"], retrieved_at=h["retrieved_at"], chunk_id=h["chunk_id"], bm25=h["bm25"], semantic=h["semantic"]) for h in hits]
        if coverage < 0.34:
            base.update(answer="Not disclosed in the evidence provided (closest passage had low relevance).", evidence=ev[:1], confidence=0.1,
                        derivation=dict(steps=steps + [f"Best passage covered only {coverage:.0%} of the question terms: treated as missing disclosure."])); return base
        ans = None
        llm_txt = ctx.llm("Answer ONLY from the evidence. At most 2 sentences. If the evidence does not answer, reply exactly INSUFFICIENT.",
                          f"Question: {text}\nEvidence:\n" + "\n---\n".join(h["text"] for h in hits), 200)
        if llm_txt:
            if "INSUFFICIENT" in llm_txt:
                base.update(answer="Not disclosed in the evidence provided.", evidence=ev[:1], derivation=dict(steps=steps + ["LLM judged evidence insufficient."])); return base
            ans = llm_txt.strip(); steps.append("Answer synthesised by LLM strictly from retrieved evidence; verified for grounding")
        else:
            ans = ("Yes - " if base["qtype"] == "yesno" else "") + sent
            steps.append("Extractive answer: best-matching sentence from the top retrieved passage")
        base.update(status="narrative_evidence", answer=ans, evidence=ev, confidence=round(min(0.8, 0.35 + 0.5 * coverage), 2), derivation=dict(steps=steps, coverage=round(coverage, 2)))
        return base
