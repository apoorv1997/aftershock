"""One PR, every applicable lens, one comment. Driven by an estate manifest (JSON):

  repos:          name -> {slug, path, default, ext?}
  libraries:      [{repo, package, search, consumers, pins?: [{repo, file, pattern}]}]
  named_queries:  {registry_repo, registry_path, consumers}
  routes:         {services, consumers}
  charts:         {repo, apps: {app: {code_repo, code_sub, chart}}}

Every touched Python package is checked against the repository at the PR head (callers the PR forgot) and,
when the manifest lists it as a library, against each consumer's default branch. Nothing is posted unless
--post is given; the comment carries a marker so a later run edits it instead of adding another."""
from __future__ import annotations

import collections, json, os, pathlib, re, subprocess, sys, tempfile

from . import config_contract, contracts, named_queries, reach, routes

MARK = "<!-- aftershock:pr-check -->"
# a settings module: config/settings in the file name OR any directory of the path (Prefect: settings/models/root.py)
SETTINGS_PATH = re.compile(r"(^|/)(\w*(config|settings)\w*\.py|\w*(config|settings)\w*/.+\.py)$")


class CheckFailed(RuntimeError):
    """A lens could not run. Never reported as clean: an empty result from a crashed check looks like 'no caller affected'."""


def sh(*a, cwd=None, check=False):
    r = subprocess.run(a, capture_output=True, text=True, cwd=cwd)
    if check and r.returncode:
        raise CheckFailed((r.stderr.strip() or f"`{a[0]}` exited {r.returncode}")[-300:])
    return r.stdout


def git(repo, *a):
    return sh("git", "-C", repo, *a)


def packages(repo, base, head):
    """(search, package) for every Python package the PR touched (tests excluded), any layout: a changed .py/.pyi
    belongs to the TOP-most chain of directories that each hold an __init__ — `src/click`, `libs/mylib/src/mylib`,
    `pydantic-core/python/pydantic_core` (pydantic #12924's stub change was missed by a two-levels-deep scan)."""
    tree = set(git(repo, "ls-tree", "-r", "--name-only", head).splitlines()) | \
           set(git(repo, "ls-tree", "-r", "--name-only", base).splitlines())       # a deleted module's package too
    has_init = lambda p: any("/".join(p + [n]) in tree for n in ("__init__.py", "__init__.pyi"))
    out = set()
    for f in git(repo, "diff", "--name-only", base, head).splitlines():
        if not f.endswith((".py", ".pyi")) or re.search(r"(^|/)tests?/", f):
            continue
        parts = f.split("/")[:-1]
        if not parts or not has_init(parts):
            continue                                   # a script or a namespace directory: no package to diff
        i = len(parts)
        while i > 1 and has_init(parts[:i - 1]) and parts[i - 2].isidentifier():
            i -= 1
        if parts[i - 1].isidentifier():
            out.add(("/".join(parts[:i - 1]), parts[i - 1]))
    return sorted(out)


def archive(repo, ref, tmpdirs, sub=""):
    """The files of `ref` unpacked into a new temporary directory."""
    tmp = tempfile.mkdtemp(prefix="aftershock-pr-")
    tmpdirs.append(tmp)
    tar = subprocess.run(["git", "-C", repo, "archive", ref, *([sub] if sub else [])], capture_output=True)
    if tar.returncode:
        raise CheckFailed(f"cannot read {ref} of {repo}: {tar.stderr.decode(errors='replace').strip()[-200:]}")
    subprocess.run(["tar", "-x", "-C", tmp], input=tar.stdout, check=True)
    return tmp


def fetch_default(repo):
    """Bring a manifest repository's default branch up to date and return its ref."""
    sh("git", "-C", repo["path"], "fetch", "-q", "origin", repo["default"], check=True)
    return f"origin/{repo['default']}"


def has_package(repo, ref, search, pkg):
    return bool(git(repo, "ls-tree", ref, "--", f"{search}/{pkg}" if search else pkg).strip())


