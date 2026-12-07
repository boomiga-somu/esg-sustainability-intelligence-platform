import pytest
from backend.app.engines import units as U, extraction as X, conflicts as C, compliance as CE, calculation as K
from backend.app.engines.catalog import find_years

def test_unit_conversion():
    assert U.convert(1.2, "MWh", "energy")[0] == pytest.approx(1200)
    assert U.convert(5, "ML", "volume_water")[0] == pytest.approx(5000)
    assert U.convert(320000, "kg", "mass")[0] == pytest.approx(320)
    assert U.convert(5, "kWh", "mass")[0] is None          # incompatible unit is rejected, not guessed
    assert U.convert(5, None, "energy")[1] == "unit_missing"

def test_years():
    assert find_years("FY 2023-24 and FY2022 and 2021") == ["2023-24", "FY2022", "2021"]

def test_line_extraction_multi_year_and_basis():
    ctx = {"year": None, "facility": None, "ycols": []}
    _, ctx = X.extract_line("FY 2022-23 FY 2023-24", "p1", ctx, False)
    r, _ = X.extract_line("Total employees 800 850", "p1", ctx, False)
    assert [(x["year"], x["value"]) for x in r] == [("2022-23", 800.0), ("2023-24", 850.0)]
    r, _ = X.extract_line("Diesel consumption 55 kL FY 2023-24 (estimated)", "p2", {"year": None, "facility": "Pune Plant", "ycols": []}, False)
    assert r[0]["basis"] == "estimated" and r[0]["norm_value"] == 55000 and r[0]["facility"] == "Pune Plant"

def test_specific_metric_wins():
    assert X.match_metric("Renewable electricity consumption (MWh)")[0] == "renewable_electricity"
    assert X.match_metric("Hazardous waste generated")[0] == "hazardous_waste"
    assert X.match_metric("Non-hazardous waste recycled")[0] == "nonhazardous_waste_recycled"
    assert X.match_metric("Expected Scope 1 arithmetic: 5,000 L × 2.68 kgCO2e/L ÷ 1,000 = 13.40 tCO2e") is None

def test_hazardous_and_nonhazardous_waste_are_not_conflicted(tmp_path):
    import contextlib
    openpyxl = pytest.importorskip("openpyxl")
    path = tmp_path / "waste_categories.xlsx"
    wb = openpyxl.Workbook(); ws = wb.active
    ws.append(["Metric", "Value", "Unit", "Reporting Year", "Facility"])
    ws.append(["Hazardous waste generated", 3.2, "tonnes", "FY 2024-25", "Chennai Plant"])
    ws.append(["Non-hazardous waste recycled", 21.5, "tonnes", "FY 2024-25", "Chennai Plant"])
    wb.save(path)
    _, content = X.read_document(path, lambda _: contextlib.nullcontext())
    records, _ = X.extract_all(content)
    assert {(r["key"], r["norm_value"]) for r in records} == {
        ("hazardous_waste", 3.2), ("nonhazardous_waste_recycled", 21.5)}
    _, conflicts = C.detect([_m(1, 3.2, "d1", "hazardous", unit="t"),
                             {**_m(2, 21.5, "d1", "nonhazardous", unit="t"), "key": "nonhazardous_waste_recycled"}])
    assert not conflicts

def test_excel_cross_sheet_formula_and_unsupported_formula_notes(tmp_path):
    import contextlib
    openpyxl = pytest.importorskip("openpyxl")
    path = tmp_path / "formula_sources.xlsx"
    wb = openpyxl.Workbook()
    data = wb.active; data.title = "Data Sheet"
    data["A1"], data["B1"] = "Metric", "Value"
    data["A2"], data["B2"] = "Electricity consumption", 1200
    data["A3"], data["B3"] = "Additional electricity", 300
    summary = wb.create_sheet("Summary")
    summary.append(["Metric", "Value", "Unit", "Basis"])
    summary.append(["Electricity consumption", "='Data Sheet'!$B$2*2", "MWh", "Actual"])
    summary.append(["Electricity consumption", "=SUM('Data Sheet'!$B$2:$B$3)", "MWh", "Actual"])
    summary.append(["Water withdrawal", "=UNSUPPORTED(2)", "kL", "Actual"])
    wb.save(path)

    _, content = X.read_document(path, lambda _: contextlib.nullcontext())
    records, _ = X.extract_all(content)
    assert any(r["key"] == "electricity_consumption" and r["value"] == 2400 and r["location"] == "Sheet 'Summary'!B2" and "formula_evaluated" in r["flags"] for r in records)
    assert any(r["key"] == "electricity_consumption" and r["value"] == 1500 and r["location"] == "Sheet 'Summary'!B3" and "formula_evaluated" in r["flags"] for r in records)
    assert any(note == "formula_unevaluated:Sheet 'Summary'!B4" for note in content["notes"])

