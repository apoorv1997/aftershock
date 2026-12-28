"""Contract diff: what changed in a library's public API between two git refs.

Deterministic. Wraps `griffe check` rather than re-implementing API diffing; griffe found 37/38 and
43/46 real breaks on httpx 0.28 / click 8.2 in a pre-test."""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass

_LINE = re.compile(r"^(?P<path>[^:]+):(?P<line>\d+): (?P<symbol>[^:]+): (?P<message>.+)$")
_COSMETIC = ("__version__", "TypeVar(")


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    symbol: str          # e.g. "Client.__init__(proxies)" or "BaseCommand"
    message: str         # griffe's message, e.g. "Parameter was removed"

    @property
    def object_name(self) -> str:
        """`Client.__init__(proxies)` -> `Client.__init__`; `BaseCommand` -> `BaseCommand`."""
        return self.symbol.split("(")[0]

    @property
    def module(self) -> str:
        """`src/click/parser.py` -> `click.parser`; `httpx/_client.py` -> `httpx._client`."""
        parts = self.path.replace("\\", "/").split("/")
        if "src" in parts:                       # libs/my-lib/src/mylib/core.py -> mylib.core
            parts = parts[len(parts) - parts[::-1].index("src"):]
        if parts:
            parts[-1] = parts[-1].removesuffix(".py")   # before the identifier check: `my-service/main.py` -> `main`
        while parts and not parts[0].isidentifier():   # drop non-importable prefixes such as `my-lib`
            parts = parts[1:]
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        return ".".join(parts)

    @property
    def qualified(self) -> str:
        """Fully qualified changed object, e.g. `click.parser.Option` or `httpx._client.Client.__init__`."""
        return f"{self.module}.{self.object_name}"

    @property
    def parameter(self) -> str | None:
        m = re.search(r"\((\w+)\)$", self.symbol)
        return m.group(1) if m else None

    @property
    def search_tokens(self) -> list[str]:
        """Tokens a consumer scan looks for: the parameter as `name=` when there is one, else the object's last component."""
        if self.parameter:
            return [f"{self.parameter}="]
        return [self.object_name.split(".")[-1]]

    def describe(self) -> str:
        return f"{self.qualified}{self.symbol[len(self.object_name):]}: {self.message}"


def package_exports(lib_root: str, package: str, ref: str, search: str | None = None) -> dict[str, str]:
    """Top-level re-exports of the package at `ref`: name -> defining module (from `<package>/__init__.py`).

    `click.Option` is `click.core.Option`, not the removed `click.parser.Option`; without this map a
    consumer scan cannot tell them apart and neither can the model (click calibration)."""
    import ast
    rel = f"{search + '/' if search else ''}{package}/__init__.py"
    src = subprocess.run(["git", "-C", lib_root, "show", f"{ref}:{rel}"], capture_output=True, text=True).stdout
    out: dict[str, str] = {}
    if not src:
        return out
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.ImportFrom) and node.module:
            mod = f"{package}.{node.module}" if node.level else node.module
            for a in node.names:
                out[a.asname or a.name] = f"{mod}.{a.name}"
    return out


def parse_oneline(text: str, drop_cosmetic: bool = True) -> list[Finding]:
    out = []
    for raw in text.splitlines():
        m = _LINE.match(raw.strip())
        if not m:
            continue
        if drop_cosmetic and any(c in raw for c in _COSMETIC):
            continue
        out.append(Finding(m["path"], int(m["line"]), m["symbol"], m["message"]))
    return out


def _griffe_exe() -> str:
    """griffe from the same environment as this interpreter, even when the venv is not on PATH."""
    import pathlib, shutil, sys
    local = pathlib.Path(sys.executable).parent / "griffe"
    return str(local) if local.exists() else (shutil.which("griffe") or "griffe")


class DiffFailed(RuntimeError):
    """griffe could not compare the two versions."""


def require_refs(repo: str, *refs: str) -> None:
    """Raise DiffFailed unless every ref is a commit in this repository: a missing version must not read as "no change"."""
    for ref in refs:
        r = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], capture_output=True, text=True)
        if r.returncode:
            raise DiffFailed(f"{ref} is not a commit in {repo}: {r.stderr.strip()[-200:] or 'fetch it first (GitHub Actions: fetch-depth: 0)'}")


