"""Central settings. Override any of these with environment variables."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("ONCALL_DATA_DIR", ROOT / "data"))
RUNBOOK_DIR = DATA_DIR / "runbooks"
GENERATED_DIR = DATA_DIR / "generated"

ES_URL = os.getenv("ES_URL", "http://localhost:9200")

# Index names
LOGS_INDEX = "oncall-logs"
INCIDENTS_INDEX = "oncall-incidents"
RUNBOOKS_INDEX = "oncall-runbooks"

# Embeddings. "minilm" = sentence-transformers/all-MiniLM-L6-v2 (384 dims, runs on CPU).
# "hash" = offline lexical stand-in for tests only; it is NOT semantic.
EMBEDDER = os.getenv("ONCALL_EMBEDDER", "minilm")
MINILM_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
EMBED_DIMS = 384
RERANKER_MODEL = os.getenv("ONCALL_RERANKER", "cross-encoder/ms-marco-MiniLM-L-6-v2")

# Reciprocal Rank Fusion constant (60 is the value from the original RRF paper).
RRF_K = int(os.getenv("ONCALL_RRF_K", "60"))
