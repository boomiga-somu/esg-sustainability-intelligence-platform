"""Optional LLM access (Anthropic Messages API over HTTPS). Fully tracked: tokens, latency, cost, retries, errors.
If no API key is configured, returns None and callers use deterministic fallbacks."""
import time, requests
from . import config, db

def enabled():
    return bool(config.ANTHROPIC_API_KEY)

def complete(ctx, system, prompt, max_tokens=500):
    if not enabled():
        return None
    err, retries, t0 = None, 0, time.time()
    for attempt in range(3):
        try:
            r = requests.post("https://api.anthropic.com/v1/messages", timeout=60,
                              headers={"x-api-key": config.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                              json={"model": config.LLM_MODEL, "max_tokens": max_tokens, "system": system, "messages": [{"role": "user", "content": prompt}]})
            if r.status_code == 200:
                j = r.json(); u = j.get("usage", {})
                ti, to = u.get("input_tokens", 0), u.get("output_tokens", 0)
                cost = ti / 1e6 * config.LLM_PRICE_IN + to / 1e6 * config.LLM_PRICE_OUT
                db.insert("llm_calls", workflow_id=ctx.workflow_id, task_id=ctx.task_id, agent=ctx.agent, model=config.LLM_MODEL, tokens_in=ti, tokens_out=to,
                          latency_ms=round((time.time() - t0) * 1000, 1), cost_usd=round(cost, 6), retries=retries, error=None, ts=db.now())
                return "".join(b.get("text", "") for b in j.get("content", []))
            err = f"HTTP {r.status_code}: {r.text[:200]}"
        except Exception as e:
            err = str(e)
        retries += 1
        time.sleep(1.5 * (attempt + 1))
    db.insert("llm_calls", workflow_id=ctx.workflow_id, task_id=ctx.task_id, agent=ctx.agent, model=config.LLM_MODEL, tokens_in=0, tokens_out=0,
              latency_ms=round((time.time() - t0) * 1000, 1), cost_usd=0, retries=retries, error=err, ts=db.now())
    return None
