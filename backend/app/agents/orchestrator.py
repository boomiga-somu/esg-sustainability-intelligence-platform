import time, json, threading
from pydantic import BaseModel
from .. import db, registry, config
from ..registry import Agent, Ctx, register, AgentIO

class OrchIn(BaseModel):
    workflow_id: str
class OrchOut(AgentIO):
    status: str

@register
class OrchestratorAgent(Agent):
    name = "orchestrator"
    description = "Runs a workflow end-to-end: asks the Planner for a plan, dispatches each step to the right agent from the registry, retries with back-off, checkpoints every step and supports resume after failure."
    capabilities = ["orchestrate"]; tools = ["agent_registry", "task_queue", "sqlite_checkpoint"]
    Input, Output = OrchIn, OrchOut

    def run(self, ctx, inp):
        return self.execute(inp["workflow_id"], resume=False)

    # ---- the real engine -------------------------------------------------
    def execute(self, workflow_id, resume=False, from_step=None):
        def setwf(**kw):
            db.update("workflows", "id", workflow_id, updated_at=db.now(), **kw)
        setwf(status="running", error=None)
        db.audit(workflow_id, "orchestrator", "workflow_resumed" if resume else "workflow_started", payload={"from_step": from_step})
        cfgj = db.jl(db.q1("SELECT config FROM workflows WHERE id=?", (workflow_id,))["config"], {})
        max_retries = int(cfgj.get("max_retries", config.MAX_RETRIES))
        plan = db.jl(db.q1("SELECT plan FROM workflows WHERE id=?", (workflow_id,))["plan"])
        if not plan:
            ok = self._step(workflow_id, {"id": "plan", "agent": "planner", "params": {}}, max_retries)
            if not ok:
                return setwf(status="failed", current_agent="planner", error="planner failed")
            plan = db.jl(db.q1("SELECT plan FROM workflows WHERE id=?", (workflow_id,))["plan"])
        order = [s["id"] for s in plan["steps"]]
        start = order.index(from_step) if from_step in order else 0
        for i, step in enumerate(plan["steps"]):
            last = db.q1("SELECT status FROM tasks WHERE workflow_id=? AND step=? ORDER BY id DESC LIMIT 1", (workflow_id, step["id"]))
            if last and last["status"] in ("completed", "skipped") and (i < start or (resume and from_step is None)):
                continue
            setwf(current_agent=step["agent"])
            ok = self._step(workflow_id, step, max_retries)
            if not ok:
                err = db.q1("SELECT error FROM tasks WHERE workflow_id=? AND step=? ORDER BY id DESC LIMIT 1", (workflow_id, step["id"]))["error"]
                setwf(status="failed", current_agent=step["agent"], error=f"step '{step['id']}' failed after {max_retries + 1} attempts: {err}")
                db.audit(workflow_id, "orchestrator", "workflow_failed", step["id"], {"error": err})
                return {"status": "failed", "step": step["id"]}
        setwf(status="completed", current_agent=None)
        db.audit(workflow_id, "orchestrator", "workflow_completed")
        return {"status": "completed"}

    def _step(self, workflow_id, step, max_retries):
        agent = registry.get(step["agent"])
        tid = db.insert("tasks", workflow_id=workflow_id, step=step["id"], agent=step["agent"], status="running",
                        input=json.dumps(step.get("params", {})), attempts=0, started_at=db.now())
        t0 = time.time(); err = None
        for attempt in range(1, max_retries + 2):
            db.x("UPDATE tasks SET attempts=?, status='running', error=NULL WHERE id=?", (attempt, tid))
            registry.set_status(agent.name, "running", ran=(attempt == 1))
            ctx = Ctx(workflow_id, agent.name, step["id"], tid, cfg_for(workflow_id))
            try:
                if registry.consume_fault(workflow_id, agent.name):
                    raise RuntimeError(f"injected fault in agent '{agent.name}' (resilience test)")
                params = {"workflow_id": workflow_id, **step.get("params", {})}
                params = agent.Input(**params).model_dump()
                out = agent.run(ctx, params)
                out = agent.Output(**(out or {})).model_dump()
                status = "skipped" if out.get("skipped") else "completed"
                db.update("tasks", "id", tid, status=status, output=json.dumps(out, default=str)[:20000], finished_at=db.now(),
                          latency_ms=round((time.time() - t0) * 1000, 1))
                registry.set_status(agent.name, "idle")
                db.audit(workflow_id, agent.name, f"step_{status}", step["id"], {"task_id": tid, "attempt": attempt})
                return True
            except Exception as e:
                err = f"{type(e).__name__}: {e}"
                registry.set_status(agent.name, "error", error=err)
                db.update("tasks", "id", tid, error=err[:1000])
                db.audit(workflow_id, agent.name, "attempt_failed", step["id"], {"task_id": tid, "attempt": attempt, "error": err[:300]})
                if attempt <= max_retries:
                    time.sleep(0.4 * attempt)
        db.update("tasks", "id", tid, status="failed", error=err[:1000], finished_at=db.now(), latency_ms=round((time.time() - t0) * 1000, 1))
        return False

def cfg_for(workflow_id):
    from .base_util import cfg
    return cfg(workflow_id)

def run_in_background(workflow_id, resume=False, from_step=None):
    t = threading.Thread(target=lambda: registry.get("orchestrator").execute(workflow_id, resume, from_step), daemon=True)
    t.start(); return t