def test_word_table_evidence_uses_exact_cell_location(tmp_path):
    import contextlib, docx
    path = tmp_path / "word_table.docx"
    document = docx.Document()
    table = document.add_table(rows=2, cols=3)
    for cell, value in zip(table.rows[0].cells, ("Parameter", "Value", "Unit")):
        cell.text = value
    for cell, value in zip(table.rows[1].cells, ("Water withdrawal", "44", "kL")):
        cell.text = value
    document.save(path)
    _, content = X.read_document(path, lambda _: contextlib.nullcontext())
    records, _ = X.extract_all(content)
    assert any(r["key"] == "water_withdrawal" and r["value"] == 44 and r["location"] == "Table 1!B2" for r in records)

def test_emission_factor_is_not_electricity_consumption():
    assert X.match_metric("Electricity emission factor 0.716 kg CO2e/kWh") is None
    assert X.match_metric("Electricity consumption", "EF 0.716 kg CO2e/kWh") is None

def test_scope2_methods_use_separate_factor_ids_and_label_fallback(monkeypatch):
    factors = {
        "EF_GRID_IN": dict(ef_id="EF_GRID_IN", version="v1", value=0.716, unit="kgCO2e/kWh", source="grid default", notes="Approximate default", url=""),
        "EF_RESIDUAL_IN": dict(ef_id="EF_RESIDUAL_IN", version="v1", value=0.716, unit="kgCO2e/kWh", source="grid-average fallback", notes="Default fallback", url=""),
    }
    monkeypatch.setattr(K, "get_ef", lambda efid: factors[efid])
    record = dict(value=1000, unit="kWh", best={"id": 1}, members=[])
    resolved = {("electricity_consumption", "2023-24", "ALL"): record}
    location = K.scope2(resolved, "2023-24", "ALL", "location")
    market = K.scope2(resolved, "2023-24", "ALL", "market")
    assert location["ef_refs"][0]["ef_id"] == "EF_GRID_IN"
    assert market["ef_refs"][0]["ef_id"] == "EF_RESIDUAL_IN"
    assert location["result"] == market["result"]
    assert market["ef_refs"][0]["quality"] == "default/approximate"
    assert "fallback" in market["ef_refs"][0]["source"]
    assert "assumes zero renewable consumption" in market["notes"]

def test_missing_emission_factor_blocks_without_substitution(monkeypatch):
    def missing(efid):
        raise K.MissingEmissionFactorError(f"required emission factor {efid} is missing")
    monkeypatch.setattr(K, "get_ef", missing)
    record = dict(value=1000, unit="kWh", best={"id": 1}, members=[])
    calculations = K.run_all({("electricity_consumption", "2023-24", "ALL"): record})
    scope2 = [c for c in calculations if c["scope"] == "2"]
    assert len(scope2) == 2
    assert all(c["result"] is None and "no substitute factor used" in c["notes"] for c in scope2)

def test_facility_aggregation_only_sums_additive_metrics():
    from backend.app.agents.calculation import aggregate_facility_values
    best = {"id": 1}
    resolved = {
        ("electricity_consumption", "2023-24", "Plant A"): dict(value=100, unit="kWh", best=best, members=[{"id": 1}]),
        ("electricity_consumption", "2023-24", "Plant B"): dict(value=200, unit="kWh", best=best, members=[{"id": 2}]),
        ("employees_total", "2023-24", "Plant A"): dict(value=100, unit="count", best=best, members=[{"id": 3}]),
        ("employees_total", "2023-24", "Plant B"): dict(value=200, unit="count", best=best, members=[{"id": 4}]),
    }
    got, blocked = aggregate_facility_values(resolved, set())
    assert got[("electricity_consumption", "2023-24", "ALL")]["value"] == 300
    assert ("employees_total", "2023-24", "ALL") not in got
    assert not blocked

def _m(i, v, doc, raw, basis="actual", unit="kL"):
    return dict(id=i, key="diesel_consumption", year="2023-24", facility="Pune", norm_value=v, norm_unit="L", value=v / 1000, unit=unit,
                document_id=doc, location="x", raw=raw, basis=basis, source_class="primary", confidence=0.9, duplicate_of=None)

