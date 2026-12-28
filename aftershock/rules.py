"""Deterministic routing: what code can decide, code decides; the model gets only the rest.

Shared by the CLI and the benchmarks so they can never drift apart."""
from __future__ import annotations

import functools
import re

from . import contracts, positional
from .reach import Span
from .verify import SKIPPED, Verdict

RULE_BREAK = Verdict(1.0, "breaks_consumer", 1.0, {}, 0)
RULE_COMPAT = Verdict(1.0, "compatible", 1.0, {}, 0)
RULE_NOT_REACHED = Verdict(0.0, "compatible", 1.0, {}, 0)


def still_bound(s: Span, lib_root: str, new_ref: str) -> bool:
    """False when the 'removed' name is still bound somewhere in its module at the new ref — a conditional definition
    (`if TYPE_CHECKING: X = ...` / `else: class X`) griffe saw only one branch of. Such a name may or may not be
    importable at runtime, so it is a review item, not a verified break (pydantic's IPvAnyAddress)."""
    import ast
    import subprocess
    f = s.finding
    if "." in f.object_name or f.object_name == "<module>":
        return True
    r = subprocess.run(["git", "-C", lib_root, "show", f"{new_ref}:{f.path}"], capture_output=True, text=True)
    if r.returncode:
        return True                                     # the file is gone: the removal is real
    return not contracts.binds(r.stdout, f.object_name)


def still_served(s: Span, lib_root: str, new_ref: str) -> bool | None:
    """Can the consumer still reach a 'removed' module-level name the way it spells it? The definition may have moved
    while the package keeps exporting it, or the module may serve it with a deprecation warning. None: cannot tell."""
    f = s.finding
    if "." in f.object_name or f.object_name == "<module>":
        return False
    package, mod_file = f.module.split(".")[0], f.module.replace(".", "/")
    prefix = f.path[: f.path.rfind(mod_file)] if mod_file in f.path else ""
    module, _, name = s.path.rpartition(".")
    if name != f.object_name or module.split(".")[0] != package:
        module, name = f.module, f.object_name         # an untraced name: judge the place it was defined
    for path in ([f.path] if module == f.module else
                 [f"{prefix}{module.replace('.', '/')}/__init__.py", f"{prefix}{module.replace('.', '/')}.py"]):
        src = _show(lib_root, new_ref, path)
        if src is not None:
            exported = contracts.provides(src, name) if module != f.module else False
            return contracts.served_lazily(src, name) if exported is False else exported
    return False


