"""Deterministic GHG calculation guardrail. No LLM arithmetic: every figure = quantity x versioned emission factor, with formula and references."""
from decimal import Decimal as D
from .. import db
from .catalog import EF_SEED

class MissingEmissionFactorError(ValueError):
    pass

def seed_emission_factors():
    if not db.q("SELECT 1 FROM emission_factors LIMIT 1"):
        for e in EF_SEED:
            db.insert("emission_factors", ef_id=e["ef_id"], name=e["name"], value=e["value"], unit=e["unit"], version=e["version"],
                      source=e["source"], url=e["url"], notes=e["notes"], created_at=db.now())

def get_ef(ef_id):
    rows = db.q("SELECT * FROM emission_factors WHERE ef_id=? ORDER BY id DESC LIMIT 1", (ef_id,))
    if not rows:
        raise MissingEmissionFactorError(f"required emission factor {ef_id} is missing")
    return rows[0]

def ef_ref(ef):
    provenance = f"{ef.get('source') or ''} {ef.get('notes') or ''}".lower()
    quality = "default/approximate" if any(term in provenance for term in ("default", "approximate", "placeholder", "fallback")) else "specified"
    return dict(ef_id=ef["ef_id"], version=ef["version"], value=ef["value"], unit=ef["unit"], source=ef["source"],
                notes=ef.get("notes"), quality=quality, url=ef["url"])

FUELS = [("diesel_consumption", "EF_DIESEL", "Diesel"), ("petrol_consumption", "EF_PETROL", "Petrol"),
         ("natural_gas_consumption", "EF_NATGAS", "Natural gas"), ("coal_consumption", "EF_COAL", "Coal")]

def _kg(qty, ef_value):
    return D(str(qty)) * D(str(ef_value))  # kgCO2e

def _metric_ids(record):
    ids = list(dict.fromkeys(m.get("id") for m in record.get("members", []) if m.get("id")))
    if not ids and record.get("best", {}).get("id"):
        ids.append(record["best"]["id"])
    return ids

def _source_refs(record):
    members = record.get("members") or [record.get("best", {})]
    refs = []
    for member in members:
        if member.get("document_id") or member.get("location"):
            refs.append(dict(metric_id=member.get("id"), document_id=member.get("document_id"), location=member.get("location"),
                             raw=member.get("raw"), value=member.get("value"), unit=member.get("unit")))
    return refs

def _t(kg):
    return float((kg / D(1000)).quantize(D("0.0001")))

def scope1(resolved, year, facility):
    parts, kg = [], D(0)
    for key, efid, nm in FUELS:
        r = resolved.get((key, year, facility))
        if not r:
            continue
        ef = get_ef(efid); k = _kg(r["value"], ef["value"]); kg += k
        ids = _metric_ids(r)
        parts.append(dict(item=nm, quantity=r["value"], quantity_unit=r["unit"], ef=ef_ref(ef), kgco2e=float(k),
                  metric_id=ids[0] if ids else None, metric_ids=ids, source_refs=_source_refs(r)))
    if not parts:
        return None
    return dict(name="Scope 1 GHG emissions", scope="1", method="activity-based", year=year, facility=facility,
                formula="sum(fuel quantity x emission factor) / 1000", inputs=parts, ef_refs=[p["ef"] for p in parts], result=_t(kg), unit="tCO2e")

