from freefall.capture.roi import choose_roi, _round_out


def test_large_foreground_gets_padded_roi():
    r = choose_roi(1280, 800, (200, 100, 600, 400), padding=20)
    assert r is not None
    x, y, w, h = r
    assert x <= 180 and y <= 80 and x + w >= 820 and y + h >= 520


def test_maximised_or_tiny_window_falls_back_to_full_screen():
    assert choose_roi(1280, 800, (0, 0, 1280, 800)) is None
    assert choose_roi(1280, 800, (10, 10, 40, 30)) is None
    assert choose_roi(1280, 800, None) is None


def test_rect_is_rounded_out_and_clipped():
    assert _round_out((15, 9, 22, 20), 100, 80) == (8, 8, 32, 24)
    assert _round_out((-5, -5, 20, 20), 100, 80) == (0, 0, 16, 16)


def test_previous_roi_only_sticks_when_centre_is_still_inside_it():
    prev = (100, 100, 500, 400)
    # same window, small move: previous rectangle is unioned for stability
    r = choose_roi(1280, 800, (120, 120, 450, 350), prev)
    assert r is not None and r[0] <= 100 and r[1] <= 100
    # totally different window: previous rectangle is ignored
    r2 = choose_roi(1280, 800, (700, 500, 300, 200), prev)
    assert r2 is not None and r2[0] >= 600


def test_roi_never_exceeds_max_fraction():
    r = choose_roi(1000, 800, (20, 20, 800, 700), max_fraction=0.5)
    assert r is None or r[2] * r[3] < 500 * 800
