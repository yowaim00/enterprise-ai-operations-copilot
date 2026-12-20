from functools import lru_cache
from pathlib import Path

from fastembed import TextEmbedding


@lru_cache(maxsize=1)
def get_model():
    return TextEmbedding(
        "nomic-ai/nomic-embed-text-v1.5-Q",
        cache_dir=str(
            Path(__file__).parent / ".local-tools" / "embedding-cache"
        ),
        threads=2,
    )


def embed_query(question):
    return next(
        get_model().embed(["search_query: " + question])
    ).tolist()


def embed_document(text):
    return next(
        get_model().embed(["search_document: " + text])
    ).tolist()


if __name__ == "__main__":
    print(len(embed_query("How many days can I take off?")))
    print(len(embed_document("Employees get 18 days of leave.")))