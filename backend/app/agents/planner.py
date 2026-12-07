import json
from pydantic import BaseModel
from .. import db, registry
from ..registry import Agent, register, AgentIO
from .base_util import cfg

class In(BaseModel):
    workflow_id: str
class Out(AgentIO):
    steps: list
    rationale: str

@register
class PlannerAgent(Agent):
    name = "planner"
    description = "Turns the ESG objective plus the available inputs into an executable plan, choosing agents dynamically from the registry by capability and skipping steps that are not needed."
    capabilities = ["plan"]; tools = ["agent_registry", "llm(optional)"]
    Input, Output = In, Out

    def run(self, ctx, inp):
        wid = inp["workflow_id"]; c = cfg(wid)
        docs = db.q("SELECT role, COUNT(*) n FROM documents WHERE workflow_id=? GROUP BY role", (wid,))
        n = {d["role"]: d["n"] for d in docs}
        web = bool(c.get("web_enabled"))
        if not n.get("evidence") and not web:
            raise ValueError("No evidence documents uploaded and web research disabled: nothing to analyse")
        S = lambda sid, cap, **p: {"id": sid, "agent": registry.by_capability(cap).name, "capability": cap, "params": p}
        steps = []
        if n.get("evidence") or n.get("questionnaire"):
            steps.append(S("extract_uploaded", "extract"))
        if web:
            steps += [S("research", "research"), S("web_search", "web_search"), S("web_scrape", "web_scrape"), S("extract_web", "extract")]
        steps += [S("index", "index"), S("calculate", "calculate"), S("map", "map"), S("verify", "verify"), S("comply", "comply"), S("report", "report")]
        why = (f"Objective: {c['_objective']!r}. Inputs: {n.get('evidence', 0)} evidence document(s), {n.get('questionnaire', 0)} questionnaire(s); "
               f"web research {'enabled (gap-driven)' if web else 'disabled'}. "
               + ("Questionnaire supplied: semantic auto-fill." if n.get("questionnaire") else "No questionnaire supplied: a standard question set is generated from the ESG metric catalog."))
        llm_note = ctx.llm("You are a planning agent for an ESG reporting pipeline. Reply in <=2 sentences.",
                           f"Objective: {c['_objective']}\nPlan steps: {[s['id'] for s in steps]}\nBriefly justify the order and flag any risk.", 150)
        if llm_note:
            why += " LLM note: " + llm_note.strip()
        plan = {"steps": steps, "rationale": why}
        db.update("workflows", "id", wid, plan=json.dumps(plan))
        ctx.audit("plan_created", payload={"steps": [s["id"] for s in steps]})
        return {"steps": steps, "rationale": why}
