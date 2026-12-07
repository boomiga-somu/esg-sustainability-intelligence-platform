"""Configurable compliance engine. Separates: not_applicable, not_material, compliant, missing_disclosure (a disclosure gap)
and non_compliant (a disclosed value violates a rule). Mapping is indicative and editable in data/frameworks.json."""
from .catalog import FRAMEWORKS

def evaluate(available, config, frameworks=None, conflicted=frozenset(), unverified=frozenset(), unapproved=frozenset(), period_mismatch=frozenset()):
    """available: metric_key -> value/evidence; review gates prevent premature compliance verdicts."""
    out = []
    fw_sel = frameworks or config.get("frameworks") or list(FRAMEWORKS)
    material = config.get("material_topics")
    for fw in fw_sel:
        spec = FRAMEWORKS.get(fw)
        if not spec:
            continue
        for rq in spec["requirements"]:
            base = dict(framework=fw, requirement_id=rq["id"], title=rq["title"])
            ok_app = all(bool(config.get(k, False)) == v for k, v in rq["applicability"].items())
            if not ok_app:
                out.append({**base, "status": "not_applicable", "detail": f"Applicability condition {rq['applicability']} not met for this company.", "evidence": []}); continue
            if material is not None and rq["topic"] not in material:
                out.append({**base, "status": "not_material", "detail": f"Topic '{rq['topic']}' not in the materiality assessment; no disclosure required.", "evidence": []}); continue
            blocked = [m for m in rq["metrics"] if m in conflicted]
            if blocked:
                out.append({**base, "status": "pending_conflict_resolution", "detail": f"Evidence conflicts unresolved for: {', '.join(blocked)}. Neither a disclosure gap nor a compliance verdict until resolved.", "evidence": []}); continue
            present = [m for m in rq["metrics"] if m in available]
            missing = [m for m in rq["metrics"] if m not in available]
            ev = [e for m in present for e in available[m].get("evidence", [])]
            mismatched = [m for m in missing if m in period_mismatch]
            if mismatched:
                out.append({**base, "status": "period_mismatch", "detail": f"Evidence exists for a different reporting period for: {', '.join(mismatched)}. It was excluded from this period's assessment.", "evidence": []}); continue
            if rq.get("manual_review"):
                detail = rq.get("review_detail", "This requirement requires reviewer assessment.")
                if present:
                    detail = f"Evidence candidates found for {', '.join(present)}. {detail}"
                out.append({**base, "status": "manual_review_required", "detail": detail, "evidence": ev}); continue
            if not present:
                out.append({**base, "status": "missing_disclosure", "detail": f"No evidence found for: {', '.join(missing)}. This is a disclosure gap, not a confirmed non-compliance.", "evidence": []}); continue
            pending_verification = [m for m in present if m in unverified]
            if pending_verification:
                out.append({**base, "status": "pending_verification", "detail": f"Evidence has not passed verification for: {', '.join(pending_verification)}. No compliance verdict is made.", "evidence": ev}); continue
            pending_approval = [m for m in present if m in unapproved]
            if pending_approval:
                out.append({**base, "status": "pending_evidence_approval", "detail": f"Evidence requires reviewer approval for: {', '.join(pending_approval)}. No compliance verdict is made.", "evidence": ev}); continue
            viol = []
            for rule in rq["rules"]:
                a = available.get(rule["metric"])
                if a is None:
                    continue
                v = a["value"]
                if rule["type"] == "min" and v < rule["value"]:
                    viol.append(f"{rule['message']} ({rule['metric']}={v:g}, required >= {rule['value']}); ref: {rule['ref']}")
                if rule["type"] == "max" and v > rule["value"]:
                    viol.append(f"{rule['message']} ({rule['metric']}={v:g}, limit {rule['value']}); ref: {rule['ref']}")
            if viol:
                out.append({**base, "status": "non_compliant", "detail": " | ".join(viol), "evidence": ev})
            elif missing:
                out.append({**base, "status": "partially_disclosed", "detail": f"Disclosed: {', '.join(present)}. Missing: {', '.join(missing)} (disclosure gap).", "evidence": ev})
            else:
                out.append({**base, "status": "compliant", "detail": "All required data points disclosed with evidence; no rule violations.", "evidence": ev})
    return out
