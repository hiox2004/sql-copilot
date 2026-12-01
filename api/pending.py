"""Server-side store for answers that wait for their agreement check (`POST /trust/{answer_id}`).

The client only ever sends an id back. The SQL, the rows and the prompt stay here, so a client can
never send SQL to be run. The store is a bounded LRU: at most MAX_ENTRIES answers are kept, and the
least recently used one is dropped first. An entry also expires after TTL_S seconds without use.
Both cases look the same to the client: 404 "no longer available".

It lives in memory of one API process, so it is lost on restart (the client then asks again).
"""

import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

from t2sql.graph.pipeline import Answer

MAX_ENTRIES = 256
TTL_S = 1800.0  # 30 minutes


@dataclass
class PendingAnswer:
    """One greedy answer that still needs its agreement run."""

    answer: Answer  # as the pipeline returned it (rows capped at 200, trust state 'checking')
    messages: list[dict[str, str]]  # the prompt the greedy answer was made from
    flags: list  # flags of the greedy answer, computed at /ask (no model, no database)
    result: dict | None = None  # the final trust block, kept once the run has finished


class PendingStore:
    """Thread-safe bounded LRU with a time limit. Keys are random hex ids (uuid4)."""

    def __init__(
        self,
        max_entries: int = MAX_ENTRIES,
        ttl_s: float = TTL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self.max_entries = max_entries
        self.ttl_s = ttl_s
        self._clock = clock
        self._items: OrderedDict[str, tuple[float, PendingAnswer]] = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def put(self, item: PendingAnswer) -> str:
        """Store one answer and return its id. The oldest entries are dropped to make room."""
        key = uuid.uuid4().hex
        now = self._clock()
        with self._lock:
            self._expire(now)
            self._items[key] = (now, item)
            while len(self._items) > self.max_entries:
                self._items.popitem(last=False)
        return key

    def get(self, key: str) -> PendingAnswer | None:
        """The stored answer, or None when the id is unknown, expired or evicted."""
        now = self._clock()
        with self._lock:
            self._expire(now)
            entry = self._items.get(key)
            if entry is None:
                return None
            self._items[key] = (now, entry[1])  # refresh: most recently used moves to the end
            self._items.move_to_end(key)
            return entry[1]

    def discard(self, key: str) -> None:
        """Forget one answer (used when its payload was withheld and must not be checked)."""
        with self._lock:
            self._items.pop(key, None)

    def _expire(self, now: float) -> None:
        # Last-use times rise from the front to the back, so expired entries are at the front.
        while self._items:
            key, (used, _) = next(iter(self._items.items()))
            if now - used <= self.ttl_s:
                break
            self._items.pop(key)
