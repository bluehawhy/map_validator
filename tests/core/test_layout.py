"""Static smoke checks: no Windows application is opened."""
import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]


class LayoutTests(unittest.TestCase):
    def test_main_and_resources_exist(self):
        for relative in ("main.py", "ui/screens/main_window.py",
                         "ui/resources/style.qss", "src/core/app_logging.py",
                         "src/analysis/input_tool/color_ranges.json"):
            with self.subTest(relative=relative):
                self.assertTrue((ROOT / relative).is_file())
        self.assertFalse((ROOT / "map_validator").is_dir())

    def test_python_sources_parse_and_project_imports_resolve(self):
        paths = [ROOT / "main.py"]
        for folder in ("src", "ui", "tests"):
            paths.extend((ROOT / folder).rglob("*.py"))
        for path in paths:
            with self.subTest(path=path.relative_to(ROOT)):
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom):
                        self.assertFalse(node.level, f"Use explicit src/ui imports: {path}:{node.lineno}")
                        modules = [node.module or ""]
                    elif isinstance(node, ast.Import):
                        modules = [alias.name for alias in node.names]
                    else:
                        continue
                    for module in modules:
                        root = module.split(".")[0]
                        self.assertNotIn(root, ("map_validator", "UI"),
                                         f"Legacy import: {path}:{node.lineno}")
                        if root in ("src", "ui"):
                            candidate = ROOT.joinpath(*module.split("."))
                            self.assertTrue(candidate.with_suffix(".py").is_file() or
                                            (candidate / "__init__.py").is_file(),
                                            f"{path}:{node.lineno}: {module}")
