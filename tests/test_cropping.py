"""Tests for the consent-aware largest 4:5 crop search."""

from __future__ import annotations

import random
import time

import pytest

from cropping import Crop, Rect, find_best_crop


def top_lefts(crop: Crop):
    return crop.x, crop.y


def brute_force_best(width, height, selected, forbidden, step=1):
    """Exhaustive reference used only by tests (small images)."""
    best = None
    for k in range(1, min(width // 4, height // 5) + 1):
        w, h = 4 * k, 5 * k
        for x in range(0, width - w + 1, step):
            for y in range(0, height - h + 1, step):
                rect = Rect(x, y, x + w, y + h)
                if not rect.contains(selected):
                    continue
                if any(rect.intersects(f) for f in forbidden):
                    continue
                area = w * h
                if best is None or area > best[0]:
                    best = (area, Crop(x, y, w, h))
    return best[1] if best else None


def test_largest_ratio_crop_with_no_forbidden_boxes():
    crop = find_best_crop(1000, 900, Rect(400, 300, 500, 500), [])
    assert crop is not None
    assert crop.width == 720 and crop.height == 900  # 180*4 x 180*5
    assert crop.width * 5 == crop.height * 4
    assert crop.rect.contains(Rect(400, 300, 500, 500))
    assert 0 <= crop.x <= 1000 - crop.width
    assert 0 <= crop.y <= 900 - crop.height


def test_crop_is_pixel_aligned_and_contains_selected():
    selected = Rect(11, 17, 63, 101)
    crop = find_best_crop(500, 500, selected, [])
    assert crop is not None
    for value in (crop.x, crop.y, crop.width, crop.height):
        assert isinstance(value, int)
    assert crop.width % 4 == 0 and crop.height % 5 == 0
    assert crop.width * 5 == crop.height * 4
    assert crop.rect.contains(selected)


def test_avoids_forbidden_pixels_and_allows_touching_edges():
    # Forbidden box occupies the right 300 px of the image.  The largest
    # crop is 700x875 and must stop exactly at the forbidden box's x0.
    forbidden = [Rect(700, 0, 1000, 1000)]
    selected = Rect(100, 100, 500, 700)
    crop = find_best_crop(1000, 1000, selected, forbidden)
    assert crop is not None
    assert crop.width == 700 and crop.height == 875
    assert crop.x + crop.width == 700  # touches but does not overlap
    assert not crop.rect.intersects(forbidden[0])
    assert crop.rect.contains(selected)


def test_touching_a_forbidden_box_is_allowed():
    # Selected is immediately left of a forbidden box.  The largest crop
    # should end exactly at the forbidden box's x0.
    selected = Rect(0, 0, 400, 400)
    forbidden = [Rect(400, 0, 800, 800)]
    crop = find_best_crop(800, 800, selected, forbidden)
    assert crop is not None
    assert crop.x + crop.width <= 400
    assert not crop.rect.intersects(forbidden[0])


def test_no_crop_when_selected_box_cannot_fit_4x5():
    # 1000 wide but only 4 tall: no 4:5 rectangle of positive size fits.
    assert find_best_crop(1000, 4, Rect(0, 0, 10, 4), []) is None
    # A selected box taller than any 5k that fits the 100 px height.
    assert find_best_crop(40, 100, Rect(0, 0, 5, 100), []) is None
    # A selected box wider than any 4k that fits the 50 px width.
    assert find_best_crop(50, 100, Rect(0, 0, 50, 10), []) is None


def test_revoked_box_blocks_all_crops_when_it_surrounds_everything():
    # Forbidden box covers the whole image except nothing -> impossible.
    selected = Rect(10, 10, 20, 20)
    assert find_best_crop(100, 100, selected, [Rect(0, 0, 100, 100)]) is None


def test_selected_box_outside_image_returns_none():
    assert find_best_crop(100, 100, Rect(90, 10, 120, 30), []) is None


def test_crop_result_matches_brute_force_area_on_random_cases():
    rng = random.Random(20261127)
    for _ in range(120):
        width = rng.randint(5, 120)
        height = rng.randint(5, 120)
        x0 = rng.randint(0, width - 1)
        y0 = rng.randint(0, height - 1)
        selected = Rect(x0, y0, rng.randint(x0 + 1, width), rng.randint(y0 + 1, height))
        forbidden = []
        for _ in range(rng.randint(0, 4)):
            fx0 = rng.randint(0, width - 1)
            fy0 = rng.randint(0, height - 1)
            forbidden.append(
                Rect(fx0, fy0, rng.randint(fx0 + 1, width), rng.randint(fy0 + 1, height))
            )
        expected = brute_force_best(width, height, selected, forbidden)
        actual = find_best_crop(width, height, selected, forbidden)

        if expected is None:
            assert actual is None, (width, height, selected, forbidden, actual)
            continue
        assert actual is not None, (width, height, selected, forbidden)
        assert actual.area == expected.area, (
            width,
            height,
            selected,
            forbidden,
            actual,
            expected,
        )
        assert actual.width * 5 == actual.height * 4
        assert actual.rect.contains(selected)
        assert all(not actual.rect.intersects(f) for f in forbidden)
        assert 0 <= actual.x <= width - actual.width
        assert 0 <= actual.y <= height - actual.height


def test_does_not_scan_pixel_positions_for_max_size_image():
    """A 6000x6000 photo with 20 boxes must be answered quickly.

    A per-pixel position scan would be ~36M placements per candidate size;
    the sweep-and-binary-search approach is milliseconds.
    """
    width = height = 6000
    # 19 unconsented people stand in two columns far left and far right,
    # leaving a clear central corridor around the selected person.
    selected = Rect(2500, 2000, 2700, 3400)
    forbidden = []
    for index in range(19):
        x = 300 if index % 2 == 0 else 5500
        y = 300 + (index // 2) * 550
        forbidden.append(Rect(x, y, x + 150, min(6000, y + 400)))

    started = time.perf_counter()
    crop = find_best_crop(width, height, selected, forbidden)
    elapsed = time.perf_counter() - started

    assert crop is not None
    assert crop.width * 5 == crop.height * 4
    assert crop.rect.contains(selected)
    assert all(not crop.rect.intersects(f) for f in forbidden)
    assert elapsed < 1.0, f"crop search took {elapsed:.3f}s"


def test_gap_between_forbidden_boxes_can_hold_crop():
    # Two forbidden towers with a vertical gap; selected sits inside it.
    forbidden = [Rect(0, 0, 1000, 400), Rect(0, 900, 1000, 1400)]
    selected = Rect(400, 500, 700, 800)
    crop = find_best_crop(1000, 1400, selected, forbidden)
    assert crop is not None
    assert crop.y >= 400 and crop.y + crop.height <= 900
    assert all(not crop.rect.intersects(f) for f in forbidden)


def test_equal_area_prefers_centred_crop():
    selected = Rect(450, 450, 550, 550)
    crop = find_best_crop(1000, 1000, selected, [])
    assert crop is not None
    # Full height, 800 wide; centred horizontally would be x=100.
    assert crop.height == 1000 and crop.width == 800
    assert crop.x == 100


@pytest.mark.parametrize(
    "width,height,step",
    [
        (48, 40, 1),
        (60, 50, 2),
        (37, 41, 1),
        (80, 65, 3),
    ],
)
def test_brute_force_over_dense_forbidden_layouts(width, height, step):
    rng = random.Random(width * 1000 + height)
    for _ in range(40):
        x0 = rng.randint(0, width - 2)
        y0 = rng.randint(0, height - 2)
        selected = Rect(x0, y0, rng.randint(x0 + 1, width), rng.randint(y0 + 1, height))
        forbidden = []
        for _ in range(rng.randint(1, 8)):
            fx0 = rng.randint(0, width - 1)
            fy0 = rng.randint(0, height - 1)
            forbidden.append(
                Rect(fx0, fy0, rng.randint(fx0 + 1, width), rng.randint(fy0 + 1, height))
            )
        expected = brute_force_best(width, height, selected, forbidden)
        actual = find_best_crop(width, height, selected, forbidden)
        if expected is None:
            assert actual is None
        else:
            assert actual is not None
            assert actual.area == expected.area


def test_crop_touching_image_corners_is_valid():
    crop = find_best_crop(400, 500, Rect(0, 0, 10, 10), [])
    assert crop is not None
    assert (crop.x, crop.y) == (0, 0)
    assert crop.width == 400 and crop.height == 500


def test_largest_when_subject_is_at_bottom_right():
    selected = Rect(590, 590, 600, 600)
    crop = find_best_crop(600, 600, selected, [])
    assert crop is not None
    assert crop.width == 480 and crop.height == 600
    assert crop.rect.contains(selected)
    assert crop.x == 120
