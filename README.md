# aftershock

[![tests](https://github.com/apoorv1997/aftershock/actions/workflows/tests.yml/badge.svg)](https://github.com/apoorv1997/aftershock/actions/workflows/tests.yml)
[![PyPI](https://img.shields.io/pypi/v/aftershock.svg)](https://pypi.org/project/aftershock/)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Find the exact lines a library, API or config change breaks in other code — verified, with `file:line`, never a risk score.**

A signature diff tells you *what* changed. aftershock tells you *which lines elsewhere stop working*: in the same
repository, in the services that import the library, in the Helm chart that configures it, or in the TypeScript UI that
calls its routes. Rules decide everything they can; a calibrated model judges only what code cannot decide; anything still
uncertain goes to a person, never into a verdict.

```text
what changed (griffe API diff)  ─►  who might use it (AST candidates)  ─►  rules decide what rules can
                                                                                   │
                                                  a calibrated model judges the rest (optional)
                                                                                   │
                                     ❌ breaks · ❓ for a person · ✅ still valid — each with file:line
```

## A real break it catches

On 2026-02-25 Prefect's CLI rewrite ([#20838](https://github.com/PrefectHQ/prefect/pull/20838)) removed
`prefect.cli.root`. `scripts/generate_cli_docs.py` still imported it, and stayed broken for 145 days until
[#22503](https://github.com/PrefectHQ/prefect/pull/22503) deleted the import. Here is aftershock on that commit: rules only,
no API key, about five seconds. The change has over 500 API findings (the exact count depends on the griffe version), and
one line breaks:

```console
$ git -C prefect worktree add ../prefect-20838 e977a2ca64
$ aftershock api-impact --lib prefect --package prefect --search src \
    --old e977a2ca64~1 --new e977a2ca64 --consumer ../prefect-20838/scripts
Contract diff prefect e977a2ca64~1 -> e977a2ca64: 507 findings
...
Verified consequence (1 in production code, 0 in tests):
  generate_cli_docs.py:399  prefect.cli.root.<module>: Public object was removed
      reach=1.00  break=breaks_consumer (1.00)
```

The elided lines are the spend summary and 14 advisory rows for parameters whose defaults changed, which only a person can
judge. Add `--format md` to get the same report as a PR comment.

A type checker can catch this one too, if it checks the script and reports missing imports. At that commit, Prefect's CI
type-checked only `src/` and no workflow ran the script, so nothing flagged it.

## Install

```bash
pip install aftershock               # rules only
pip install "aftershock[model]"      # + model judgement
```

Python 3.11+. The rules-only install depends on `griffe` alone; spans the rules cannot decide are listed for review.
The `model` extra adds TypeSafe's Jev, which returns probabilities rather than prose, for exactly two questions: does this
consumer really use the changed API (not a look-alike), and does the change break it. It needs `TYPESAFE_API_KEY`
(https://console.typesafe.ai/keys); every call is capped by a spend budget.

## Quickstart

```bash
# a library's API change -> the lines it breaks in a consumer tree
aftershock api-impact --lib ../httpx --package httpx --old 0.27.2 --new 0.28.0 --consumer ../my-service
aftershock api-impact ... --github --per-query 60 --max-queries 12      # public consumers via GitHub code search
aftershock api-impact ... --no-tests --format md --json out.json        # production code only, PR-comment markdown

# env keys the code reads (os.getenv, pydantic settings with env_prefix / aliases / helper-built prefixes) vs keys a chart sets
aftershock config-contract --code ./service --chart ./charts/service/values.yaml ./charts/service/templates

# HTTP routes a Python service exposes (FastAPI decorators + include_router prefixes, across files and repositories),
# old vs new, against URL literals in any consumer — a TypeScript UI included
aftershock routes --lib ../api --old <ref> --new <ref> --consumer ../web-ui --ext .ts,.tsx

# a named-query registry (function signatures served over HTTP) vs the payload keys its consumers send
aftershock named-queries --lib ../data-service --src app/queries --old <ref> --new <ref> --consumer ../reporting --no-tests

# one pull request, every applicable lens, one comment, driven by a manifest of which repositories consume which
# library and which chart configures which service; printed by default, --post sends it, --only-breaks posts only on ❌
aftershock pr-check --estate ~/.config/aftershock/estate.json --repo my-lib --pr 123
```

Spend caps: `--budget-usd` per run (default $0.02; skipped spans are reported for review, never guessed) and
`AFTERSHOCK_MAX_SPEND_USD` across runs (default $1), tracked in `~/.cache/aftershock/spend.jsonl`.

## From Python

```python
import aftershock

lines = aftershock.check("werkzeug", old="2.3.7", new="3.0.0", lib="../werkzeug", search="src", consumer="../my-app")
for line in lines:
    if line.breaks:
        print(f"{line.file}:{line.line}  {line.change}")
```

`check` uses the rules only and prints nothing. Each `Line` has a `status` (`breaks_consumer`, `needs_review` or `compatible`)
and `name_only`. It raises `aftershock.DiffFailed` when the check could not run, so an empty list means nothing is affected.

## In CI

Every command exits **0** when nothing breaks, **1** when a line verifiably breaks and **2** when the check did not run (a
version that is not fetched, a mistyped path). Lines left for a person never fail a build. `--exit-zero` reports without
failing, but a check that did not run still exits 2. `config-contract` only lists keys, so it never exits 1.

The GitHub Action writes the report to the job summary and marks each broken line on the pull request. It uses the rules
only: no API key and no token, and it reads the code of both sides without running it.

**Your own package:** does this pull request break a caller elsewhere in the repository?

```yaml
on: pull_request
permissions: { contents: read }
jobs:
  aftershock:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with: { fetch-depth: 0 }          # both versions are needed
      - uses: apoorv1997/aftershock@main
        with: { package: mypkg, search: src }
```

**A dependency:** which lines would break if you moved from Werkzeug 2.3.7 to 3.0.0?

```yaml
      - uses: actions/checkout@v7
        with: { path: app }
      - uses: actions/checkout@v7
        with: { repository: pallets/werkzeug, path: werkzeug, fetch-depth: 0 }
      - uses: apoorv1997/aftershock@main
        with: { package: werkzeug, search: src, lib: werkzeug, old: "2.3.7", new: "3.0.0", consumer: app }
```

On Flask-Login 0.6.2 the second one marks the four lines that Werkzeug 3.0.0 broke. Test files are skipped unless
`tests: true`; `fail-on-break: false` only reports. `@main` follows development: pin a commit if you need it to stay put.

## What a report means

| mark | meaning |
|---|---|
| ❌ verified consequence | the code uses the changed API and the change breaks it — `file:line` and the finding |
| ❓ for a person | evidence exists but the receiver's type or the intent is unclear, or a cap stopped the call |
| only the name matches | `x.append(...)` when a class lost `append` and nothing says what `x` is: one entry per change, with three example lines |
| ✅ still valid | the use was checked and still works after the change |
| not reached | a look-alike: the same name on a different object or library |

Production code is listed before tests; `--no-tests` drops tests. Long lists are cut to a few lines per
change; `--all` prints every line and `--json` always holds them. A new or changed settings default is reported as an
advisory ⚠️ row with the charts that set the key — no signature changes, so only a person can judge it.

## Proposed fixes, and whether they hold up

`aftershock.fix` proposes a fix for each broken file, most certain first: pass moved or keyword-only arguments by name
(behaviour-identical by construction); import a removed object from the one module that now defines it (exact only if its
definition is unchanged); or apply the edit the change itself made to its other callers. `aftershock.fixcheck` then climbs
a ladder and reports the highest rung the fix reaches:

| rung | passes when |
|---|---|
| parses | the patched file is valid Python |
| resolves | every library module and name it uses exists at the new version — and, for a file of the library's own repository, nothing it imports is a dependency the change dropped |
| clears | re-running the rules on the patched file finds no break of the change, and no new one |
| runs | the patched module imports against the new library |

A fix that deletes an argument, a call or a line is flagged as a **behaviour change** whatever it passes, and a fix that makes
code outside the library import one of its `_private` names is flagged too. "Runs" means it imports, not that it does what
the author intended. (Python API today; not yet a CLI command.)

## Evidence (public repositories, reproducible)

Rules only, no API key; method and every number in [`spike/CALIBRATION.md`](spike/CALIBRATION.md).

**On other people's projects.** Nine library releases, each run against the last version its users had published before it
came out. Every name and argument behind a ❌ was tried on an install of the new version.

| release | projects | marked ❌ | really broken | lines for a person | only the name matches |
|---|---|---|---|---|---|
| Werkzeug 3.0.0 | 29 | 19 | 19 | 14 | 139 lines, 5 entries |
| click 8.2.0 | 30 | 3 | 3 | 12 | 2 lines, 1 entry |
| huggingface_hub 1.0.0 | 28 | 39 | 39 | 143 | 50 lines, 6 entries |
| Flask 2.3.0 | 34 | 4 | 4 | 23 | none |
| pydantic 2.0 | 27 | 17 | 17 | 987 | 245 lines, 11 entries |
| pandas 2.0.0 | 25 | 2 | 2 | 401 | 3,608 lines, 119 entries |
| Jinja 3.1.0, packaging 22.0, urllib3 2.0.0 | 90 | 39 | 37 | 54 | 61 lines, 6 entries |
| marshmallow 4.0.0 | 19 | 9 | 9 | 37 | 10 lines, 3 of them real breaks |

The first six releases are where the rules were fixed, so they show the known mistakes are gone, not how often a new one
will appear. The last two rows are the fair tests of ❌: releases no rule had seen, scored once. The two false alarms are now a
rule too. Only marshmallow is a fair test of the last two columns, and its three misplaced breaks
(`schema_class(context=...)`, a class held in a variable) now get their own lines. What it caught includes Flask-Login 0.6.2, which could not be imported with Werkzeug 3.0.0 until its next release 30
days later.

It misses breaks as well: on pydantic 2.0 at least 357 real ones are left for a person, because pydantic decides those names
at run time. The last column can hide a real break too: one pandas `append(..., ignore_index=True)` is in there.

**On each library's own history.** For every commit that changed a public API, are the lines marked ❌ lines that commit had
to edit? (Since 2023, the latest 40 such commits at most.)

| library | commits | edited / marked ❌ | edited uses of a removed name that the report lists |
|---|---|---|---|
| click | 11 | 33 / 33 | 87% |
| Flask | 8 | 51 / 51 | 85% |
| Werkzeug | 40 | 300 / 300 | 88% |
| fastapi | 32 | 187 / 189 — the other two import a module the commit deleted | 81% |
| pydantic | 40 | 19 / 19 | 84% |
| huggingface_hub | 40 | 35 / 35 | 89% |
| Prefect | 10, since 2026-05 | 16 / 16 | 100% |

Earlier versions of this table were too generous. A commit that deprecates a name edits its uses too, and those were counted
as breaks although the name still worked: 72 of click's 109, for example.

**Live pull requests.** Every open, non-draft PR updated since 2026-11-08 that touches Python, at its latest commit,
across Prefect, fastapi, pydantic, pydantic-settings, huggingface_hub, click and flask, rules only (2026-12-08): 136 PRs,
nothing posted. No verified break and one item for a person. In an earlier sweep the one false flag (fastapi #16236
removes `APIRouter.app` because Starlette's `Router`, an external base class, provides it) became a rule, as did every
false positive found on the way.

**Fixes** (measured 2026-10, before the rules above were corrected). Hiding one file's edits from its commit and asking for a fix: on click, 11 of 13 files got a fix that holds up to
*runs*. Few match the author's edit exactly — most are working alternatives — and every rejection inspected was right
(for example, an import fix for a script that also used a dependency the change had removed).

**Model calibration** on httpx 0.28 and click 8.2: with the whole call statement as evidence the reach answer is bimodal
(48/48 at 0.5, 50/50 on 14 adversarial cases — kwargs dicts, `partial`, wrappers, subclasses, aliases); a planted misleading
comment never flipped a verdict, so comments are stripped from evidence. Thresholds: reach ≥ 0.7 / < 0.4, break ≥ 0.8.

Reproduce: `spike/cross_repo.py <repo> <package> <old> <new> --before <release date> <projects>`,
`spike/history_bench.py <repo> <package> --search src --since <date>`, `spike/pr_sweep.py --estate <manifest>`,
`spike/fix_bench.py <repo> <package> --rows <history rows>`, `spike/head_scan.py <repo> <package>`.

## Known limits

- **Python only.** The routes lens reads consumers in any language; the API lens reads Python.
- **Behaviour changes are invisible by design.** A new default, a changed return value or a slower query changes no
  signature; settings defaults get an advisory row, nothing more.
- **Unknown receivers** (`x.method(...)`) are matched by method name and never marked ❌ by a rule: `", ".join(x)` looks
  like pandas' `Index.join`. They go to review, so that list can be very long.
- **Names decided at run time** (a module `__getattr__` built by a helper) go to review, even when they are really gone.
- **Members provided by an external base class** cannot be checked (its source is not in the repository), so their removal
  is never verified — it goes to review.
- A branch whose copy of a library is behind the trunk is API-compatible yet behaviourally stale; it is reported as a
  commits-behind note.

## Layout

```text
aftershock/contracts.py        griffe wrapper, Finding, re-export map, library module list, name bindings
aftershock/reach.py            AST candidates: imports and re-exports, receivers, aliases, scopes, ambiguity
aftershock/rules.py            the one deterministic router (CLI and benchmarks share it); inheritance and still-bound checks
aftershock/guards.py           code that already handles both versions: version checks, caught imports
aftershock/api.py              `aftershock.check`, the same check from Python
aftershock/action.py           the GitHub Action: job summary, marks on the pull request, exit code
aftershock/positional.py       signature rules: moved, newly required, kind-changed, removed-and-passed-positionally
aftershock/verify.py           optional model claims (reach, break) with calibrated thresholds; review on any failure
aftershock/fix.py              proposed fixes: keyword rewrite, moved import, analogy from the change's own edits
aftershock/fixcheck.py         the hold-up ladder: parses, resolves, clears, runs
aftershock/config_contract.py  env keys read (os.getenv, pydantic settings) vs set by a chart
aftershock/routes.py           HTTP route contract across files, repositories and languages
aftershock/named_queries.py    named-query registry signatures vs consumer payload keys
aftershock/prcheck.py          pr-check: one PR, every applicable lens, one comment
aftershock/explain.py          prose over verified consequences only (template / ollama / anthropic), with checks on the prose
aftershock/budget.py           per-run and cumulative spend caps
spike/                         benchmarks (history, PR pairs, fixes, still-broken-at-HEAD, PR sweep) and the calibration record
tests/                         rule-level tests, no network
```

## Contributing

Contributions are welcome, and the most useful one is often a false positive turned into a test. Found a ❌ that does
not break? Open a [False positive](https://github.com/apoorv1997/aftershock/issues/new?template=false_positive.yml) issue.
Want to add a rule, a lens or a benchmark on a new library? Start with [CONTRIBUTING.md](CONTRIBUTING.md): setup takes a
minute and the tests need no network.

License: MIT (see [`LICENSE`](LICENSE)).
