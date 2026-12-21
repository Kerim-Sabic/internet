"""Push notification of interface, address and route changes (hot-plug, link,
DHCP, roaming that changes addresses). Low overhead: the scheduler can wait on
``wait()`` and run discover() immediately instead of polling faster.
"""
from __future__ import annotations

import threading
import time
from collections import Counter

from ._records import NativeError


class ChangeMonitor:
    """NotifyIpInterfaceChange + NotifyUnicastIpAddressChange + NotifyRouteChange2.

    Callbacks arrive on a system thread; they only bump a counter and set an
    event. ``generation`` increases on every notification.
    """

    def __init__(self, backend):
        self._backend = backend
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._cancel = None
        self.generation = 0
        self.last_ms: int | None = None
        self.kinds: Counter = Counter()

    def _on_change(self, kind: str, ntype: int, _unused: int) -> None:
        with self._lock:
            self.generation += 1
            self.kinds[kind] += 1
            self.last_ms = time.time_ns() // 1_000_000
        self._event.set()

    def start(self) -> "ChangeMonitor":
        if self._cancel is None:
            self._cancel = self._backend.register_changes(self._on_change)
        return self

    @property
    def running(self) -> bool:
        return self._cancel is not None

    def wait(self, timeout: float | None = None) -> bool:
        """True if a change arrived (since the last wait) within ``timeout`` seconds."""
        fired = self._event.wait(timeout)
        self._event.clear()
        return fired

    def close(self) -> None:
        cancel, self._cancel = self._cancel, None
        if cancel is not None:
            try:
                cancel()
            except NativeError:
                pass

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.close()
