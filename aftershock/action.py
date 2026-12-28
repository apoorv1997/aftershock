"""The GitHub Action (action.yml): run `api-impact`, write the job summary, mark the broken lines on the pull request.

Settings arrive as AFTERSHOCK_* environment variables, never as text pasted into a shell command. It needs no token."""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import secrets
import subprocess
import sys
import tempfile
import traceback

from . import cli, contracts

SUMMARY_LIMIT = 900_000      # GitHub refuses a job summary over 1 MiB


def escape(text: str, in_property: bool = False) -> str:
    """Escape a value for a `::error ...::` line, so a file name cannot start a command of its own."""
    text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return text.replace(":", "%3A").replace(",", "%2C") if in_property else text


def pull_request_base(repo: str, env) -> str:
    """The commit a pull request is compared with. GitHub checks out a merge of the pull request into its base, whose first
    parent is that base; for any other checkout it is the point where the branch left the base."""
    base = env.get("AFTERSHOCK_BASE_SHA", "")
    if not base:
        raise contracts.DiffFailed("not a pull request: set `old` and `new`")
    git = lambda *a: subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True).stdout.strip()
    parents = git("rev-list", "--parents", "-n", "1", "HEAD").split()[1:]
    if git("rev-parse", "HEAD") == env.get("GITHUB_SHA") and len(parents) == 2:
        return parents[0]
    contracts.require_refs(repo, base)
    found = git("merge-base", base, "HEAD")
    if not found:
        raise contracts.DiffFailed("the pull request's base is not in this checkout: use actions/checkout with fetch-depth: 0")
    return found


def run(env) -> int:
    get = lambda name, default="": (env.get(f"AFTERSHOCK_{name}") or default).strip()
    lib, consumer = get("LIB", "."), get("CONSUMER", ".")
    old, new = get("OLD"), get("NEW", "HEAD")
    if not old:
        if pathlib.Path(lib).resolve() != pathlib.Path(".").resolve():
            raise contracts.DiffFailed("`lib` is another repository: set `old` and `new` to its two versions")
        old = pull_request_base(lib, env)
    with tempfile.TemporaryDirectory(prefix="aftershock-action-") as tmp:
        out = pathlib.Path(tmp, "report.json")
        args = ["api-impact", "--lib", lib, "--package", get("PACKAGE"), "--old", old, "--new", new, "--consumer", consumer,
                "--format", "md", "--json", str(out)]
        args += ["--search", get("SEARCH")] if get("SEARCH") else []
        args += [] if get("TESTS") == "true" else ["--no-tests"]
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            code = cli.main(args)
        if code == cli.NOT_CHECKED:
            return code
        rows = json.loads(out.read_text())
    report = text.getvalue()
    report = report[max(report.find("### aftershock:"), 0):]
    token = secrets.token_hex(16)                     # the report quotes file names: GitHub must not read commands from it
    print(f"::stop-commands::{token}\n{report}\n::{token}::")
    breaks = [r for r in rows if r["status"] == "breaks_consumer"]
    review = [r for r in rows if r["status"] == "needs_review" and not r["name_only"]]
    failing = get("FAIL_ON_BREAK", "true") != "false"
    for r in breaks:
        path = os.path.relpath(os.path.join(consumer, r["file"]))
        print(f"::{'error' if failing else 'warning'} file={escape(path, True)},line={r['line']},title=aftershock::{escape(r['finding'])}")
    append(env.get("GITHUB_STEP_SUMMARY"), report.encode()[:SUMMARY_LIMIT].decode(errors="ignore") + "\n")
    append(env.get("GITHUB_OUTPUT"), f"breaks={len(breaks)}\nreview={len(review)}\n")
    return code if failing else cli.OK


def append(path: str | None, text: str) -> None:
    if path:
        with open(path, "a") as f:
            f.write(text)


def main() -> int:
    try:
        code = run(os.environ)
    except contracts.DiffFailed as e:
        print(f"::error title=aftershock did not run::{escape(str(e))}")
        return cli.NOT_CHECKED
    except Exception as e:
        traceback.print_exc()
        print(f"::error title=aftershock did not run::{escape(f'{type(e).__name__}: {e}')}")
        return cli.NOT_CHECKED
    if code == cli.NOT_CHECKED:
        print("::error title=aftershock did not run::nothing was checked; the reason is in the log")
    return code


if __name__ == "__main__":
    sys.exit(main())
