"""Universal document extraction: PDF (digital + OCR), Excel (merged cells, hidden sheets, formulas), Word, CSV, HTML/text, images.
Every metric is normalised with value, unit, year, facility, page/cell reference and confidence."""
import re, csv, io, hashlib, pathlib
from . import units as U
from .catalog import METRICS, norm_facility, find_years, strip_years

NUM_RE = re.compile(r"(?<![\w.])-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?<![\w.])-?\d+(?:\.\d+)?")
ESTIMATE_RE = re.compile(r"(?i)\b(estimated|estimate|approx\w*|assumed|projected|extrapolated|proxy)\b")
ACTUAL_RE = re.compile(r"(?i)\b(actual|measured|metered|invoice[sd]?|audited|reported|verified)\b")
GENERIC_SHEETS = re.compile(r"(?i)^(sheet\d*|summary|data|energy|water|emissions?|waste|social|governance|overview|index|notes?|hr|ghg|esg|environment)$")
FAC_SHEET = re.compile(r"(?i)(plant|site|facility|factory|office|warehouse|unit)\b")
FAC_LINE = re.compile(r"(?i)^\s*(?:facility|plant|site|location|unit|factory)\s*[:\-]\s*(.+?)\s*$")
FACTOR_CONTEXT = re.compile(r"(?i)\b(?:emission|emissions|grid|residual|conversion)\s+factor\b|\b(?:electricity|grid electricity)\b.{0,35}\b(?:emission\s+)?factor\b|\bkg\s*co2e?\s*(?:/|per)\s*kwh\b")
EXAMPLE_CONTEXT = re.compile(r"(?i)\b(?:expected|illustrative|synthetic data|test data|test only|worked example|arithmetic)\b")

_SYN = []
for k, v in METRICS.items():
    for s in v["synonyms"]:
        _SYN.append((k, s.lower(), re.compile(r"(?<![a-z0-9])" + re.escape(s.lower()) + r"(?![a-z0-9])")))

def match_metric(text, context=""):
    """Return (key, start, end) of the best synonym match in text or None. Earliest start wins, then longest."""
    t = (text or "").lower().replace("\u00a0", " ")
    full_context = f"{text or ''} {context or ''}"
    if FACTOR_CONTEXT.search(full_context) or EXAMPLE_CONTEXT.search(full_context):
        return None
    best = None
    for k, s, rx in _SYN:
        if k == "hazardous_waste" and re.search(r"(?i)\bnon[-\s]?hazardous\b", t):
            continue
        m = rx.search(t)
        if m:
            cand = (m.start(), -(m.end() - m.start()), k, m.end())
            if best is None or cand < best:
                best = cand
    return (best[2], best[0], best[3]) if best else None

def parse_number(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "")
    if re.fullmatch(r"-?\d+(\.\d+)?", s):
        return float(s)
    return None

# ---------------------------------------------------------------- readers
def _ocr_image(img):
    try:
        import pytesseract
        return pytesseract.image_to_string(img)
    except Exception:
        return None

def read_pdf(path, tool):
    from pypdf import PdfReader
    r = PdfReader(str(path))
    lines, notes = [], []
    with tool("pypdf.extract_text"):
        for i, page in enumerate(r.pages, 1):
            txt = page.extract_text() or ""
            ocr = False
            if len(txt.strip()) < 20:
                with tool("ocr.tesseract"):
                    got = ""
                    try:
                        for im in page.images:
                            from PIL import Image
                            o = _ocr_image(Image.open(io.BytesIO(im.data)))
                            if o is None:
                                notes.append("ocr_unavailable (install Tesseract + pytesseract for scanned pages)")
                                break
                            got += o + "\n"
                    except Exception as e:
                        notes.append(f"ocr_failed:{e}")
                    if got.strip():
                        txt, ocr = got, True
            for ln in txt.splitlines():
                if ln.strip():
                    lines.append((f"p.{i}", ln.strip(), ocr))
    return {"blocks": [{"type": "text", "lines": lines}], "pages": len(r.pages), "notes": sorted(set(notes))}

