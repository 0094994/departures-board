"""Pure board-layout and flap-animation logic. No tkinter, so it can be unit tested."""
from __future__ import annotations

import random

from .models import Status

# (header, width in characters). Order is the on-screen order.
COLUMNS = [("TIME", 5), ("DESTINATION", 22), ("PLAT", 4), ("STATUS", 11), ("OPERATOR", 14)]
ARRIVAL_HEADERS = {"DESTINATION": "ORIGIN"}
ROWS = 10
FRAME_MS = 40
MAX_FRAMES = 10            # 10 x 40 ms = 0.4 s, under the half-second cap
ROW_STAGGER_MS = 35
CHARSET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789:"

OK, LATE, CANCELLED, NORMAL = "ok", "late", "cancelled", "normal"


def headers(kind):
    return [ARRIVAL_HEADERS.get(h, h) if kind == "arrivals" else h for h, _ in COLUMNS]


def fit(text, width):
    return (text or "").upper()[:width].ljust(width)


def service_cells(svc):
    """One Service -> padded, upper-case strings, one per column."""
    vals = [svc.scheduled, svc.place, svc.platform or "", svc.status_text, svc.operator]
    return [fit(v, w) for v, (_, w) in zip(vals, COLUMNS)]


def blank_cells():
    return [" " * w for _, w in COLUMNS]


def board_cells(services, rows=ROWS):
    """The full grid: `rows` rows of cell strings, padded with blank rows like a real board."""
    grid = [service_cells(s) for s in services[:rows]]
    grid += [blank_cells() for _ in range(rows - len(grid))]
    return grid


def status_class(svc):
    if svc is None:
        return NORMAL
    if svc.status is Status.CANCELLED:
        return CANCELLED
    if svc.status is Status.ON_TIME:
        return OK
    if svc.status in (Status.DELAYED, Status.DELAYED_UNKNOWN):
        return LATE
    return NORMAL


def changed_cells(old, new):
    """Positional cell-by-cell diff: the set of (row, col) whose text differs."""
    out = set()
    for r, row in enumerate(new):
        for c, text in enumerate(row):
            if old is None or r >= len(old) or c >= len(old[r]) or old[r][c] != text:
                out.add((r, c))
    return out


def flap_frames(start, target, rng=None, max_frames=MAX_FRAMES):
    """Frames from `start` to `target`: each changed character cycles random glyphs and settles
    left to right. The last frame is always exactly `target`. Spaces never flip.
    """
    rng = rng or random.Random()
    n = len(target)
    start = start.ljust(n)[:n]
    todo = [i for i in range(n) if start[i] != target[i]]
    if not todo:
        return [target]
    frames = []
    # character at todo-position k settles on frame settle[k]; spread across max_frames-1 frames
    span = max(1, max_frames - 1)
    settle = {i: 2 + (k * (span - 2)) // max(1, len(todo) - 1) if len(todo) > 1 else span
              for k, i in enumerate(todo)}
    for f in range(1, max_frames):
        chars = list(target)
        for i in todo:
            if f < settle[i]:
                chars[i] = " " if target[i] == " " else rng.choice(CHARSET)
        frames.append("".join(chars))
    frames.append(target)
    return frames[:max_frames]


def row_at(y, y0, pitch, rows=ROWS):
    """Which board row (0-based) a canvas y coordinate falls in, or None above/below the rows."""
    if y < y0:
        return None
    r = int((y - y0) // pitch)
    return r if r < rows else None


def scroller_text(notices):
    return "   +++   ".join(n.text for n in notices) if notices else ""
