"""Write the example COGs to examples/data/cogs (seeded: the same files every
run). The notebooks and tests make them on the fly with
georest.cog.make_test_cogs; this keeps a copy in the repository for browsing
and for tools that want files on disk.

    python scripts/make_test_cogs.py
"""
import pathlib

from georest.cog import make_test_cogs

OUT = pathlib.Path(__file__).resolve().parents[1] / "examples" / "data" / "cogs"

if __name__ == "__main__":
    paths = make_test_cogs(OUT)
    n = sum(len(v) if isinstance(v, dict) else 1 for v in paths.values())
    print(f"Wrote {n} files to {OUT}")