def read_docx(path, tool):
    import docx
    d = docx.Document(str(path))
    blocks, lines = [], []
    with tool("python-docx.read"):
        for i, p in enumerate(d.paragraphs, 1):
            if p.text.strip():
                lines.append((f"para {i}", p.text.strip(), False))
        blocks.append({"type": "text", "lines": lines})
        for ti, t in enumerate(d.tables, 1):
            rows = []
            for ri, row in enumerate(t.rows, 1):
                cells, seen = [], set()
                for c in row.cells:  # merged cells repeat the same object
                    cells.append(c.text.strip() if id(c._tc) not in seen else c.text.strip())
                    seen.add(id(c._tc))
                rows.append((ri, cells, set()))
            blocks.append({"type": "table", "name": f"Table {ti}", "hidden": False, "rows": rows,
                           "cell_loc": (lambda ti: lambda r, c: f"Table {ti}!{_col(c + 1)}{r}")(ti), "sheet_fac": None})
    return {"blocks": blocks, "pages": 1, "notes": []}

def _col(n):
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s

def _colnum(s):
    n = 0
    for ch in s:
        n = n * 26 + ord(ch) - 64
    return n

def read_xlsx(path, tool):
    import openpyxl
    blocks, notes = [], []
    with tool("openpyxl.load"):
        wb_f = openpyxl.load_workbook(str(path), data_only=False)
        wb_v = openpyxl.load_workbook(str(path), data_only=True)
    merged_by_sheet, formulas_by_sheet = {}, {ws.title: set() for ws in wb_f.worksheets}
    for sheet in wb_f.worksheets:
        merged = {}
        for rng in sheet.merged_cells.ranges:
            tl = sheet.cell(rng.min_row, rng.min_col).value
            for r in range(rng.min_row, rng.max_row + 1):
                for c in range(rng.min_col, rng.max_col + 1):
                    merged[(r, c)] = tl
        merged_by_sheet[sheet.title] = merged
    for ws in wb_f.worksheets:
        wv = wb_v[ws.title]
        hidden = ws.sheet_state != "visible"
        if hidden:
            notes.append(f"hidden_sheet:{ws.title}")
        def val(r, c, depth=0, sheet_name=ws.title):
            target_ws, target_wv = wb_f[sheet_name], wb_v[sheet_name]
            merged = merged_by_sheet[sheet_name]
            if (r, c) in merged:
                return merged[(r, c)]
            v = target_wv.cell(r, c).value
            f = target_ws.cell(r, c).value
            if v is None and isinstance(f, str) and f.startswith("="):
                if depth > 6:
                    return None
                ev = _eval_formula(f, lambda rr, cc, target: parse_number(val(rr, cc, depth + 1, target)), sheet_name)
                if ev is not None:
                    formulas_by_sheet[sheet_name].add((r, c))
                else:
                    note = f"formula_unevaluated:Sheet '{sheet_name}'!{_col(c)}{r}"
                    if note not in notes:
                        notes.append(note)
                return ev
            if isinstance(f, str) and f.startswith("=") and v is not None:
                formulas_by_sheet[sheet_name].add((r, c))
            return v
        rows = []
        for r in range(1, ws.max_row + 1):
            cells = [val(r, c) for c in range(1, ws.max_column + 1)]
            if any(x not in (None, "") for x in cells):
                flags = set()
                if ws.row_dimensions[r].hidden:
                    flags.add("hidden_row")
                if any((r, c) in formulas_by_sheet[ws.title] for c in range(1, ws.max_column + 1)):
                    flags.add("formula")
                rows.append((r, cells, flags))
        sheet_fac = None
        if FAC_SHEET.search(ws.title) and not GENERIC_SHEETS.match(ws.title):
            sheet_fac = re.sub(r"(?i)^(plant|site|facility)\s*[-:_]\s*", "", ws.title).replace("_", " ")
        title = ws.title
        blocks.append({"type": "table", "name": title + (" (hidden)" if hidden else ""), "hidden": hidden, "rows": rows,
                       "cell_loc": (lambda t: lambda r, c: f"Sheet '{t}'!{_col(c + 1)}{r}")(title + (" (hidden)" if hidden else "")),
                       "sheet_fac": sheet_fac})
    return {"blocks": blocks, "pages": len(wb_f.worksheets), "notes": notes}

