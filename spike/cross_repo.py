#!/usr/bin/env python3
"""Does a library release break other people's projects? Rules only, no API key.

Downloads the last source release each project published before a date (normally the library's release date), runs
aftershock on it, and prints every line it calls broken. Whether a line is really broken is for you to check: install the
new version and try the name or argument.

Usage: cross_repo.py <lib-repo> <package> <old> <new> --before 2023-09-30 [--search src] [--json out.json] project ..."""
from __future__ import annotations

import argparse, collections, io, json, pathlib, sys, tarfile, tempfile, urllib.request
from aftershock import contracts, reach, rules

PRERELEASE = ("a", "b", "rc", "dev")


def fetch(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "python-urllib"}), timeout=30).read()


def last_sdist(project, before):
    releases = json.loads(fetch(f"https://pypi.org/pypi/{project}/json"))["releases"]
    files = [(f["upload_time"], version, f["url"]) for version, fs in releases.items() for f in fs
             if f["packagetype"] == "sdist" and f["filename"].endswith(".tar.gz") and not f["yanked"]
             and f["upload_time"] < before and not any(p in version for p in PRERELEASE)]
    return max(files) if files else None


def main():
    ap = argparse.ArgumentParser()
    for name in ("lib", "package", "old", "new"):
        ap.add_argument(name)
    ap.add_argument("projects", nargs="+"); ap.add_argument("--before", required=True)
    ap.add_argument("--search"); ap.add_argument("--json")
    a = ap.parse_args()
    findings = contracts.griffe_findings(a.package, a.old, a.new, cwd=a.lib, search=a.search, strict=True)
    exports = contracts.package_exports(a.lib, a.package, a.old, a.search)
    modules = contracts.library_modules(a.lib, a.package, a.old, a.search)
    owner = reach.library_owner(a.lib, a.old, a.search)
    unchanged = reach.unchanged_members(a.lib, a.old, a.new, a.package, findings, a.search)
    print(f"{a.package} {a.old} -> {a.new}: {len(findings)} API changes")
    rows, total = [], collections.Counter()
    for project in a.projects:
        found = last_sdist(project, a.before)
        if not found:
            print(f"{project}: no source release before {a.before}"); continue
        with tempfile.TemporaryDirectory(prefix="aftershock-cross-") as d:
            tarfile.open(fileobj=io.BytesIO(fetch(found[2]))).extractall(d, filter="data")
            count = collections.Counter()
            for s in reach.candidates(d, findings, exports=exports, modules=modules, owner=owner):
                if reach.is_test_path(s.file):
                    continue
                v = rules.decide(s, a.lib, a.old, a.new)
                status = v.status if v else "needs_review"
                if status == "needs_review" and reach.name_only(s, unchanged):
                    status = "name_only"
                count[status] += 1
                rows.append({"project": project, "version": found[1], "file": s.file, "line": s.line,
                             "finding": s.finding.describe(), "status": status})
                if status == "breaks_consumer":
                    print(f"  {project} {found[1]}  {s.file.split('/', 1)[-1]}:{s.line}  {s.finding.describe()}")
        total += count
    print(", ".join(f"{n} {status}" for status, n in total.most_common()) or "nothing found")
    if a.json:
        pathlib.Path(a.json).write_text(json.dumps(rows, indent=1))


if __name__ == "__main__":
    sys.exit(main())