def scope2(resolved, year, facility, method):
    el = resolved.get(("electricity_consumption", year, facility))
    if not el:
        return None
    kwh = D(str(el["value"]))
    if method == "location":
        ef = get_ef("EF_GRID_IN"); kg = kwh * D(str(ef["value"]))
        return dict(name="Scope 2 GHG emissions (location-based)", scope="2", method="location-based", year=year, facility=facility,
                    formula="total electricity (kWh) x grid average EF / 1000",
                    inputs=[dict(item="Electricity", quantity=float(kwh), quantity_unit="kWh", ef=ef_ref(ef), kgco2e=float(kg),
                                 metric_id=(_metric_ids(el) or [None])[0], metric_ids=_metric_ids(el), source_refs=_source_refs(el))],
                    ef_refs=[ef_ref(ef)], result=_t(kg), unit="tCO2e")
    ren = resolved.get(("renewable_electricity", year, facility))
    rkwh = D(str(ren["value"])) if ren else D(0)
    net = max(kwh - rkwh, D(0)); ef = get_ef("EF_RESIDUAL_IN"); kg = net * D(str(ef["value"]))
    inputs = [dict(item="Electricity (total)", quantity=float(kwh), quantity_unit="kWh", metric_id=(_metric_ids(el) or [None])[0], metric_ids=_metric_ids(el), source_refs=_source_refs(el)),
              dict(item="Renewable electricity (zero-rated, assumes contractual evidence)", quantity=float(rkwh), quantity_unit="kWh",
                   metric_id=(_metric_ids(ren) or [None])[0] if ren else None, metric_ids=_metric_ids(ren) if ren else [], source_refs=_source_refs(ren) if ren else []),
              dict(item="Residual electricity", quantity=float(net), quantity_unit="kWh", ef=ef_ref(ef), kgco2e=float(kg))]
    return dict(name="Scope 2 GHG emissions (market-based)", scope="2", method="market-based", year=year, facility=facility,
                 formula="(total electricity - renewable electricity) kWh x residual EF / 1000", inputs=inputs, ef_refs=[ef_ref(ef)], result=_t(kg), unit="tCO2e",
                 notes="No renewable electricity evidence found; assumes zero renewable consumption for this market-based estimate." if not ren else None)

def scope3(resolved, year, facility):
    parts, kg = [], D(0)
    for key, efid, nm in (("waste_generated", "EF_WASTE_LANDFILL", "Waste disposal (cat. 5)"), ("business_travel_air", "EF_AIR_TRAVEL", "Business air travel (cat. 6)")):
        r = resolved.get((key, year, facility))
        if r:
            ef = get_ef(efid); k = _kg(r["value"], ef["value"]); kg += k
            ids = _metric_ids(r)
            parts.append(dict(item=nm, quantity=r["value"], quantity_unit=r["unit"], ef=ef_ref(ef), kgco2e=float(k),
                              metric_id=ids[0] if ids else None, metric_ids=ids, source_refs=_source_refs(r)))
    if not parts:
        return None
    return dict(name="Scope 3 GHG emissions (categories 5 and 6 only)", scope="3", method="activity-based", year=year, facility=facility,
                formula="sum(activity x EF) / 1000", inputs=parts, ef_refs=[p["ef"] for p in parts], result=_t(kg), unit="tCO2e",
                notes="Partial Scope 3: only categories with activity data in the evidence are included.")

def intensity(calcs, resolved, year, blocked_inputs=False):
    out = []
    if blocked_inputs:
        for nm in ("GHG intensity per revenue (Scope 1+2 location-based)", "GHG intensity per employee (Scope 1+2 location-based)"):
            out.append(dict(name=nm, scope="intensity", method="ratio", year=year, facility="ALL", formula="not computed", inputs=[], ef_refs=[], result=None,
                            unit="tCO2e per INR crore" if "revenue" in nm else "tCO2e per employee",
                            notes="BLOCKED: Scope 1 or Scope 2 is unavailable for the requested period because evidence is missing, conflicted, or belongs to another period."))
        return out
    s1 = next((c for c in calcs if c["scope"] == "1" and c["facility"] == "ALL" and c["year"] == year), None)
    s2 = next((c for c in calcs if c["method"] == "location-based" and c["facility"] == "ALL" and c["year"] == year), None)
    if not (s1 or s2):
        return out
    tot = D(str((s1 or {}).get("result", 0))) + D(str((s2 or {}).get("result", 0)))
    components = [c for c in (s1, s2) if c]
    component_ids = list(dict.fromkeys(mid for c in components for item in c.get("inputs", [])
                                       for mid in item.get("metric_ids", []) + ([item["metric_id"]] if item.get("metric_id") else [])))
    component_source_refs = [ref for c in components for item in c.get("inputs", []) for ref in item.get("source_refs", [])]
    component_refs = [dict(name=c["name"], formula=c["formula"], result=c["result"], unit=c["unit"], ef_refs=c["ef_refs"])
                      for c in components]
    for key, nm, unit in (("revenue", "GHG intensity per revenue (Scope 1+2 location-based)", "tCO2e per INR crore"),
                          ("employees_total", "GHG intensity per employee (Scope 1+2 location-based)", "tCO2e per employee")):
        r = resolved.get((key, year, "ALL"))
        if r and r["value"]:
            val = float((tot / D(str(r["value"]))).quantize(D("0.0001")))
            out.append(dict(name=nm, scope="intensity", method="ratio", year=year, facility="ALL", formula="(Scope 1 + Scope 2 location-based) / denominator",
                           inputs=[dict(item="Scope 1+2 (tCO2e)", quantity=float(tot), metric_ids=component_ids, components=component_refs,
                                     source_refs=component_source_refs),
                                 dict(item=METRICS_LABEL[key], quantity=r["value"], metric_id=(_metric_ids(r) or [None])[0],
                                     metric_ids=_metric_ids(r), source_refs=_source_refs(r))],
                            ef_refs=[], result=val, unit=unit))
    return out

