import json, re
from ..config import DATA_FILES
METRICS = json.loads((DATA_FILES / "metrics.json").read_text(encoding="utf-8"))
FRAMEWORKS = json.loads((DATA_FILES / "frameworks.json").read_text(encoding="utf-8"))
EF_SEED = json.loads((DATA_FILES / "emission_factors.json").read_text(encoding="utf-8"))

def norm_facility(f):
    if not f:
        return "ALL"
    f = re.sub(r"\s+", " ", str(f)).strip()
    if f.lower() in ("all", "total", "consolidated", "group", "company", "company-wide", "company wide", "overall", "corporate", "n/a", ""):
        return "ALL"
    return f.title()

_YR = re.compile(r"(?:FY|F\.Y\.?|year|period)?\s*'?((?:19|20)\d{2})\s*[-–/]\s*((?:19|20)?\d{2})\b|\bFY\s*'?((?:19|20)?\d{2})\b|\b((?:19|20)\d{2})\b", re.I)

def find_years(text):
    """Return list of normalised years found, in order. 'FY 2023-24' -> '2023-24'; 'FY2024' -> 'FY2024'; '2023' -> '2023'."""
    out = []
    for m in _YR.finditer(text or ""):
        if m.group(1):
            a, b = m.group(1), m.group(2)
            out.append(f"{a}-{b[-2:]}")
        elif m.group(3):
            y = m.group(3)
            out.append("FY" + (y if len(y) == 4 else "20" + y))
        elif m.group(4):
            out.append(m.group(4))
    return out

def strip_years(text):
    return _YR.sub(" ", text or "")