_REF = re.compile(r"(?:(?:'(?P<quoted>(?:[^']|'')+)'|(?P<plain>[A-Za-z_][A-Za-z0-9_ ]*))!)?\$?(?P<col>[A-Z]{1,3})\$?(?P<row>\d+)")
def _eval_formula(f, getter, sheet):
    expr = f[1:]
    def sum_rng(m):
        a, b = m.group(3), m.group(4)
        ma, mb = re.match(r"([A-Z]+)(\d+)", a.replace("$", "")), re.match(r"([A-Z]+)(\d+)", b.replace("$", ""))
        target = (m.group(1) or m.group(2) or sheet).replace("''", "'")
        tot = 0.0
        for r in range(int(ma.group(2)), int(mb.group(2)) + 1):
            for c in range(_colnum(ma.group(1)), _colnum(mb.group(1)) + 1):
                v = getter(r, c, target)
                tot += v or 0
        return repr(tot)
    expr = re.sub(r"(?i)SUM\(\s*(?:(?:'((?:[^']|'')+)'|([A-Za-z_][A-Za-z0-9_ ]*))!)?\$?([A-Z]+\$?\d+)\s*:\s*\$?([A-Z]+\$?\d+)\s*\)", sum_rng, expr)
    def ref(m):
        target = (m.group("quoted") or m.group("plain") or sheet).replace("''", "'")
        v = getter(int(m.group("row")), _colnum(m.group("col")), target)
        return repr(v) if v is not None else "None"
    expr = _REF.sub(ref, expr)
    if "None" in expr or not re.fullmatch(r"[0-9+\-*/(). eE]+", expr):
        return None
    try:
        return float(eval(expr, {"__builtins__": {}}, {}))
    except Exception:
        return None

def read_csv(path, tool):
    with tool("csv.read"):
        txt = pathlib.Path(path).read_text(encoding="utf-8-sig", errors="ignore")
        rows = [(i, [c.strip() for c in r], set()) for i, r in enumerate(csv.reader(io.StringIO(txt)), 1) if any(c.strip() for c in r)]
    return {"blocks": [{"type": "table", "name": "csv", "hidden": False, "rows": rows,
                        "cell_loc": lambda r, c: f"row {r}", "sheet_fac": None}], "pages": 1, "notes": []}

def read_text(path, tool, html=False):
    with tool("text.read"):
        raw = pathlib.Path(path).read_text(encoding="utf-8", errors="ignore")
        if html:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(raw, "html.parser")
            for t in soup(["script", "style", "noscript"]):
                t.decompose()
            raw = soup.get_text("\n")
    lines = [(f"line {i}", l.strip(), False) for i, l in enumerate(raw.splitlines(), 1) if l.strip()]
    return {"blocks": [{"type": "text", "lines": lines}], "pages": 1, "notes": []}

def read_image(path, tool):
    from PIL import Image
    with tool("ocr.tesseract"):
        t = _ocr_image(Image.open(path))
    if t is None:
        return {"blocks": [], "pages": 1, "notes": ["ocr_unavailable (install Tesseract + pytesseract)"]}
    return {"blocks": [{"type": "text", "lines": [("image", l.strip(), True) for l in t.splitlines() if l.strip()]}], "pages": 1, "notes": []}

def read_document(path, tool):
    ext = pathlib.Path(path).suffix.lower()
    if ext == ".pdf": return "pdf", read_pdf(path, tool)
    if ext in (".docx",): return "docx", read_docx(path, tool)
    if ext in (".xlsx", ".xlsm"): return "xlsx", read_xlsx(path, tool)
    if ext in (".csv",): return "csv", read_csv(path, tool)
    if ext in (".html", ".htm"): return "html", read_text(path, tool, html=True)
    if ext in (".png", ".jpg", ".jpeg", ".tif", ".tiff"): return "image", read_image(path, tool)
    return "text", read_text(path, tool)

# ---------------------------------------------------------------- metric extraction
HDR = {
 "metric": ("metric", "indicator", "parameter", "particulars", "description", "item", "kpi", "disclosure", "topic"),
 "unit": ("unit", "uom", "units"),
 "facility": ("facility", "plant", "site", "location", "entity", "business unit", "factory"),
 "year": ("year", "period", "fy", "reporting period", "reporting year"),
 "value": ("value", "amount", "quantity", "data", "reported", "current"),
 "basis": ("basis", "data type", "actual/estimated", "actual / estimated", "type", "nature"),
}
YEAR_CELL = re.compile(r"(?i)^\s*(?:FY|F\.Y\.?)?\s*'?(?:19|20)\d{2}(?:\s*[-–/]\s*(?:19|20)?\d{2})?\s*$")

