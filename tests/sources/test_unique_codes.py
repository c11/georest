"""Class counting without sorting every pixel: _unique_rows gives what
np.unique gives (values in order, each pixel's position among them) for
class values, and falls back to np.unique for anything else."""
import time

import numpy as np
import pytest

from georest.sources import _base
from georest.sources._base import _unique_rows


def _reference(cols):
    if len(cols) == 1:
        u, inv = np.unique(cols[0], return_inverse=True)
        return u[:, None], np.asarray(inv).ravel()
    u, inv = np.unique(np.stack(cols, axis=1), axis=0, return_inverse=True)
    return u, np.asarray(inv).ravel()


CASES = {
    "classes": [np.array([3, 1, 2, 3, 3, 11, 1], float)],
    "negative": [np.array([-5, 0, 7, -5, 2], float)],
    "one value": [np.full(9, 4.0)],
    "empty": [np.array([], float)],
    "fractions": [np.array([0.25, 0.5, 0.25, 1.0])],
    "huge range": [np.array([0, 1e12, 5, 0], float)],
    "pairs": [np.array([1, 2, 2, 1, 1, 11], float), np.array([2, 2, 1, 1, 2, 11], float)],
    "pairs with fractions": [np.array([1, 2, 2], float), np.array([0.5, 2, 0.5], float)],
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_unique_rows_is_np_unique(name):
    cols = CASES[name]
    got_u, got_inv = _unique_rows(cols)
    ref_u, ref_inv = _reference(cols)
    np.testing.assert_array_equal(got_u, ref_u)
    np.testing.assert_array_equal(got_inv, ref_inv)


def test_random_classes_match_np_unique():
    rng = np.random.default_rng(0)
    a = rng.integers(0, 12, 200_000).astype(float)
    b = rng.integers(0, 12, 200_000).astype(float)
    for cols in ([a], [a, b]):
        got_u, got_inv = _unique_rows(cols)
        ref_u, ref_inv = _reference(cols)
        np.testing.assert_array_equal(got_u, ref_u)
        np.testing.assert_array_equal(got_inv, ref_inv)


def test_class_pairs_are_counted_without_sorting(monkeypatch):
    """Two million pixel pairs of classes: counted by value, not by sorting
    rows (np.unique along an axis takes seconds on this)."""
    calls = []
    real = np.unique

    def spy(*a, **k):
        calls.append(len(np.ravel(a[0])))
        return real(*a, **k)

    monkeypatch.setattr(_base.np, "unique", spy)
    rng = np.random.default_rng(1)
    a = rng.integers(1, 12, 2_000_000).astype(float)
    b = rng.integers(1, 12, 2_000_000).astype(float)
    t = time.perf_counter()
    _unique_rows([a, b])
    assert not [n for n in calls if n > 1000], "sorted every pixel"
    assert time.perf_counter() - t < 2.0
