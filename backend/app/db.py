import sqlite3, json, threading, datetime, uuid
from .config import DB_PATH, SCHEMA_PATH
_lock = threading.RLock()

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds")

def new_id(prefix=""):
    return prefix + uuid.uuid4().hex[:10]

def conn():
    c = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c

def init_db():
    with _lock, conn() as c:
        c.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        report_columns = {r[1] for r in c.execute("PRAGMA table_info(reports)")}
        if "counts" not in report_columns:
            c.execute("ALTER TABLE reports ADD COLUMN counts TEXT")

def q(sql, args=()):
    with _lock, conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]

def q1(sql, args=()):
    r = q(sql, args)
    return r[0] if r else None

def x(sql, args=()):
    with _lock, conn() as c:
        cur = c.execute(sql, args)
        c.commit()
        return cur.lastrowid

def insert(table, **cols):
    keys = list(cols)
    vals = [json.dumps(v) if isinstance(v, (dict, list)) else v for v in cols.values()]
    return x(f"INSERT INTO {table}({','.join(keys)}) VALUES({','.join('?'*len(keys))})", vals)

def update(table, where_col, where_val, **cols):
    vals = [json.dumps(v) if isinstance(v, (dict, list)) else v for v in cols.values()]
    x(f"UPDATE {table} SET {','.join(k+'=?' for k in cols)} WHERE {where_col}=?", vals + [where_val])

def audit(workflow_id, actor, event, ref="", payload=None):
    insert("audit", workflow_id=workflow_id, ts=now(), actor=actor, event=event, ref=ref,
           payload=json.dumps(payload or {}, default=str))

def jl(s, default=None):
    try:
        return json.loads(s) if s else default
    except Exception:
        return default
