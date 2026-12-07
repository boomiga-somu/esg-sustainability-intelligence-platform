from pydantic import BaseModel
from .. import db
from ..registry import Agent, register, AgentIO
from ..engines.catalog import METRICS
from .base_util import cfg

class In(BaseModel):
    workflow_id: str
class Out(AgentIO):
    queries: list = []
    seed_urls: list = []
    gaps: list = []
    skipped: bool = False

@register
class ResearchAgent(Agent):
    name = "research"
    description = "Gap-driven research strategist: compares what the uploaded evidence already covers with the ESG metric catalog and decides which web searches are worth running."
    capabilities = ["research"]; tools = ["metric_catalog", "sqlite"]
    Input, Output = In, Out

    def run(self, ctx, inp):
        wid = inp["workflow_id"]; c = cfg(wid)
        have = {r["key"] for r in db.q("SELECT DISTINCT key FROM metrics WHERE workflow_id=?", (wid,))}
        gaps = [k for k in METRICS if k not in have]
        co, yr = c["_company"], (c["_period"] or "")
        groups = [("energy", ["electricity_consumption", "diesel_consumption", "natural_gas_consumption"], "energy consumption"),
                  ("emissions", ["scope1_reported", "scope2_reported"], "Scope 1 Scope 2 GHG emissions"),
                  ("water", ["water_withdrawal"], "water withdrawal"), ("waste", ["waste_generated"], "waste generated"),
                  ("social", ["employees_total", "female_employees", "lost_time_injuries"], "employees women safety LTIFR"),
                  ("governance", ["board_members_total", "women_on_board"], "board of directors women directors")]
        queries = [f"{co} sustainability report {yr}".strip(), f"{co} BRSR {yr}".strip()]
        queries += [f"{co} {phrase} {yr}".strip() for _, keys, phrase in groups if any(k in gaps for k in keys)]
        queries = queries[: int(c.get("max_queries", 5))]
        seeds = [u for u in c.get("seed_urls", []) if u]
        if not queries and not seeds:
            return {"skipped": True, "gaps": []}
        ctx.audit("research_plan", payload={"queries": queries, "gap_count": len(gaps)})
        return {"queries": queries, "seed_urls": seeds, "gaps": gaps}
