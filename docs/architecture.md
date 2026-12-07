# Architecture

```mermaid
flowchart LR
  UI["Dashboard (HTML/JS)"] -->|REST + polling| API[FastAPI]
  API --> ORC[Orchestrator agent]
  ORC -->|asks| PLN[Planner]
  ORC -->|dispatch by capability| REG[(Agent registry)]
  REG --> RES[Research] --> WS[Web Search] --> WSC[Web Scraping]
  REG --> EXT[Document Extraction]
  REG --> RAG["RAG: BM25 + semantic + RRF"]
  REG --> CAL[Calculation + Conflict engine]
  REG --> MAP[ESG Mapping]
  REG --> CMP[Compliance]
  REG --> VER[Verification]
  REG --> REP[Report Generation]
  ORC --> DB[("SQLite: tasks, evidence, answers, audit, llm/tool calls")]
```

## Workflow (the Planner builds it dynamically)
`extract_uploaded -> [research -> web_search -> web_scrape -> extract_web] -> index -> calculate -> map -> comply -> verify -> report`

* Web steps appear only if web research is enabled; research queries are driven by the metric gaps left after extraction.
* Every step is a row in `tasks` (attempts, latency, error). Failed steps are retried with back-off; when retries run out the workflow stops as `failed`,
  and `POST /resume` continues from the failed step without re-running completed ones (the database is the checkpoint).
* `POST /resume?from_step=calculate` recomputes downstream steps after a conflict is resolved; approvals and resolutions are preserved.

## Trust model
| Concern | Mechanism |
|---|---|
| Scattered evidence | Universal extractor + semantic mapper (no dependence on column names or exact wording) |
| Untrustworthy numbers | Unit normalisation, versioned emission-factor register, Decimal math, no LLM arithmetic, verifier recomputes everything |
| Blind compliance | applicability -> materiality -> evidence -> rules; `missing_disclosure` is never `non_compliant` |
| Silent choices | Conflict engine clusters values per metric/year/facility after normalisation, withholds the answer and blocks dependent calculations until a human resolves it |
| Fake independence | Identical evidence in two files counts once (`independent_sources`); near-duplicate chunks are excluded from retrieval |
| Traceability | `GET /lineage/{qid}`: question -> agent task -> source -> evidence -> calculation/EF version -> approvals; `audit` table records every event |

Database: `database/schema.sql` (SQLite).
