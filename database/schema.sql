-- ESG Sustainability Intelligence Platform: SQLite schema
CREATE TABLE IF NOT EXISTS workflows(
  id TEXT PRIMARY KEY, objective TEXT, company TEXT, period TEXT, status TEXT,
  config TEXT, plan TEXT, current_agent TEXT, error TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS documents(
  id TEXT PRIMARY KEY, workflow_id TEXT, filename TEXT, path TEXT, role TEXT DEFAULT 'evidence',
  kind TEXT, source_class TEXT DEFAULT 'primary', url TEXT, retrieved_at TEXT, content_hash TEXT,
  pages INTEGER, status TEXT DEFAULT 'pending', notes TEXT, duplicate_of TEXT, uploaded_at TEXT);
CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT, step TEXT, agent TEXT, status TEXT,
  input TEXT, output TEXT, error TEXT, attempts INTEGER DEFAULT 0, started_at TEXT, finished_at TEXT, latency_ms REAL);
CREATE TABLE IF NOT EXISTS metrics(
  id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT, document_id TEXT, key TEXT, label TEXT,
  value REAL, unit TEXT, norm_value REAL, norm_unit TEXT, year TEXT, facility TEXT DEFAULT 'ALL',
  location TEXT, confidence REAL, basis TEXT DEFAULT 'unknown', raw TEXT, source_class TEXT, duplicate_of INTEGER, flags TEXT);
CREATE TABLE IF NOT EXISTS chunks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT, document_id TEXT, text TEXT, location TEXT,
  year TEXT, facility TEXT, source_class TEXT, text_hash TEXT, duplicate_of INTEGER);
CREATE TABLE IF NOT EXISTS questions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT, qid TEXT, section TEXT, question TEXT,
  metric_key TEXT, mapping_score REAL, qtype TEXT, answer TEXT, value REAL, unit TEXT, status TEXT,
  confidence REAL, evidence TEXT, derivation TEXT, approval_status TEXT DEFAULT 'pending', task_id INTEGER);
CREATE TABLE IF NOT EXISTS calculations(
  id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT, name TEXT, scope TEXT, method TEXT, year TEXT,
  facility TEXT, formula TEXT, inputs TEXT, ef_refs TEXT, result REAL, unit TEXT, task_id INTEGER, notes TEXT);
CREATE TABLE IF NOT EXISTS emission_factors(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ef_id TEXT, name TEXT, value REAL, unit TEXT, version TEXT,
  source TEXT, url TEXT, notes TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS conflicts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT, metric_key TEXT, year TEXT, facility TEXT,
  candidates TEXT, reasons TEXT, status TEXT DEFAULT 'open', resolution TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS findings(
  id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT, framework TEXT, requirement_id TEXT, title TEXT,
  status TEXT, detail TEXT, evidence TEXT);
CREATE TABLE IF NOT EXISTS llm_calls(
  id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT, task_id INTEGER, agent TEXT, model TEXT,
  tokens_in INTEGER, tokens_out INTEGER, latency_ms REAL, cost_usd REAL, retries INTEGER, error TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS tool_calls(
  id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT, task_id INTEGER, agent TEXT, tool TEXT,
  latency_ms REAL, status TEXT, error TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS approvals(
  id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT, ref_type TEXT, ref TEXT, action TEXT, actor TEXT,
  value TEXT, comment TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT, ts TEXT, actor TEXT, event TEXT, ref TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS reports(
  id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT, path TEXT, xlsx_path TEXT, summary TEXT, counts TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS agents(
  name TEXT PRIMARY KEY, description TEXT, version TEXT, capabilities TEXT, tools TEXT, input_schema TEXT,
  output_schema TEXT, status TEXT, runs INTEGER DEFAULT 0, errors INTEGER DEFAULT 0, last_run TEXT, last_error TEXT);
CREATE INDEX IF NOT EXISTS ix_metrics_wf ON metrics(workflow_id, key, year);
CREATE INDEX IF NOT EXISTS ix_chunks_wf ON chunks(workflow_id);
CREATE INDEX IF NOT EXISTS ix_tasks_wf ON tasks(workflow_id);
