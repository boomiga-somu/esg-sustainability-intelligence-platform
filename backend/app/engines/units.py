"""Unit normalisation. Every metric dimension has one canonical unit."""
import re
CANON = {"energy": "kWh", "volume_liquid": "L", "volume_gas": "m3", "volume_water": "kL", "mass": "t",
         "emissions": "tCO2e", "distance": "km", "currency": "INR crore", "count": "count", "hours": "hours"}
# unit token (lowercase) -> (dimension, factor to canonical)
_U = {}
def _add(dim, table):
    for k, f in table.items():
        _U.setdefault(k, {})[dim] = f
_add("energy", {"kwh": 1, "mwh": 1e3, "gwh": 1e6, "gj": 277.7778, "mj": 0.2777778, "tj": 277777.8})
_add("volume_liquid", {"l": 1, "litre": 1, "litres": 1, "liter": 1, "liters": 1, "kl": 1e3, "kilolitre": 1e3, "kilolitres": 1e3, "m3": 1e3})
_add("volume_gas", {"m3": 1, "scm": 1, "nm3": 1, "sm3": 1, "kscm": 1e3, "mscm": 1e6})
_add("volume_water", {"kl": 1, "kilolitre": 1, "kilolitres": 1, "m3": 1, "ml_mega": 1e3, "l": 1e-3, "litre": 1e-3, "litres": 1e-3, "cubic metres": 1, "cubic meters": 1})
_add("mass", {"t": 1, "tonne": 1, "tonnes": 1, "tons": 1, "ton": 1, "mt": 1, "kg": 1e-3, "kgs": 1e-3, "kilogram": 1e-3, "kilograms": 1e-3, "kt": 1e3})
_add("emissions", {"tco2e": 1, "tco2": 1, "tonnes co2e": 1, "tonnes of co2e": 1, "tonnes co2": 1, "tco2-e": 1, "mtco2e": 1e6,
                   "ktco2e": 1e3, "kgco2e": 1e-3, "kg co2e": 1e-3, "tonnes of co2 equivalent": 1, "tco2 eq": 1, "t co2e": 1})
_add("distance", {"km": 1, "kms": 1, "kilometres": 1, "kilometers": 1, "miles": 1.609344, "mi": 1.609344})
_add("currency", {"inr crore": 1, "crore": 1, "cr": 1, "crores": 1, "inr cr": 1, "₹ crore": 1, "rs crore": 1, "inr lakh": 0.01, "lakh": 0.01,
                  "inr million": 0.1, "million inr": 0.1, "inr mn": 0.1, "inr": 1e-7, "rs": 1e-7})
_add("count", {"count": 1, "nos": 1, "no.": 1, "number": 1, "persons": 1, "employees": 1, "people": 1, "cases": 1, "incidents": 1, "": 1})
_add("hours", {"hours": 1, "hrs": 1, "hour": 1, "hr": 1, "hours/year": 1})

UNIT_RE = re.compile(r"(?i)(?<![A-Za-z])(inr\s*(?:crore|cr|lakh|million|mn)|₹\s*crore|rs\.?\s*crore|million\s*inr|kg\s*co2e|t\s*co2e|tonnes?\s*of\s*co2\s*equivalent|tonnes?\s*of\s*co2e|tonnes?\s*co2e?|"
                     r"mtco2e|ktco2e|tco2-?e|tco2\s*eq|tco2|cubic\s*met(?:re|er)s|kilolit(?:re|er)s?|megalit(?:re|er)s?|kwh|mwh|gwh|tj|gj|mj|kscm|mscm|scm|nm3|sm3|m3|m³|kl|ml|lakh|crores?|"
                     r"litres?|liters?|l|tonnes?|tons?|kgs?|kg|mt|kt|km|miles|hours/year|hours|hrs?|persons|employees|cases|incidents|nos\.?|people|inr)\b")

def canon_token(tok, dim=None):
    t = re.sub(r"\s+", " ", tok.strip().lower().replace("m³", "m3").replace("₹", "inr"))
    t = t.replace("tonnes of co2 equivalent", "tonnes of co2e")
    if tok.strip() == "ML" or t.startswith("megalit"):
        return "ml_mega"
    if t in ("tonnes co2e", "tonne co2e", "tonnes co2", "tonne co2"):
        return "tonnes co2e"
    if t.startswith("cubic"):
        return "cubic metres"
    if t.startswith("kilolit"):
        return "kl"
    return t

def convert(value, unit, dimension):
    """Return (norm_value, norm_unit) or (None, reason)."""
    if value is None:
        return None, "no_value"
    canon = CANON[dimension]
    if dimension == "count":
        return float(value), canon
    if not unit:
        return None, "unit_missing"
    tok = canon_token(unit, dimension)
    f = _U.get(tok, {}).get(dimension)
    if f is None:
        return None, f"unit_incompatible:{unit}"
    return float(value) * f, canon

def find_unit(text, dimension):
    """Find the first plausible unit token in text for the dimension; returns raw token or None."""
    for m in UNIT_RE.finditer(text):
        tok = m.group(1)
        if tok == "ml" and dimension != "volume_water":
            continue
        c = canon_token(tok, dimension)
        if _U.get(c, {}).get(dimension) is not None:
            return tok
    return None

def from_canonical(value, unit, dimension):
    """Convert a canonical value into a requested unit; returns None if incompatible."""
    if dimension == "count" or not unit:
        return None
    f = _U.get(canon_token(unit, dimension), {}).get(dimension)
    return None if not f else value / f
