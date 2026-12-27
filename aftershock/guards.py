"""Does the consumer already handle both versions of the library at this reference?"""
from __future__ import annotations

import ast
import re

IMPORT_ERRORS = {"ImportError", "Exception", "BaseException"}


def _tail(node: ast.AST | None) -> str:
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _head(node: ast.AST) -> str:
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else ""


def assignments(tree: ast.AST) -> dict[str, list[ast.AST]]:
    """Name -> every value this file assigns to it."""
    out: dict[str, list[ast.AST]] = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    out.setdefault(t.id, []).append(n.value)
        elif isinstance(n, (ast.AnnAssign, ast.NamedExpr)) and isinstance(n.target, ast.Name) and n.value is not None:
            out.setdefault(n.target.id, []).append(n.value)
    return out


def checks_library(test: ast.AST, package: str, member: str, imports: dict[str, str],
                   assigned: dict[str, list[ast.AST]], depth: int = 3) -> bool:
    """Does this condition ask which version of the library is installed, or whether it has a feature?
    A check on something else (`sys.version_info`, a user setting) does not count."""
    def from_library(node):
        q = imports.get(_head(node), "")
        return q == package or q.startswith(package + ".")

    for n in ast.walk(test):
        if isinstance(n, (ast.Name, ast.Attribute)):
            name = _tail(n)
            if re.search(rf"{re.escape(package)}.*(version|\d)", name, re.I):          # `click_version_ge_8_2`
                return True
            if name in ("__version__", "version_info", "VERSION") and from_library(n):
                return True
        if isinstance(n, ast.Call) and n.args:
            arg, fn = n.args[0], _tail(n.func)
            named = isinstance(arg, ast.Constant) and str(arg.value).split(".")[0].replace("-", "_") == package
            if fn in ("version", "get_distribution", "find_spec") and named:
                return True
            probe = fn in ("hasattr", "signature") or (fn == "getattr" and len(n.args) == 3)
            if probe and (from_library(arg) or _tail(arg) == member):
                return True
        if depth and isinstance(n, ast.Name) and any(
                checks_library(v, package, member, imports, assigned, depth - 1) for v in assigned.get(n.id, [])):
            return True
    return False


def _caught(handler: ast.ExceptHandler) -> set[str]:
    if handler.type is None:
        return {"BaseException"}
    return {_tail(t) for t in (handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type])}


def _leaves(body: list[ast.stmt]) -> bool:
    return bool(body) and isinstance(body[-1], (ast.Return, ast.Raise, ast.Continue, ast.Break))


def guard(node: ast.AST, parents: dict, package: str, member: str, imports: dict[str, str],
          assigned: dict[str, list[ast.AST]], module_gone: bool = False) -> str:
    """"caught": an import whose failure the code catches. "checked": the reference runs only after the code looked at
    the library's version or features, so which branch runs is not known here. "" otherwise."""
    is_import = isinstance(node, (ast.Import, ast.ImportFrom))
    child, p, same_function = node, parents.get(node), True
    while p is not None:
        if isinstance(p, (ast.If, ast.IfExp)) and child is not p.test and checks_library(p.test, package, member, imports, assigned):
            return "checked"
        if isinstance(p, ast.Try) and same_function:
            if child in p.body:
                for h in p.handlers:
                    names = _caught(h)
                    if is_import and names & (IMPORT_ERRORS | ({"ModuleNotFoundError"} if module_gone else set())):
                        # a handler that raises again only changes the error message
                        return "" if any(isinstance(n, ast.Raise) for n in ast.walk(h)) else "caught"
                    if not is_import and names & {"AttributeError", "TypeError"}:
                        return "checked"
            elif child in p.handlers and _caught(child) & {"ImportError", "ModuleNotFoundError", "AttributeError", "TypeError"}:
                tried = [imports_of(s) for s in p.body if isinstance(s, (ast.Import, ast.ImportFrom))]
                if any(m == package or m.startswith(package + ".") for ms in tried for m in ms):
                    return "checked"          # the old spelling, tried after the new one failed
        # `if NEW: return new_way()` above, then the old way
        for field in ("body", "orelse", "finalbody"):
            block = getattr(p, field, None)
            if isinstance(block, list) and child in block:
                for prev in block[:block.index(child)]:
                    if isinstance(prev, ast.If) and _leaves(prev.body) and checks_library(prev.test, package, member, imports, assigned):
                        return "checked"
        if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            same_function = False             # a `try` around a `def` does not catch what its body raises later
        child, p = p, parents.get(p)
    return ""


def imports_of(node: ast.Import | ast.ImportFrom) -> list[str]:
    return [node.module or ""] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names]
