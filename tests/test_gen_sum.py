"""Generators must give the same data on every supported Python. No model calls."""
import random
import sys

import pytest

from mockmcp.gen import _sum


def test_sum_carries_the_rounding_error():
    assert _sum([0.1] * 10) == 1.0 and _sum([1e16, 1.0, -1e16]) == 1.0
    assert _sum([1, 2, 3]) == 6 and isinstance(_sum([1, 2, 3]), int) and _sum([]) == 0
    assert _sum(x for x in (1, 0.5)) == 1.5


@pytest.mark.skipif(sys.version_info < (3, 12), reason="the built-in this copies came with 3.12")
def test_sum_is_the_built_in_of_3_12():
    rng = random.Random(1)
    for _ in range(2000):
        xs = [rng.choice((rng.uniform(-1e6, 1e6), round(rng.uniform(0, 99), 2), rng.randrange(1000))) for _ in range(rng.randrange(40))]
        assert _sum(xs) == sum(xs)
