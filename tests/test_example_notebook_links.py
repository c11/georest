"""Every example notebook opens in Colab and links its source on GitHub, and
installs its package when it is missing (as on Colab), so the Colab link runs."""
import json
import pathlib

import pytest

EXAMPLES = pathlib.Path(__file__).resolve().parents[1] / "examples"
NOTEBOOKS = sorted(EXAMPLES.glob("*.ipynb"))


def test_there_are_notebooks():
    assert len(NOTEBOOKS) > 5


@pytest.mark.parametrize("nb", NOTEBOOKS, ids=lambda p: p.name)
def test_notebook_has_colab_and_github_links_and_installs(nb):
    cells = json.loads(nb.read_text(encoding="utf-8"))["cells"]
    md = "".join("".join(c["source"]) for c in cells if c["cell_type"] == "markdown")
    assert "https://colab.research.google.com/github/redcastle-resources/georest/blob/main/examples/%s)" % nb.name in md
    assert "https://github.com/" in md and "/blob/main/examples/%s)" % nb.name in md
    # the sources link is the GitHub badge, as in every notebook, pointing at this notebook
    badge = ("[![github](https://img.shields.io/badge/-see%20sources-white?logo=github&labelColor=555)]"
             "(https://github.com/redcastle-resources/georest/blob/main/examples/" + nb.name + ")")
    assert badge in md, "no GitHub sources badge linking this notebook"
    code = ["".join(c["source"]) for c in cells if c["cell_type"] == "code"]
    assert any("except ImportError" in c and "pip" in c for c in code), "no install step for Colab"