def griffe_findings(package: str, old_ref: str, new_ref: str, cwd: str, search: str | None = None,
                    timeout: float | None = None, strict: bool = False) -> list[Finding]:
    """With `strict`, a griffe crash raises DiffFailed rather than looking like "nothing changed"."""
    if strict:
        require_refs(cwd, old_ref, new_ref)
    cmd = [_griffe_exe(), "check", package, "-a", old_ref, "-b", new_ref, "-f", "oneline", "--no-color",
           "--no-inspection"]      # read source only: griffe would import a package that exists only in compiled form
    if search:
        cmd += ["-s", search]
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    # griffe prints findings on stderr and exits 1 when it finds breakages
    if strict and r.returncode and "Traceback (most recent call last)" in r.stderr:
        reason = r.stderr.strip().splitlines()[-1][:200]
        raise DiffFailed(f"griffe could not compare {package} {old_ref} -> {new_ref}: {reason}")
    return parse_oneline(r.stdout + "\n" + r.stderr)


def binds(src: str, name: str) -> bool:
    """Does this module source bind `name` anywhere — def/class, assignment (any branch, `if TYPE_CHECKING` too),
    import, or by name in `__all__` / a lazy-export table (`_dynamic_imports = {"X": (...)}`)? Unparseable = unknown = True."""
    import ast
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return True
    for n in ast.walk(tree):
        if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name:
            return True
        if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Store):
            return True
        if isinstance(n, (ast.Import, ast.ImportFrom)) and any((a.asname or a.name.split(".")[0]) == name for a in n.names):
            return True
        if isinstance(n, (ast.Assign, ast.AnnAssign)) and any(isinstance(t, ast.Name) and t.id in ("__all__", "_dynamic_imports")
                                                              for t in (n.targets if isinstance(n, ast.Assign) else [n.target])):
            if n.value is not None and any(isinstance(c, ast.Constant) and c.value == name for c in ast.walk(n.value)):
                return True
    return False


def provides(src: str, name: str) -> bool | None:
    """Does importing this module bind `name`? None when it depends on a condition or a star import."""
    import ast
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None
    certain = []
    for n in tree.body:
        certain += n.body if isinstance(n, ast.Try) else [n]
    for n in certain:
        if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name:
            return True
        if isinstance(n, (ast.Import, ast.ImportFrom)) and any((a.asname or a.name.split(".")[0]) == name for a in n.names):
            return True
        if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None and any(
                isinstance(t, ast.Name) and t.id == name for t in (n.targets if isinstance(n, ast.Assign) else [n.target])):
            return True
    star = any(isinstance(n, ast.ImportFrom) and n.names[0].name == "*" for n in ast.walk(tree))
    return None if star or binds(src, name) else False


def served_lazily(src: str, name: str) -> bool | None:
    """Does the module's own `__getattr__` still provide `name`, as libraries do while they deprecate it?
    True when the branch for that name returns something, False when it provably does not, None when unclear."""
    import ast
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None
    scope = list(tree.body)
    for n in tree.body:                    # `if not TYPE_CHECKING:` hides the fallback from type checkers only
        if isinstance(n, ast.If) and isinstance(n.test, ast.UnaryOp) and isinstance(n.test.op, ast.Not) \
                and "TYPE_CHECKING" in ast.unparse(n.test):
            scope += n.body
    fn = next((n for n in scope if isinstance(n, ast.FunctionDef) and n.name == "__getattr__" and n.args.args), None)
    tables = {t.id: n.value for n in tree.body if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None
              for t in (n.targets if isinstance(n, ast.Assign) else [n.target]) if isinstance(t, ast.Name)}
    if fn is None:
        # `__getattr__ = make(__name__)` is decided elsewhere, unless the helper is handed the table of names to serve:
        # `__getattr__, __dir__, __all__ = attach(__name__, submod_attrs=NAMES)`
        built = [n.value for n in tree.body if isinstance(n, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__getattr__" for target in n.targets for t in ast.walk(target))]
        if not built:
            return None if binds(src, "__getattr__") else False
        args = [*built[0].args, *(k.value for k in built[0].keywords)] if isinstance(built[0], ast.Call) else []
        listed = {c.value for a in args for c in ast.walk(tables.get(a.id, a) if isinstance(a, ast.Name) else a)
                  if isinstance(c, ast.Constant) and isinstance(c.value, str)}
        return name in listed if listed else None
    asked = fn.args.args[0].arg
    tables |= {n.targets[0].id: n.value for n in ast.walk(fn) if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)}

    def names_in(node):
        """The names a comparison lists, or None when they are computed."""
        if isinstance(node, ast.Name):
            node = tables.get(node.id)
        items = node.keys if isinstance(node, ast.Dict) else getattr(node, "elts", None)
        return {i.value for i in items} if items is not None and all(isinstance(i, ast.Constant) for i in items) else None

    def matches(test):
        if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or):
            got = [matches(v) for v in test.values]
            return True if True in got else None if None in got else False
        if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.left, ast.Name) and test.left.id == asked):
            return None
        right = test.comparators[0]
        if isinstance(test.ops[0], ast.Eq) and isinstance(right, ast.Constant):
            return right.value == name
        if isinstance(test.ops[0], ast.In):
            listed = names_in(right)
            return None if listed is None else name in listed
        return None

    def run(body):
        """What this block does for `name`: True returns a value, False raises, None unclear, "next" falls through."""
        for st in body:
            if isinstance(st, ast.Return):
                return True if st.value is not None and not (isinstance(st.value, ast.Constant) and st.value.value is None) else None
            if isinstance(st, ast.Raise):
                return False
            if isinstance(st, ast.If):
                hit = matches(st.test)
                got = None if hit is None else run(st.body if hit else st.orelse)
                if got != "next":
                    return got
            elif not isinstance(st, (ast.Import, ast.ImportFrom, ast.Expr, ast.Assign, ast.AnnAssign)):
                return None
        return "next"

    got = run(fn.body)
    if got is True and not any(isinstance(n, ast.Constant) and n.value == name for n in ast.walk(tree)):
        return None          # `return getattr(other, name)`: whether it works depends on another module
    return None if got == "next" else got