def removed_routes(services, repos, own, base, head):
    """Routes `own` served at `base` that no service serves once the pull request is merged."""
    after_merge = [(repos[s]["path"], head if s == own else fetch_default(repos[s])) for s in services]
    lib = repos[own]["path"]
    return routes.diff(routes.routes(lib, base), routes.routes(lib, head), routes.estate_routes(after_merge))["removed"]


def query_verdicts(lib, base, head, registry_path, consumer):
    """(signature changes, a verdict for each of the consumer's call sites)."""
    old = named_queries.registry(lib, base, registry_path)
    new = named_queries.registry(lib, head, registry_path)
    if old and not new:
        raise CheckFailed(f"no query registry at `{registry_path}` on the PR head: moved, or the branch predates it")
    sites = [s for s in named_queries.call_sites(consumer, names=set(old) | set(new)) if not reach.is_test_path(s.file)]
    injected = named_queries.injected_keys(consumer)
    return named_queries.diff(old, new), named_queries.verify(sites, old, new, injected=injected)


def unset_required(code, chart, values):
    """(required keys the chart never sets, keys the chart sets that nothing reads)."""
    paths = [os.path.join(chart, v) for v in values] + [os.path.join(chart, "templates")]
    c = config_contract.scan(code, paths)
    return c.required_by_code - c.set_by_chart, c.set_but_unread


def uses_env_from(chart):
    """The chart pulls in a whole Secret or ConfigMap, so not every key it provides is visible."""
    return any("envFrom" in f.read_text(errors="replace") for f in pathlib.Path(chart).rglob("*.y*ml"))


def api_impact(aftershock, lib, pkg, search, old, new, consumer, budget):
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
        out = f.name
    r = subprocess.run([aftershock, "api-impact", "--lib", lib, "--package", pkg, "--search", search, "--old", old, "--new", new,
                        "--consumer", consumer, "--no-tests", "--budget-usd", str(budget), "--json", out],
                       capture_output=True, text=True)
    text = r.stdout
    try:
        # a run that finished always writes the JSON (an empty list when nothing is affected) and exits 0, or 1 on a break
        if r.returncode not in (0, 1) or not os.path.getsize(out):
            tail = (r.stderr.strip().splitlines() or ["no output"])[-1][:160]
            raise CheckFailed(f"`aftershock api-impact` exited {r.returncode}: {tail}")
        m = re.search(r"Contract diff .*?: (\d+) findings", text)
        return (int(m.group(1)) if m else 0), json.load(open(out)), text
    except (OSError, ValueError) as e:
        raise CheckFailed(f"`aftershock api-impact` left no readable result ({e.__class__.__name__})")
    finally:
        if os.path.exists(out):
            os.unlink(out)


