# ESG Sustainability Intelligence Platform

An autonomous multi-agent system that reads company evidence (PDF incl. scanned, Excel with merged/hidden/formula cells, Word, CSV, HTML, web pages),
auto-fills ESG questionnaires of any layout with a source reference for every answer, calculates Scope 1/2/3 and intensity KPIs deterministically,
detects conflicts instead of silently picking a value, separates a *missing disclosure* from a *non-compliance*, and records a full audit lineage.

## Tech stack
Python 3.10+ · FastAPI · SQLite · pypdf / openpyxl / python-docx / Tesseract (optional OCR) · scikit-learn (char-n-gram semantic) + own BM25 with reciprocal-rank fusion ·
Pydantic I/O schemas · vanilla HTML/JS dashboard (no build step) · optional Claude via the Anthropic API (works fully without a key) · pytest · Docker.

## The 12 agents (dynamic registry: `backend/app/registry.py`, schemas visible in the dashboard "Agents" tab)
| Agent | Role |
|---|---|
| orchestrator | runs the plan, dispatches by capability, retries with back-off, checkpoints, resumes after failure |
| planner | builds the plan from objective + available inputs (skips unneeded steps) |
| research | gap-driven: decides which web queries are worth running after extraction |
| web_search | executes queries (DuckDuckGo HTML, no key), records URL/snippet/timestamp |
| web_scraping | robots.txt, per-host rate limit, pagination, PDFs, optional JS rendering (Playwright) |
| document_extraction | universal extractor, normalises value/unit/year/facility/page-or-cell/basis/confidence |
| esg_mapping | semantic questionnaire mapping + answers with evidence, conflict escalation |
| rag | hybrid BM25 + semantic retrieval with period/facility/primary-secondary filters, duplicate-evidence detection |
| calculation | conflict detection + Scope 1, 2 (location & market), partial 3, intensity; versioned emission factors; Decimal math |
| compliance | BRSR / GRI / IFRS S1 / IFRS S2 / ESRS and GHG Protocol calculation-alignment mappings; unsupported narrative and partial scopes require manual review |
| verification | re-derives answers, recomputes calculations, checks citations exist, blocks conflicts presented as final |
| report_generation | HTML report + filled questionnaire (.xlsx) |

## Run locally on Windows with VS Code (step by step)
1. Install **Python 3.10+** from python.org (tick "Add Python to PATH") and **VS Code**.
2. Unzip the project, then in VS Code: **File → Open Folder** → `esg-platform`. Open a terminal: **Terminal → New Terminal** (PowerShell).
3. Run these commands one by one:
```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python scripts\generate_samples.py --stress 500
python run.py
```
If PowerShell blocks activation, run once: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.
4. Open **http://localhost:8000**. (Shortcut for later runs: double-click `run.bat`.)

### Demo in 3 minutes (uses the generated sample pack in `samples/`)
1. **Run** tab → *Create workflow* (company `Demo Industries Ltd`, period `FY 2023-24`).
2. Upload evidence: the PDF, XLSX and DOCX from `samples/`; upload `Customer_ESG_Questionnaire.xlsx` as the questionnaire → *Upload*.
3. For the failure-recovery demo choose agent `calculation`, "fails 3×", then *Start*. The workflow stops as **failed**; click *Resume after failure* and watch it complete without re-running finished steps.
4. **Questionnaire**: answers with sources; click *lineage* for question → task → source → evidence → calculation → approvals. Approve / reject / override (override needs a justification).
5. **Conflicts**: diesel at Pune (40 kL actual vs 55 kL estimated in a hidden sheet), waste at Pune (320 vs 320,000 t: suspected unit error), hazardous waste total vs facility sum. Scope 1 and intensity stay **blocked** until you pick evidence → *Run → Recompute from calculation*.
6. **Monitoring**: timeline, retries, errors, tool calls, LLM tokens/latency/cost. **Audit**: every event. **Report**: HTML + Excel.

### Optional settings (`.env`, copy from `.env.example`)
| Variable | Meaning |
|---|---|
| `ANTHROPIC_API_KEY` | enables LLM assistance (plan note, narrative answers grounded in retrieved text, executive summary). Empty = deterministic mode |
| `ESG_LLM_MODEL`, `LLM_PRICE_IN/OUT` | model name and USD per million tokens for cost tracking |
| `ESG_MAX_RETRIES` | retries per agent step (default 2) |
| `WEB_RATE_LIMIT_SECONDS` | minimum gap per host (default 2) |
| `PORT`, `ESG_DATA_DIR`, `ESG_DB_PATH` | server port, persistent storage folder, and optional SQLite path |

