from oncall.embed import get_embedder


def make_backend(kind: str = "local"):
    if kind == "es":
        from oncall.search.es_backend import ESBackend
        return ESBackend(get_embedder())
    from oncall.corpus import load_corpora
    from oncall.search.local_backend import LocalBackend
    return LocalBackend(load_corpora(), get_embedder())
