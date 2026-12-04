"""analyze_complexity: the Time Complexity tool.

Reads a case's source code and estimates each function's worst-case Big-O by
looking at the code's structure. It never runs or times the code.

Rules it follows:
  * each loop (for, while, list/set/dict comprehension, generator) multiplies
    the work by n
  * a loop over a fixed range, like range(10), does not grow with the input
  * built-ins that touch a whole collection (sum, max, min, list(...), ...)
    cost n; sorted(...) and .sort() cost n log n
  * calling another function from the same file adds that function's cost
  * recursion is reported as "could not determine" instead of guessed

n means the size of the function's input, such as the length of a list.

Quick test from the project folder:
    python agent/complexity_tool.py duplicate_finder
"""
import ast
import json
import sys
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(AGENT_DIR.parent))
import tools  # noqa: E402  (the supplied tools.py: gives us the case list and file paths)

# Our extra case (duplicate_finder) lives in personal_tests/, outside the supplied files.
_PERSONAL_CASES = tools.ROOT / "personal_tests" / "cases.json"
if _PERSONAL_CASES.exists():
    tools.CASES.update(json.loads(_PERSONAL_CASES.read_text(encoding="utf-8")))

COLLECTION_BUILTINS = {"sum", "min", "max", "any", "all", "list", "set", "tuple",
                       "dict", "frozenset", "sorted"}
LINEAR_METHODS = {"count", "index", "remove", "copy", "extend"}  # list methods that touch every item
COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)

TOOL_DESCRIPTION = {
    "name": "analyze_complexity",
    "description": (
        "Estimate the worst-case Big-O time complexity of every function in a bundled case "
        "by reading the structure of its source code: loops, nested loops, comprehensions, "
        "whole-collection built-ins, calls between functions, and recursion. Returns each "
        "function's Big-O with the exact lines that justify it, plus assumptions. "
        "This is a static estimate from the code, not a timing measurement."
    ),
}


def big_o(cost):
    """Turn (power of n, log factor) into text such as O(1), O(n), O(n^2), O(n log n)."""
    power, logs = cost
    if power == 0 and logs == 0:
        return "O(1)"
    parts = []
    if power == 1:
        parts.append("n")
    elif power > 1:
        parts.append(f"n^{power}")
    if logs:
        parts.append("log n")
    return "O(" + " ".join(parts) + ")"


def _is_fixed_range(node):
    """True for range(10) or range(2, 5): a loop that never grows with the input."""
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "range" and node.args
            and all(isinstance(a, ast.Constant) for a in node.args))


