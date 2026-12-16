import hashlib
import logging
import os
from functools import lru_cache
from uuid import UUID

from redis import Redis, RedisError


logger = logging.getLogger(__name__)
SESSION_TTL = 3600
CACHE_TTL = 60


@lru_cache(maxsize=1)
def redis_client(url: str) -> Redis:
    return Redis.from_url(url, decode_responses=True, socket_connect_timeout=1, socket_timeout=1)


class SessionStore:
    def __init__(self) -> None:
        url = os.getenv("REDIS_URL")
        self.client = redis_client(url) if url else None

    def get(self, key: str) -> str | None:
        if self.client is None:
            return None
        try:
            return self.client.get(key)
        except RedisError:
            logger.warning("redis_read_unavailable")
            return None

    def put(self, key: str, value: str, ttl: int) -> None:
        if self.client is None:
            return
        try:
            self.client.set(key, value, ex=ttl)
        except RedisError:
            logger.warning("redis_write_unavailable")


def memory_key(username: str, session_id: UUID) -> str:
    return f"ops:memory:{username}:{session_id}"


def cache_key(username: str, question: str) -> str:
    normalized = " ".join(question.lower().split())
    digest = hashlib.sha256(normalized.encode()).hexdigest()
    return f"ops:cache:{username}:{digest}"
