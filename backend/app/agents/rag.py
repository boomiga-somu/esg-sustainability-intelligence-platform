from pydantic import BaseModel
from .. import db
from ..registry import Agent, register, AgentIO
from ..engines.rag import HybridIndex, mark_duplicates

class In(BaseModel):
    workflow_id: str
    query: str = ""
    year: str = ""
    facility: str = ""
    source_class: str = ""
    k: int = 5
class Out(AgentIO):
    chunks: int = 0
    duplicate_chunks: int = 0
    hits: list = []

@register
class RagAgent(Agent):
    name = "rag"
    description = "Hybrid retrieval agent: indexes evidence chunks, flags near-duplicate evidence so it is never counted as independent confirmation, and serves BM25 + semantic search with period, facility and primary/secondary source filters."
    capabilities = ["index", "retrieve"]; tools = ["bm25", "tfidf_char_ngram_semantic", "reciprocal_rank_fusion", "shingle_dedup"]
    Input, Output = In, Out

    def run(self, ctx, inp):
        wid = inp["workflow_id"]
        if inp.get("query"):
            return {"hits": self.retrieve(ctx, wid, inp["query"], inp.get("year"), inp.get("facility"), inp.get("source_class"), inp.get("k", 5))}
        with ctx.tool("rag.dedup"):
            dups = mark_duplicates(wid)
        n = db.q1("SELECT COUNT(*) c FROM chunks WHERE workflow_id=? AND duplicate_of IS NULL", (wid,))["c"]
        ctx.audit("index_built", payload={"chunks": n, "duplicates": dups})
        return {"chunks": n, "duplicate_chunks": dups}

    def retrieve(self, ctx, wid, query, year=None, facility=None, source_class=None, k=5, index=None):
        idx = index or HybridIndex(wid)
        with ctx.tool("rag.hybrid_search"):
            return idx.search(query, k=k, year=year or None, facility=facility or None, source_class=source_class or None)