OCR for scanned PDFs/images is optional: install [Tesseract](https://github.com/UB-Mannheim/tesseract/wiki) and `pip install pytesseract`. Without it, scanned pages are flagged in the document notes rather than silently skipped.
Web research is off by default (tick *Gap-driven web research* on the Run tab; needs internet). For JavaScript pages: `pip install playwright` then `playwright install chromium`, and set `render_js` in the workflow config.

## Tests, accuracy and stress results
```powershell
python -m pytest -q                       # engine, pipeline, API, local web, and optional OCR regressions
python scripts\evaluate.py --stress 500   # writes docs\accuracy_report.json
```
**Dataset:** a *synthetic* evidence pack for a fictional company (`scripts/generate_samples.py`): PDF report, Excel workbook (merged cells, hidden sheet, formulas, mixed units), Word file, and a 31-question questionnaire with different wording and odd column names, plus planted traps (unit error, actual vs estimated, boundary mismatch, duplicate evidence). Ground truth is in `samples/ground_truth.json`.

| Metric | Result (this run) |
|---|---|
| Extraction accuracy (recall / precision) | 100% / 100% (43 of 43 expected records) |
| Auto-fill accuracy | 100% (31 / 31; conflicted questions counted correct only if withheld and escalated) |
| Evidence coverage | 100% (28/28 non-empty answers cite a source) · 100% of extracted metrics have a page/cell reference |
| Validation pass rate | 100% (177 checks) |
| Conflict detection | 3/3 planted conflicts found |
| Failure recovery / retry / conflict-resolve-and-recompute | all pass |
| Stress test | 500-question questionnaire in about 1.3 s (~380 questions/s), mapping accuracy 100% |

**Please read these honestly:** the sample pack was written alongside the system, so these scores show the pipeline behaves correctly on the cases it was designed and tuned for. They are **not** a claim of accuracy on arbitrary real-world reports. Real BRSR/sustainability PDFs will expose gaps (complex table layouts, unusual terms), which is exactly why unmatched questions come back as `not_disclosed` or low-confidence rather than guessed.
To evaluate on real public documents, put them in `samples/real/`, upload them, and review in the dashboard (the metric catalog `backend/app/data/metrics.json` is editable: add synonyms).

## Data and compliance caveats
* Emission factors in `backend/app/data/emission_factors.json` are approximate public defaults with version/source fields; the India grid factor is a placeholder default. **Add the correct version for your reporting year** before regulatory use (`POST /api/emission-factors`; versions are immutable and every calculation records the version it used).
* The framework mapping (`frameworks.json`) is an indicative, editable configuration, not legal advice.

## Project layout
```
backend/app/  main.py (API) · registry.py · db.py · llm.py · agents/ (12 agents) · engines/ (extraction, rag, conflicts, calculation, compliance, units, web) · data/ (metrics, emission factors, frameworks)
frontend/     index.html (dashboard)        database/schema.sql        docs/architecture.md, accuracy_report.json
scripts/      generate_samples.py, evaluate.py, pipeline.py            tests/       pytest suite
Dockerfile · render.yaml · run.bat · run.py · requirements.txt · .env.example
```
## Deploy locally with Docker
```powershell
docker build -t esg-platform .
docker volume create esgdata
docker run --name esg-platform -p 8000:8000 -v esgdata:/data --env-file .env esg-platform
```
Create `.env` from `.env.example` before the Docker run command; leave `ANTHROPIC_API_KEY` blank to use deterministic fallbacks. The `.dockerignore` excludes `.env` and local storage from the image. Keep the named Docker volume to preserve SQLite, uploads, and reports across container replacement. Check `http://localhost:8000/api/health` and `http://localhost:8000/docs` after startup.

## Deploy to Render
1. Push this repository to a private or public Git repository and create a Render account.
2. In Render, choose **New → Blueprint**, connect the repository, and apply the included `render.yaml`.
3. Enter `ANTHROPIC_API_KEY` as a secret in the Render environment settings if LLM-assisted narrative and summary features are needed. Do not commit the key or place it in `render.yaml`.
4. The blueprint uses one `starter` web instance and a 10 GB persistent disk mounted at `/data`; `ESG_DATA_DIR` and `ESG_DB_PATH` point uploads, reports, and SQLite to that disk. The free instance tier is not suitable because it has no persistent disk. Keep one instance while using SQLite; use a managed production database and shared object storage before scaling horizontally.
5. Wait for the Docker build and health check at `/api/health` to pass, then open the Render service URL. Verify `/`, `/docs`, and a test workflow before uploading production evidence.

Render is not deployed by building this repository locally. A public deployment requires the user's own Render account and cloud resources. For another platform, configure `PORT`, set both data paths to persistent storage, preserve one instance while SQLite is in use, and route the frontend and `/api` on the same origin (the bundled UI uses same-origin API requests).

## API (interactive docs at `/docs`)
`POST /api/workflows` · `POST /api/workflows/{id}/documents` · `POST /start` · `POST /resume[?from_step=]` · `GET /questions|calculations|conflicts|compliance|monitoring|audit|tasks` · `GET /lineage/{qid}` · `POST /questions/{qid}/approval` · `POST /conflicts/{cid}/resolve` · `GET/POST /api/emission-factors` · `GET /api/agents`
