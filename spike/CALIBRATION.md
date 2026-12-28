# Calibration record — 2026-09-27, jev-1.13.0

Ground truth by rule, never by the model: removed parameters (callee == the finding's object and the
keyword is passed), removed objects (reference resolves through the consumer's imports and the library's
re-exports to the finding's module). Positional moves and "parameter added as required" are decided by
signature diffs in the engine and are not calibrated here. Evidence: `plain` = the call statement with 3
lines of context, comments stripped; `truncated` = only the line holding the keyword/name.

| set | labelled | reach acc @0.5 | reach ≥0.8 truly reached | reach <0.4 truly reached | break conf≥0.9 acc |
|---|---|---|---|---|---|
| httpx 0.27.2→0.28.0, plain | 40 (14+) | 40/40 | 13/13 | 0/25 | 14/14 |
| httpx, truncated | 40 | 38/40 | 13/14 | 0/23 | 14/14 |
| click 8.1.8→8.2.0, plain | 8 (7+) | 8/8 | 7/7 | 0/1 | 7/7 |
| click, truncated | 8 | 7/8 | 6/6 | 1/1 miss at <0.2 | 6/6 (one conf<0.5 answer, wrong) |

Findings that changed the design:
1. Evidence quality dominates calibration. With the callee visible the answer is bimodal and the
   0.2–0.8 band is nearly empty; with one line it is not, and each tail picks up ~1 error in 40.
   The renderer therefore always includes the whole call statement.
2. Two apparent model failures were question/label defects: "reach" is the wrong question for a
   positional move (the consumer never passes the moved keyword), and a removed `click.parser.Option`
   was being matched against `click.Option` (= `click.core.Option`) by both the label and the evidence.
   Both moved into deterministic code (`aftershock/positional.py`, `reach.resolve`).
3. First thresholds: REACH_YES 0.8, REACH_NO 0.4, BREAK_AUTO 0.8 (current ones below). Re-run
   `spike/calibrate.py` after any change to the questions, the renderer, or the model version.

Cost: ~200 requests, ~$0.006.

## Cutoffs, public data only (2026-12-23)

REACH_YES **0.7**, REACH_NO **0.4**, BREAK_AUTO **0.8**. Re-derived on public repositories only; earlier evidence was
discarded. Data: the httpx and click sets above, plus the histories of click, flask, werkzeug, fastapi, pydantic,
huggingface_hub and Prefect (the pandas commits in range gave no spans). Truth is the commit's own diff.

**Upper cutoff.** Of 365 answers that could verify a break (receiver not ambiguous), those that said "breaks" with
confidence >= 0.8:

| reach at least | line repaired by the commit | commits |
|---|---|---|
| 0.5 | 32 / 33 | 9 |
| 0.6 | 30 / 31 | 8 |
| **0.7** | **28 / 29** | 7 |
| 0.8 | 26 / 27 | 7 |
| 0.9 | 8 / 8 | 4 |

The one unrepaired line is a real break: werkzeug ea77ffd6 deleted the `charset` keyword two lines above the flagged call
(`src/werkzeug/wrappers/request.py:151`). Precision alone would allow 0.5, but only 4 answers lie between 0.5 and 0.7, and
a wrong verified break costs more than a review item, so the cutoff stays at 0.7. On the httpx and click sets, reach >= 0.7
was truly reached 21 / 21.

**Lower cutoff.** `--ask-all` also asks the model about breaks the rules proved and the commit repaired. Of 584 uses of a
removed object or parameter, reach fell below 0.4 for 4 (0.7%) and below 0.5 for 12 (2.1%). On the httpx and click sets,
0 of 26 answers below 0.4 were truly reached.

**Break confidence.** At reach >= 0.7: 28 / 29 at 0.8, against 30 / 33 at 0.6.

**Limits.** Most of the 29 come from three fastapi commits. The reach question does not fit signature changes: for "added as
required", 19 of 23 proven breaks scored below 0.4. The section "Signature changes" at the end covers what follows from it.

Reproduce, one repository at a time (about $0.12 in all; raise `--budget-usd` for large commits, or answers past the cap
are skipped and stored as reach 0.5, confidence 0):

```bash
python spike/history_bench.py ../werkzeug werkzeug --search src --since 2023-01-01 --max-commits 40 --ask-all \
    --budget-usd 0.05 --out spike/cal-werkzeug.jsonl
```

## The settings-defaults row

A new environment-backed setting with a default, or a changed default, changes behaviour for every deployment that does
not set the key — and no signature changes, so no contract lens can see it. `pr-check` therefore lists every new or changed
default in a touched settings module (pydantic fields behind their env_prefix and aliases, rename-aware) with the charts that
set the key, and calls out a chart that pins the old value. Advisory (⚠️), never a verdict: only a person knows whether a
default is wrong for a deployment.

## 2026-10-02 public estate: pydantic and Prefect history (public repositories only)

`spike/history_bench.py` on public repositories (full clones, truth = the commit's own diff, rules plus the model,
$0.048 of model spend in total). The first run of each exposed rule gaps that earlier benchmarks never hit; each was
fixed by rule with a test, then the benchmark re-run.

| run | commits | verified | false | notes |
|---|---|---|---|---|
| pydantic, first | 24 | 31 | 17 (45% precision) | same-named members in the changed module (decode/encode/__hash__ on other classes), an unknown receiver the consumer also defines, a name still bound under `if TYPE_CHECKING` / `else` |
| pydantic, after | 24 | 10 | 0 (100%), recall 14/16 | the name still exported through `__all__` or a lazy table is a review item, never verified (the model, shown one statement, said reach 0.93) |
| Prefect, first | 16 (partial) | 165 | 8 | `serve()` imported from another module, `prefect.context.X` read as an instance, `build_image()` defined in the calling file |
| Prefect, after | 20 | 182 | 1 | the one is a real escape: `scripts/generate_cli_docs.py` imported `prefect.cli.root`, removed by the CLI promotion (#20838, 2026-02-25), repaired by #22503 on 2026-07-20 (145 days) |

Prefect without the bulk rewrite (`e977a2ca`, typer to cyclopts): 19 commits, 74 verified, 74 true, nothing unsurfaced.
The bulk commit alone: 108 verified, 107 true, 267 changed lines in the new CLI package never surfaced (modules replaced
wholesale; bulk rewrites are reported apart). Of 1,161 model-judged spans below reach 0.4, 67 sat on lines the commit
touched — the removed definitions themselves, which the model correctly calls not a use.

Rules added from this data: a module-level object reached through a receiver or an import must come from the finding's
module or a package above it; a receiver that resolves to a module of the library (`contracts.library_modules`) is never a
class instance; a member of the changed module's own name does not resolve by name; a member through an ambiguous
receiver is never decided by a positional rule; a 'removed' name still bound or exported at the new ref goes to a person;
a bare name the file defines itself is not the library's. Every one of these changes moves findings from verified to review,
never the other way.

Config lens on the public Helm chart (prefect-helm, `charts/prefect-server`): `read by code` 52 → 540 keys once an
`env_prefix` built by a helper function, a `...BaseSettings` subclass and `AliasChoices` are understood; 'set by chart, read
nowhere' fell from 11 to 1 (`HOME`).

## 2026-10-07 live dry-run sweep of public PRs, and the fix ladder

Every open, non-draft PR updated in the last 30 days that touches Python, at its latest commit, in PrefectHQ/prefect,
fastapi, pydantic, pydantic-settings, huggingface_hub, click and flask: 106 PRs, nothing posted. 0 verified breaks
after one false flag was traced and fixed: fastapi #16236 removes APIRouter.app because Starlette's Router, an external
base, provides it — three ❌ (self.app inherited from that base; route.app on fastapi's own APIRoute instances). Rules
added: a member removed from a class with a base outside the library is not verified gone; `self.x = ...` instance
attributes count when deciding that an unknown receiver is ambiguous. Also found by the sweep: packages deeper than two
directories (pydantic-core/python/pydantic_core) were never checked. 3 PRs carry review items only, which the
comment-only-where-it-breaks policy leaves silent.

History precision after the rules of 2026-10-06/07 (rules plus the model, truth = the commit's diff): flask 124/128,
huggingface_hub 41/41, pandas 11/11, werkzeug 364/373, click 109/109, Prefect 181/182 (the one is a real 145-day escape),
pydantic 10/10. flask's verified-true count fell 233 -> 124: 105 of the 109 were members moved into the sansio base in
1d8b53f7, lines the commit touched because it moved them, not because they broke.

Fixes (aftershock/fix.py proposes, aftershock/fixcheck.py climbs parses / resolves / clears / runs; spike/fix_bench.py hides one file's
edits from its commit and compares with what the author wrote). Per (commit, file), excluding files that define the
changed object: click 11 of 13 held up to runs, werkzeug 14 of 30, flask 4 of 18, Prefect 0 of 24 (19 rejected at
resolves: the CLI files import typer, which the change dropped), huggingface_hub 0 of 5, pandas 0 of 5 (partial: the
author also deleted a line). Of the fixes that held up to runs, few match the author exactly; most are working
alternatives (a newly private name, a kept alias the author deleted). Every rejection inspected was right.

## 2026-10-21 still broken at HEAD, and the rules it taught

`spike/head_scan.py` looks, at today's HEAD, for references to something an earlier commit removed or changed and that is
still gone. The first full run over the public estate reported 272 references in werkzeug, 8 in pydantic and 1 in fastapi.
None is a live break:

| hits | cause | rule |
|---|---|---|
| ~245 (werkzeug) | the builtin `set(...)` matched the changed `Headers.set` | a member is never reached by its bare name |
| 25 (werkzeug) | `url_map = Map(...)`; `url_map.add(...)` matched `Headers.add` | a receiver typed as another library class is ambiguous: a person decides |
| 1 (werkzeug) | `Authorization` moved to another module and kept `username` | a removed member is looked up where its class lives now |
| 7 (pydantic) | `pydantic/v1/mypy.py` keeps its own copy of the classes in `pydantic/mypy.py` | a class that defines the member itself, or a same-named class this file defines, is not the library's |
| 1 (pydantic) | the scan dropped a first parameter named `cls` from a module-level function | `self` / `cls` is dropped only for methods |
| 1 (werkzeug) | an example's `TemplateResponse.__call__` definition was judged as a call to `SharedDataMiddleware.__call__` | the scan judges calls only, never override definitions |
| 1 (fastapi) | the migration guide imports `fastapi.temp_pydantic_v1_params`, removed in 0.128.0 | none: the page documents 0.119-0.127 on purpose and no test runs the example |

After the rules, werkzeug and pydantic have 0 references left.

Rules-only history (no model, `--since 2023-01-01 --max-commits 40`, commits both versions scored), before -> after:
click true break lines 87 -> 88, false 0 -> 0; flask 74 -> 74, false 0 -> 0, review lines 317 -> 338 (members moved into
the sansio base, correctly left to review); werkzeug 319 -> 337, false 3 -> 0, review lines 971 -> 926. One fix found the extra
true breaks: when several classes change the same member, a reference is paired with the first finding it can reach (a
subclass's own override, the sansio class's own property), not only the first finding of that name.

## 2026-11-03 builtins, stdlib modules and locals

Running `api-impact` on Prefect's CLI rewrite (e977a2ca64) against its own `scripts/` gave the one real break
(`generate_cli_docs.py:399`, the 145-day escape) and 33 review items, all look-alikes: the builtin `open(...)` and `set(...)`
matched the removed `prefect.cli.dashboard.open` and `prefect.cli.cloud.set`, `import inspect; inspect.cleandoc` matched
`prefect.cli.flow_run.inspect`, and a local `start = info.get(...)` matched `prefect.cli.worker.start`. Rules, for a reference
outside the changed module:

| reference | rule |
|---|---|
| its head is imported from outside the library (`import inspect`) | not the library's object |
| a bare builtin name the file does not import, unless it star-imports from the library | the builtin |
| a bare name bound in the enclosing function, for a module-level object | a local variable |

After: 1 verified, 0 review. Rules-only history (`--since 2023-01-01 --max-commits 40`), before -> after: click 109/109
verified true, 131 spans -> 131; flask 74/74, 502 -> 502; werkzeug 435/435, 1901 -> 1885; Prefect 186/187, 1407 -> 343 spans.
Recall is unchanged except Prefect, 184 -> 179 truth lines: all 50 lost spans sit on lines e977a2ca64 rewrote while moving
from typer to cyclopts, and every one is a look-alike (`with open(file_path)`, `set(recipe_inputs)`,
`inspect.getmembers`, a local `run` / `container` / `status` / `watch`). No true break was lost.

## 2026-12-24 signature changes

The reach question asks whether the code passes the changed parameter. A call that breaks because a parameter became
required, moved or changed kind may never mention it, so the model scored real breaks as look-alikes and they were dropped:
click 4ece17a1 made `ctx` required, and `self.type.get_metavar(self)` got reach 0.39.

A low reach on such a change now means review. To keep the review list short, rules first settle what cannot break:

| reference | rule |
|---|---|
| a type annotation, or the class in `isinstance(x, C)` | names the object, never calls it (a removed object still breaks) |
| `self` or `cls` changed kind or became required, called on an instance | the instance passes it |
| a moved parameter, and the call passes nothing by position | not a candidate |
| a receiver of unknown type | safe when the call would work even on the library's own object |
| `f(*args)`, a removed `*args` or `**kwargs` that took arguments, a signature that cannot be read | unknown, never safe |

Same commits as the cutoffs above, old rules -> new, with the stored model answers: verified breaks 795 -> 795, the same
lines; review 1166 -> 1125; calls dropped as look-alikes 1125 -> 582. Of the calls that used to be dropped, 41 now go to
review. The 40 spans newly settled as safe on a line the commit edited were read one by one: none is a break. 6 spans
that only the new rules send to the model have no stored answer and are not counted.

## 2026-12-27 other people's projects

Every benchmark above scores a library's own repository, where a commit's edits stand in for the truth. This one runs a
release against projects that use the library (`spike/cross_repo.py`): the last source release before the library's own,
rules only, tests excluded. Each name or argument marked broken was then tried on an install of the new version.

The first run was poor. Of 27 lines marked broken by click 8.2.0, 4 were. The causes, and what the rules do now:

| cause | example | now |
|---|---|---|
| deprecated, still served by a module `__getattr__` | click `MultiCommand` | compatible when the code provably returns it, else review |
| moved, still exported where the consumer imports it | `from pydantic import validator` | judged at the path the consumer wrote |
| the code checks the library's version or features | `x.f() if CLICK_82 else x.f(ctx)` | review |
| the import's failure is caught | `except ImportError: f = None` | compatible; uses of a name bound by a fallback import go to review |
| a removed argument is accepted and ignored | huggingface_hub 1.0 `proxies` | review when a decorator names it, or the signature has `**kwargs` |
| renamed in place, passed by position | pydantic `__field` to `field, /` | review |
| a class method became static | pydantic `from_annotation` | `cls` is never a caller's argument |
| the object before the dot has no known type | `", ".join(x)` and pandas `Index.join` | never a verified break by rule |
| became keyword-only | `s.fillna(0)` | breaks only calls long enough to reach the parameter |
| a call inside an override's body | geopandas `interpolate` | says nothing about the override |
| a fork's own classes | asyncclick | not candidates |

Marked broken / really broken, first scored -> final code. The first score of click, Werkzeug, Flask and huggingface_hub is
the code before any of these rules; pydantic and pandas were first scored part-way through.

| release | projects | first | final |
|---|---|---|---|
| click 8.1.8 -> 8.2.0 | 30 | 27 / 4 | 3 / 3 |
| Werkzeug 2.3.7 -> 3.0.0 (moto left out: too large) | 29 | 20 / 19 | 19 / 19 |
| Flask 2.2.5 -> 2.3.0 | 34 | 4 / 4 | 4 / 4 |
| huggingface_hub 0.36.0 -> 1.0.0 | 28 | 64 / 39 | 39 / 39 |
| pydantic 1.10.9 -> 2.0 | 27 | 680 / 376 | 17 / 17 |
| pandas 1.5.3 -> 2.0.0 | 25 | 1072 / not counted | 2 / 2 |

The cost is recall. On click, two real breaks on objects of unknown type moved to review; on pydantic 2.0, 357 did, because
its `__getattr__` is built by a helper. One break was gained: Typer 0.15.3 `core.py:501` calls a method it inherits through
two click classes from a nested function.

Those six releases taught the rules, so they cannot measure them. Three releases no rule had seen were then scored once:

| release | projects | marked broken | really broken |
|---|---|---|---|
| Jinja 3.0.3 -> 3.1.0 | 30 | 28 | 26 |
| packaging 21.3 -> 22.0 | 31 | 8 | 8 |
| urllib3 1.26.15 -> 2.0.0 | 29 | 3 | 3 |

Both false alarms were Sphinx using a name bound by a fallback import. That became a rule too, so the next honest measurement
needs new releases.

History, rules only, the same commits and API diffs (`--since 2023-01-01 --max-commits 40`), before -> after:

| library | marked broken | on edited lines | review |
|---|---|---|---|
| click | 109 -> 33 | 109 -> 33 | 9 -> 9 |
| Flask | 74 -> 51 | 74 -> 51 | 423 -> 425 |
| fastapi | 194 -> 189 | 188 -> 187 | 311 -> 316 |
| pydantic | 52 -> 19 | 30 -> 19 | 173 -> 189 |
| Werkzeug | 435 -> 300 | 435 -> 300 | 860 -> 815 |
| huggingface_hub | 35 -> 35 | 35 -> 35 | 182 -> 182 |
| Prefect, latest 10 commits | 16 -> 16 | 16 -> 16 | 6 -> 6 |

No line became newly broken. 222 lines in click, Flask and Werkzeug went from broken to compatible; each name was imported
from the library at that commit, and all 222 work. They were deprecations: the commit edited the uses, but nothing failed.

## 2026-12-28 a shorter review list

The same nine releases and projects, rules only. "Name only" lines are listed once per change (`reach.name_only`): the type
of the object is unknown, and ordinary Python objects or unchanged classes of the library have a member of that name.

| release | review before | review now | name only (entries) | marked broken |
|---|---|---|---|---|
| click 8.2.0 | 14 | 12 | 2 (1) | 3 -> 3 |
| Werkzeug 3.0.0 | 507 | 14 | 139 (5) | 19 -> 19 |
| Flask 2.3.0 | 23 | 23 | 0 | 4 -> 4 |
| huggingface_hub 1.0.0 | 241 | 143 | 50 (6) | 39 -> 39 |
| pydantic 2.0 | 1267 | 987 | 245 (11) | 17 -> 17 |
| pandas 2.0.0 | 6731 | 401 | 3608 (119) | 2 -> 2 |
| Jinja 3.1.0 | 3 | 2 | 1 (1) | 26 -> 26 |
| packaging 22.0 | 21 | 15 | 6 (1) | 8 -> 8 |
| urllib3 2.0.0 | 478 | 37 | 54 (4) | 3 -> 3 |

The net difference, 3546 lines, was settled or is no longer a candidate. An independent pass over every settled "parameter was removed"
call found none that passes the parameter by name. The report prints at most ten review lines per change, 935 in all.

marshmallow 3.26.1 -> 4.0.0 (19 projects) was run once these rules were written. Marked broken: 9, all real. Review: 107
before, 37 now, plus 10 name only, of which 3 were real breaks in marshmallow-jsonapi (`schema_class(context=...)`). Calls
through a variable now count as review lines: 42 and 5, none of the 5 real. The next fair test needs another release.

A known real break still listed as name only: featuretools `append(..., ignore_index=True)` on pandas 2.0.

History (same commits as above): every library marks the same lines broken. Review: Flask 425 -> 411, fastapi 316 -> 315,
pydantic 189 -> 178, Werkzeug 815 -> 581, huggingface_hub 182 -> 158, click 9 -> 9. Eight edited lines are no longer listed:
`parts.append(...)` on lists and `pop` on a dict (Werkzeug, 90% -> 88%), `os.environ.get` (Flask) and `Path.name`
(huggingface_hub). None used the library's object. This comparison also caught a bug on the way: `FormDataParser(cls=cls)`
was settled as safe although it passes the removed argument. Prefect's history was not rerun.
