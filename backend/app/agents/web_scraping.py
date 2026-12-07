import json, pathlib
from pydantic import BaseModel
from .. import db, config
from ..registry import Agent, register, AgentIO
from ..engines import web
from ..engines.extraction import file_hash

class In(BaseModel):
    workflow_id: str
class Out(AgentIO):
    documents: list = []
    skipped_urls: list = []
    skipped: bool = False

@register
class WebScrapingAgent(Agent):
    name = "web_scraping"
    description = "Fetches candidate pages and PDFs while respecting robots.txt and per-host rate limits; follows pagination, optionally renders JavaScript pages (Playwright), and stores each page as secondary evidence with URL, date and retrieval timestamp."
    capabilities = ["web_scrape"]; tools = ["requests", "robots.txt parser", "playwright(optional)"]
    Input, Output = In, Out

    def run(self, ctx, inp):
        wid = inp["workflow_id"]
        prev = db.q1("SELECT output FROM tasks WHERE workflow_id=? AND step='web_search' AND status='completed' ORDER BY id DESC LIMIT 1", (wid,))
        res = db.jl(prev["output"], {}).get("results", []) if prev else []
        if not res:
            return {"skipped": True}
        docs, skipped = [], []
        limit = int(ctx.config.get("max_pages", 4))
        for h in res[:limit]:
            try:
                with ctx.tool("web.scrape"):
                    saved, sk = web.scrape(h["url"], config.UPLOAD_DIR / wid / "web", max_pages=int(ctx.config.get("pagination_pages", 2)),
                                           render_js=bool(ctx.config.get("render_js")))
                skipped += sk
                for s in saved:
                    did = db.new_id("web_")
                    db.insert("documents", id=did, workflow_id=wid, filename=(s["title"] or s["url"])[:120], path=s["path"], role="evidence",
                              kind=s["kind"], source_class="secondary", url=s["url"], retrieved_at=s["retrieved_at"], content_hash=file_hash(s["path"]),
                              status="pending", notes=s.get("note"), uploaded_at=db.now())
                    docs.append(dict(document_id=did, url=s["url"], retrieved_at=s["retrieved_at"]))
            except Exception as e:
                skipped.append(dict(url=h["url"], reason=f"error:{e}"))
        ctx.audit("web_scrape_done", payload={"saved": len(docs), "skipped": len(skipped)})
        return {"documents": docs, "skipped_urls": skipped, "skipped": not docs and not skipped}