class _Analyzer:
    def __init__(self, functions):
        self.functions = functions      # "name" or "Class.method" -> FunctionDef
        self.results = {}
        self.in_progress = set()

    def analyze(self, name):
        if name in self.results:
            return self.results[name]
        if name in self.in_progress:   # A calls B calls A: recursion
            return None
        self.in_progress.add(name)
        info = {"cost": (0, 0), "why": [], "assumptions": [], "recursive": False}
        for stmt in self.functions[name].body:
            self._visit(stmt, 0, name, info)
        self.in_progress.discard(name)
        self.results[name] = info
        return info

    @staticmethod
    def _bump(info, cost):
        info["cost"] = max(info["cost"], cost)

    def _visit(self, node, depth, fname, info):
        # Code inside a nested def/class/lambda doesn't run unless it's called.
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            return

        if isinstance(node, (ast.For, ast.AsyncFor)):
            self._visit(node.iter, depth, fname, info)
            if _is_fixed_range(node.iter):
                inner = depth
                info["why"].append(f"line {node.lineno}: loop over `{ast.unparse(node.iter)}`, a fixed "
                                   "number of times, so it does not grow with the input")
            else:
                inner = depth + 1
                self._bump(info, (inner, 0))
                info["why"].append(f"line {node.lineno}: for-loop over `{ast.unparse(node.iter)}` "
                                   f"(loop nesting depth {inner})")
            for child in node.body + node.orelse:
                self._visit(child, inner, fname, info)
            return

        if isinstance(node, ast.While):
            inner = depth + 1
            self._bump(info, (inner, 0))
            info["why"].append(f"line {node.lineno}: while-loop (loop nesting depth {inner})")
            info["assumptions"].append(f"line {node.lineno}: the while-loop is assumed to run up to n times")
            self._visit(node.test, inner, fname, info)
            for child in node.body + node.orelse:
                self._visit(child, inner, fname, info)
            return

        if isinstance(node, COMPREHENSIONS):
            inner = depth
            for gen in node.generators:
                self._visit(gen.iter, inner, fname, info)
                if not _is_fixed_range(gen.iter):
                    inner += 1
                    info["why"].append(f"line {node.lineno}: comprehension/generator loops over "
                                       f"`{ast.unparse(gen.iter)}` (loop nesting depth {inner})")
                for cond in gen.ifs:
                    self._visit(cond, inner, fname, info)
            self._bump(info, (inner, 0))
            parts = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
            for part in parts:
                self._visit(part, inner, fname, info)
            return

        if isinstance(node, ast.Call):
            self._visit_call(node, depth, fname, info)

        if isinstance(node, ast.Compare) and any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops):
            info["assumptions"].append(
                f"line {node.lineno}: `{ast.unparse(node)}` checks membership. That is O(1) for a set or "
                "dict but O(n) for a list; it was not counted as a loop")

        for child in ast.iter_child_nodes(node):
            self._visit(child, depth, fname, info)

    def _visit_call(self, node, depth, fname, info):
        func = node.func
        callee = None
        if isinstance(func, ast.Name):
            if func.id in COLLECTION_BUILTINS and node.args and not isinstance(node.args[0], COMPREHENSIONS):
                logs = 1 if func.id == "sorted" else 0
                self._bump(info, (depth + 1, logs))
                info["why"].append(f"line {node.lineno}: `{func.id}(...)` goes through every item"
                                   + (" and sorts them (n log n)" if logs else ""))
            callee = func.id
        elif isinstance(func, ast.Attribute):
            if func.attr == "sort":
                self._bump(info, (depth + 1, 1))
                info["why"].append(f"line {node.lineno}: `.sort()` sorts every item (n log n)")
            elif func.attr in LINEAR_METHODS:
                self._bump(info, (depth + 1, 0))
                info["why"].append(f"line {node.lineno}: `.{func.attr}(...)` goes through every item "
                                   "(assuming a list)")
            if isinstance(func.value, ast.Name) and func.value.id == "self" and "." in fname:
                callee = fname.split(".")[0] + "." + func.attr

        if callee is None or callee not in self.functions:
            return
        if callee == fname:
            info["recursive"] = True
            info["why"].append(f"line {node.lineno}: `{fname}` calls itself (recursion)")
            return
        sub = self.analyze(callee)
        if sub is None or sub["recursive"]:
            info["recursive"] = True
            info["why"].append(f"line {node.lineno}: calls `{callee}`, which is recursive")
            return
        cost = (depth + sub["cost"][0], sub["cost"][1])
        self._bump(info, cost)
        info["why"].append(f"line {node.lineno}: calls `{callee}`, which is {big_o(sub['cost'])}")


def analyze_complexity(case_id):
    """Return a Big-O estimate for each function in the selected case's source code."""
    case = tools._case(case_id)
    source = (tools.ROOT / case["source"]).read_text()
    tree = ast.parse(source)

    functions = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions[node.name] = node
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    functions[f"{node.name}.{item.name}"] = item

    analyzer = _Analyzer(functions)
    results = []
    for name, node in functions.items():
        info = analyzer.analyze(name)
        why = info["why"] or ["No loops, recursion, or whole-collection operations: it does the same "
                              "fixed amount of work whatever the input."]
        results.append({
            "function": name,
            "line": node.lineno,
            "big_o": "could not determine (recursive)" if info["recursive"] else big_o(info["cost"]),
            "why": why,
            "assumptions": info["assumptions"],
            "_cost": info["cost"],
            "_recursive": info["recursive"],
        })

    known = [r for r in results if not r["_recursive"]]
    slowest = max(known, key=lambda r: r["_cost"]) if known else None
    for r in results:
        r.pop("_cost")
        r.pop("_recursive")

    return {
        "case_id": case_id,
        "method": "Static analysis: the tool read the source code's structure. "
                  "The code was not run or timed.",
        "input_size": "n = the size of the function's input, such as the number of items in a list.",
        "functions": results,
        "slowest": {"function": slowest["function"], "big_o": slowest["big_o"]} if slowest else None,
        "general_assumptions": [
            "Worst case: every loop is assumed to run to the end, though an early return can stop sooner.",
            "Simple operations (+, -, ==, indexing, len(), one dict/set lookup) count as O(1).",
            "Numbers are assumed to be ordinary-sized; arithmetic on enormous integers is slower.",
        ],
    }


if __name__ == "__main__":
    print(json.dumps(analyze_complexity(sys.argv[1] if len(sys.argv) > 1 else "calculator"), indent=2))