def run(a):
    est = json.load(open(os.path.expanduser(a.estate)))
    repos = {k: {**v, "path": os.path.expanduser(v["path"])} for k, v in est["repos"].items()}
    me = repos[a.repo]; R = me["path"]; head = f"refs/pr/{a.pr}"
    try:
        sh("git", "-C", R, "fetch", "-q", "origin", f"+refs/pull/{a.pr}/head:{head}", me["default"], check=True)   # + : a PR may be force-pushed
        base = sh("git", "-C", R, "merge-base", f"origin/{me['default']}", head, check=True).strip()
    except CheckFailed as e:
        print(f"[check failed] pull request #{a.pr} could not be read: {e}", file=sys.stderr)
        print("[verdict] unchecked breaks=0 looks=0 checks=0 failed=1")
        sys.exit(2)
    title = sh("gh", "pr", "view", str(a.pr), "-R", me["slug"], "--json", "title", "-q", ".title").strip()
    files = git(R, "diff", "--name-only", base, head).splitlines()
    behind = git(R, "rev-list", "--count", f"{head}..origin/{me['default']}").strip()
    aftershock = a.aftershock
    checks: list[tuple[str, str, str]] = []     # (what was checked, against, result)
    breaks: list[str] = []; looks: list[str] = []; notes: list[str] = []; failed: list[str] = []
    tmpdirs: list[str] = []

    def did_not_run(what, against, error):
        why = f"{error}" if isinstance(error, (CheckFailed, contracts.DiffFailed)) else f"{type(error).__name__}: {error}"
        why = " ".join(why.split())[:200]
        failed.append(f"{what} against {against}: {why}")
        checks.append((what, against, f"⚠️ **check did not run** — {why}"))

    own_root = archive(R, head, tmpdirs)
    covered: set[str] = set()
    # 1. public-API impact per touched package
    for search, pkg in packages(R, base, head):
        covered |= {f for f in files if f.startswith((search + "/" if search else "") + pkg + "/")}
        what = f"public API of `{pkg}`"
        if not has_package(R, base, search, pkg):
            checks.append((what, "—", "new package: nothing to compare"))
            continue
        try:
            if not has_package(R, head, search, pkg):
                raise CheckFailed(f"`{pkg}` is gone at the PR head, so its callers were not checked")
            findings = contracts.griffe_findings(pkg, base, head, cwd=R, search=search, strict=True)
        except (CheckFailed, contracts.DiffFailed) as e:
            did_not_run(what, "—", e)
            continue
        if not findings:
            checks.append((what, "—", "no public-API change"))
            continue
        def short(d: str) -> str:                       # `pkg.mod.Obj.attr: Attribute value was changed: Field(...) -> Field(...)` -> `Obj.attr: default changed`
            head, _, msg = d.partition(": ")
            head = ".".join(head.split(".")[-2:]) if head.count(".") > 1 else head
            msg = re.sub(r"Attribute value was changed:.*", "default changed", msg)
            msg = re.sub(r"Parameter default was changed:.*", "default changed", msg)
            return f"{head}: {msg}"[:90]
        desc = [short(f.describe()) for f in findings]
        what += f" — {len(desc)} change{'s' if len(desc) > 1 else ''}: " + "; ".join(f"`{d}`" for d in desc[:3]) + (f" … +{len(desc) - 3} more" if len(desc) > 3 else "")
        consumers = [("this repository at the PR head", own_root)]
        for lib in est.get("libraries", []):
            if lib["repo"] == a.repo and lib["package"] == pkg:
                for c in lib["consumers"]:
                    if c != a.repo:
                        try:
                            d = archive(repos[c]["path"], fetch_default(repos[c]), tmpdirs)
                            consumers.append((f"{c} @ {repos[c]['default']}", d))
                        except CheckFailed as e:
                            did_not_run(f"public API of `{pkg}`", c, e)
                for pin in lib.get("pins", []):
                    src = git(repos[pin["repo"]]["path"], "show", f"origin/{repos[pin['repo']]['default']}:{pin['file']}")
                    m = re.search(pin["pattern"], src)
                    if m:
                        n = git(R, "rev-list", "--count", f"{m.group(1)}..{head}", "--", lib["search"]).strip()
                        notes.append(f"{pin['repo']} pins `{pkg}` at `{m.group(1)[:8]}` in `{pin['file']}` — {n} `{pkg}` commit{'s' if n != '1' else ''} behind this PR; it will not see this change until the pin moves")
        for name, croot in consumers:
            try:
                _, rows, _ = api_impact(aftershock, R, pkg, search, base, head, croot, a.budget_usd)
            except CheckFailed as e:
                failed.append(f"{what.split(' — ')[0]} against {name}: {e}")
                checks.append((what, name, f"⚠️ **check did not run** — {e}")); what = f"same, `{pkg}`"
                continue
            ver = [r for r in rows if r["status"] == "breaks_consumer"]; rev = [r for r in rows if r["status"] == "needs_review" and not r.get("name_only")]
            same_name = sum(1 for r in rows if r["status"] == "needs_review" and r.get("name_only"))
            ok = sum(1 for r in rows if r["status"] == "compatible")
            if ver:
                res = f"❌ **{len(ver)} place{'s' if len(ver) > 1 else ''} break**" + (f", {len(rev)} to look at" if rev else "")
            elif rev:
                res = f"❓ {len(rev)} place{'s' if len(rev) > 1 else ''} to look at"
            else:
                res = f"✅ no caller affected" + (f" ({ok} use{'s' if ok != 1 else ''} still valid)" if ok else "")
            if same_name:
                res += f"; {same_name} more share only a name with a change"
            checks.append((what, name, res)); what = f"same, `{pkg}`"
            for r in ver[:a.max_lines]:
                breaks.append(f"`{r['file']}:{r['line']}` — {r['finding']}" + ("" if name.startswith("this") else f"  _(in {name.split(' @')[0]})_"))
            for r in rev[:a.max_lines]:
                looks.append(f"`{r['file']}:{r['line']}` — {r['finding']} (reach {r['reach']:.2f}, break {r['confidence']:.2f})" + ("" if name.startswith("this") else f"  _(in {name.split(' @')[0]})_"))
    # 2. named-query registry contract
    nq = est.get("named_queries")
    if nq and nq["registry_repo"] == a.repo and any(f.startswith(nq["registry_path"]) for f in files):
        covered |= {f for f in files if f.startswith(nq["registry_path"])}
        for c in nq["consumers"]:
            what, against = "named-query signatures this repository serves", f"{c} call sites"
            try:
                d = archive(repos[c]["path"], fetch_default(repos[c]), tmpdirs)
                changes, verdicts = query_verdicts(R, base, head, nq["registry_path"], d)
            except Exception as e:                # a crashed lens is reported, never read as clean
                did_not_run(what, against, e)
                continue
            broken = [v for v in verdicts if v.status == "breaks_consumer"]
            unsure = [v for v in verdicts if v.status == "needs_review"]
            breaks += [f"`{v.site.file}:{v.site.line}` — `{v.site.name}` {v.reason}  _(in {c})_" for v in broken[:a.max_lines]]
            looks += [f"`{v.site.file}:{v.site.line}` — `{v.site.name}` {v.reason}  _(in {c})_" for v in unsure[:a.max_lines]]
            res = (f"❌ **{len(broken)} call{'s' if len(broken) > 1 else ''} break**" if broken else
                   f"❓ {len(unsure)} to look at" if unsure else
                   "✅ no call site affected" if changes else "✅ no query signature changed")
            if changes:
                res += " (" + "; ".join(f"{x.kind} `{x.name}`" for x in changes[:3]) + ")"
            checks.append((what, against, res))
    # 3. HTTP route contract vs UI consumers
    rt = est.get("routes")
    if rt and a.repo in rt["services"] and any(f.endswith(".py") for f in files):
        what = "HTTP routes this service exposes"
        try:
            gone = removed_routes(rt["services"], repos, a.repo, base, head)
            too_short = [r for r in gone if not routes.matchable(r.path)]
            looks += [f"`{r.file}:{r.line}` — removed route `{r.path}` is too short to search for" for r in too_short]
            for c in rt["consumers"]:
                d = archive(repos[c]["path"], fetch_default(repos[c]), tmpdirs)
                hits = routes.consumers(d, [r.path for r in gone], tuple(repos[c].get("ext", ".ts,.tsx,.js,.jsx").split(",")))
                found = [(r, f, ln, code) for r in gone for f, ln, code in hits.get(r.path, [])]
                stale = [x for x in found if "[stale constant" in x[3]]
                live = [x for x in found if x not in stale]
                breaks += [f"`{f}:{ln}` — still calls removed route `{r.method.upper()} {r.path}`  _(in {c})_"
                           for r, f, ln, _ in live[:a.max_lines]]
                looks += [f"`{f}:{ln}` — removed route `{r.method.upper()} {r.path}` sits in a constant nothing uses  _(in {c})_"
                          for r, f, ln, _ in stale[:a.max_lines]]
                if not gone:
                    res = "✅ no route removed"
                else:
                    res = f"{len(gone)} route{'s' if len(gone) > 1 else ''} removed; " + (
                        f"❌ {len(live)} line{'s' if len(live) > 1 else ''} in {c} still call one" if live else
                        f"❓ only unused constants name one" if stale else
                        f"❓ too short to search for" if len(too_short) == len(gone) else f"✅ none named in {c}")
                checks.append((what, f"URL literals in {c}", res))
        except Exception as e:
            did_not_run(what, "URL literals in consumers", e)
    # 4. env-key contract vs the deployed chart
    ch = est.get("charts")
    hroot = base_root = None
    if ch:
        try:                                       # "root": where the charts live
            hroot = archive(repos[ch["repo"]]["path"], fetch_default(repos[ch["repo"]]), tmpdirs, ch.get("root", "charts"))
        except Exception as e:
            did_not_run("deployment charts", ch["repo"], e)
    for app, spec in (ch["apps"].items() if hroot else []):
        touched_code = spec["code_repo"] == a.repo and any(f.startswith(spec["code_sub"]) for f in files) and any(SETTINGS_PATH.search(f) for f in files)
        touched_chart = ch["repo"] == a.repo and any(f.startswith(spec["chart"]) for f in files)
        if not (touched_code or touched_chart):
            continue
        covered |= {f for f in files if f.startswith(spec["chart"])}
        what, against = f"env keys `{app}` reads (settings + os.getenv)", f"its chart `{spec['chart']}`"
        try:
            base_root = base_root or archive(R, base, tmpdirs)
            if spec["code_repo"] == a.repo:
                code_now, code_was = (os.path.join(root, spec["code_sub"]) for root in (own_root, base_root))
            else:
                other = repos[spec["code_repo"]]
                code_now = code_was = os.path.join(archive(other["path"], fetch_default(other), tmpdirs), spec["code_sub"])
            chart_now, chart_was = (os.path.join(root, spec["chart"]) for root in
                                    ((own_root, base_root) if touched_chart else (hroot, hroot)))
            values = spec.get("values", ["values.yaml"])   # a chart's values files; an environment overlay can be listed too
            for needed in [code_now, *(os.path.join(chart_now, v) for v in values)]:
                if not os.path.exists(needed):
                    raise CheckFailed(f"`{needed.rstrip('/').split('/')[-1]}` is not where the manifest says")
            missing, unread = unset_required(code_now, chart_now, values)
            before = unset_required(code_was, chart_was, values)[0] if os.path.isdir(chart_was) else set()
        except Exception as e:
            did_not_run(what, against, e)
            continue
        new, old = sorted(missing - before), sorted(missing & before)
        names = ", ".join(f"`{k}`" for k in new)
        if new and uses_env_from(chart_now):
            looks += [f"`{spec['chart']}` — required setting `{k}` is not listed; the chart uses `envFrom`, so it may come from a Secret  _(app {app})_" for k in new]
            res = f"❓ {len(new)} required key{'s' if len(new) > 1 else ''} not listed in the chart: {names}"
        elif new:
            breaks += [f"`{spec['chart']}` — required setting `{k}` is never set  _(app {app})_" for k in new]
            res = f"❌ {len(new)} required key{'s' if len(new) > 1 else ''} this PR leaves unset: {names}"
        else:
            res = "✅ no required key newly unset"
        if old:
            res += "; already unset before this PR: " + ", ".join(f"`{k}`" for k in old)
        if unread:
            res += f"; {len(unread)} chart key{'s' if len(unread) > 1 else ''} nothing reads"
        checks.append((what, against, res))
    # 5. settings defaults: a new env-backed setting, or a changed default, changes behaviour for every deployment
    #    that does not set the key (a new timeout with a default cuts short every job that runs longer)
    helpers = config_contract.collect_helpers(own_root)                         # env_prefix built by a helper function (public estates)
    renamed = {}                                                # new path -> old path when the PR moved the file
    for l in git(R, "diff", "-M", "--name-status", base, head).splitlines():
        parts = l.split("\t")
        if parts[0].startswith("R") and len(parts) == 3:
            renamed[parts[2]] = parts[1]
    for f in files:
        if not f.endswith(".py") or not SETTINGS_PATH.search(f) or re.search(r"(^|/)tests?/", f):
            continue
        old_src = git(R, "show", f"{base}:{renamed.get(f, f)}"); new_src = git(R, "show", f"{head}:{f}")
        if "BaseSettings" not in new_src and "BaseSettings" not in old_src:
            continue
        od, nd = config_contract.settings_defaults(old_src, helpers), config_contract.settings_defaults(new_src, helpers)
        changed = [(k, od.get(k), nd[k]) for k in nd if k not in od or od[k] != nd[k]]
        if not changed:
            continue
        covered.add(f)
        # which chart apps of this code repo set these keys (stage + common values + templates)
        setters: dict[str, set] = {k: set() for k, _, _ in changed}
        chart_value: dict[str, str] = {}
        if hroot:
            for app, spec in ch["apps"].items():
                if spec["code_repo"] != a.repo or not f.startswith(spec["code_sub"]):
                    continue
                chart = os.path.join(hroot, spec["chart"])
                txt = ""
                for cf in [f"{chart}/{v}" for v in spec.get("values", ["values.yaml"])]:
                    txt += open(cf).read() if os.path.exists(cf) else ""
                for tf in pathlib.Path(chart, "templates").glob("*.y*ml") if os.path.isdir(os.path.join(chart, "templates")) else []:
                    txt += tf.read_text(errors="replace")
                for k, _, _ in changed:
                    m = re.search(rf"^\s*{re.escape(k)}\s*:\s*(.+?)\s*$", txt, re.M)
                    if m or re.search(rf"\b{re.escape(k)}\b", txt):
                        setters[k].add(app)
                    if m:
                        chart_value[k] = m.group(1).strip().strip("'\"")
        changed.sort(key=lambda t: (bool(setters[t[0]]), t[1] is not None))   # unset new keys first, then changed defaults
        items = []
        def same_value(a_: str, b_: str) -> bool:
            return a_.strip("'\"") == b_.strip("'\"")
        for k, o, n in changed[:a.max_lines]:
            kind = "new" if o is None else "default changed"
            cv = chart_value.get(k)
            if ch and not hroot:
                where = "the charts could not be read"
            elif not setters[k]:
                where = "**no chart sets it**" if n == "(required)" else "**no chart sets it → the default applies to every deployment**"
            elif o is not None and cv is not None and same_value(cv, o) and not same_value(cv, n):
                where = f"**chart {', '.join(sorted(setters[k]))} pins the OLD value `{cv}` → the new default never reaches that deployment**"
            elif cv is not None and not same_value(cv, n):
                where = f"chart {', '.join(sorted(setters[k]))} sets `{cv}` (differs from the default)"
            else:
                where = f"set by chart {', '.join(sorted(setters[k]))}"
            items.append(f"`{k}` {kind}: {(o + ' → ') if o else ''}`{n}` — {where}")
        more = f" … +{len(changed) - a.max_lines} more" if len(changed) > a.max_lines else ""
        checks.append((f"settings defaults in `{f.split('/')[-1]}`" + (" (file moved)" if f in renamed else ""), "the deployed charts", "⚠️ " + "; ".join(items) + more))
    # what the PR touched that no lens reads
    is_test = lambda f: bool(re.search(r"(^|/)tests?/|(^|/)test_[^/]+\.py$|conftest\.py$", f))
    uncovered = collections.Counter("/".join(f.split("/")[:2]) for f in files if f not in covered and not is_test(f))
    uncovered_py = collections.Counter()
    # compose
    n_break = len(breaks); n_look = len(looks)
    verdict = (f"❌ **{n_break} place{'s' if n_break > 1 else ''} in the estate break{'' if n_break > 1 else 's'} because of this PR**" + (f", {n_look} more to look at" if n_look else "")
               if n_break else (f"❓ **nothing verified as breaking; {n_look} place{'s' if n_look > 1 else ''} for a person to look at**" if n_look else "✅ **nothing in the estate breaks because of this PR** (within what was checked — see below)"))
    if failed:                                               # a check that did not run is never part of a clean verdict
        unrun = f"⚠️ **{len(failed)} check{'s' if len(failed) > 1 else ''} did not run — not a clean result**"
        verdict = f"{verdict}; {unrun}" if (n_break or n_look) else unrun
    lines = [MARK, f"## Change impact — #{a.pr} `{title[:70]}`", "", verdict, ""]
    if checks:
        lines += ["| What was checked | Against | Result |", "|---|---|---|"]
        lines += [f"| {w} | {ag} | {r} |" for w, ag, r in checks]
        lines.append("")
    if breaks:
        lines += [f"### ❌ Breaks ({n_break}) — change these before merging", *[f"- {b}" for b in breaks], ""]
    if looks:
        lines += [f"### ❓ Look at ({n_look}) — evidence exists, a person decides", *[f"- {l}" for l in looks], ""]
    for n in notes:
        lines.append(f"**Pin:** {n}"); lines.append("")
    if uncovered or uncovered_py:
        parts = [f"`{d}` ({n} file{'s' if n > 1 else ''})" for d, n in uncovered.most_common(6)]
        lines.append(f"**Not covered:** {', '.join(parts)} — scripts, configuration, YAML, and edits that change behaviour without changing a signature are outside what this check can see. Tests are skipped on purpose."); lines.append("")
    lines += ["<details><summary>How to read this</summary>", "",
              f"- Compared against `{me['default']}` at merge-base `{base[:8]}`; this branch is {behind} commit{'s' if behind != '1' else ''} behind it.",
              "- ❌ = that line stops working when this PR merges (a removed object, a parameter it no longer accepts, an argument now landing in the wrong place, a removed route still called, a required setting nothing sets). ❓ = the evidence is real but the receiver's type or the intent is unclear; a person decides.",
              "- \"no caller affected\" = every use of the changed API in the checked code still works, or no such use exists; \"still valid\" counts the uses that were checked.",
              "- Decided by code wherever code can decide; a calibrated model judges only the rest, under a spend cap. Nothing here is a risk score."]
    if est.get("basis"):
        lines.append(f"- Basis: {est['basis']}.")
    lines += ["", "</details>"]
    body = "\n".join(lines)
    for d in tmpdirs:
        subprocess.run(["rm", "-rf", d])
    print(body)
    word = 'break' if n_break else ('unchecked' if failed else ('look' if n_look else 'clean'))
    print(f"\n[verdict] {word} breaks={n_break} looks={n_look} checks={len(checks)} failed={len(failed)}")
    for f_ in failed:
        print(f"[check failed] {f_}", file=sys.stderr)
    code = 1 if n_break else (2 if failed else 0)
    existing = sh("gh", "api", f"repos/{me['slug']}/issues/{a.pr}/comments", "--jq", f'.[] | select(.body | startswith("{MARK}")) | .id').strip().splitlines() if (a.post or a.only_breaks) else []
    if a.only_breaks and not n_break and failed:             # unchecked is not clean: keep any earlier comment, fail the run
        print("[kept earlier comment, if any: a check did not run]")
        sys.exit(2)
    if a.only_breaks and not n_break:                        # policy: a comment only where something breaks
        for cid in existing:
            sh("gh", "api", "-X", "DELETE", f"repos/{me['slug']}/issues/comments/{cid}")
            print(f"[removed earlier comment {cid}: nothing breaks]")
        return 0
    if a.post and not checks:
        print("\n[not posted: nothing to say for this PR]")
        return code
    if a.post or a.only_breaks:
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as f:
            f.write(body); path = f.name
        if existing:
            sh("gh", "api", "-X", "PATCH", f"repos/{me['slug']}/issues/comments/{existing[0]}", "-F", f"body=@{path}", check=True)
            print(f"\n[updated comment {existing[0]}]")
        else:
            sh("gh", "pr", "comment", str(a.pr), "-R", me["slug"], "--body-file", path, check=True)
            print("\n[posted]")
        os.unlink(path)
    return code
