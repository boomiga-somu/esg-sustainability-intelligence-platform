import json
from pydantic import BaseModel
from .. import db
from ..registry import Agent, register, AgentIO
from ..engines import web

class In(BaseModel):
    workflow_id: str
class Out(AgentIO):
    results: list = []
    errors: list = []
    skipped: bool = False

@register
class WebSearchAgent(Agent):
    name = "web_search"
    description = "Executes the Research agent's queries against a search engine (DuckDuckGo HTML, no API key), records URL, title, snippet and retrieval timestamp, and de-duplicates URLs."
    capabilities = ["web_search"]; tools = ["duckduckgo_html_search"]
    Input, Output = In, Out

    def run(self, ctx, inp):
        prev = db.q1("SELECT output FROM tasks WHERE workflow_id=? AND step='research' AND status='completed' ORDER BY id DESC LIMIT 1", (inp["workflow_id"],))
        r = db.jl(prev["output"], {}) if prev else {}
        queries, seeds = r.get("queries", []), r.get("seed_urls", [])
        results, errors, seen = [], [], set()
        for u in seeds:
            seen.add(u); results.append(dict(url=u, title="seed url", snippet="", query=None, retrieved_at=db.now()))
        for qy in queries:
            try:
                with ctx.tool("web.search"):
                    for h in web.search(qy, max_results=int(ctx.config.get("results_per_query", 4))):
                        if h["url"] not in seen:
                            seen.add(h["url"]); results.append({**h, "query": qy, "retrieved_at": db.now()})
            except Exception as e:
                errors.append(f"{qy}: {e}")
        if not results and not queries:
            return {"skipped": True}
        ctx.audit("web_search_done", payload={"results": len(results), "errors": len(errors)})
        return {"results": results, "errors": errors}
