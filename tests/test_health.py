import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = (ROOT / "crate.py").read_text(encoding="utf-8")
MAX_CC = 10
MAX_LINES = 60
# Framework overrides and the entry point have no call site by design.
EXEMPT = {"main", "redirect_request", "do_GET", "do_POST", "log_message"}
_NESTED = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def cyclomatic(func):
    """McCabe CC of one function; nested defs/classes/lambdas are measured on their own."""
    total = 1
    stack = list(func.body)
    while stack:
        node = stack.pop()
        if isinstance(node, _NESTED):
            continue
        if isinstance(node, (ast.If, ast.For, ast.While, ast.ExceptHandler,
                             ast.IfExp, ast.comprehension)):
            total += 1
        elif isinstance(node, ast.BoolOp):
            total += len(node.values) - 1
        stack.extend(ast.iter_child_nodes(node))
    return total


def _functions():
    return [n for n in ast.walk(ast.parse(SRC)) if isinstance(n, ast.FunctionDef)]


class HealthTests(unittest.TestCase):
    def test_complexity_threshold(self):
        bad = {f.name: cyclomatic(f) for f in _functions() if cyclomatic(f) > MAX_CC}
        self.assertEqual(bad, {}, f"functions over CC {MAX_CC}")

    def test_function_length(self):
        bad = {f.name: f.end_lineno - f.lineno + 1 for f in _functions()
               if f.end_lineno - f.lineno + 1 > MAX_LINES}
        self.assertEqual(bad, {}, f"functions over {MAX_LINES} lines")

    def test_no_orphaned_module_functions(self):
        tests_src = "\n".join(p.read_text(encoding="utf-8")
                              for p in (ROOT / "tests").glob("*.py") if p.name != "test_health.py")
        orphans = []
        for node in ast.parse(SRC).body:
            if not isinstance(node, ast.FunctionDef) or node.name in EXEMPT:
                continue
            pat = re.compile(rf"\b{re.escape(node.name)}\b")
            if len(pat.findall(SRC)) < 2 and not pat.search(tests_src):
                orphans.append(node.name)
        self.assertEqual(orphans, [])


if __name__ == "__main__":
    unittest.main()
