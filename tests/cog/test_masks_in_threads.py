"""Masks are drawn one at a time. Collection.reduce reads its items on threads, and
rasterio's rasterize, when two calls overlap, can warn NotGeoreferencedWarning
about the other thread's in-memory dataset, although every mask has its
transform: the warning printed under a notebook cell."""
import threading
import time

from rasterio.transform import from_bounds

import georest.cog._source as cs

SQUARE = {"type": "Polygon", "coordinates": [[(10, 10), (90, 10), (90, 90), (10, 90), (10, 10)]]}


def test_masks_drawn_on_threads_never_overlap(monkeypatch):
    inside, most = [0], [0]
    count = threading.Lock()

    def slow_mask(*args, **kwargs):
        with count:
            inside[0] += 1
            most[0] = max(most[0], inside[0])
        time.sleep(0.01)
        with count:
            inside[0] -= 1

    monkeypatch.setattr(cs, "geometry_mask", slow_mask)
    threads = [threading.Thread(target=cs._geometry_mask, args=([SQUARE], (100, 100),
                                                                 from_bounds(0, 0, 100, 100, 100, 100)))
               for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert most[0] == 1
