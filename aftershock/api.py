"""Use aftershock from Python: `aftershock.check(...)`. Rules only, no model and no printing."""
from __future__ import annotations

import os
from dataclasses import dataclass

from . import contracts, reach, rules


@dataclass(frozen=True)
class Line:
    """One line of the checked code that a change of the library touches."""
    file: str
    line: int
    change: str          # e.g. "werkzeug.urls.url_decode: Public object was removed"
    status: str          # breaks_consumer, needs_review or compatible
    name_only: bool      # for review, but nothing except a shared name links it to the change

    @property
    def breaks(self) -> bool:
        return self.status == "breaks_consumer"


def check(package: str, *, old: str, new: str, lib: str | os.PathLike, consumer: str | os.PathLike,
          search: str | None = None, tests: bool = False) -> list[Line]:
    """The lines of `consumer` that use an API `package` changed between two versions.

    `lib` is a git checkout of the library, `old` and `new` are tags or commits in it, and `search` is the directory that
    holds the package (often "src"). Raises DiffFailed when the check could not run."""
    lib = os.fspath(lib)
    reach.require_python(consumer)
    findings = contracts.griffe_findings(package, old, new, cwd=lib, search=search, strict=True)
    if not findings:
        return []
    spans = reach.candidates(consumer, findings, exports=contracts.package_exports(lib, package, old, search),
                             modules=contracts.library_modules(lib, package, old, search),
                             owner=reach.library_owner(lib, old, search))
    unchanged = reach.unchanged_members(lib, old, new, package, findings, search)
    lines = []
    for s in spans:
        if not tests and reach.is_test_path(s.file):
            continue
        verdict = rules.decide(s, lib, old, new)
        # a rule that leaves it to a person answers "unclear", which counts as review
        status = verdict.status if verdict else "needs_review"
        lines.append(Line(s.file, s.line, s.finding.describe(), status, status == "needs_review" and reach.name_only(s, unchanged)))
    return lines
