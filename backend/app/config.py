import os, pathlib
ROOT = pathlib.Path(__file__).resolve().parents[2]
def _load_env():
    f = ROOT / ".env"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
_load_env()

DATA_DIR = pathlib.Path(os.getenv("ESG_DATA_DIR", ROOT / "storage"))
UPLOAD_DIR = DATA_DIR / "uploads"
REPORT_DIR = DATA_DIR / "reports"
DB_PATH = pathlib.Path(os.getenv("ESG_DB_PATH", DATA_DIR / "esg.db"))
SCHEMA_PATH = ROOT / "database" / "schema.sql"
DATA_FILES = pathlib.Path(__file__).resolve().parent / "data"
for p in (DATA_DIR, UPLOAD_DIR, REPORT_DIR):
    p.mkdir(parents=True, exist_ok=True)

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
LLM_MODEL = os.getenv("ESG_LLM_MODEL", "claude-sonnet-5-5")
LLM_PRICE_IN = float(os.getenv("LLM_PRICE_IN", "3.0"))
LLM_PRICE_OUT = float(os.getenv("LLM_PRICE_OUT", "15.0"))
MAX_RETRIES = int(os.getenv("ESG_MAX_RETRIES", "2"))
WEB_RATE_LIMIT = float(os.getenv("WEB_RATE_LIMIT_SECONDS", "2.0"))
USER_AGENT = os.getenv("ESG_USER_AGENT", "ImpactreeESGBot/1.0 (+research; respects robots.txt)")