def test_conflict_never_picks():
    res, conf = C.detect([_m(1, 40000, "d1", "diesel 40 kL"), _m(2, 55000, "d2", "diesel 55 kL", "estimated")])
    assert not res and len(conf) == 1 and "actual_vs_estimated" in conf[0]["reasons"]

def test_duplicate_evidence_not_independent():
    res, conf = C.detect([_m(1, 40000, "d1", "diesel 40 kL"), _m(2, 40000, "d2", "Diesel 40 kL")])
    r = res[("diesel_consumption", "2023-24", "Pune")]
    assert not conf and r["independent_sources"] == 1 and r["duplicates"] == 1
    res, _ = C.detect([_m(1, 40000, "d1", "diesel 40 kL"), _m(2, 40000, "d2", "40,000 litres of diesel")])
    assert res[("diesel_consumption", "2023-24", "Pune")]["independent_sources"] == 2

def test_identical_cross_document_values_keep_both_source_references():
    res, _ = C.detect([_m(1, 40000, "d1", "diesel 40 kL"), _m(2, 40000, "d2", "Diesel 40 kL")])
    members = res[("diesel_consumption", "2023-24", "Pune")]["members"]
    assert {m["document_id"] for m in members} == {"d1", "d2"}
    assert {m["location"] for m in members} == {"x"}

def test_unit_mismatch_flagged():
    _, conf = C.detect([_m(1, 320, "d1", "a"), _m(2, 320000, "d2", "b")])
    assert "unit_mismatch_suspected" in conf[0]["reasons"]

def test_compliance_separates_missing_from_noncompliant():
    cfg = {"listed": True, "frameworks": ["BRSR"]}
    out = {f["requirement_id"]: f for f in CE.evaluate({"women_on_board": dict(value=0, evidence=[]), "board_members_total": dict(value=9, evidence=[])}, cfg)}
    assert out["BRSR-P1-BOARD"]["status"] == "non_compliant"
    assert out["BRSR-P6-WATER"]["status"] == "missing_disclosure"
    out = {f["requirement_id"]: f for f in CE.evaluate({}, {"listed": False, "frameworks": ["BRSR"]})}
    assert out["BRSR-P6-WATER"]["status"] == "not_applicable"
    out = {f["requirement_id"]: f for f in CE.evaluate({}, {"listed": True, "frameworks": ["BRSR"], "material_topics": ["energy"]})}
    assert out["BRSR-P6-WATER"]["status"] == "not_material"

def test_compliance_requires_verified_and_approved_evidence():
    cfg = {"listed": True, "frameworks": ["BRSR"]}
    available = {"women_on_board": dict(value=0, evidence=[dict(metric_id=1)]), "board_members_total": dict(value=9, evidence=[dict(metric_id=2)])}
    out = {f["requirement_id"]: f for f in CE.evaluate(available, cfg, unverified={"women_on_board"})}
    assert out["BRSR-P1-BOARD"]["status"] == "pending_verification"
    out = {f["requirement_id"]: f for f in CE.evaluate(available, cfg, unapproved={"women_on_board"})}
    assert out["BRSR-P1-BOARD"]["status"] == "pending_evidence_approval"
    out = {f["requirement_id"]: f for f in CE.evaluate(available, cfg, conflicted={"women_on_board"})}
    assert out["BRSR-P1-BOARD"]["status"] == "pending_conflict_resolution"

def test_unmodeled_ifrs_s1_and_partial_ghg_protocol_are_manual_review():
    out = CE.evaluate({"scope3_calc": dict(value=123, evidence=[dict(calculation_id=7)])}, {"frameworks": ["IFRS_S1", "GHG_PROTOCOL"]})
    by_id = {f["requirement_id"]: f for f in out}
    assert by_id["IFRS-S1-GOVERNANCE"]["status"] == "manual_review_required"
    assert by_id["GHG-PROTOCOL-SCOPE-3"]["status"] == "manual_review_required"
    assert by_id["GHG-PROTOCOL-SCOPE-3"]["evidence"] == [dict(calculation_id=7)]

def test_reported_scope_conflicts_block_matching_compliance_calculations():
    from backend.app.agents.compliance import map_conflicts_to_calculations
    mapped = map_conflicts_to_calculations({"scope1_reported", "scope2_reported"})
    assert {"scope1_calc", "scope2_location_calc"} <= mapped
