"""Generates a SYNTHETIC but realistic ESG evidence pack + questionnaire + ground truth for a fictional company.
Why synthetic: it lets us measure accuracy against known answers and plant realistic traps (unit errors, actual-vs-estimated,
boundary mismatch, duplicate evidence, merged cells, hidden sheets, formulas).  Put real public reports (BRSR / sustainability PDFs)
in samples/real/ and upload them in the dashboard to use the platform on real documents.

Usage:  python scripts/generate_samples.py [--stress N]
"""
import json, pathlib, sys, argparse, random
import openpyxl, docx
from openpyxl.styles import Font
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

OUT = pathlib.Path(__file__).resolve().parents[1] / "samples"
CO, YEAR, PRIOR = "Demo Industries Ltd", "2023-24", "2022-23"

def pdf(path, pages):
    c = canvas.Canvas(str(path), pagesize=A4)
    for lines in pages:
        y = 800
        for ln in lines:
            c.setFont("Helvetica-Bold" if ln.startswith("#") else "Helvetica", 11)
            c.drawString(50, y, ln.lstrip("# ")); y -= 17
        c.showPage()
    c.save()

def build():
    OUT.mkdir(exist_ok=True)
    # ---------------- PDF sustainability report ----------------
    pdf(OUT / "Demo_Sustainability_Report_FY2023-24.pdf", [
        ["# Demo Industries Ltd - Sustainability Report", "Reporting period: FY 2023-24 (1 April 2023 to 31 March 2024)", "",
         "# Pune Plant", "Facility: Pune Plant",
         "Electricity consumption 1,200 MWh (actual, metered)", "Diesel consumption 40 kL (actual, invoices)", "Water withdrawal 15,000 kL",
         "Waste generated 320 tonnes", "Hazardous waste generated 20 tonnes", "",
         "# Chennai Plant", "Facility: Chennai Plant",
         "Electricity consumption 2,500 MWh (actual, metered)", "Diesel consumption 20 kL (actual, invoices)", "Water withdrawal 8,000 kL",
         "Waste generated 150 tonnes", "Hazardous waste generated 10 tonnes"],
        ["# Company-wide disclosures", "Facility: Consolidated",
         "Total electricity consumption 3,700 MWh", "Renewable electricity consumption 600 MWh", "Total water withdrawal 23,000 kL",
         "Total hazardous waste generated 45 tonnes",
         "Scope 1 emissions 161 tCO2e", "Scope 2 emissions 2,650 tCO2e",
         "Total employees 850", "Female employees 190", "Board members 9", "Women directors 2", "Independent directors 5", "",
         "FY 2022-23 FY 2023-24", "Total employees 800 850", "",
         "# Policies",
         "The Board of Directors approved a Climate Change Policy in March 2023 which commits the",
         "company to reach net zero emissions by 2050 and to report progress annually.",
         "Employees can raise concerns through a grievance redressal mechanism administered by the",
         "Human Resources committee, including an anonymous helpline and quarterly review of cases."]])
    # ---------------- Excel workbook ----------------
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Summary"
    ws["A1"] = "Energy and materials data (FY 2023-24)"; ws.merge_cells("A1:F1"); ws["A1"].font = Font(bold=True)
    ws.append([]); ws.append(["Metric", "Facility", "Year", "Value", "Unit", "Basis"])
    ws.append(["Electricity consumption", "Pune Plant", "FY 2023-24", 1200, "MWh", "Actual"])
    ws.append(["Waste generated", None, "FY 2023-24", 320000, "tonnes", "Actual"])         # B5 merged with B4 -> Pune Plant  (unit error trap)
    ws.merge_cells("B4:B5")
    ws.append(["Electricity consumption", "Chennai Plant", "FY 2023-24", 2500000, "kWh", "Actual"])
    ws.append(["Hazardous waste generated", "Consolidated", "FY 2023-24", 45, "tonnes", "Actual"])
    ch = wb.create_sheet("Chennai Plant")
    ch["A1"] = "Chennai Plant energy and water, FY 2022-23 and FY 2023-24"; ch.merge_cells("A1:D1")
    ch.append([]); ch.append(["Parameter", "Unit", "FY 2022-23", "FY 2023-24"])
    ch.append(["Electricity consumption", "MWh", 2400, 2500]); ch.append(["Diesel consumption", "kL", 22, 20])
    ch.append(["Borewell", "kL", 4000, 4500]); ch.append(["Municipal", "kL", 3500, 3500])
    ch.append(["Water withdrawal", "kL", "=SUM(C6:C7)", "=SUM(D6:D7)"])
    hid = wb.create_sheet("Pune Plant"); hid.sheet_state = "hidden"
    hid.append(["Parameter", "Unit", "Value", "Type"]); hid.append(["Diesel consumption", "kL", 55, "Estimated"])   # actual-vs-estimated trap
    wb.save(OUT / "Energy_Data_FY2023-24.xlsx")
    # ---------------- Word document ----------------
    d = docx.Document()
    d.add_heading("Governance and workforce disclosures", 1)
    d.add_paragraph("Data for FY 2023-24.")
    d.add_paragraph("Total employees 850")                                  # exact duplicate of PDF line (duplicate evidence trap)
    d.add_paragraph("Our supplier code of conduct requires all suppliers to respect human rights and prohibits child labour and forced labour.")
    d.add_paragraph("The company has zero tolerance for bribery. Corruption cases 0")
    t = d.add_table(rows=4, cols=2)
    for r, (a, b) in enumerate([("Metric", "Value"), ("Total board members", "9"), ("Women directors", "2"), ("Independent directors", "5")]):
        t.cell(r, 0).text, t.cell(r, 1).text = a, b
    t2 = d.add_table(rows=5, cols=3)
    for r, row in enumerate([("Indicator", "Value", "Unit"), ("Lost time injuries", "3", "cases"), ("Fatalities", "0", "cases"), ("Training hours", "12,400", "hours"), ("Total revenue", "1,250", "INR crore")]):
        for c, v in enumerate(row): t2.cell(r, c).text = v
    d.save(OUT / "Governance_Workforce_FY2023-24.docx")

    # ---------------- ground truth: expected extracted records ----------------
    K = lambda *a: dict(zip(("key", "year", "facility", "norm_value"), a))
    mt = [
        K("electricity_consumption", YEAR, "Pune Plant", 1.2e6), K("diesel_consumption", YEAR, "Pune Plant", 40000), K("water_withdrawal", YEAR, "Pune Plant", 15000),
        K("waste_generated", YEAR, "Pune Plant", 320), K("hazardous_waste", YEAR, "Pune Plant", 20),
        K("electricity_consumption", YEAR, "Chennai Plant", 2.5e6), K("diesel_consumption", YEAR, "Chennai Plant", 20000), K("water_withdrawal", YEAR, "Chennai Plant", 8000),
        K("waste_generated", YEAR, "Chennai Plant", 150), K("hazardous_waste", YEAR, "Chennai Plant", 10),
        K("electricity_consumption", YEAR, "ALL", 3.7e6), K("renewable_electricity", YEAR, "ALL", 6e5), K("water_withdrawal", YEAR, "ALL", 23000),
        K("hazardous_waste", YEAR, "ALL", 45), K("scope1_reported", YEAR, "ALL", 161), K("scope2_reported", YEAR, "ALL", 2650),
        K("employees_total", YEAR, "ALL", 850), K("female_employees", YEAR, "ALL", 190), K("board_members_total", YEAR, "ALL", 9),
        K("women_on_board", YEAR, "ALL", 2), K("independent_directors", YEAR, "ALL", 5),
        K("employees_total", PRIOR, "ALL", 800), K("employees_total", YEAR, "ALL", 850),
        # excel
        K("electricity_consumption", YEAR, "Pune Plant", 1.2e6), K("waste_generated", YEAR, "Pune Plant", 320000), K("electricity_consumption", YEAR, "Chennai Plant", 2.5e6),
        K("hazardous_waste", YEAR, "ALL", 45),
        K("electricity_consumption", PRIOR, "Chennai Plant", 2.4e6), K("electricity_consumption", YEAR, "Chennai Plant", 2.5e6),
        K("diesel_consumption", PRIOR, "Chennai Plant", 22000), K("diesel_consumption", YEAR, "Chennai Plant", 20000),
        K("water_withdrawal", PRIOR, "Chennai Plant", 7500), K("water_withdrawal", YEAR, "Chennai Plant", 8000),
        K("diesel_consumption", YEAR, "Pune Plant", 55000),
        # word
        K("employees_total", YEAR, "ALL", 850), K("corruption_cases", YEAR, "ALL", 0),
        K("board_members_total", YEAR, "ALL", 9), K("women_on_board", YEAR, "ALL", 2), K("independent_directors", YEAR, "ALL", 5),
        K("lost_time_injuries", YEAR, "ALL", 3), K("fatalities", YEAR, "ALL", 0), K("training_hours", YEAR, "ALL", 12400), K("revenue", YEAR, "ALL", 1250),
    ]
    # ---------------- questionnaire (deliberately different wording, odd columns) ----------------
    Q = [  # (ref, theme, text, expect)
     ("A.1", "Energy", "How much grid power did the whole organisation use in FY 2023-24? Please answer in MWh.", dict(status="answered", value=3700, tol=0.005)),
     ("A.2", "Water", "Report the total amount of water drawn from all sources during the year (kL).", dict(status="answered", value=23000)),
     ("A.3", "Emissions", "Provide your gross direct (Scope 1) greenhouse gas emissions for the reporting year.", dict(status="blocked_by_conflict")),
     ("A.4", "Emissions", "What are the Scope 2 emissions of the company on a location basis?", dict(status="calculated", value=2649.2, tol=0.001)),
     ("A.5", "Emissions", "Scope 2 emissions calculated with the market-based method", dict(status="calculated", value=2219.6, tol=0.001)),
     ("A.6", "Workforce", "What is the company's headcount at year end?", dict(status="answered", value=850)),
     ("A.7", "Workforce", "Number of women employed by the company", dict(status="answered", value=190)),
     ("A.8", "Board", "How many directors sit on the board?", dict(status="answered", value=9)),
     ("A.9", "Board", "Number of women directors on the board of the company", dict(status="answered", value=2)),
     ("A.10", "Safety", "Number of lost time injury cases recorded", dict(status="answered", value=3)),
     ("A.11", "Safety", "Number of work-related fatalities", dict(status="answered", value=0)),
     ("A.12", "Workforce", "Total hours of training provided to employees", dict(status="answered", value=12400)),
     ("A.13", "Finance", "What was the annual turnover of the company (INR crore)?", dict(status="answered", value=1250)),
     ("A.14", "Waste", "Total waste produced across the company in tonnes", dict(status="conflict_escalated")),
     ("A.15", "Waste", "Hazardous waste generated by the company in total", dict(status="conflict_escalated")),
     ("A.16", "Energy", "How much diesel was consumed at the Pune plant?", dict(status="conflict_escalated")),
     ("A.17", "Energy", "Diesel consumed at the Chennai Plant in kL", dict(status="answered", value=20)),
     ("A.18", "Energy", "Electricity consumption at the Pune Plant, in kWh", dict(status="answered", value=1200000)),
     ("A.19", "Emissions", "Emission intensity per rupee of turnover", dict(status="blocked_by_conflict")),
     ("A.20", "Emissions", "What is the GHG intensity per employee?", dict(status="blocked_by_conflict")),
     ("A.21", "Emissions", "Disclose Scope 3 emissions from your value chain", dict(status="blocked_by_conflict")),
     ("A.22", "Water", "Water withdrawal at the Chennai Plant in FY 2022-23 (kL)", dict(status="answered", value=7500)),
     ("A.23", "Workforce", "Total employees in FY 2022-23", dict(status="answered", value=800)),
     ("A.24", "Governance", "Number of confirmed corruption incidents during the year", dict(status="answered", value=0)),
     ("A.25", "Energy", "Renewable electricity consumed during the year (MWh)", dict(status="answered", value=600)),
     ("B.1", "Policy", "Does the company have a board-approved climate change policy?", dict(status="narrative_evidence", contains="Climate Change Policy")),
     ("B.2", "Social", "Describe the grievance redressal mechanism available to employees", dict(status="narrative_evidence", contains="grievance")),
     ("B.3", "Supply chain", "Is there a supplier code of conduct covering human rights?", dict(status="narrative_evidence", contains="supplier code of conduct")),
     ("C.1", "Energy", "How much natural gas was consumed in the year?", dict(status="not_disclosed")),
     ("C.2", "Biodiversity", "Describe the impact of operations on biodiversity in protected areas", dict(status="not_disclosed")),
     ("C.3", "Energy", "Total coal consumption of the company", dict(status="not_disclosed")),
    ]
    wbq = openpyxl.Workbook(); q = wbq.active; q.title = "Questionnaire"
    q.append(["Ref", "Theme", "Disclosure requested", "Response", "Evidence ref", "Reviewer notes"])
    for ref, th, text, exp in Q: q.append([ref, th, text, None, None, None])
    q.column_dimensions["C"].width = 90
    wbq.save(OUT / "Customer_ESG_Questionnaire.xlsx")
    gt = dict(company=CO, period=YEAR, metrics=mt, answers={ref: exp for ref, _, _, exp in Q},
              expected_conflicts=[["diesel_consumption", "Pune Plant"], ["waste_generated", "Pune Plant"], ["hazardous_waste", "ALL"]],
              note="Synthetic evidence pack generated by scripts/generate_samples.py. Figures are fictional.")
    (OUT / "ground_truth.json").write_text(json.dumps(gt, indent=1), encoding="utf-8")
    print("wrote", [p.name for p in OUT.iterdir()])

