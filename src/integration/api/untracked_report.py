"""Periodic summary of edge detections that carry no track id."""

from __future__ import annotations

from collections import Counter
from time import monotonic

REPORT_INTERVAL_SECONDS = 60.0


class UntrackedReport:
    """Count untracked detections per camera and render them once per window.

    The edge tracker sends a box without an id until it confirms the track, so
    these are expected; one line per box would flood the log.  A window starts
    at its first untracked detection.  Not thread-safe: the store calls it
    under its own lock.
    """

    def __init__(self) -> None:
        self._started_at: float | None = None
        self._counts: Counter[str] = Counter()

    def add(self, camera_id: str) -> None:
        if self._started_at is None:
            self._started_at = monotonic()
        self._counts[camera_id] += 1

    def pop_due(self) -> str | None:
        """Return the summary and start over when the window has passed."""
        if self._started_at is None:
            return None
        elapsed = monotonic() - self._started_at
        if elapsed < REPORT_INTERVAL_SECONDS:
            return None
        cameras = " ".join(f"{camera}={count}" for camera, count in sorted(self._counts.items()))
        line = f"untracked_edge_detections window={elapsed:.0f}s total={self._counts.total()} {cameras}"
        self._started_at = None
        self._counts.clear()
        return line
