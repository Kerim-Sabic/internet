"""Incident analysis: deterministic streaming correlation and time-weighted statistics.

Public API (see documentation/ANALYSIS.md):
  Engine(merge_seconds=120, *, stall_seconds=20, unresolved_seconds=300, hold_seconds=0)
  Engine.feed(samples: list[dict], now_ms: int) -> list[dict]   incident upserts by 'id'
  Engine.state() -> dict                                         current domain status
  statistics(samples, start_ms, end_ms, *, merge_ms=0, micro_ms=5000, degraded_above_ms=None)
  merge_intervals, subtract_intervals, weighted_percentile, RobustBaseline, classify
No database, Qt, socket or clock access.
"""
from .common import (CONFIDENCES, CONFIRMED, DEGRADED, HEALTHY, INSUFFICIENT, OBSERVING, RECOVERED,
                     RECOVERING, STATUSES, classify)
from .engine import Engine
from .stats import (RobustBaseline, merge_intervals, statistics, subtract_intervals,
                    weighted_percentile)

__all__ = ["Engine", "statistics", "merge_intervals", "subtract_intervals", "weighted_percentile",
           "RobustBaseline", "classify", "STATUSES", "CONFIDENCES", "HEALTHY", "OBSERVING",
           "DEGRADED", "CONFIRMED", "RECOVERING", "RECOVERED", "INSUFFICIENT"]
