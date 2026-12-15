"""Status bars for work that takes a while: drawn in place in a notebook
(the saved notebook keeps the final state), one line per finished step
elsewhere. Shared by the HRRR, GFS and WindNinja downloads, discover.search
and the STAC searches across catalogs.

Copyright 2026 Ryan Rock and Ian Housman

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0
"""
from __future__ import annotations

import threading
import time


def in_notebook() -> bool:
    try:
        from IPython import get_ipython

        shell = get_ipython()
        return shell is not None and "IPKernelApp" in shell.config
    except Exception:
        return False


class _NotebookBar:
    """A status bar drawn as a display that updates in place. Unlike a
    widget, the saved notebook keeps its final state, so the file shows what
    happened rather than a bar stuck at 0%."""

    def __init__(self, total, desc, unit="hours", eta=True):
        from IPython.display import display

        self.total, self.desc, self.n, self.unit, self.eta = total, desc, 0, unit, eta
        self.postfix = ""
        self.start = time.time()
        self.handle = display(self, display_id=True)

    def update(self, n=1):
        self.n += n

    def set_postfix_str(self, text, refresh=True):
        self.postfix = text
        if refresh:
            self.handle.update(self)

    def close(self):
        self.handle.update(self)

    def _numbers(self):
        elapsed = time.time() - self.start
        left = elapsed / self.n * (self.total - self.n) if self.n and self.eta else None
        timing = f"{elapsed:.1f} s" + (f", about {left:.0f} s left" if left else "")
        return f"{self.n}/{self.total} {self.unit}, {timing}"

    def __repr__(self):
        filled = int(round(20 * self.n / max(self.total, 1)))
        return f"{self.desc} [{'#' * filled}{'.' * (20 - filled)}] {self._numbers()} | {self.postfix}"

    def _repr_html_(self):
        from html import escape

        return (f'<div style="font-family:monospace;font-size:12px;line-height:1.6">'
                f'<b>{escape(self.desc)}</b> <progress value="{self.n}" max="{self.total}" '
                f'style="width:220px;vertical-align:middle"></progress> {escape(self._numbers())}'
                f'<br>{escape(self.postfix)}</div>')


class _PrintBar(_NotebookBar):
    """Outside a notebook: one line per finished hour."""

    def __init__(self, total, desc, unit="hours", eta=True):
        self.total, self.desc, self.n, self.unit, self.eta = total, desc, 0, unit, eta
        self.postfix = ""
        self.start = time.time()
        self._printed = 0

    def set_postfix_str(self, text, refresh=True):
        self.postfix = text
        if self.n > self._printed:
            self._printed = self.n
            print(f"  {self._numbers()} | {text}", flush=True)

    def close(self):
        pass


def status_bar(total, desc, unit="steps", eta=True, notebook=None):
    """A bar for ``total`` ``unit``: in place in a notebook, printed lines
    elsewhere. ``notebook`` overrides the detection."""
    nb = in_notebook() if notebook is None else notebook
    return _NotebookBar(total, desc, unit, eta) if nb else _PrintBar(total, desc, unit, eta)


class _Status:
    """Counts shown in the status bar, shared by the worker threads: how many
    hours are in each stage, the totals ``summary`` describes, and the hour
    done last. WindNinja's runs use it with their own stages and summary."""

    def __init__(self, bar, stages=("fetching", "decoding", "writing"), summary=None):
        self.bar = bar
        self.lock = threading.Lock()
        self.stage = {s: 0 for s in stages}
        self.fetched = self.written = 0
        self.last = ""
        self.summary = summary or (lambda st: f"{st.fetched / 1e6:.1f} MB fetched, {st.written / 1e6:.2f} MB written")

    def enter(self, stage):
        with self.lock:
            self.stage[stage] += 1
            self._show()

    def leave(self, stage):
        with self.lock:
            self.stage[stage] -= 1

    def done(self, note, fetched=0, written=0):
        with self.lock:
            self.fetched += fetched
            self.written += written
            self.last = note
            if self.bar is not None:
                self.bar.update(1)
            self._show()

    def _show(self):
        if self.bar is None:
            return
        busy = ", ".join(f"{k} {v}" for k, v in self.stage.items() if v)
        self.bar.set_postfix_str(f"{busy or 'idle'} | {self.summary(self)} | last done: {self.last or 'none yet'}",
                                 refresh=True)
