"""Every line on the Friends charts gets a color of its own."""

import math
from itertools import combinations

from clippertv.web.rider_colors import PICKED, _to_oklab, rider_color


def test_colors_do_not_repeat_or_look_alike():
    colors = [rider_color(i) for i in range(16)]
    assert tuple(colors[: len(PICKED)]) == PICKED
    labs = [_to_oklab(c) for c in colors]
    assert min(math.dist(a, b) for a, b in combinations(labs, 2)) > 0.08


def test_there_is_always_another_color():
    assert len({rider_color(i) for i in range(60)}) == 60
