"""Hybrid retrieval: BM25 keyword + char-ngram TF-IDF semantic (cosine), fused with reciprocal rank fusion.
Supports period / facility / source-class filters and near-duplicate evidence detection."""
import math, re
from collections import Counter
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from .. import db

TOK = re.compile(r"[a-z0-9]+")
STOP = set("the a an of and or in on for to is are was were be by with at as from that this it its do does did how what which whose total".split())

def tokens(t):
    return [w for w in TOK.findall((t or "").lower()) if w not in STOP]

def shingles(t, n=4):
    w = tokens(t)
    return {" ".join(w[i:i + n]) for i in range(max(1, len(w) - n + 1))}

def jaccard(a, b):
    return len(a & b) / max(1, len(a | b))

class HybridIndex:
    def __init__(self, workflow_id):
        self.rows = db.q("SELECT * FROM chunks WHERE workflow_id=? AND duplicate_of IS NULL", (workflow_id,))
        self.docs = {d["id"]: d for d in db.q("SELECT id, filename, source_class, url, retrieved_at, role FROM documents WHERE workflow_id=?", (workflow_id,))}
        self.texts = [r["text"] for r in self.rows]
        self.toks = [tokens(t) for t in self.texts]
        n = max(1, len(self.rows))
        df = Counter(w for ts in self.toks for w in set(ts))
        self.idf = {w: math.log(1 + (n - c + 0.5) / (c + 0.5)) for w, c in df.items()}
        self.avgdl = sum(len(t) for t in self.toks) / n if self.toks else 1
        self.vec = None
        if self.texts:
            self.vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True, min_df=1)
            self.mat = self.vec.fit_transform(self.texts)

    def _bm25(self, qt, i, k1=1.5, b=0.75):
        tf = Counter(self.toks[i]); dl = len(self.toks[i]) or 1; s = 0.0
        for w in qt:
            if w in tf:
                s += self.idf.get(w, 0) * tf[w] * (k1 + 1) / (tf[w] + k1 * (1 - b + b * dl / self.avgdl))
        return s

    def search(self, query, k=5, year=None, facility=None, source_class=None):
        if not self.rows:
            return []
        idxs = [i for i, r in enumerate(self.rows)
            if self.docs.get(r["document_id"], {}).get("role") != "questionnaire"
                if (not year or r["year"] == year)
                and (not facility or facility == "ALL" or r["facility"] in (facility, "ALL", None))
                and (not source_class or r["source_class"] == source_class)]
        if not idxs:
            return []
        qt = tokens(query)
        bm = {i: self._bm25(qt, i) for i in idxs}
        sem = {}
        if self.vec is not None:
            qv = self.vec.transform([query])
            sims = (self.mat[idxs] @ qv.T).toarray().ravel()
            sem = {i: float(s) for i, s in zip(idxs, sims)}
        rb = {i: r for r, i in enumerate(sorted(idxs, key=lambda i: -bm[i]))}
        rs = {i: r for r, i in enumerate(sorted(idxs, key=lambda i: -sem.get(i, 0)))}
        out = []
        for i in idxs:
            if bm[i] <= 0 and sem.get(i, 0) < 0.05:
                continue
            fused = 1 / (60 + rb[i]) + 1 / (60 + rs[i])
            r = self.rows[i]
            d = self.docs.get(r["document_id"], {})
            out.append(dict(chunk_id=r["id"], text=r["text"], location=r["location"], document_id=r["document_id"],
                            filename=d.get("filename"), source_class=r["source_class"], url=d.get("url"), retrieved_at=d.get("retrieved_at"),
                            year=r["year"], facility=r["facility"], bm25=round(bm[i], 3), semantic=round(sem.get(i, 0), 3), score=round(fused * 30, 4)))
        out.sort(key=lambda x: -x["score"])
        return out[:k]

def mark_duplicates(workflow_id):
    """Near-duplicate chunk detection across documents: duplicates are kept for lineage but excluded from independent evidence."""
    rows = db.q("SELECT id, document_id, text, text_hash FROM chunks WHERE workflow_id=? ORDER BY id", (workflow_id,))
    seen, sh, dups = {}, {}, 0
    for r in rows:
        s = shingles(r["text"])
        dup = seen.get(r["text_hash"])
        if dup is None:
            for oid, (odoc, os_) in sh.items():
                if odoc != r["document_id"] and len(s) > 3 and jaccard(s, os_) >= 0.9:
                    dup = oid; break
        if dup is not None and dup != r["id"]:
            db.x("UPDATE chunks SET duplicate_of=? WHERE id=?", (dup, r["id"])); dups += 1
        else:
            seen[r["text_hash"]] = r["id"]; sh[r["id"]] = (r["document_id"], s)
    return dups
