# Changelog

## 0.1.1

- `pr-check` no longer reports ✅ for a break it found or a check it did not run:
  - The route check compared against the branch the pull request replaces, so it never reported a removed route, and a
    pip install lacked the script it called.
  - A required setting the chart does not set now counts as a break, when the pull request is what leaves it unset. If the
    chart uses `envFrom`, it is left for a person.
  - Broken named-query calls now count in the headline.
  - A pull request that cannot be fetched, a crashed diff, a removed package or a crashed lens is reported as unchecked.
  - A force-pushed pull request is read at its new head, not the copy fetched earlier.
- `api-impact` stops with an error when griffe cannot compare the two versions, instead of reporting no findings.
- A route constant no longer counts its own definition as a use, and a settings class that only tests define requires
  nothing.
- Fewer look-alikes left for review: a builtin (`open`, `set`), a stdlib module (`import inspect`) or a function's local
  variable no longer matches a library's same-named module-level object. On Prefect's history, review spans fall from
  1407 to 343 with no true break lost.
- A call the rules cannot decide after a signature change (a parameter became required, moved or changed kind) now goes to
  review when the model doubts it; it used to be dropped as a look-alike. click's `self.type.get_metavar(self)`, broken by
  a newly required `ctx`, was one.
- Rules settle more references that cannot break: type annotations and `isinstance` checks, a `self` that became
  positional-only, and a call on an unknown receiver that would work even on the library's own object.
- `f(*args)` is no longer counted as one positional argument, and an unreadable signature no longer reads as safe.
- The model's cutoffs are re-derived on public repositories only, and unchanged; `history_bench.py --ask-all` reproduces the
  data.
- Far fewer false breaks on other projects' code. Checked against real installs of six library releases, these no longer
  count as verified breaks:
  - A deprecated name the library still serves through a module `__getattr__` (click's `MultiCommand`), or one whose
    definition moved while the package keeps exporting it (`from pydantic import validator`).
  - Code behind a check of the library's version or features, and an import whose `ImportError` is caught.
  - A removed argument the library still takes and ignores, through a decorator or `**kwargs` (`proxies` in
    huggingface_hub 1.0).
  - A parameter renamed in place, on calls that pass it by position.
  - A method of an object whose type is not known: `", ".join(x)` is not pandas' `Index.join`. These go to review.
  - A fork's own classes (asyncclick is not click).
- A parameter that became keyword-only breaks only calls that pass enough positional arguments to reach it.
- `self.method()` is followed through the library's own class hierarchy, and inside nested functions. This finds a break in
  Typer that was missed.
- A much shorter review list. Over nine library releases it falls from 9,285 lines to 1,634, with every break still found:
  - A call that does not pass the removed argument is settled whatever the object is: `config.get("X")` against werkzeug's
    `Headers.get(as_bytes)`.
  - Plain Python values and standard modules are no longer taken for library objects (`names = []`, `", ".join(x)`,
    `os.path`), and neither is a keyword on another package's function (`click.option(default=...)`).
  - The old signature is found after a file moved (urllib3's `request.py`).
  - 4,105 lines where only the name matches become 148 entries, one per change. `--all` prints every line, and `--json`
    marks them `name_only`.
- `functools.partial(read, squeeze=True)` is now a candidate when `read` loses `squeeze`.
- A constructor's own `cls` argument is no longer mistaken for the implicit one of a class method.
- Exit codes: 0 when nothing breaks, 1 when a line verifiably breaks, 2 when the check did not run. Every command used to
  exit 0 on a break, so **a scheduled `pr-check` can now fail**; `--exit-zero` keeps it reporting only.
- A mistyped `--consumer`, a `--lib` that is not a repository and a version that is not fetched used to report "0 affected".
  They now stop with exit code 2.
- Comparing two versions never runs the package. griffe imported one that existed only in compiled form, which a pull
  request could have used to run code in CI.
- `aftershock.check(...)` runs the check from Python and returns the lines.
- A GitHub Action (`action.yml`): job summary, broken lines marked on the pull request, no token or API key.
- README: the evidence now says what each number measures. Earlier tables counted deprecations as breaks.
- README: a real break it catches (Prefect's CLI rewrite and the script it left broken for 145 days), with the command
  to reproduce it.

## 0.1.0

First release on PyPI.

- `aftershock api-impact`: a library's API change (griffe diff) to the exact consumer lines it breaks, each one verified by
  rules or, with the `model` extra, by a calibrated model; anything uncertain is left for review.
- `aftershock config-contract`, `routes`, `named-queries`: env keys read vs set by a Helm chart, HTTP routes vs URL
  literals in any language, named-query signatures vs payload keys.
- `aftershock pr-check`: one pull request, every applicable lens, one comment.
- Fix proposals and the hold-up ladder (parses, resolves, clears, runs) as a Python API: `aftershock.fix`,
  `aftershock.fixcheck`.
- `aftershock --version`.
- Rules-only install depends on `griffe` alone; the model SDK is the optional `model` extra.
- Benchmarks in `spike/` and their results in `spike/CALIBRATION.md`.