PARA = {  # paraphrase templates per metric for the stress test
 "electricity_consumption": ["How much grid power did the company use in FY 2023-24?", "Total electricity consumed during the year (MWh)", "Please state purchased electricity for FY 2023-24", "Electricity usage of the organisation, MWh", "Report power consumption for the reporting year"],
 "water_withdrawal": ["Total water drawn from all sources in the year (kL)", "What was the water withdrawal of the organisation for FY 2023-24?", "Freshwater withdrawal during the reporting year", "Quantity of water withdrawn, kL"],
 "employees_total": ["What is the headcount at year end?", "Total number of employees as of 31 March 2024", "How many people work for the company?"],
 "women_on_board": ["Number of women directors on the board", "How many female directors does the company have?"],
 "lost_time_injuries": ["Number of lost time injury cases recorded", "Report recordable lost time injuries for the year"],
 "revenue": ["What was the annual turnover of the company (INR crore)?", "Total revenue for FY 2023-24 in INR crore"],
 "hazardous_waste": ["Hazardous waste generated by the company in total", "Total hazardous waste produced during the year (tonnes)"],
 "fatalities": ["Number of work-related fatalities", "How many fatalities occurred at work?"],
}
NARR = ["Describe the grievance redressal mechanism available to employees", "Does the company have a board-approved climate change policy?",
        "Describe the impact of operations on biodiversity in protected areas", "Is there a supplier code of conduct covering human rights?",
        "Explain your approach to stakeholder engagement and community investment", "Describe the data privacy and cybersecurity controls in place"]

def stress(n):
    random.seed(7); rows, truth = [], {}
    keys = list(PARA)
    for i in range(n):
        ref = f"S{i+1:04d}"
        if i % 5 == 4:
            text = random.choice(NARR) + (f" (variant {i})" if i % 2 else "")
            truth[ref] = "narrative"
        else:
            k = keys[i % len(keys)]; text = random.choice(PARA[k]); truth[ref] = k
        rows.append((ref, "Stress", text))
    wb = openpyxl.Workbook(); ws = wb.active; ws.append(["Ref", "Theme", "Disclosure requested", "Response"])
    for r in rows: ws.append([*r, None])
    wb.save(OUT / f"Stress_Questionnaire_{n}.xlsx")
    (OUT / f"stress_truth_{n}.json").write_text(json.dumps(truth), encoding="utf-8")
    print("wrote stress questionnaire with", n, "questions")

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--stress", type=int, default=0); a = ap.parse_args()
    build()
    if a.stress: stress(a.stress)
