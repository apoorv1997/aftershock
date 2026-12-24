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
