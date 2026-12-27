"""Load runbooks, past incidents and logs into Elasticsearch.

Usage:  python -m oncall.ingest            (needs `docker compose up -d` first)
Open incidents and ground truth are deliberately NOT indexed: the agent must not see answers.
"""
from oncall.corpus import load_corpora
from oncall.embed import get_embedder
from oncall.search.es_backend import ESBackend


def main():
    backend = ESBackend(get_embedder())
    print("ES:", backend.es.info()["version"]["number"])
    backend.recreate_indices()
    backend.load(load_corpora())


if __name__ == "__main__":
    main()