def _role(cell):
    t = str(cell or "").strip().lower()
    if not t:
        return None
    if YEAR_CELL.match(t):
        return "yearcol"
    for r, words in HDR.items():
        if t in words or any(t == w + "s" for w in words):
            return r
    return None

def _rec(key, value, unit, year, facility, loc, conf, basis, raw, flags):
    dim = METRICS[key]["dimension"]
    nv, nu = U.convert(value, unit, dim)
    fl = list(flags)
    if nv is None:
        fl.append(nu)
        conf = min(conf, 0.3)
    return dict(key=key, label=METRICS[key]["label"], value=value, unit=unit or ("count" if dim == "count" else None),
                norm_value=nv, norm_unit=nu if nv is not None else None, year=year, facility=norm_facility(facility),
                location=loc, confidence=round(conf, 2), basis=basis, raw=raw[:300], flags=fl)

def _basis(text):
    if ESTIMATE_RE.search(text or ""): return "estimated"
    if ACTUAL_RE.search(text or ""): return "actual"
    return "unknown"

def extract_table(block, default_year):
    rows = block["rows"]
    recs = []
    hdr_i, roles = None, None
    for i, (rn, cells, fl) in enumerate(rows[:20]):
        rr = [_role(c) for c in cells]
        yc = sum(1 for x in rr if x == "yearcol")
        other = sum(1 for x in rr if x and x != "yearcol")
        if (rr.count("metric") and (other >= 2 or yc >= 1)) or other >= 3:
            hdr_i, roles = i, rr
            break
    hidden = block["hidden"]
    base_flags = ["hidden_sheet"] if hidden else []
    fac_ctx = block.get("sheet_fac")
    yr_ctx = default_year
    for idx, (rn, cells, fl) in enumerate(rows):
        flags = list(base_flags) + (["formula_evaluated"] if "formula" in fl else []) + (["hidden_row"] if "hidden_row" in fl else [])
        textcells = [str(c) for c in cells if c not in (None, "")]
        rowtext = " | ".join(textcells)
        # facility section rows (single non-empty cell)
        if len(textcells) == 1:
            m = FAC_LINE.match(textcells[0])
            if m:
                fac_ctx = m.group(1); continue
            ys = find_years(textcells[0])
            if ys and not match_metric(textcells[0]):
                yr_ctx = ys[0]; continue
        if hdr_i is not None and idx <= hdr_i:
            continue
        pen = 0.0 if not (hidden or "hidden_row" in fl) else 0.1
        base = 0.92 - pen - (0.1 if "formula" in fl else 0)
        if hdr_i is not None:
            def g(role):
                for ci, r in enumerate(roles):
                    if r == role and ci < len(cells):
                        return ci, cells[ci]
                return None, None
            mi, mlabel = g("metric")
            if mlabel is None:
                mi = 0; mlabel = cells[0] if cells else None
            mm = match_metric(str(mlabel), rowtext) if mlabel else None
            if not mm:
                continue
            key = mm[0]
            dim = METRICS[key]["dimension"]
            _, ucell = g("unit")
            unit = str(ucell).strip() if ucell not in (None, "") else U.find_unit(str(mlabel), dim)
            _, fcell = g("facility")
            fac = fcell if fcell not in (None, "") else fac_ctx
            _, bcell = g("basis")
            basis = _basis(str(bcell)) if bcell else _basis(rowtext)
            _, ycell = g("year")
            yrs = find_years(str(ycell)) if ycell else []
            ycols = [(ci, find_years(str(cells_h))[0]) for ci, cells_h in enumerate(rows[hdr_i][1]) if roles[ci] == "yearcol" and find_years(str(cells_h))]
            if ycols:
                for ci, yv in ycols:
                    if ci < len(cells):
                        v = parse_number(cells[ci])
                        if v is not None:
                            recs.append(_rec(key, v, unit, yv, fac, block["cell_loc"](rn, ci), base, basis, rowtext, flags))
            else:
                vi, vcell = g("value")
                if vcell is None:  # first numeric cell after metric
                    for ci in range((mi or 0) + 1, len(cells)):
                        if parse_number(cells[ci]) is not None and roles[ci] not in ("year", "unit"):
                            vi, vcell = ci, cells[ci]; break
                v = parse_number(vcell)
                if v is not None:
                    recs.append(_rec(key, v, unit, (yrs[0] if yrs else yr_ctx), fac, block["cell_loc"](rn, vi), base, basis, rowtext, flags))
        else:
            recs.extend(extract_line(rowtext, block["cell_loc"](rn, 0), {"year": yr_ctx, "facility": fac_ctx, "ycols": []}, False)[0])
    return recs

