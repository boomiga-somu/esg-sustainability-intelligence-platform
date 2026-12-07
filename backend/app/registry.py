"""Dynamic agent registry: agents self-register with I/O schemas, tools and capabilities; auto-discovered at start-up.
Status, run counts and errors are persisted so the dashboard shows live state."""
import importlib, pkgutil, json, contextlib, time, threading
from pydantic import BaseModel, ConfigDict
from . import db

REGISTRY = {}
FAULTS = {}          # (workflow_id, agent) -> remaining injected failures (fault-injection for resilience demos/tests)
_flock = threading.Lock()

class InjectedAgentFailure(RuntimeError):
    pass

class AgentIO(BaseModel):
    model_config = ConfigDict(extra="allow")

class Ctx:
    """Execution context handed to every agent: tracking helpers for tools, audit and LLM."""
    def __init__(self, workflow_id, agent, step, task_id, config):
        self.workflow_id, self.agent, self.step, self.task_id, self.config = workflow_id, agent, step, task_id, config

    @contextlib.contextmanager
    def tool(self, name):
        t0, status, err = time.time(), "ok", None
        try:
            yield
        except Exception as e:
            status, err = "error", str(e)[:300]
            raise
        finally:
            db.insert("tool_calls", workflow_id=self.workflow_id, task_id=self.task_id, agent=self.agent, tool=name,
                      latency_ms=round((time.time() - t0) * 1000, 1), status=status, error=err, ts=db.now())

    def audit(self, event, ref="", payload=None):
        db.audit(self.workflow_id, self.agent, event, ref, payload)

    def llm(self, system, prompt, max_tokens=500):
        from . import llm
        return llm.complete(self, system, prompt, max_tokens)

class Agent:
    name = "agent"; description = ""; version = "1.0"; capabilities = []; tools = []
    Input = AgentIO; Output = AgentIO
    def run(self, ctx, inp):
        raise NotImplementedError

def register(cls):
    REGISTRY[cls.name] = cls()
    return cls

def discover():
    from . import agents
    for m in pkgutil.iter_modules(agents.__path__):
        importlib.import_module(f"{agents.__name__}.{m.name}")
    sync_db()

def get(name):
    return REGISTRY[name]

def by_capability(cap):
    for a in REGISTRY.values():
        if cap in a.capabilities:
            return a
    raise KeyError(f"no agent provides capability '{cap}'")

def sync_db():
    for a in REGISTRY.values():
        row = db.q1("SELECT name FROM agents WHERE name=?", (a.name,))
        vals = dict(description=a.description, version=a.version, capabilities=json.dumps(a.capabilities), tools=json.dumps(a.tools),
                    input_schema=json.dumps(a.Input.model_json_schema()), output_schema=json.dumps(a.Output.model_json_schema()))
        if row:
            db.update("agents", "name", a.name, **vals)
        else:
            db.insert("agents", name=a.name, status="idle", runs=0, errors=0, **vals)

def set_status(name, status, error=None, ran=False, injected=False):
    if ran:
        db.x("UPDATE agents SET runs=runs+1, last_run=? WHERE name=?", (db.now(), name))
    if error and not injected:
        db.x("UPDATE agents SET errors=errors+1, last_error=? WHERE name=?", (error[:300], name))
    db.x("UPDATE agents SET status=? WHERE name=?", (status, name))

def record_error(name, error):
    db.x("UPDATE agents SET errors=errors+1, last_error=? WHERE name=?", (error[:300], name))

def inject_fault(workflow_id, agent, times):
    with _flock:
        FAULTS[(workflow_id, agent)] = times

def consume_fault(workflow_id, agent):
    with _flock:
        n = FAULTS.get((workflow_id, agent), 0)
        if n > 0:
            FAULTS[(workflow_id, agent)] = n - 1
            return True
    return False