@functools.lru_cache(maxsize=512)
def _show(lib_root: str, ref: str, path: str) -> str | None:
    import subprocess
    r = subprocess.run(["git", "-C", lib_root, "show", f"{ref}:{path}"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def inherited(f, lib_root: str, new_ref: str, depth: int = 3) -> bool:
    """Is the 'removed' member `Class.member` still provided at the new ref by Class itself or a base class of the
    library? Moving members up into a new base (flask 1d8b53f7, sansio App) is reported by griffe as removal."""
    import ast
    from . import reach
    parts = f.object_name.split(".")
    if len(parts) < 2:
        return False
    cls_name, member = parts[-2], parts[-1]
    mod_file = f.module.replace(".", "/")
    prefix = f.path[: f.path.rfind(mod_file)] if mod_file and mod_file in f.path else ""

    show = lambda path: _show(lib_root, new_ref, path)

    def find(module, name, d):
        for path in (f"{prefix}{module.replace('.', '/')}.py", f"{prefix}{module.replace('.', '/')}/__init__.py"):
            src = show(path)
            if src is None:
                continue
            try:
                tree = ast.parse(src)
            except SyntaxError:
                return False
            for c in tree.body:
                if isinstance(c, ast.ClassDef) and c.name == name:
                    if any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in (member, "__getattr__", "__getattribute__")
                           for n in c.body) or \
                       any(member in reach.target_names(t) for n in c.body if isinstance(n, ast.Assign) for t in n.targets) or \
                       any(isinstance(n, ast.AnnAssign) and member in reach.target_names(n.target) for n in c.body) or \
                       any(isinstance(n, ast.Attribute) and n.attr == member and isinstance(n.ctx, ast.Store)
                           and isinstance(n.value, ast.Name) and n.value.id == "self" for n in ast.walk(c)):
                        return True
                    if d <= 0:
                        return False
                    imports = reach._import_map(tree, path[len(prefix):])
                    pkg = f.module.split(".")[0]
                    for b in c.bases:
                        dotted = reach._dotted(b)
                        if not dotted or dotted in ("object", "Generic", "Protocol"):
                            continue
                        q = reach.resolve(dotted, imports, {})
                        if not (q == pkg or q.startswith(pkg + ".")) and dotted.split(".")[0] in imports:
                            # a base from another package (fastapi APIRouter(starlette.routing.Router), PR #16236 removed
                            # its own `app` because Starlette's Router provides it): it may provide the member, and its
                            # source is not in this repository — so the removal cannot be verified
                            return True
                        bmod, _, bname = q.rpartition(".")
                        if find(bmod or module, bname, d - 1):
                            return True
                    return False
            return False
        return False
    return find(f.module, cls_name, depth)


# decorators that pass every argument through unchanged
_TRANSPARENT = {"staticmethod", "classmethod", "abstractmethod", "override", "final", "property", "cached_property",
                "contextmanager", "asynccontextmanager", "lru_cache", "cache", "wraps", "overload", "deprecated"}


@functools.lru_cache(maxsize=512)
def still_accepted(f, lib_root: str, new_ref: str) -> bool:
    """May the new version still take the 'removed' parameter without an error? True when its signature has `**kwargs`, or
    when a decorator names the parameter (it drops the argument with a warning) or cannot be read."""
    import ast
    from . import reach
    mod_file = f.module.replace(".", "/")
    prefix = f.path[: f.path.rfind(mod_file)] if mod_file and mod_file in f.path else ""
    tree = reach._library_module(lib_root, new_ref, f.path)
    fn = positional.find_def(tree, f.object_name) if tree else None
    if fn is None:
        return False
    if fn.args.kwarg:
        return True

    def source_of(tree, rel, name, hops=4):
        """The library module that defines `name`, following re-exports. None when it is not the library's."""
        if any(isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name == name for n in ast.walk(tree)):
            return tree
        target = reach._import_map(tree, rel).get(name, "")
        mod, _, real = target.rpartition(".")
        if not hops or mod.split(".")[0] != f.module.split(".")[0]:
            return None
        for path in (f"{mod.replace('.', '/')}.py", f"{mod.replace('.', '/')}/__init__.py"):
            nxt = reach._library_module(lib_root, new_ref, prefix + path)
            if nxt is not None:
                return source_of(nxt, path, real, hops - 1)
        return None

    for d in fn.decorator_list:
        d = d.func if isinstance(d, ast.Call) else d
        dotted = reach._dotted(d) or ""
        if dotted.split(".")[-1] in _TRANSPARENT:
            continue
        src = source_of(tree, f.path[len(prefix):], dotted) if dotted and "." not in dotted else None
        if src is None or any(isinstance(n, ast.Constant) and n.value == f.parameter for n in ast.walk(src)):
            return True
    return False


def signature_breaks(s: Span, lib_root: str, old_ref: str, new_ref: str) -> bool | str | None:
    """Does a changed signature break this reference, taking it for the library's object? None when unknown."""
    f, m, code = s.finding, s.finding.message, s.call or s.code
    parts = f.object_name.split(".")
    if s.names_only:
        return False
    # `self` or `cls` in first place is filled in by Python; `Parser(cls=dict)` is an ordinary argument
    implicit = len(parts) > 1 and f.parameter in ("self", "cls") and positional.comes_first(f, lib_root, old_ref, new_ref)
    if f.parameter == "cls" and implicit:
        return False                                  # a class method became static, or back: no caller passes `cls`
    if implicit and ("kind was changed" in m or "added as required" in m):
        by_class = any(r.split(".")[-1] == parts[-2] for r in s.receiver.split(","))
        if not by_class:
            return False                              # `x.m()` passes self by itself; only `Class.m(x)` can tell
    if not s.call and s.code.lstrip().startswith(("def ", "async def ")) and "added as required" not in m:
        return None                                   # an override: calls inside its body say nothing about it
    if "Positional parameter was moved" in m:
        return positional.breaks(code, f, lib_root, old_ref, new_ref, s.alias)
    if "Parameter was added as required" in m:
        return positional.added_required_breaks(code, f, s.receiver, s.alias, lib_root, new_ref)
    if "Parameter kind was changed" in m:
        return positional.kind_changed_breaks(code, f, s.alias, lib_root, old_ref)
    if "Parameter was removed" in m:
        return positional.removed_param_breaks(code, f, s.alias, lib_root, old_ref, new_ref)
    return None


def decide(s: Span, lib_root: str, old_ref: str, new_ref: str) -> Verdict | None:
    """A Verdict when a rule settles the span, None when the model must judge."""
    v = _decide(s, lib_root, old_ref, new_ref)
    if s.guard and (v is None or v.status == "breaks_consumer"):
        # the consumer catches the failure, or chose this branch by looking at the library: never a verified break
        return RULE_COMPAT if s.guard == "caught" else SKIPPED
    return v


def _decide(s: Span, lib_root: str, old_ref: str, new_ref: str) -> Verdict | None:
    m, b = s.finding.message, None
    if "Public object was removed" in m and "." in s.finding.object_name and inherited(s.finding, lib_root, new_ref):
        return SKIPPED     # still provided by the class or a base at the new ref: a person decides
    if "Public object was removed" in m:
        served = still_served(s, lib_root, new_ref)
        if served is not False:
            return RULE_COMPAT if served else SKIPPED
    if "." in s.finding.object_name and s.ambiguous and s.receiver != "self":
        # the receiver's type decides, unless the call works even on the library's own object. `Class.m(x, a)` passes
        # self by hand, which the rules do not count
        unbound = s.receiver.split(".")[-1][:1].isupper() or bool(re.search(r"\((self|cls)\b", s.call))
        safe = "Public object was removed" not in m and not unbound and signature_breaks(s, lib_root, old_ref, new_ref) is False
        return RULE_COMPAT if safe else None
    if "Public object was removed" not in m:
        b = signature_breaks(s, lib_root, old_ref, new_ref)
        if b and "Parameter was removed" in m and not s.resolved:
            b = None           # it passes the parameter, but the callee is not traced to the library
        elif b and not s.known:
            return None        # it would break the library's object, but nothing says this is one
    elif "Public object was removed" in m and "." in s.finding.object_name and s.receiver == "self":
        b = True          # `self.<removed member>` inside the class that lost it
    elif s.finding.object_name == "<module>" and "Public object was removed" in m:
        b = True          # importing a deleted module fails at import time
    elif "Public object was removed" in m and s.resolved and not s.ambiguous:
        # the reference resolves through an import (or the module's own name) to exactly the removed
        # object: nothing is left for the model to judge
        if not still_bound(s, lib_root, new_ref):
            return SKIPPED     # still exported at the new ref: a person decides; the model cannot see the new module
        b = True
    if "Parameter was removed" in m and b is not False and still_accepted(s.finding, lib_root, new_ref):
        return SKIPPED     # the argument may be ignored rather than rejected: a person decides
    if b == "not_reached":
        return RULE_NOT_REACHED
    if b is None:
        return None
    return RULE_BREAK if b else RULE_COMPAT