def library_modules(lib_root: str, package: str, ref: str, search: str | None = None) -> set[str]:
    """Dotted names of every module and package of the library at `ref` (`prefect`, `prefect.context`, ...).
    A receiver that resolves to one of these is a module, never an instance of a class: `prefect.context.X` cannot
    be a member of `TaskRunResponse` (Prefect 10a5fd26: 26 false 'removed field' matches)."""
    pkg_dir = f"{search + '/' if search else ''}{package}"
    files = subprocess.run(["git", "-C", lib_root, "ls-tree", "-r", "--name-only", ref, pkg_dir],
                           capture_output=True, text=True).stdout.split()
    base = f"{search}/" if search else ""
    out: set[str] = set()
    for f in files:
        if not f.endswith(".py") or not f.startswith(base):
            continue
        parts = f[len(base):-3].split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
        for i in range(1, len(parts) + 1):
            out.add(".".join(parts[:i]))
    return out


def commits_behind(lib_root: str, old_ref: str, new_ref: str, path: str) -> tuple[int, int]:
    """(commits on old_ref not in new_ref, commits on new_ref not in old_ref) that touch `path`.

    A signature diff sees API changes only; a branch whose copy of a library is *behind* the trunk
    also lacks every behavioural fix made since. Reported as a lag, not a finding."""
    def count(rng):
        r = subprocess.run(["git", "-C", lib_root, "rev-list", "--count", rng, "--", path], capture_output=True, text=True)
        return int(r.stdout.strip() or 0)
    return count(f"{new_ref}..{old_ref}"), count(f"{old_ref}..{new_ref}")


def public_names(lib_root: str, package: str, ref: str, search: str | None = None) -> set[str]:
    """Every top-level class/function name and module name in the package at `ref`, plus re-exports —
    the vocabulary an explanation may legitimately propose as a replacement API."""
    import ast
    pkg_dir = f"{search + '/' if search else ''}{package}"
    files = subprocess.run(["git", "-C", lib_root, "ls-tree", "-r", "--name-only", ref, pkg_dir],
                           capture_output=True, text=True).stdout.split()
    names: set[str] = set()
    for path in files:
        if not path.endswith(".py"):
            continue
        names.add(path.split("/")[-1].removesuffix(".py"))
        src = subprocess.run(["git", "-C", lib_root, "show", f"{ref}:{path}"], capture_output=True, text=True).stdout
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        for node in tree.body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                names.add(node.name)
                if isinstance(node, ast.ClassDef):
                    for sub in node.body:
                        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            names.add(sub.name)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for a in node.names:
                    names.add((a.asname or a.name).split(".")[-1])
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        names.add(t.id)
    return names
