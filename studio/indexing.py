import ast, json, os, math, threading
from collections import defaultdict

from .utils import WORKSPACE, INDEX_PATH

class ProjectIndex:
    def __init__(self, workspace, llm=None):
        self.workspace = workspace
        self.llm = llm
        self.files = {}
        self.symbols = defaultdict(list)
        self.embeddings = {}
        self._embed_dirty = True
        self._lock = threading.Lock()

    def build(self):
        with self._lock:
            self.files.clear()
            self.symbols.clear()
            for root, _, names in os.walk(self.workspace):
                for name in names:
                    full = os.path.join(root, name)
                    rel = os.path.relpath(full, self.workspace)
                    try:
                        with open(full, "r", encoding="utf-8", errors="ignore") as f:
                            content = f.read()
                    except Exception:
                        continue
                    self.files[rel] = {"size": len(content), "preview": content[:1000]}
                    if name.endswith(".py"):
                        try:
                            tree = ast.parse(content)
                            for node in ast.walk(tree):
                                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                                    self.symbols[node.name].append(rel)
                        except Exception:
                            pass
            self._embed_dirty = True
            self._save()

    def _save(self):
        data = {"files": self.files, "symbols": dict(self.symbols)}
        if self.embeddings:
            data["embeddings"] = {k: v for k, v in self.embeddings.items()}
        try:
            with open(INDEX_PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except Exception:
            pass

    def _load_embeddings_from_disk(self):
        try:
            with open(INDEX_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.embeddings = data.get("embeddings", {})
        except Exception:
            self.embeddings = {}

    def _ensure_embeddings(self):
        if not self._embed_dirty or not self.llm or not self.files:
            return
        self._embed_dirty = False
        self._load_embeddings_from_disk()
        with self._lock:
            missing = [p for p in self.files if p not in self.embeddings]
        if not missing:
            return
        for path in missing:
            preview = self.files[path].get("preview", "")
            if not preview.strip():
                continue
            try:
                r = self.llm.create_embedding(preview)
                vec = r["data"][0]["embedding"]
                with self._lock:
                    self.embeddings[path] = [round(v, 6) for v in vec]
            except Exception:
                pass
        with self._lock:
            self._save()

    @staticmethod
    def _cosine_sim(a, b):
        dot = sum(ai * bi for ai, bi in zip(a, b))
        na = math.sqrt(sum(ai * ai for ai in a))
        nb = math.sqrt(sum(bi * bi for bi in b))
        return dot / (na * nb + 1e-10)

    def semantic_search(self, query):
        query = query.lower()
        self._ensure_embeddings()
        with self._lock:
            embeddings = dict(self.embeddings)
            files = dict(self.files)
        if embeddings and self.llm:
            try:
                r = self.llm.create_embedding(query)
                qv = r["data"][0]["embedding"]
                scores = [(self._cosine_sim(qv, vec), path) for path, vec in embeddings.items()]
                scores.sort(reverse=True)
                return [x[1] for x in scores[:20]]
            except Exception:
                pass
        scores = []
        for path, meta in files.items():
            text = (path + " " + meta.get("preview", "")).lower()
            score = sum(text.count(term) for term in query.split())
            if score > 0:
                scores.append((score, path))
        scores.sort(reverse=True)
        return [x[1] for x in scores[:20]]

_app_index = None
