import hashlib
import json
import logging
import os
import time
from functools import lru_cache
from uuid import UUID

from redis import Redis, RedisError


logger = logging.getLogger(__name__)
SESSION_TTL = 3600
CACHE_TTL = 60
HISTORY_MAX_TURNS = 10
DEFAULT_RATE_LIMIT_PER_MINUTE = 30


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

    def history(self, username: str, session_id: UUID) -> list[dict[str, str]]:
        if self.client is None:
            return []
        try:
            raw = self.client.lrange(history_key(username, session_id), 0, -1)
            messages = [json.loads(item) for item in raw]
            if any(
                not isinstance(message, dict)
                or message.get("role") not in {"user", "assistant"}
                or not isinstance(message.get("content"), str)
                for message in messages
            ):
                return []
            return messages
        except (RedisError, ValueError):
            logger.warning("redis_history_read_unavailable")
            return []

    def append_turn(self, username: str, session_id: UUID, question: str, answer: str) -> None:
        if self.client is None:
            return
        key = history_key(username, session_id)
        try:
            with self.client.pipeline() as pipeline:
                pipeline.rpush(
                    key,
                    json.dumps({"role": "user", "content": question}),
                    json.dumps({"role": "assistant", "content": answer}),
                )
                pipeline.ltrim(key, -2 * HISTORY_MAX_TURNS, -1)
                pipeline.expire(key, SESSION_TTL)
                pipeline.execute()
        except RedisError:
            logger.warning("redis_history_write_unavailable")

    def get_state(self, username: str, session_id: UUID) -> dict:
        if self.client is None:
            return {}
        try:
            raw = self.client.get(state_key(username, session_id))
            if not raw:
                return {}
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except (RedisError, ValueError, TypeError):
            logger.warning("redis_state_read_unavailable")
            return {}

    def put_state(
        self, username: str, session_id: UUID, state: dict, ttl: int = SESSION_TTL
    ) -> None:
        if self.client is None or not isinstance(state, dict):
            return
        try:
            self.client.set(
                state_key(username, session_id),
                json.dumps(state, default=str),
                ex=ttl,
            )
        except (RedisError, ValueError, TypeError):
            logger.warning("redis_state_write_unavailable")

    def clear_session(self, username: str, session_id: UUID) -> None:
        """Clear the caller's Redis session memory, history, and tool-agent state."""
        if self.client is None:
            return
        try:
            self.client.delete(
                memory_key(username, session_id),
                history_key(username, session_id),
                state_key(username, session_id),
            )
        except RedisError:
            logger.warning("redis_session_clear_unavailable")

    def check_rate_limit(
        self, username: str, limit_per_minute: int = DEFAULT_RATE_LIMIT_PER_MINUTE
    ) -> tuple[bool, int, int]:
        """Fixed 60s window limiter per user; fails open if Redis is unavailable."""
        if limit_per_minute <= 0:
            return True, 0, 60
        if self.client is None:
            return True, limit_per_minute, 60
        now = int(time.time())
        window = now // 60
        reset_seconds = max(1, 60 - (now % 60))
        key = rate_limit_key(username, window)
        try:
            with self.client.pipeline() as pipeline:
                pipeline.incr(key)
                pipeline.expire(key, 61)
                count, _ = pipeline.execute()
        except RedisError:
            logger.warning("redis_rate_limit_unavailable")
            return True, limit_per_minute, reset_seconds
        if int(count) > limit_per_minute:
            return False, 0, reset_seconds
        return True, max(0, limit_per_minute - int(count)), reset_seconds

    def invalidate_answer_cache(self) -> int:
        """Delete cached policy answers after document ingestion or deletion."""
        if self.client is None:
            return 0
        try:
            keys = list(self.client.scan_iter("ops:cache:*", count=500))
            return int(self.client.delete(*keys)) if keys else 0
        except RedisError:
            logger.warning("redis_cache_invalidation_unavailable")
            return 0


def memory_key(username: str, session_id: UUID) -> str:
    return f"ops:memory:{username}:{session_id}"


def history_key(username: str, session_id: UUID) -> str:
    return f"ops:history:{username}:{session_id}"


def state_key(username: str, session_id: UUID) -> str:
    return f"ops:state:{username}:{session_id}"


def rate_limit_key(username: str, window: int) -> str:
    return f"ops:ratelimit:{username}:{window}"


def cache_key(username: str, question: str) -> str:
    normalized = " ".join(question.lower().split())
    digest = hashlib.sha256(normalized.encode()).hexdigest()
    return f"ops:cache:{username}:{digest}"