METRICS_LABEL = {"revenue": "Revenue (INR crore)", "employees_total": "Employees"}

DEPS = {"1": ["diesel_consumption", "petrol_consumption", "natural_gas_consumption", "coal_consumption"],
        "2l": ["electricity_consumption"], "2m": ["electricity_consumption", "renewable_electricity"],
        "3": ["waste_generated", "business_travel_air"]}

def _blocked(name, scope, method, year, fac, deps_hit):
    return dict(name=name, scope=scope, method=method, year=year, facility=fac, formula="not computed", inputs=[], ef_refs=[], result=None, unit="tCO2e",
                notes="BLOCKED: unresolved conflict on " + ", ".join(sorted(deps_hit)) + ". Resolve the conflict, then re-run from the calculation step.")

def run_all(resolved, conflicted=frozenset()):
    """conflicted: set of (metric_key, year, facility) with an unresolved conflict. A scope is never computed from partial/ambiguous inputs."""
    years = sorted({k[1] for k in resolved if k[1]} | {k[1] for k in conflicted if k[1]})
    facs = {}
    for k in list(resolved) + list(conflicted):
        facs.setdefault(k[1], set()).add(k[2])
    calcs = []
    for y in years:
        for f in sorted(facs[y]):
            def hit(dep):
                return {d for d in DEPS[dep] if (d, y, f) in conflicted}
            for dep, fn, nm, sc, me in (("1", lambda: scope1(resolved, y, f), "Scope 1 GHG emissions", "1", "activity-based"),
                                        ("2l", lambda: scope2(resolved, y, f, "location"), "Scope 2 GHG emissions (location-based)", "2", "location-based"),
                                        ("2m", lambda: scope2(resolved, y, f, "market"), "Scope 2 GHG emissions (market-based)", "2", "market-based"),
                                        ("3", lambda: scope3(resolved, y, f), "Scope 3 GHG emissions (categories 5 and 6 only)", "3", "activity-based")):
                h = hit(dep)
                if h:
                    calcs.append(_blocked(nm, sc, me, y, f, h))
                else:
                    try:
                        c = fn()
                    except MissingEmissionFactorError as e:
                        c = dict(name=nm, scope=sc, method=me, year=y, facility=f, formula="not computed", inputs=[], ef_refs=[],
                                 result=None, unit="tCO2e", notes=f"BLOCKED: {e}; no substitute factor used.")
                    if c:
                        calcs.append(c)
        co = [c for c in calcs if c["facility"] == "ALL" and c["year"] == y and c["scope"] in ("1", "2") and c["method"] in ("activity-based", "location-based")]
        has_block = any(c["result"] is None for c in co)
        missing_part = not any(c["scope"] == "1" for c in co) or not any(c["scope"] == "2" for c in co)
        if has_block:
            calcs.extend(intensity([], resolved, y, blocked_inputs=True))
        elif not missing_part:
            calcs.extend(intensity(co, resolved, y))
    return calcs
