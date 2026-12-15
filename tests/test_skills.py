"""georest.skills: short tested workflows an agent loads only when a request
needs one (the open Agent Skills layout: a folder holding SKILL.md)."""
import ast
import importlib
import re
import unittest

from georest import skills

#: geeViz's own skills: geeViz gathers georest's after its own, and a later
#: skill with the same name replaces the earlier, so these names are taken
GEEVIZ_NAMES = {"fire"}


class Catalog(unittest.TestCase):
    def test_every_skill_has_a_name_and_a_description(self):
        found = skills.list_skills()
        self.assertGreaterEqual(set(found), {"weather", "fire-weather", "lidar"})
        for name, s in found.items():
            with self.subTest(skill=name):
                self.assertRegex(name, r"^[a-z0-9][a-z0-9-]{0,63}$")
                self.assertEqual(s["path"].parent.name, name, "the folder is the skill's name")
                self.assertGreater(len(s["description"]), 60)
                self.assertLessEqual(len(s["description"]), 400, "the description is read on every turn")

    def test_no_skill_replaces_one_of_geeviz(self):
        self.assertFalse(set(skills.list_skills()) & GEEVIZ_NAMES)

    def test_the_index_is_one_line_per_skill(self):
        index = skills.index_markdown()
        lines = [l for l in index.splitlines() if l.strip()]
        self.assertEqual(len(lines), len(skills.list_skills()))
        for name in skills.list_skills():
            self.assertIn(f"`{name}`", index)

    def test_load_skill_returns_the_body_without_front_matter(self):
        body = skills.load_skill("weather")
        self.assertFalse(body.startswith("---"))
        self.assertIn("getHRRR", body)

    def test_an_unknown_skill_names_the_ones_there_are(self):
        with self.assertRaises(LookupError) as cm:
            skills.load_skill("nope")
        self.assertIn("weather", str(cm.exception))

    def test_skills_stay_short(self):
        for name in skills.list_skills():
            with self.subTest(skill=name):
                self.assertLess(len(skills.load_skill(name).splitlines()), 140)


class TheCodeIsReal(unittest.TestCase):
    """A skill is trusted over a lookup, so every georest name in its code
    must exist: a renamed function would otherwise be taught for months."""

    def blocks(self, name):
        return re.findall(r"```python\n(.*?)```", skills.load_skill(name), re.S)

    def test_every_block_parses(self):
        for name in skills.list_skills():
            for i, code in enumerate(self.blocks(name)):
                with self.subTest(skill=name, block=i):
                    ast.parse(code)

    def test_every_georest_import_and_attribute_exists(self):
        for name in skills.list_skills():
            aliases = {}  # a skill's blocks run in order: an import in one serves the next
            for code in self.blocks(name):
                tree = ast.parse(code)
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("georest"):
                        mod = importlib.import_module(node.module)
                        for a in node.names:
                            with self.subTest(skill=name, name=f"{node.module}.{a.name}"):
                                self.assertTrue(hasattr(mod, a.name) or importlib.util.find_spec(
                                    f"{node.module}.{a.name}"), f"{node.module} has no {a.name}")
                            target = getattr(mod, a.name, None)
                            if target is None:
                                target = importlib.import_module(f"{node.module}.{a.name}")
                            aliases[a.asname or a.name] = target
                for node in ast.walk(tree):
                    if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                            and node.value.id in aliases and hasattr(aliases[node.value.id], "__spec__")):
                        with self.subTest(skill=name, name=f"{node.value.id}.{node.attr}"):
                            self.assertTrue(hasattr(aliases[node.value.id], node.attr),
                                            f"{node.value.id} has no {node.attr}")


if __name__ == "__main__":
    unittest.main()