def extract_line(text, loc, ctx, ocr):
    """Free-text line extraction. ctx: dict(year, facility, ycols). Returns (records, updated_ctx)."""
    recs = []
    mm = match_metric(text)
    fm = FAC_LINE.match(text)
    if fm and not mm:
        ctx["facility"] = fm.group(1); return recs, ctx
    yrs = find_years(text)
    if not mm:
        if yrs and re.search(r"(?i)(reporting|period|fy|financial year|year ended|data for)", text):
            if len(yrs) >= 2 and len(strip_years(text).strip()) < 25:
                ctx["ycols"] = yrs
            else:
                ctx["year"] = yrs[0]; ctx["ycols"] = []
        return recs, ctx
    key, s, e = mm
    dim = METRICS[key]["dimension"]
    tail = text[e:]
    tail_noyr = strip_years(tail)
    unit = U.find_unit(tail_noyr, dim) or U.find_unit(text[:s + (e - s)], dim)
    nums = [parse_number(n) for n in NUM_RE.findall(tail_noyr)]
    nums = [n for n in nums if n is not None]
    if not nums:
        return recs, ctx
    conf = 0.82 - (0.2 if ocr else 0)
    basis = _basis(text)
    flags = ["ocr"] if ocr else []
    fac = ctx.get("facility")
    ycols = ctx.get("ycols") or []
    if len(yrs) == 0 and len(ycols) >= 2 and len(nums) >= len(ycols):
        for yv, n in zip(ycols, nums[:len(ycols)]):
            recs.append(_rec(key, n, unit, yv, fac, loc, conf, basis, text, flags))
    else:
        y = yrs[0] if yrs else ctx.get("year")
        if len(yrs) >= 2 and len(nums) >= len(yrs):
            for yv, n in zip(yrs, nums):
                recs.append(_rec(key, n, unit, yv, fac, loc, conf, basis, text, flags))
        else:
            recs.append(_rec(key, nums[0], unit, y, fac, loc, conf, basis, text, flags))
    return recs, ctx

def extract_text_block(block, default_year):
    recs, chunks = [], []
    ctx = {"year": default_year, "facility": None, "ycols": []}
    buf, buf_loc = [], None
    for loc, text, ocr in block["lines"]:
        r, ctx = extract_line(text, loc, ctx, ocr)
        recs.extend(r)
        if buf_loc is None:
            buf_loc = loc
        buf.append(text)
        if sum(len(b) for b in buf) > 450:
            chunks.append(_chunk(buf, buf_loc, ctx)); buf, buf_loc = [], None
    if buf:
        chunks.append(_chunk(buf, buf_loc, ctx))
    return recs, chunks

def _chunk(buf, loc, ctx):
    return dict(text=" ".join(buf), location=loc, year=ctx.get("year"), facility=norm_facility(ctx.get("facility")))

def table_chunks(block, default_year):
    chunks, buf, loc0 = [], [], None
    for rn, cells, fl in block["rows"]:
        line = " | ".join(str(c) for c in cells if c not in (None, ""))
        if not line:
            continue
        if loc0 is None: loc0 = block["cell_loc"](rn, 0)
        buf.append(line)
        if sum(len(b) for b in buf) > 450:
            chunks.append(dict(text=" ; ".join(buf), location=loc0, year=(find_years(" ".join(buf)) or [default_year])[0], facility=norm_facility(block.get("sheet_fac"))))
            buf, loc0 = [], None
    if buf:
        chunks.append(dict(text=" ; ".join(buf), location=loc0, year=(find_years(" ".join(buf)) or [default_year])[0], facility=norm_facility(block.get("sheet_fac"))))
    return chunks

def extract_all(content, default_year=None):
    recs, chunks = [], []
    for b in content["blocks"]:
        if b["type"] == "text":
            r, c = extract_text_block(b, default_year)
        else:
            r, c = extract_table(b, default_year), table_chunks(b, default_year)
        recs.extend(r); chunks.extend(c)
    return recs, chunks

def text_hash(t):
    return hashlib.sha1(re.sub(r"\W+", " ", t.lower()).strip().encode()).hexdigest()

def file_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()
