"""Geometry helpers for finding the largest portrait 4:5 crop.

All coordinates are integer pixel edges over half-open rectangles:
``Rect(x0, y0, x1, y1)`` covers columns ``x0 .. x1 - 1`` and rows
``y0 .. y1 - 1``.  A crop therefore includes exactly the pixels a box
occupies when the two rectangles intersect.

The search never iterates over pixel positions.  For a candidate crop
size, every forbidden person box rules out one rectangle of possible
top-left positions; the union of those rectangles is swept to decide
whether any legal position remains.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class Rect:
    x0: int
    y0: int
    x1: int
    y1: int

    @property
    def width(self) -> int:
        return self.x1 - self.x0

    @property
    def height(self) -> int:
        return self.y1 - self.y0

    @property
    def area(self) -> int:
        return self.width * self.height

    def intersects(self, other: "Rect") -> bool:
        return (
            self.x0 < other.x1
            and other.x0 < self.x1
            and self.y0 < other.y1
            and other.y0 < self.y1
        )

    def contains(self, other: "Rect") -> bool:
        return (
            self.x0 <= other.x0
            and self.y0 <= other.y0
            and other.x1 <= self.x1
            and other.y1 <= self.y1
        )


@dataclass(frozen=True)
class Crop:
    x: int
    y: int
    width: int
    height: int

    @property
    def area(self) -> int:
        return self.width * self.height

    @property
    def scale(self) -> int:
        """The k in width=4k, height=5k."""
        return self.width // 4

    @property
    def rect(self) -> Rect:
        return Rect(self.x, self.y, self.x + self.width, self.y + self.height)

    def as_dict(self) -> dict:
        return {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "area": self.area,
            "scale": self.scale,
        }


def _placement_bounds(
    image_width: int,
    image_height: int,
    selected: Rect,
    crop_width: int,
    crop_height: int,
) -> tuple[int, int, int, int] | None:
    """Integer inclusive x/y range for crop top-left positions that both
    stay inside the image and fully contain the selected person."""
    ax0 = max(0, selected.x1 - crop_width)
    ax1 = min(selected.x0, image_width - crop_width)
    ay0 = max(0, selected.y1 - crop_height)
    ay1 = min(selected.y0, image_height - crop_height)
    if ax0 > ax1 or ay0 > ay1:
        return None
    return ax0, ax1, ay0, ay1


def _forbidden_placements(
    forbidden: Iterable[Rect],
    crop_width: int,
    crop_height: int,
    ax0: int,
    ax1: int,
    ay0: int,
    ay1: int,
) -> list[tuple[int, int, int, int]]:
    """Rectangles (half-open) in top-left placement space that would make
    the crop overlap a forbidden box.  Clipped to the allowed placement
    region."""
    out: list[tuple[int, int, int, int]] = []
    for box in forbidden:
        # crop [x, x+w) overlaps [bx0, bx1) iff x <= bx1-1 and x >= bx0-w+1
        x0 = max(box.x0 - crop_width + 1, ax0)
        x1 = min(box.x1, ax1 + 1)
        y0 = max(box.y0 - crop_height + 1, ay0)
        y1 = min(box.y1, ay1 + 1)
        if x0 < x1 and y0 < y1:
            out.append((x0, x1, y0, y1))
    return out


def _y_gaps(
    active: dict[tuple[int, int], int], ay0: int, ay1: int
) -> list[tuple[int, int]]:
    """Inclusive y ranges not covered by any active forbidden rectangle."""
    intervals = sorted((y0, y1) for (y0, y1), count in active.items() if count > 0)
    gaps: list[tuple[int, int]] = []
    cursor = ay0
    for y0, y1 in intervals:
        if y1 <= cursor:
            continue
        if y0 > cursor:
            gaps.append((cursor, y0 - 1))
        cursor = max(cursor, y1)
        if cursor > ay1:
            break
    if cursor <= ay1:
        gaps.append((cursor, ay1))
    return gaps


def _uncovered_regions(
    ax0: int,
    ax1: int,
    ay0: int,
    ay1: int,
    forbidden_rects: list[tuple[int, int, int, int]],
) -> list[tuple[int, int, int, int]]:
    """Return the legal placement region as inclusive rectangles.

    Each returned region is a maximal x-slab by uncovered-y-gap product
    produced by a sweep over the at most 2*n rectangle edges.
    """
    events: dict[int, list[tuple[int, int, int]]] = {}
    for x0, x1, y0, y1 in forbidden_rects:
        events.setdefault(x0, []).append((y0, y1, 1))
        events.setdefault(x1, []).append((y0, y1, -1))

    xs = sorted({ax0, ax1 + 1} | {x for x in events if ax0 <= x <= ax1 + 1})
    active: dict[tuple[int, int], int] = {}
    regions: list[tuple[int, int, int, int]] = []

    for index in range(len(xs) - 1):
        x = xs[index]
        for y0, y1, delta in events.get(x, ()):
            count = active.get((y0, y1), 0) + delta
            if count > 0:
                active[(y0, y1)] = count
            else:
                active.pop((y0, y1), None)
        next_x = xs[index + 1]
        if x > ax1 or x >= next_x:
            continue
        for gy0, gy1 in _y_gaps(active, ay0, ay1):
            regions.append((x, next_x - 1, gy0, gy1))
    return regions


def _legal_regions(
    image_width: int,
    image_height: int,
    selected: Rect,
    forbidden: Iterable[Rect],
    crop_width: int,
    crop_height: int,
) -> list[tuple[int, int, int, int]]:
    bounds = _placement_bounds(
        image_width, image_height, selected, crop_width, crop_height
    )
    if bounds is None:
        return []
    ax0, ax1, ay0, ay1 = bounds
    rects = _forbidden_placements(
        forbidden, crop_width, crop_height, ax0, ax1, ay0, ay1
    )
    return _uncovered_regions(ax0, ax1, ay0, ay1, rects)


def find_best_crop(
    image_width: int,
    image_height: int,
    selected: Rect,
    forbidden: Iterable[Rect],
) -> Crop | None:
    """Largest-area 4:5 crop containing *selected* and touching no
    forbidden box.  Among equal-area crops, the one whose top-left is
    closest to centring the selected person wins.

    Returns ``None`` when no whole-pixel 4:5 crop exists.
    """
    forbidden = list(forbidden)
    if image_width < 4 or image_height < 5:
        return None
    if selected.width <= 0 or selected.height <= 0:
        return None

    min_k = max(
        1,
        (selected.width + 3) // 4,
        (selected.height + 4) // 5,
    )
    max_k = min(image_width // 4, image_height // 5)
    if min_k > max_k:
        return None

    def legal(k: int) -> list[tuple[int, int, int, int]]:
        return _legal_regions(
            image_width, image_height, selected, forbidden, 4 * k, 5 * k
        )

    if not legal(min_k):
        return None

    # Feasibility is monotone: any legal k crop contains a legal (k-1)
    # crop around the same selected box, so binary search is exact.
    low, high = min_k, max_k
    while low < high:
        mid = (low + high + 1) // 2
        if legal(mid):
            low = mid
        else:
            high = mid - 1

    width, height = 4 * low, 5 * low
    regions = legal(low)
    if not regions:  # defensive; monotonicity guarantees this is not reached
        return None

    target_x = (selected.x0 + selected.x1) / 2 - width / 2
    target_y = (selected.y0 + selected.y1) / 2 - height / 2

    best_key: tuple[float, int, int] | None = None
    best_xy = (0, 0)
    for rx0, rx1, ry0, ry1 in regions:
        px = min(max(round(target_x), rx0), rx1)
        py = min(max(round(target_y), ry0), ry1)
        key = ((px - target_x) ** 2 + (py - target_y) ** 2, py, px)
        if best_key is None or key < best_key:
            best_key = key
            best_xy = (px, py)

    return Crop(best_xy[0], best_xy[1], width, height)
