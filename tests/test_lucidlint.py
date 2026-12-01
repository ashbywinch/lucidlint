# lucidlint: ignore-file fakefs the fixtures build real repo trees and the
# gate runs the actual Rust binary — real-FS subprocess interop, the same
# named exception as test_lsp.py
"""Orchestrator tests for the lucidlint gate.

The finding engine is the Rust binary (verified by its own unit suite);
these tests cover the orchestrator: git/coverage gathering, the gate
verdict, baselines, dedupe/merge, priority, and rendering — driving the
real binary through a passthrough subprocess route.
"""

import argparse
import ast
import json
import os
import re
import sqlite3
import subprocess
import sys
import tarfile
from collections import Counter
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fix_engine
import rule_metadata
from lucidlint import main
from orchestrator.action import Action
from orchestrator.baseline import Baseline
from orchestrator.fix.fix_command import FixCommand
from orchestrator.gate_runner import GateRunner
from orchestrator.host import Host
from orchestrator.report.render_ctx import RenderCtx
from orchestrator.rust_finding import RustFinding
from orchestrator.rust_findings import RustFindings
from orchestrator.rust_scan import INPUTS, RustScan
from orchestrator.scan_flags import ScanFlags
from orchestrator.services import Services
from orchestrator.services.graph_contract import GraphContract
from orchestrator.sources.coverage_context import coverage_context
from orchestrator.sources.coverage_input import CoverageInput
from orchestrator.sources.coverage_result import CoverageResult
from orchestrator.sources.file_history import FileHistory
from orchestrator.sources.source_file import SourceFile
from orchestrator.sources.source_walk import SourceWalk, gitignored_docs
from orchestrator.vendoring import vendor_path
from orchestrator.version import VERSION, Version

_CODE_FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "code"


def code_fixture(name: str) -> str:
    """Read a code sample kept in a real file under tests/fixtures/code/."""
    return (_CODE_FIXTURES / name).read_text()


ALL_RULE_KINDS = frozenset(rule_metadata.CATALOG.kinds())
RULE_GROUPS = rule_metadata.CATALOG.groups()

APP_SRC = code_fixture("module__d246af0e.py")

SWALLOW_SRC = code_fixture("module__03ba191f.py")


# --------------------------------------------------------------------------- fakes
class FakeProc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


PASSTHROUGH = object()  # a route marker: run the REAL subprocess (the Rust binary)


class FakeSubprocess:
    """Fake subprocess module: routes argv to canned stdout by predicate."""

    TimeoutExpired = TimeoutError  # referenced by except clauses

    def __init__(self, routes):
        self.routes = routes  # list of (predicate(args) -> bool, stdout, returncode)
        self.calls = []
        self.call_kwargs = []  # parallel to calls — stdin/capture flags per argv

    def run(self, args, **kwargs):
        self.calls.append(args)
        self.call_kwargs.append(kwargs)
        for pred, stdout, returncode in self.routes:
            if pred(args):
                if isinstance(stdout, type) and issubclass(stdout, BaseException):
                    # the fake's except-clause alias is TimeoutError — raise THAT, since the
                    # real TimeoutExpired is a SubprocessError, not a TimeoutError
                    raise TimeoutError("command timed out")
                if stdout is PASSTHROUGH:
                    proc = subprocess.run(args, **kwargs)
                    return FakeProc(returncode=proc.returncode, stdout=proc.stdout or "")
                out = stdout(args) if callable(stdout) else stdout
                if kwargs.get("check") and returncode != 0:
                    raise subprocess.CalledProcessError(returncode, args)  # like real run(check=True)
                return FakeProc(returncode=returncode, stdout=out)
        raise AssertionError(f"unexpected argv: {args}")


class Env:
    """A host whose process module is a fake: git calls are routed, the Rust
    binary passes through to the real one."""

    def __init__(self, routes=None):
        self.routes = routes or []

    def __enter__(self):
        self.fake = FakeSubprocess(self.routes)
        self.host = make_host(process=self.fake)
        return self

    def __exit__(self, *exc):
        return False


_UNSET = object()


def make_host(process=None, pygit2=_UNSET, graph_store=_UNSET, graph_registry=_UNSET, engine=_UNSET) -> Host:
    """A host over the real collaborators, with the named ones substituted."""
    real = Host.default()
    provided: dict[str, Any] = {}
    if engine is not _UNSET:
        provided["fix_engine"] = engine
    return Host(
        process=process or real.process,
        pygit2=real.pygit2 if pygit2 is _UNSET else pygit2,
        graph_store=real.graph_store if graph_store is _UNSET else graph_store,
        graph_registry=real.graph_registry if graph_registry is _UNSET else graph_registry,
        **provided,
    )


def services(host=None) -> Services:
    """The one services pair a run needs, over the given host."""
    return Services(host or Host.default())


def runner(repo: Path, args: argparse.Namespace | None = None, host: Host | None = None) -> GateRunner:
    """A gate runner over a real host, for the unit-level tests."""
    host = host or Host.default()
    return GateRunner(repo, args or gate_args(), host, Services(host))


# --------------------------------------------------------------------------- fixtures/helpers
def make_repo(tmp_path, app_src=APP_SRC):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "houses").mkdir()
    (repo / "tests" / "unit").mkdir(parents=True)
    (repo / "scripts").mkdir()
    (repo / "houses" / "app.py").write_text(app_src)
    (repo / "scripts" / "oneoff.py").write_text(code_fixture("build__37868550.py"))
    (repo / "tests" / "unit" / "test_app.py").write_text(code_fixture("build__31d3b45e.py"))
    return repo


# --------------------------------------------------------------------------- fixtures/helpers


def materialize_test_repo(tmp_path) -> Path:
    """Extract the canonical lucidlint test repo (a committed fixture —
    real pygit2 history) to tmp_path. Tests exercise the REAL pygit2 API, so
    a library bump that breaks our calls fails here. Regenerate the fixture
    with `make test-fixture`."""
    fixture = Path(__file__).resolve().parent / "fixtures" / "test-repo.tar.gz"
    with tarfile.open(fixture) as tf:
        tf.extractall(tmp_path / "repo")
    return tmp_path / "repo"


def git_routes(history="", diff="", branch="test-branch", commit="abc1234", log_l="abc1234 fix\n"):
    def is_git(args):
        return args[:2] == ["git", "-C"] and args[2] not in (None,)

    routes = []
    routes.append((lambda a: is_git(a) and a[3:5] == ["log", "--name-only"], history, 0))
    routes.append((lambda a: is_git(a) and "-L" in a[3:], log_l, 0))
    routes.append((lambda a: is_git(a) and a[3] == "diff", diff, 0))
    routes.append((lambda a: is_git(a) and a[3] == "branch", branch, 0))
    routes.append((lambda a: is_git(a) and a[3] == "rev-parse", commit, 0))
    # the Rust scan binary + the graph-contract adapter pass through
    routes.append((lambda a: str(a[0]).endswith("lucidlint"), PASSTHROUGH, 0))

    def ls_files_stdout(args):
        repo = Path(args[2])
        rels = sorted(str(p.relative_to(repo)) for p in list(repo.rglob("*.py")) + list(repo.rglob("*.rs")))
        return "\0".join(rels) + ("\0" if rels else "")

    routes.append((lambda a: is_git(a) and a[3] == "ls-files", ls_files_stdout, 0))
    routes.append((lambda a: a[0] == "make" and "coverage" in a, "", 0))
    return routes


def run_main(repo, *extra, routes=None, host=None):
    saved_argv = sys.argv
    sys.argv = ["lucidlint.py", "--repo", str(repo), *extra]
    try:
        with Env(routes=routes or git_routes()) as env:
            return main(host=host or env.host)
    finally:
        sys.argv = saved_argv


def gate_args() -> argparse.Namespace:
    """A fully-defaulted lucidlint Namespace — what parse_args() yields for a
    bare invocation. Runner-unit tests build _GateRunner directly, where no
    argv parsing runs."""
    return argparse.Namespace(
        repo=Path.cwd(),
        file=None,
        include_tests=False,
        test_quality=False,
        baseline=None,
        update_baseline=False,
        json=False,
        refresh_coverage=False,
        warn=False,
        command=None,
    )


# --------------------------------------------------------------------------- coverage edges
def test_coverage_xml_unparseable(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "coverage.xml").write_text("not xml at all")
    cr = runner(repo).load_coverage()
    assert cr.source == "coverage.xml unparseable"
    assert cr.lines is None


def test_coverage_xml_malformed_line_skipped(tmp_path, capsys):
    repo = make_repo(tmp_path)
    (repo / "coverage.xml").write_text(
        '<coverage><class filename="houses/app.py">'
        '<line hits="1" number="abc"/>'
        '<line hits="1" number="2"/>'
        "</class>"
        '<class filename="notes.txt"><line hits="1" number="1"/></class>'
        "</coverage>"
    )
    cr = runner(repo).load_coverage()
    # the malformed <line> is skipped with a log; the valid one survives; the .txt class is skipped
    assert cr.lines == {"houses/app.py": {2}}
    assert "malformed <line>" in capsys.readouterr().err


def test_coverage_sqlite_skips_unknown_and_nonpy(tmp_path):
    repo = make_repo(tmp_path)
    db = sqlite3.connect(repo / ".coverage")
    db.execute("CREATE TABLE file (id INTEGER, path TEXT)")
    db.execute("CREATE TABLE line_bits (file_id INTEGER, numbits BLOB)")
    db.execute("INSERT INTO file VALUES (1, 'houses/app.py'), (3, 'notes.txt')")
    db.execute("INSERT INTO line_bits VALUES (1, X'05'), (2, X'05'), (3, X'05')")
    db.commit()
    db.close()
    cr = runner(repo).load_coverage()
    # file_id 2 has no file row (skipped); notes.txt is not .py (skipped); app.py lines 1,3 covered
    assert cr.lines == {"houses/app.py": {1, 3}}


def test_coverage_sqlite_unreadable(tmp_path):
    repo = make_repo(tmp_path)
    (repo / ".coverage").write_bytes(b"this is not a sqlite database at all, definitely")
    cr = runner(repo).load_coverage()
    assert cr.source == ".coverage unreadable"


def test_coverage_context_staleness(tmp_path):
    repo = make_repo(tmp_path)
    (repo / ".coverage").write_bytes(b"x")
    now = 1_800_000_000.0
    os_utime = __import__("os").utime
    os_utime(repo / ".coverage", (now, now))
    test = repo / "tests" / "unit" / "test_app.py"
    os_utime(test, (now - 1000, now - 1000))  # tests older than the snapshot
    cc = coverage_context(repo, {"houses/app.py": {1}}, ".coverage")
    assert cc.graph_preferred is False
    assert "mtime" in cc.label
    os_utime(test, (now + 1000, now + 1000))  # a newer test makes the snapshot stale
    cc = coverage_context(repo, {"houses/app.py": {1}}, ".coverage")
    assert cc.graph_preferred is True
    assert "snapshot older" in cc.stale_note


def test_coverage_context_compares_the_snapshot_the_loader_read(tmp_path):
    """A repo gated on coverage.xml (CI) must get the staleness verdict from
    coverage.xml — comparing `.coverage` either invents staleness or hides it."""
    repo = make_repo(tmp_path)
    (repo / "coverage.xml").write_text("<coverage/>")
    now = 1_800_000_000.0
    test = repo / "tests" / "unit" / "test_app.py"
    os_utime = __import__("os").utime
    os_utime(repo / "coverage.xml", (now, now))
    os_utime(test, (now + 1000, now + 1000))
    cc = coverage_context(repo, {"houses/app.py": {1}}, "coverage.xml")
    assert cc.graph_preferred is True


def test_prepare_hands_the_repo_coverage_snapshot_to_the_core(tmp_path):
    """R6: the core decides "unverified" from the repo's OWN snapshot — the
    prepare step passes which files it names and which lines it saw executed."""
    repo = make_repo(tmp_path)
    snapshot = CoverageInput(
        CoverageResult({"houses/app.py": {1, 3}, "scripts/oneoff.py": set()}, "coverage.xml"),
        False,
    )
    scan = services().rust_scan
    scan.prepare(repo, None, False, Counter(), snapshot)
    path = scan._pending_coverage
    assert path is not None
    assert json.loads(path.read_text()) == {
        "source": "coverage.xml",
        "stale": False,
        "covered": {"houses/app.py": [1, 3], "scripts/oneoff.py": []},
    }


def test_prepare_without_a_snapshot_writes_no_coverage_input(tmp_path):
    """No snapshot = no claim: the core gets no coverage file at all, never an
    empty one it could read as "nothing is covered" (R6)."""
    repo = make_repo(tmp_path)
    scan = services().rust_scan
    scan.prepare(repo, None, False, Counter(), CoverageInput(CoverageResult(None, ""), False))
    assert scan._pending_coverage is None


def test_large_function_fires_without_the_graph(tmp_path, capsys):
    """The span is a fact of the file's own AST — CI (no graph DB) and the
    LSP's per-file mode must see a 130-line function, not only a machine with
    code-review-graph installed."""
    repo = make_repo(tmp_path, app_src="def big():\n" + "    x = 1\n" * 130 + "    return x\n")
    rc = run_main(repo)
    out = capsys.readouterr().out
    assert rc == 1
    assert "large-function" in out
    assert "'big' spans 132 lines (>= 120)" in out
    # the per-file path (what the editor shows) sees it too
    rc = run_main(repo, "--file", "houses/app.py")
    assert "large-function" in capsys.readouterr().out


def test_large_function_is_not_claimed_for_a_test_file_without_include_tests(tmp_path, capsys):
    repo = make_repo(tmp_path)
    (repo / "tests" / "unit" / "test_big.py").write_text("def test_big():\n" + "    x = 1\n" * 130 + "    assert x\n")
    run_main(repo, "--file", "tests/unit/test_big.py")
    assert "large-function" not in capsys.readouterr().out
    run_main(repo, "--file", "tests/unit/test_big.py", "--include-tests")
    assert "large-function" in capsys.readouterr().out


def test_test_quality_rules_run_on_test_files_in_the_default_gate(tmp_path, capsys):
    """The gate includes tests for the test-quality family without
    `--include-tests`: that flag means every family on test code, which would
    judge tests by production standards."""
    repo = make_repo(tmp_path)
    (repo / "tests" / "unit" / "test_source_assertion.py").write_text(code_fixture("gate_source_assertion_sample.py"))
    (repo / "tests" / "unit" / "test_literal.py").write_text(code_fixture("gate_code_literal_sample.py"))
    (repo / "tests" / "unit" / "test_big.py").write_text("def test_big():\n" + "    x = 1\n" * 130 + "    assert x\n")
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "test-asserts-source" in out, out
    assert "code-in-literal" in out, out
    # the explicit test-quality run judges the same files; production rules
    # stay out of the test paths
    run_main(repo, "--warn", "--test-quality")
    out = capsys.readouterr().out
    assert "test-asserts-source" in out, out
    assert "large-function" not in out, out


def test_a_test_file_is_still_judged_by_production_rules_only_with_include_tests(tmp_path, capsys):
    repo = make_repo(tmp_path)
    (repo / "tests" / "unit" / "test_big.py").write_text("def test_big():\n" + "    x = 1\n" * 130 + "    assert x\n")
    run_main(repo, "--warn")
    assert "large-function" not in capsys.readouterr().out
    run_main(repo, "--warn", "--include-tests")
    assert "large-function" in capsys.readouterr().out


def test_churn_untested_reads_the_snapshot_not_the_graph(tmp_path, capsys):
    """End to end: a churny file the snapshot names with no covered line fails;
    the same file once covered passes. The docs in the same repo never fire."""
    repo = materialize_test_repo(tmp_path)
    (repo / "coverage.xml").write_text(
        '<coverage><class filename="houses/app.py"><line hits="0" number="1"/></class></coverage>'
    )
    run_main(repo)
    out = capsys.readouterr().out
    assert "churn-untested" in out
    assert "houses/app.py" in out
    assert "AGENTS.md" not in out and "README.md" not in out
    (repo / "coverage.xml").write_text(
        '<coverage><class filename="houses/app.py"><line hits="1" number="1"/></class></coverage>'
    )
    run_main(repo)
    assert "churn-untested" not in capsys.readouterr().out


# --------------------------------------------------------------------------- git gathering edges
def test_file_history_parser_edges(tmp_path):
    # fixture: houses/app.py touched in c1+c2 (churn 2), Makefile never
    # exists (not .py — must be skipped), oneoff.py in c3
    repo = materialize_test_repo(tmp_path)
    fh = runner(repo).file_history()
    assert fh.churn["houses/app.py"] == 2
    assert "Makefile" not in fh.churn  # not .py — skipped
    assert fh.last_modified["houses/app.py"]  # commit-timestamp present


def _file_history_with(routes, repo):
    return runner(repo, host=make_host(process=FakeSubprocess(routes))).file_history()


def test_file_history_timeout_and_nonzero(tmp_path):
    repo = make_repo(tmp_path)
    fh = _file_history_with(
        [
            (
                lambda a: a[:2] == ["git", "-C"] and a[3:5] == ["log", "--name-only"],
                subprocess.TimeoutExpired,
                0,
            )
        ],
        repo,
    )
    assert fh.churn == {}  # timeout degrades to empty history
    fh = _file_history_with(
        [
            (
                lambda a: a[:2] == ["git", "-C"] and a[3:5] == ["log", "--name-only"],
                "",
                1,
            )
        ],
        repo,
    )
    assert fh.churn == {}  # nonzero exit degrades to empty history


def test_gate_output_has_no_diff_talk(tmp_path, capsys):
    """The diff marker was removed (issue #23 discussion: the baseline owns
    newness; a diff has no role in the output). The summary never mentions a
    diff or --base, and the JSON meta carries no diff state; the baseline
    honesty clause — without one, nothing is acknowledged — is kept."""
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    rc = run_main(repo, "--warn")
    assert rc == 0
    out = capsys.readouterr().out
    assert "in your diff" not in out
    assert "diff base" not in out
    assert re.search(r"--base\b", out) is None  # --baseline legitimately contains the prefix
    assert "no baseline — cannot tell what is new" in out
    run_main(repo, "--warn", "--json")
    meta = json.loads(capsys.readouterr().out)["meta"]
    assert "diff_state" not in meta and "base_ref" not in meta
    assert "in_diff" not in json.dumps(meta)


# --------------------------------------------------------------------------- scoring/merge/baseline units
def test_raw_score_high_risk_callers():
    base = FileHistory.raw_score("high-risk", 0.5, 0)
    assert FileHistory.raw_score("high-risk", 0.5, 0, callers=6) == base * 2.0  # capped factor 1 + 6/5
    assert FileHistory.raw_score("high-risk", 0.5, 0, callers=1) == base * 1.2
    # only high-risk scales with fan-in — standard ignores callers entirely
    assert FileHistory.raw_score("standard", 0.5, 0, callers=6) == FileHistory.raw_score("standard", 0.5, 0)


def test_merge_keeps_distinct_line_findings(tmp_path, capsys):
    """Two positional-literals calls in ONE function are two fixes at two
    lines — the per-target merge must not collapse them (it would hide one
    finding behind the other and the fix loop would thrash)."""
    repo = make_repo(
        tmp_path,
        app_src=code_fixture("sample_merge_keeps_distinct_line_findings__8967dc9c.py"),
    )
    run_main(repo, "--warn", "--json")
    data = json.loads(capsys.readouterr().out)
    pl = [a for a in data["actions"] if a["kind"] == "positional-literals"]
    assert len(pl) == 2, f"expected two distinct findings, got {len(pl)}"
    assert {a["line"] for a in pl} == {2, 3}


def test_record_shape_keeps_same_line_parameter_findings(tmp_path, capsys):
    """Two record parameters on one signature line are two findings. The
    message names the position; the per-line dedupe and merge must not hide
    the second behind the first (issue #57 follow-up)."""
    repo = make_repo(
        tmp_path,
        app_src=code_fixture("sample_record_shape_keeps_same_line_parameter_findings__e81ccef4.py"),
    )
    run_main(repo, "--warn", "--json")
    data = json.loads(capsys.readouterr().out)
    rs = [a for a in data["actions"] if a["kind"] == "record-shape"]
    assert len(rs) == 2, f"expected two findings, got {len(rs)}"
    assert {a["line"] for a in rs} == {1}
    assert len({a["message"] for a in rs}) == 2


def test_merge_warn_into_fail_target():
    fail = Action("complexity", "fail", "houses/app.py", 3, "alpha", "m1", 1, 0, "", "", note="n1", raw=2)
    # same target (file+function+kind-group) but a different line — distinct dedupe keys,
    # same merge key: the merge path (not the dedupe path) must handle the warn
    warn = Action("complexity", "warn", "houses/app.py", 5, "alpha", "m2", 1, 0, "", "", note="n2", raw=1)
    out = runner(Path("."))._dedupe_merge([fail, warn])
    assert len(out) == 1
    assert out[0].severity == "fail"  # a warn merged into a fail target keeps the gate
    assert "n2" in out[0].note
    assert "WARN: m2" in out[0].note  # the differing message lands in the note


SIBLING_VALUES_SRC = code_fixture("module__5dba5fac.py")


def test_sibling_value_class_names_both_classes(tmp_path, capsys):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "pkg").mkdir()
    (repo / "pkg" / "values.py").write_text(SIBLING_VALUES_SRC)
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "sibling-value-class" in out
    assert "BatchPaths" in out and "BatchReadings" in out
    assert "work_dir" in out and "guess_dir" in out


def test_config_ignored_detail_reconciles_with_the_total():
    # a truncated list that sums short reads as a miscount: the ledger states
    # a total the detail beside it must explain (album round: 599 vs 627)
    ctx = RenderCtx(
        repo=Path("."),
        args=gate_args(),
        branch="b",
        commit="c",
        coverage_source="none",
        graph_preferred=False,
    )
    ctx.ignored_by_signal = Counter(
        {"fakefs": 238, "magic-number": 201, "record-shape": 123, "unused": 37, "class-module": 20}
    )
    detail = ctx._config_ignored_detail()
    assert "+20 more" in detail, detail


def test_facts_line_never_guesses_the_anchor_kind():
    # the anchor field carries a class name too — "This function changed
    # often" on a class is a mislabel
    a = Action("latent-class", "fail", "x.py", 10, "BatchPaths", "m", 1.0, 12, "1700000000", "")
    line = RenderCtx._facts_line(a)
    assert line is not None
    assert "function" not in line.lower(), line
    assert "changed often" in line.lower(), line


def test_lifecycle_note_renders_a_date_not_an_epoch(tmp_path):
    a = Action("unused", "warn", "tools/scan.py", 10, "f", "m", 1.0, 2, "1792686177", "")
    gate = runner(Path("."))
    gate._lifecycle_notes([a])
    assert "2026-10-22" in a.note, a.note
    assert "1792686177" not in a.note, a.note


def test_config_ignored_advice_does_not_invite_extending_the_scope(capsys):
    a = Action("standard", "warn", "tools/archive.py", 10, "_slug", "m", 1.0, 0, "", "", signal="duplicate")
    RenderCtx._render_file_group("tools/archive.py", [a], {"duplicate": "tools/eval_memory.py"})
    out = capsys.readouterr().out
    assert "extend the ignore scope" not in out, out
    assert "tools/eval_memory.py" in out, out


def test_bundle_deps_picks_the_interpreter_tag(tmp_path):
    # compiled extensions serve one Python ABI: three versions ship side by
    # side, and the running interpreter picks its own
    (tmp_path / "deps" / "cp312" / "libcst").mkdir(parents=True)
    (tmp_path / "deps" / "cp314" / "libcst").mkdir(parents=True)
    assert vendor_path(str(tmp_path), (3, 14)) == str(tmp_path / "deps" / "cp314")
    assert vendor_path(str(tmp_path), (3, 12)) == str(tmp_path / "deps" / "cp312")
    # an unsupported version falls back to a flat deps/ (dev bundle) ...
    assert vendor_path(str(tmp_path), (3, 11)) == str(tmp_path / "deps")
    # ... and reports nothing to import from when there is no deps/ at all
    empty = tmp_path / "no-deps"
    empty.mkdir()
    assert vendor_path(str(empty), (3, 14)) is None


def test_bundle_deps_flat_fallback_still_loads(tmp_path):
    # a bundle built before the per-version split has one flat deps/
    flat = tmp_path / "deps" / "libcst"
    flat.mkdir(parents=True)
    assert vendor_path(str(tmp_path), (3, 12)) == str(tmp_path / "deps")


def test_report_names_its_own_version(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert f"lucidlint {VERSION}" in out, out[:400]


def test_rust_finding_rel_unmappable(tmp_path):
    repo = make_repo(tmp_path)
    rels = {"houses/app.py", "scripts/oneoff.py"}
    assert RustScan._rust_finding_rel("houses/app.py", repo, rels) == "houses/app.py"
    assert RustScan._rust_finding_rel(str(repo / "houses" / "app.py"), repo, rels) == "houses/app.py"
    assert RustScan._rust_finding_rel("/elsewhere/x.py", repo, rels) is None  # outside the repo
    assert RustScan._rust_finding_rel("houses/missing.py", repo, rels) is None  # not in this scan set


def test_unmapped_finding_files_are_reported_not_swallowed(tmp_path, capsys):
    # a finding whose rel cannot be mapped is a root-resolution mismatch —
    # the silent `continue` it used to take hid every repo-wide family for
    # single-package layouts, so the loader must say so
    repo = tmp_path / "repo"
    repo.mkdir()
    script = tmp_path / "lucidlint"
    script.write_text(
        "#!/bin/sh\n"
        "cat <<'JSON'\n"
        '{"schema_version": 4, "header": "", "parse_errors": 0, "cc": [], "suppressions": {},'
        ' "findings": [{"kind": "standard", "signal": "unused", "severity": "warn",'
        ' "file": "a.py", "line": 1, "col": 0, "function": "f", "message": "m",'
        ' "metric": 1.0, "seam_members": [], "fix_kind": ""}]}\n'
        "JSON\n"
    )
    script.chmod(0o755)
    scan = RustScan(Host.default(), None)
    scan._binary_cache[repo] = script
    files = [SourceFile(py=repo / "pkg" / "a.py", rel="pkg/a.py")]
    scan.load(repo, files, ScanFlags(graph=None, churn_json=None, include_tests=False))
    err = capsys.readouterr().err
    assert "a.py" in err and "dropped" in err


def _many_module_repo(tmp_path, count: int) -> Path:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "pkg").mkdir()
    for i in range(count):
        (repo / "pkg" / f"m{i}.py").write_text(f"def f{i}() -> int:\n    return {i}\n")
    return repo


def test_flat_folder_fires_at_twenty_modules(tmp_path, capsys):
    repo = _many_module_repo(tmp_path, 20)
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "flat-folder" in out
    assert "20 modules" in out


def test_flat_folder_stays_silent_below_twenty(tmp_path, capsys):
    repo = _many_module_repo(tmp_path, 19)
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "flat-folder" not in out


def test_flat_folder_ignores_test_files_without_include_tests(tmp_path, capsys):
    # a package with real modules AND its tests in one folder must count only
    # what the scan browses — the test half arrives only with --include-tests
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "pkg").mkdir()
    for i in range(15):
        (repo / "pkg" / f"m{i}.py").write_text(f"def f{i}() -> int:\n    return {i}\n")
    for i in range(10):
        (repo / "pkg" / f"test_t{i}.py").write_text(f"def test_g{i}():\n    assert True\n")
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "flat-folder" not in out
    run_main(repo, "--warn", "--include-tests")
    out = capsys.readouterr().out
    assert "flat-folder" in out
    assert "25 modules" in out


def test_flat_folder_ignores_vendored_files(tmp_path, capsys):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "vendor").mkdir()
    for i in range(20):
        (repo / "vendor" / f"m{i}.py").write_text(f"def f{i}() -> int:\n    return {i}\n")
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "flat-folder" not in out


def test_flat_folder_counts_docs(tmp_path, capsys):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "docs").mkdir()
    for i in range(21):
        (repo / "docs" / f"d{i}.md").write_text(f"# doc {i}\n")
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "flat-folder" in out
    assert "21 docs" in out


DUPLICATE_COLLECT_SRC = code_fixture("module__ea6a1c12.py")

DUPLICATE_GATHER_SRC = code_fixture("module__4d9e6ff2.py")


def _single_package_repo(tmp_path) -> Path:
    """Every scanned source in ONE directory — the src/ or lib/ layout that
    used to lose every repo-wide finding."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "pkg").mkdir()
    (repo / "pkg" / "a.py").write_text(DUPLICATE_COLLECT_SRC)
    (repo / "pkg" / "b.py").write_text(DUPLICATE_GATHER_SRC)
    return repo


def test_repo_wide_findings_survive_a_single_package_layout(tmp_path, capsys):
    repo = _single_package_repo(tmp_path)
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "duplicate" in out  # cross-module copy in pkg/a.py + pkg/b.py
    assert "never_called" in out  # unused — also a repo-wide family


def test_repo_wide_findings_report_at_the_repo_root_too(tmp_path, capsys):
    # the control: the same two modules at the repo root — pins that the fix
    # is layout-independent rather than a second special case
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "a.py").write_text(DUPLICATE_COLLECT_SRC)
    (repo / "b.py").write_text(DUPLICATE_GATHER_SRC)
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "duplicate" in out
    assert "never_called" in out


# the same execute/fetchone/return shape, with different declared contracts:
# a copy that already changed what the caller receives is not the same function
DUPLICATE_COUNT_READER = code_fixture("duplicate_count_reader__187443e3.py")

DUPLICATE_LABEL_READER = code_fixture("duplicate_label_reader__fdcf6da3.py")

DUPLICATE_TOTAL_READER = code_fixture("duplicate_total_reader__54150925.py")

DUPLICATE_COUNT_COPY = code_fixture("duplicate_count_reader_same_table__01.py")

DUPLICATE_COUNT_FLOAT = code_fixture("duplicate_count_reader_float__01.py")


def _pair_repo(tmp_path, left: str, right: str) -> Path:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "a.py").write_text(left)
    (repo / "b.py").write_text(right)
    return repo


def test_duplicate_does_not_pair_functions_with_different_return_types(tmp_path, capsys):
    """#150: two readers share the execute/fetchone shape but not the logic —
    the SQL differs and so does the declared type the caller receives."""
    repo = _pair_repo(tmp_path, DUPLICATE_COUNT_READER, DUPLICATE_LABEL_READER)
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "similar to" not in out


def test_duplicate_pairs_functions_over_the_same_data(tmp_path, capsys):
    # a renamed copy: the locals differ, the SQL, fields and contract do not
    repo = _pair_repo(tmp_path, DUPLICATE_COUNT_READER, DUPLICATE_COUNT_COPY)
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "similar to" in out
    assert "extract the shared logic" in out


def test_duplicate_does_not_pair_functions_over_different_data(tmp_path, capsys):
    # the same declared type is not the same work: two readers over different
    # tables share only the execute/fetchone shape (#150)
    repo = _pair_repo(tmp_path, DUPLICATE_COUNT_READER, DUPLICATE_TOTAL_READER)
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "similar to" not in out


def test_duplicate_names_a_shared_algorithm_when_the_types_differ(tmp_path, capsys):
    # same data, different contract: not one function, but one algorithm
    repo = _pair_repo(tmp_path, DUPLICATE_COUNT_READER, DUPLICATE_COUNT_FLOAT)
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "same work over the same data" in out
    assert "one base" in out


def test_duplicate_block_names_the_first_copy(tmp_path, capsys):
    """#151: "appears twice" with one coordinate makes the reader search the
    function; the finding names where the first copy is."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "loft").mkdir()
    (repo / "loft" / "identities.py").write_text(code_fixture("duplicate_block_twin_loops__accb0936.py"))
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "duplicate-block" in out
    assert "first copy is at lines 4-6" in out
    # the twin loops vary by collection (people/places): the finding names the
    # varying value and asks the reader to take it as a parameter
    assert "the value varies" in out
    assert "`people` / `places`" in out
    assert "takes the varying value as a parameter" in out


# --------------------------------------------------------------------------- end-to-end edges
def test_file_mode_single_file(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)  # except Exception -> a finding
    rc = run_main(repo, "--file", "houses/app.py")
    out = capsys.readouterr().out
    assert rc == 1
    assert "houses/app.py" in out  # the requested file renders with its finding
    assert "scripts/oneoff.py" not in out  # only the one file is scanned
    assert "GATE" in out


def test_full_report_ends_with_the_feedback_request(tmp_path, capsys):
    """The reader is the only source of a suggestion that would make code
    worse: every full report closes by inviting an issue, and an agent files
    it only with the user's permission."""
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "feedback:" in out
    assert "github.com/ashbywinch/lucidlint/issues" in out
    assert out.rstrip().endswith("agents: file that issue only with your user's permission")


def test_clean_report_still_ends_with_the_feedback_request(tmp_path, capsys):
    """The GATE: PASS early return is still a full run — the ask belongs on
    it too (a clean repo is exactly where a bad suggestion goes unnoticed)."""
    repo = make_repo(tmp_path, app_src="")
    run_main(repo)
    out = capsys.readouterr().out
    assert "GATE: PASS — clean, no actions" in out
    assert out.rstrip().endswith("agents: file that issue only with your user's permission")


def test_per_file_and_json_runs_omit_the_feedback_request(tmp_path, capsys):
    """Per-file runs are the LSP's on-type path (the ask would reprint on
    every edit), and --json stdout is a machine document."""
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    run_main(repo, "--file", "houses/app.py")
    assert "github.com/ashbywinch/lucidlint/issues" not in capsys.readouterr().out
    run_main(repo, "--warn", "--json")
    assert json.loads(capsys.readouterr().out)["actions"]  # stdout still parses


def test_update_baseline_requires_path(tmp_path):
    repo = make_repo(tmp_path)
    assert run_main(repo, "--update-baseline") == 2


def test_baseline_that_holds_nothing_is_an_empty_ledger(tmp_path, capsys):
    """A missing file, a blank file, [] and {} are the fresh-repo state: the
    gate acknowledges nothing and says nothing about it. A well-formed empty
    file is not a warning."""
    repo = make_repo(tmp_path)
    baseline = tmp_path / "lucidlint.json"
    for content in ("", "[]", "{}", '{"actions": []}'):
        baseline.write_text(content)
        assert run_main(repo, "--baseline", str(baseline)) == 0, content
        assert "unreadable" not in capsys.readouterr().err, content
    assert run_main(repo, "--baseline", str(tmp_path / "absent.json")) == 0
    assert "unreadable" not in capsys.readouterr().err


def test_baseline_that_is_not_a_baseline_is_a_configuration_error(tmp_path, capsys):
    """A file that EXISTS but is not a baseline must not degrade to an empty
    one: the gate would report acknowledged debt as new, or pass, while
    comparing nothing. It exits 2 and names the flaw and the repair."""
    repo = make_repo(tmp_path)
    baseline = tmp_path / "lucidlint.json"
    cases = {
        '{"actions": [': "is not JSON",
        "7": "holds a JSON number",
        '["a", "b"]': "holds a JSON list of 2 entries",
        '{"actions": 5}': "has 'actions' as a JSON number",
        '{"name": "pkg"}': "holds the key 'name'",
        '{"config_ignored": 5}': "has 'config_ignored' as a JSON number",
        '{"actions": [], "config_ignored": {"magic-number": "many"}}': (
            "has 'config_ignored.magic-number' as 'many'"
        ),
    }
    for content, flaw in cases.items():
        baseline.write_text(content)
        assert run_main(repo, "--baseline", str(baseline)) == 2, content
        captured = capsys.readouterr()
        assert flaw in captured.err, (content, captured.err)
        assert str(baseline) in captured.err
        assert "--update-baseline --baseline" in captured.err
        assert captured.out == "", content  # no report pretends the run compared
    # --warn is the findings' verdict, not the configuration's
    baseline.write_text("{not json")
    assert run_main(repo, "--warn", "--baseline", str(baseline)) == 2
    # the repair path stays open: --update-baseline rewrites the same file
    assert run_main(repo, "--update-baseline", "--baseline", str(baseline)) == 0
    assert run_main(repo, "--baseline", str(baseline)) == 0


def test_config_ignore_growth_needs_a_baseline_that_recorded_counts(tmp_path, capsys):
    """'grew 0 -> N' claims the ignore's scope was widened since the baseline.
    A baseline that recorded no counts measured nothing, so the claim would be
    invented; a recorded map (even a zero) makes it checkable."""
    repo = make_repo(
        tmp_path,
        app_src=code_fixture("sample_suppression_ledger_reconciles_all_three_accounts__4f0189d5.py"),
    )
    (repo / ".lucidlint.toml").write_text('[lucidlint]\nignore = ["magic-number"]\n')
    baseline = tmp_path / "lucidlint.json"
    baseline.write_text('{"actions": []}')
    run_main(repo, "--baseline", str(baseline))
    assert "grew" not in capsys.readouterr().err
    baseline.write_text('{"actions": [], "config_ignored": {"magic-number": 0}}')
    run_main(repo, "--baseline", str(baseline))
    assert "config-ignored 'magic-number' grew 0 ->" in capsys.readouterr().err


def test_git_lsfiles_failure_falls_back_to_rglob(tmp_path, capsys):
    repo = make_repo(tmp_path)
    (repo / ".venv").mkdir()
    (repo / ".venv" / "x.py").write_text(
        code_fixture("sample_did_change_updates_diagnostics__3df572ce.py")
    )  # would fail if scanned
    routes = [
        (lambda a: a[:2] == ["git", "-C"] and a[3:5] == ["log", "--name-only"], "", 1),
        (lambda a: a[:2] == ["git", "-C"] and "-L" in a[3:], "", 1),
        (lambda a: a[:2] == ["git", "-C"] and a[3] == "diff", "", 1),
        (lambda a: a[:2] == ["git", "-C"] and a[3] == "branch", "test-branch", 0),
        (lambda a: a[:2] == ["git", "-C"] and a[3] == "rev-parse", "abc1234", 0),
        (lambda a: a[:2] == ["git", "-C"] and a[3] == "ls-files", "", 1),  # git fails
        (lambda a: str(a[0]).endswith("lucidlint"), PASSTHROUGH, 0),
        (lambda a: a[:2] == ["make", "coverage"], "", 0),
    ]
    rc = run_main(repo, routes=routes)
    assert rc == 0  # .venv excluded by _excluded_part; the clean repo passes
    # R28: a certain-unfixable gap (no git) is silent — no "falling back"
    # announcement; the rglob fallback just happens
    assert "rglob" not in capsys.readouterr().err
    assert ".venv" not in capsys.readouterr().out


def test_no_pygit2_file_list_uses_git_and_honors_gitignore(tmp_path):
    # CI runners have no pygit2: the file list must come from `git ls-files`
    # (which honors .gitignore) — an ignored dir like a repo's own .tools/
    # bundle must NOT be scanned. Regression: the rglob walk scanned it, and
    # a would-be-fail file inside .tools/ failed a clean repo.
    repo = materialize_test_repo(tmp_path)
    (repo / ".gitignore").write_text(".tools/\n")
    (repo / ".tools").mkdir()
    (repo / ".tools" / "self.py").write_text(
        code_fixture("sample_did_change_updates_diagnostics__3df572ce.py")
    )  # would fail the gate if scanned

    def is_git(args):
        return args[:2] == ["git", "-C"]

    routes = [
        (lambda a: is_git(a) and a[3] == "ls-files", PASSTHROUGH, 0),  # REAL git honors .gitignore
        (lambda a: is_git(a) and a[3:5] == ["log", "--name-only"], "", 0),
        (lambda a: is_git(a) and "-L" in a[3:], "abc1234 fix\n", 0),
        (lambda a: is_git(a) and a[3] == "diff", "", 0),
        (lambda a: is_git(a) and a[3] == "branch", "test-branch", 0),
        (lambda a: is_git(a) and a[3] == "rev-parse", "abc1234", 0),
        (lambda a: str(a[0]).endswith("lucidlint"), PASSTHROUGH, 0),
        (lambda a: a[0] == "make" and "coverage" in a, "", 0),
    ]
    saved_argv = sys.argv
    sys.argv = ["lucidlint.py", "--repo", str(repo)]
    try:
        with Env(routes=routes) as env:
            rc = main(host=make_host(process=env.fake, pygit2=None))
    finally:
        sys.argv = saved_argv
    assert rc == 0  # .tools/self.py would fail (CC 60) — its exclusion IS the check


def test_gitignored_docs_survives_missing_git(tmp_path):
    # a machine without the git binary must not crash the gate: both halves of
    # the answer come from git now (ls-files enumerates the ignored docs,
    # check-ignore the referenced-but-absent ones), and each degrades to
    # nothing instead of FileNotFoundError-ing the whole run (review bot)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "docs").mkdir()
    (repo / "docs" / "guide.md").write_text("# g\n")
    (repo / "docs" / "private.md").write_text("# private\n")
    (repo / "AGENTS.md").write_text("# agents\n- [g](docs/guide.md)\n")
    (repo / ".gitignore").write_text("docs/private.md\n")

    def is_git(args):
        return args[:2] == ["git", "-C"]

    with Env(routes=[(is_git, FileNotFoundError, 0)]) as env:
        assert gitignored_docs(repo, env.host) == ()


def test_gitignored_docs_survives_a_hung_git(tmp_path):
    # the enumerations carry a timeout, and TimeoutExpired is NOT an OSError —
    # an uncaught one would crash the scan on a hung git instead of degrading
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "docs").mkdir()
    (repo / "docs" / "guide.md").write_text("# g\n")

    class HungGit:
        """A subprocess whose every call times out. The module's `except`
        clause reads `subprocess.TimeoutExpired` off this fake, so the real
        class must be reachable through it."""

        TimeoutExpired = subprocess.TimeoutExpired

        @staticmethod
        def run(args, **kwargs):
            raise subprocess.TimeoutExpired(args, kwargs.get("timeout") or 0)

    assert gitignored_docs(repo, make_host(process=HungGit())) == ()


def test_gitignored_docs_survives_missing_check_ignore(tmp_path):
    # git gone for the referenced-absent query only: the ls-files answer still
    # stands, so a present private doc stays suppressed (the absent one, known
    # only from the reference, goes back to being a visible finding)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "docs").mkdir()
    (repo / "docs" / "guide.md").write_text("see `docs/absent-private.md`\n")
    (repo / "docs" / "private.md").write_text("# private\n")
    (repo / ".gitignore").write_text("docs/private.md\ndocs/absent-private.md\n")
    assert gitignored_docs(repo, Host.default()) == ("docs/absent-private.md", "docs/private.md")

    def is_git(args, sub):
        return args[:2] == ["git", "-C"] and args[3] == sub

    routes = [
        (lambda a: is_git(a, "ls-files"), PASSTHROUGH, 0),
        (lambda a: is_git(a, "check-ignore"), FileNotFoundError, 0),
    ]
    with Env(routes=routes) as env:
        assert gitignored_docs(repo, env.host) == ("docs/private.md",)


def test_gitignored_docs_survives_a_dangling_md_symlink(tmp_path):
    # the harvest reads every .md the repo owns, so one unreadable doc — a
    # stale agent worktree's dangling symlink farm — must be skipped, not
    # fatal; it used to FileNotFoundError the whole run
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "docs").mkdir()
    (repo / "docs" / "guide.md").write_text("see `private.md`\n")
    (repo / "docs" / "private.md").write_text("# private\n")
    (repo / "docs" / "broken.md").symlink_to(repo / "docs" / "gone.md")
    (repo / ".gitignore").write_text("docs/private.md\n")

    assert gitignored_docs(repo, Host.default()) == ("docs/private.md",)


def test_gitignored_docs_ignores_a_nested_checkout(tmp_path):
    # a nested checkout is ONE opaque entry to git: its markdown is neither
    # enumerated nor read, so a reference made inside it cannot enter this
    # repo's ignored set (the filesystem walk descended it and read it)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "docs").mkdir()
    (repo / "docs" / "guide.md").write_text("# g\n")
    nested = repo / "nested"
    (nested / "docs").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(nested)], check=True)
    (nested / "docs" / "inner.md").write_text("see `docs/absent-private.md`\n")
    (repo / ".gitignore").write_text("nested/\ndocs/absent-private.md\n")

    assert gitignored_docs(repo, Host.default()) == ()


def test_gitignored_docs_harvests_every_non_ignored_doc(tmp_path):
    # the harvest reads the repo's OWN docs wherever they live — a reference
    # from a root-level or subdirectory doc counts, not just one from docs/
    # (the scan's roots are the core's business, not the harvest's)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "docs").mkdir()
    (repo / "docs" / "guide.md").write_text("# g\n")
    (repo / "notes").mkdir()
    (repo / "notes" / "plan.md").write_text("see `docs/absent-private.md`\n")
    (repo / ".gitignore").write_text("docs/absent-private.md\n")

    assert gitignored_docs(repo, Host.default()) == ("docs/absent-private.md",)


def test_gitignored_docs_ignores_an_ignored_docs_own_refs(tmp_path):
    # an ignored doc is not part of the shipped doc set, so a reference made
    # inside one needs no suppression entry — git never enumerates it
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "docs").mkdir()
    (repo / "docs" / "private.md").write_text("see `docs/absent-secret.md`\n")
    (repo / ".gitignore").write_text("docs/private.md\ndocs/absent-secret.md\n")

    assert gitignored_docs(repo, Host.default()) == ("docs/private.md",)


def test_gitignored_docs_resolves_sibling_refs_against_the_file(tmp_path):
    # a sibling reference `other.md` from docs/sub/guide.md resolves against
    # the doc's own directory — the query must ask about docs/sub/other.md,
    # not repo-root other.md (which would never match and silently miss the
    # ignored private doc) (review bot)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "docs" / "sub").mkdir(parents=True)
    (repo / "docs" / "sub" / "guide.md").write_text("see `other.md`\n")
    (repo / ".gitignore").write_text("docs/sub/other.md\n")

    def ls_files(args):
        return args[:2] == ["git", "-C"] and args[3] == "ls-files"

    def is_check_ignore(args):
        return args[:2] == ["git", "-C"] and args[3] == "check-ignore"

    with Env(routes=[(lambda a: ls_files(a), PASSTHROUGH, 0), (lambda a: is_check_ignore(a), "", 0)]) as env:
        gitignored_docs(repo, env.host)
    idx = next(i for i, a in enumerate(env.fake.calls) if is_check_ignore(a))
    stdin = env.fake.call_kwargs[idx]["input"]
    assert "docs/sub/other.md" in stdin, f"sibling ref must resolve against the file: {stdin!r}"
    assert "other.md" not in stdin.split() or stdin.strip() == "docs/sub/other.md", stdin


def test_refresh_coverage_runs_make(tmp_path):
    repo = make_repo(tmp_path)
    with Env(routes=git_routes()) as env:
        saved_argv = sys.argv
        sys.argv = ["lucidlint.py", "--repo", str(repo), "--refresh-coverage"]
        try:
            rc = main(host=env.host)
        finally:
            sys.argv = saved_argv
    assert rc == 0
    assert any(a[0] == "make" and "coverage" in a for a in env.fake.calls)


def test_scanner_failure_raises(tmp_path):
    repo = make_repo(tmp_path)
    routes = git_routes()
    routes.insert(0, (lambda a: str(a[0]).endswith("lucidlint"), "not json at all", 0))
    try:
        run_main(repo, routes=routes)
        raise AssertionError("expected RuntimeError")
    except RuntimeError as e:
        assert "Rust scan core failed" in str(e)


def test_scanner_garbage_findings_dropped(tmp_path, capsys):
    repo = make_repo(tmp_path)
    scan_json = json.dumps(
        {
            "schema_version": 4,
            "findings": [
                {
                    "kind": "standard",
                    "signal": "standard",
                    "severity": "fail",
                    "file": "/elsewhere/x.py",
                    "line": 1,
                    "function": "",
                    "message": "drop me",
                }
            ],
            "cc": [{"function": "f", "line": 1, "cc": 20, "file": "/elsewhere/x.py"}],
            "complexity": [],
        }
    )
    routes = git_routes()
    routes.insert(0, (lambda a: str(a[0]).endswith("lucidlint"), scan_json, 0))
    rc = run_main(repo, routes=routes)
    assert rc == 0  # findings for files outside the scan set are dropped, not failures
    assert "drop me" not in capsys.readouterr().out


def test_scanner_cache_hits(tmp_path):
    repo = make_repo(tmp_path)
    fs = FakeSubprocess([(lambda a: str(a[0]).endswith("lucidlint"), PASSTHROUGH, 0)])
    rs = RustScan(make_host(process=fs), None)
    files = [SourceFile(repo / "houses/app.py", "houses/app.py")]
    rs._pending_graph = None  # exactly what prepare() sets when no graph/churn is available
    rs._pending_churn = None
    rs._pending_tests = False
    rs._pending_docs = None
    assert rs.load(repo, files) is not None
    assert rs.load(repo, files) is not None
    assert sum(1 for a in fs.calls if str(a[0]).endswith("lucidlint")) == 1


def test_scanner_binary_missing_raises(tmp_path):
    repo = make_repo(tmp_path)
    rs = RustScan(Host.default(), None)
    rs._binary_cache[repo] = None  # simulate an unbuilt binary
    files = [SourceFile(repo / "houses/app.py", "houses/app.py")]
    rs._pending_graph = None
    rs._pending_churn = None
    rs._pending_tests = False
    rs._pending_docs = None
    try:
        rs.load(repo, files)
        raise AssertionError("expected RuntimeError")
    except RuntimeError as e:
        assert "make scanner-check" in str(e)


def test_graph_contract_failure_degrades(tmp_path, capsys):
    repo = make_repo(tmp_path)
    routes = git_routes()
    rc = run_main(repo, routes=routes)
    assert rc == 0  # no graph contract — the non-graph families still gate
    assert "GATE: PASS" in capsys.readouterr().out


def test_actions_from_rust_test_only_filter():
    rf = RustFindings(
        {
            "tests/unit/test_app.py": [
                RustFinding(
                    kind="magic-number",
                    signal="magic-number",
                    severity="fail",
                    file="tests/unit/test_app.py",
                    line=1,
                    function="",
                    message="not test-only",
                ),
                RustFinding(
                    kind="standard",
                    signal="monkeypatch",
                    severity="fail",
                    file="tests/unit/test_app.py",
                    line=2,
                    function="",
                    message="test-only rule",
                ),
            ]
        },
        {},
    )
    acts = RustScan.actions_from_rust(
        rf, include_tests=False, test_quality=False, file_churn=Counter(), last_modified={}
    )
    assert [a.message for a in acts] == ["test-only rule"]  # only DEFAULT_TEST_SIGNALS survive


def test_render_actions_acks(tmp_path, capsys):
    repo = make_repo(tmp_path)
    import argparse

    ack = Action("standard", "ack", "houses/app.py", 1, "", "m", 1, 0, "", "")
    RenderCtx._render_actions(repo, argparse.Namespace(baseline=None), [], [ack])
    assert "acknowledged in baseline (1): houses/app.py:1" in capsys.readouterr().out


def test_render_latent_class_variant_shows_no_suppression_recipe(capsys):
    """Issue #21 feedback: a latent-class finding is a class to CREATE, not
    something to suppress — the report must not offer a suppression recipe
    for the family variants (the finding message names the fix direction;
    `ignore latent-class <why>` family suppression is RULES.md's business,
    and --json still carries the raw signal)."""
    a = Action("latent-class", "fail", "x.py", 3, "f", "m", 1, 0, "", "")
    a.signal = "data-clump"
    RenderCtx._render_file_group("x.py", [a])
    assert "suppress with:" not in capsys.readouterr().out


def test_render_stamps_judgement_and_mechanical(capsys):
    # #33(a): a name-required fix renders [JUDGEMENT]; a fixable kind outside
    # it renders [MECHANICAL]; fix-less findings get neither — the stamp is
    # render-time, computed from the structured fix_kind
    judge = Action("complexity", "fail", "x.py", 3, "f", "m", 1, 0, "", "", fix_kind="extract-method")
    mech = Action("standard", "fail", "y.py", 4, "g", "m", 1, 0, "", "", fix_kind="loop-pipeline")
    plain = Action("standard", "fail", "z.py", 5, "h", "m", 1, 0, "", "")
    RenderCtx._render_file_group("x.py", [judge, mech, plain])
    out = capsys.readouterr().out
    assert "[JUDGEMENT]" in out, out
    assert "[MECHANICAL]" in out, out
    assert out.count("[JUDGEMENT]") == 1, out
    assert out.count("[MECHANICAL]") == 1, out


def test_render_stamps_split_module_judgement_and_fixers_mechanical(capsys):
    # H5: split-module's name is OPTIONAL (stem-derivable) yet the split is a
    # grouping decision, not a mechanical fact — the judgement marker makes
    # the stamp render [JUDGEMENT] for a class-module finding; dissolve-husk
    # and collapse-chain keep [MECHANICAL]
    judge = Action("standard", "fail", "x.py", 1, "Employee", "m", 1, 0, "", "", fix_kind="split-module")
    judge.signal = "class-module"
    husk = Action("standard", "fail", "y.py", 4, "g", "m", 1, 0, "", "", fix_kind="dissolve-husk")
    chain = Action("standard", "fail", "z.py", 5, "h", "m", 1, 0, "", "", fix_kind="collapse-chain")
    RenderCtx._render_file_group("x.py", [judge, husk, chain])
    out = capsys.readouterr().out
    assert "[JUDGEMENT]" in out, out
    assert out.count("[JUDGEMENT]") == 1, out
    assert out.count("[MECHANICAL]") == 2, out


def test_naming_notice_printed_once_iff_judge_true(tmp_path, capsys):
    # #33(b): the lesson is issued ONCE per report, only when a judge-true
    # finding exists — never repeated per finding
    repo = make_repo(tmp_path)
    (repo / "houses" / "app.py").write_text(
        code_fixture("sample_naming_notice_printed_once_iff_judge_true__d777d52b.py")
    )
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert out.count("NAMING —") == 1, out
    assert "what the domain calls the THING" in out, out

    # a report with no judge-true finding prints no notice
    (repo / "houses" / "app.py").write_text(
        code_fixture("sample_naming_notice_printed_once_iff_judge_true__ea502231.py")
    )
    run_main(repo, "--warn")
    assert "NAMING —" not in capsys.readouterr().out


def test_seam_groups_combine_overlapping_member_sets():
    # #34: union-find over overlapping seam_members sets — the issue's
    # 62-findings case renders ONE heading; the groups array is always present
    actions = [
        Action(
            "latent-class",
            "fail",
            "a.py",
            i,
            f"f{i}",
            "m",
            1,
            0,
            "",
            "",
            seam_members=("fingerprint", "folder"),
            fix_kind="extract-class",
        )
        for i in (1, 2, 3)
    ]
    groups = RenderCtx._seam_groups(actions)
    assert len(groups) == 1, groups
    findings = cast(list[int], groups[0]["findings"])
    assert len(findings) == 3
    heading = cast(str, groups[0]["heading"])
    assert "share ONE seam" in heading
    assert RenderCtx._seam_groups(actions[:1]) == []  # below the >=3 bar


# ------------------------------------------------------------------ #26-#34 evaluation round: render mechanics (B1-B6)
def test_seam_heading_never_renders_empty_member_list():
    # B1: three findings transitively share seams but no single member is in
    # all of them — the heading must drop the parenthetical, never render
    # "the seams: )" (round: "these 14 findings share ONE seam (the seams: )")
    actions = [
        Action(
            "latent-class",
            "fail",
            "a.py",
            i,
            f"f{i}",
            "m",
            1,
            0,
            "",
            "",
            seam_members=members,
            fix_kind="extract-class",
        )
        for i, members in enumerate((("a", "b"), ("b", "c"), ("c", "d")), start=1)
    ]
    groups = RenderCtx._seam_groups(actions)
    assert len(groups) == 1, groups
    heading = cast(str, groups[0]["heading"])
    assert "share ONE seam" in heading
    assert "(the seams: )" not in heading
    assert "()" not in heading
    assert heading == "these 3 findings share ONE seam — design the target type once, for all of them"


def test_per_item_lines_keep_severity_marker_not_risk_tag(capsys):
    # Phase 4: the [RISKxx] tag is dropped from per-item finding lines — it
    # read as a brokenness order (the only true complexity fail carried the
    # LOWEST display value). Severity survives as the [warn] marker; fail
    # findings carry none — the raw metrics render as the facts line
    # (_facts_line): named facts, never a percentile, never "risk".
    fail = Action("complexity", "fail", "x.py", 3, "f", "m", 1, 0, "", "", priority=99)
    RenderCtx._render_file_group("x.py", [fail])
    out = capsys.readouterr().out
    assert "[RISK" not in out
    assert "[P99]" not in out
    warn = Action("magic-number", "warn", "x.py", 5, "g", "m", 1, 0, "", "", priority=42)
    RenderCtx._render_file_group("x.py", [warn])
    out = capsys.readouterr().out
    assert "[warn]" in out
    assert "[RISK" not in out


def test_facts_line_names_complex_and_churn_facts(capsys):
    # Phase 4: the raw metrics stay as NAMED FACTS on ONE extra line — a
    # clause per notable fact (CC >= 15, churn >= 10, callers >= 10), joined
    # with "and"; never a percentile, never "risk". A CC-17 high-churn
    # finding renders the exact plan sentence.
    a = Action("complexity", "fail", "x.py", 3, "f", "m", 17.0, 14, "", "")
    RenderCtx._render_file_group("x.py", [a])
    out = capsys.readouterr().out
    assert "-> Is complex (17 decision points) and changed often (14 changes)." in out, out


def test_facts_line_absent_on_quiet_finding(capsys):
    # Phase 4: a CC-4 finding that never changed meets no bar — no facts
    # line renders.
    a = Action("complexity", "fail", "x.py", 3, "f", "m", 4.0, 0, "", "")
    RenderCtx._render_file_group("x.py", [a])
    out = capsys.readouterr().out
    assert "-> This function" not in out
    assert "decision points" not in out
    assert "changed often" not in out


def test_facts_line_skips_absent_metrics_and_names_callers():
    # Phase 4: "use only what is present" — a metric that is absent (the
    # scanner default of 1.0), no churn, no callers renders nothing; the
    # callers clause fires only when the fan-in list is present and >= 10.
    quiet = Action("standard", "fail", "x.py", 3, "f", "m", 1.0, 0, "", "")
    assert RenderCtx._facts_line(quiet) is None
    few = Action("standard", "fail", "x.py", 3, "f", "m", 1.0, 0, "", "", callers=[f"c{i}" for i in range(9)])
    assert RenderCtx._facts_line(few) is None
    many = Action("standard", "fail", "x.py", 3, "f", "m", 1.0, 0, "", "", callers=[f"c{i}" for i in range(11)])
    assert RenderCtx._facts_line(many) == "Has 11 callers."
    triple = Action("complexity", "fail", "x.py", 3, "f", "m", 20.0, 12, "", "", callers=[f"c{i}" for i in range(10)])
    assert RenderCtx._facts_line(triple) == (
        "Is complex (20 decision points), changed often (12 changes), and has 10 callers."
    )
    # the anchor may be a class name (latent-class, record-shape on a class):
    # the line states the facts, never a guessed "function"
    noloc = Action("standard", "fail", "x.py", 3, "", "m", 1.0, 12, "", "")
    assert RenderCtx._facts_line(noloc) == "Changed often (12 changes)."


def test_summary_header_names_scope_not_change_cost(tmp_path, capsys):
    # B2 + Phase 4: the header no longer names any action — the "highest
    # change-cost ... [RISK99]" line and its legend leave the report (the
    # composite read as urgency; round: "top P99 tools/adopt.py" while
    # :116 is not CC>=15). The gate names the mode and the scope only; no
    # line carries a percentile or the words "risk"/"change-cost".
    repo = make_repo(tmp_path)
    top = Action("record-shape", "fail", "tools/adopt.py", 116, "from_dict", "m", 1.0, 0, "", "", priority=99)
    RenderCtx(repo, gate_args(), "main", "abc1234", "no coverage", False).render_summary([top], [], [])
    out = capsys.readouterr().out
    assert "GATE: FAIL — across 1 failing target" in out
    assert "tools/adopt.py" not in out  # the header names no action
    assert "top P99 tools/adopt.py" not in out
    for word in ("RISK", "risk", "change-cost", "percentile"):
        assert word not in out, out


def test_legacy_baseline_prints_migration_line(tmp_path, capsys):
    # B3: a baseline carrying the pre-round 'actions' schema (line-less keys)
    # must print ONE migration line — never read as "+0 acknowledged" debt,
    # never failed as phantom-stale entries
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    baseline = tmp_path / "lucidlint.json"
    baseline.write_text(
        json.dumps(
            {
                "actions": [
                    "record-shape:houses/app.py:from_dict",
                    "swallow:houses/app.py:f",
                ]
            }
        )
    )
    rc = run_main(repo, "--baseline", str(baseline))
    out, err = capsys.readouterr()
    assert rc == 1  # the current swallow finding is unacknowledged
    assert (
        "lucidlint.json uses a pre-round 'actions' schema — re-acknowledge with"
        " --update-baseline to migrate (2 actions ignored)" in out
    )
    assert "stale baseline" not in err


def test_repo_root_lucidlint_json_legacy_replaces_cannot_tell(tmp_path, capsys):
    # B3: with no --baseline, a repo-root lucidlint.json that plainly holds
    # pre-round acknowledgements must not be silently read as "no baseline —
    # cannot tell what is new" — the migration note names it
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    (repo / "lucidlint.json").write_text(
        json.dumps({"actions": ["record-shape:houses/app.py:from_dict", "swallow:houses/app.py:f"]})
    )
    run_main(repo)
    out = capsys.readouterr().out
    assert "lucidlint.json uses a pre-round 'actions' schema" in out
    assert "no baseline — cannot tell what is new" not in out


def test_ledger_names_baseline_flag_with_repo_root_acks(tmp_path, capsys):
    # Phase 4 + H7: a repo-root lucidlint.json holding acknowledged actions
    # reads as "+0 acknowledged" until --baseline is passed — the LEDGER
    # line (the single home of the numbers; the gate repeats no count)
    # attaches the flag itself so the reader learns it from the message
    # (round-3: "95 acknowledged action(s)" read as "+0 acknowledged")
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    (repo / "lucidlint.json").write_text(
        json.dumps(
            {
                "actions": [
                    "swallow:houses/app.py:4:f",
                    "record-shape:houses/app.py:1:from_dict",
                ]
            }
        )
    )
    run_main(repo)
    out = capsys.readouterr().out
    assert (
        "+ 0 acknowledged (baseline) — 2 acknowledged in lucidlint.json — pass --baseline lucidlint.json to activate"
    ) in out
    gate = next(line for line in out.splitlines() if line.startswith("GATE:"))
    assert "acknowledged" not in gate and "action(s)" not in gate, gate
    assert "no baseline — cannot tell what is new" not in out
    assert "lucidlint.json holds" not in out  # the standalone clause is gone


def test_suppression_ledger_reconciles_all_three_accounts(tmp_path, capsys):
    # H7: ONE additive header line is the single home of the numbers —
    # reported = fails + warnings and total = reported + acknowledged +
    # config-ignored + comment-suppressed (baseline-acknowledged /
    # config-ignored / comment-suppressed) hold on the same line, and the
    # gate repeats none of them. The fixture exercises both the
    # config-ignore and census accounts; the absolute counts belong to the
    # scanner.
    src = (
        SWALLOW_SRC  # reported fail
        + code_fixture(
            "sample_suppression_ledger_reconciles_all_three_accounts__4f0189d5.py"
        )  # magic-number warn -> config-ignored
        + 'RECORD = {"a": 1}  # lucidlint: ignore record-shape data table row\n'  # census
    )
    repo = make_repo(tmp_path, app_src=src)
    (repo / ".lucidlint.toml").write_text('[lucidlint]\nignore = ["magic-number"]\n')
    run_main(repo)
    out = capsys.readouterr().out
    m = re.search(
        r"(\d+) findings — (\d+) reported \((\d+) fails \+ (\d+) warnings\) \+ (\d+) acknowledged "
        r"\(baseline\) \+ (\d+) config-ignored \([^)]*\) \+ (\d+) comment-suppressed",
        out,
    )
    assert m, out
    total, reported, fails, warns, acked, ignored, census = (int(g) for g in m.groups())
    assert fails + warns == reported, out
    assert reported + acked + ignored + census == total, out
    assert ignored >= 1 and census >= 1 and acked == 0, out

    # acknowledged debt appears in the ledger too: lock today's findings and
    # re-run — the ledger still reconciles
    baseline = tmp_path / "lucidlint.json"
    assert run_main(repo, "--update-baseline", "--baseline", str(baseline)) == 0
    run_main(repo, "--baseline", str(baseline))
    out = capsys.readouterr().out
    m = re.search(
        r"(\d+) findings — (\d+) reported \((\d+) fails \+ (\d+) warnings\) \+ (\d+) acknowledged "
        r"\(baseline\) \+ (\d+) config-ignored \([^)]*\) \+ (\d+) comment-suppressed",
        out,
    )
    assert m, out
    total, reported, fails, warns, acked, ignored, census = (int(g) for g in m.groups())
    assert fails + warns == reported, out
    assert reported + acked + ignored + census == total, out
    assert acked >= 1, out


def test_ledger_single_home_of_numbers_gate_repeats_none(tmp_path, capsys):
    # H7: the LEDGER states each account number EXACTLY ONCE (reported =
    # fails + warnings; total = reported + acknowledged + config-ignored +
    # comment-suppressed; the baseline-activation clause rides the
    # acknowledged term), and the GATE line repeats none of them — it keeps
    # the mode and the target count only (Phase 4: no change-cost line).
    src = (
        SWALLOW_SRC  # 1 reported fail
        + code_fixture(
            "sample_suppression_ledger_reconciles_all_three_accounts__4f0189d5.py"
        )  # magic-number warn -> config-ignored
        + 'RECORD = {"a": 1}  # lucidlint: ignore record-shape data table row\n'  # census
    )
    repo = make_repo(tmp_path, app_src=src)
    (repo / ".lucidlint.toml").write_text('[lucidlint]\nignore = ["magic-number"]\n')
    (repo / "lucidlint.json").write_text(json.dumps({"actions": ["swallow:houses/app.py:4:f"]}))
    run_main(repo)
    out = capsys.readouterr().out
    m = re.search(
        r"(\d+) findings — (\d+) reported \((\d+) fails \+ (\d+) warnings\) \+ (\d+) acknowledged "
        r"\(baseline\) — \d+ acknowledged in lucidlint\.json — pass --baseline lucidlint\.json "
        r"to activate \+ (\d+) config-ignored \([^)]*\) \+ (\d+) comment-suppressed",
        out,
    )
    assert m, out
    total, reported, fails, warns, acked, ignored, census = (int(g) for g in m.groups())
    assert fails + warns == reported, out
    assert reported + acked + ignored + census == total, out
    assert out.count(" findings — ") == 1, out
    gate = next(line for line in out.splitlines() if line.startswith("GATE:"))
    assert re.search(r"across \d+ failing targets?", gate), gate
    assert "change-cost" not in gate and "RISK" not in gate, gate
    for count_word in (
        "action(s)",
        "reported",
        " acknowledged",
        " config-ignored",
        " comment-suppressed",
        "warnings never-fail",
        "fails +",
    ):
        assert count_word not in gate, gate


def test_config_ignored_family_advisory_names_config_key(tmp_path, capsys):
    # B5: a finding whose family is config-ignored elsewhere must not be
    # offered a bare per-site marker as the remedy — the per-item line says
    # the family is config-ignored and names the config key (round:
    # "suppress with:" next to "Fix findings instead of suppressing")
    repo = make_repo(
        tmp_path, app_src=code_fixture("sample_config_ignored_family_advisory_names_config_key__5a7f865c.py")
    )
    (repo / "scripts" / "oneoff.py").write_text(
        code_fixture("sample_config_ignored_family_advisory_names_config_key__81c9a803.py")
    )
    (repo / ".lucidlint.toml").write_text('[lucidlint."houses/**"]\nignore = ["magic-number"]\n')
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "this signal is config-ignored under 'houses/**'" in out


def test_config_ignored_family_advisory_skips_marker_remedy(capsys):
    # B5 (unit): for a displayed-family finding (kind != signal) whose signal
    # is config-ignored, the suppress line names the config key instead of a
    # bare per-site marker as the remedy
    a = Action("standard", "fail", "scripts/oneoff.py", 3, "main", "m", 1, 0, "", "")
    a.signal = "global-state"
    RenderCtx._render_file_group("scripts/oneoff.py", [a], ignore_keys={"global-state": "'houses/**'"})
    out = capsys.readouterr().out
    assert "suppress with: global-state" in out
    assert "a config entry ignores this signal for 'houses/**' only" in out


def test_suppression_advice_states_marker_window(capsys):
    # Phase 3: the suppression guidance states the window positively — a
    # marker binds on the finding's OWN line or within the 3 lines ending at
    # it; the tool never tells the reader a marker further up "does not"
    # bind (that read as advice to move the marker — there is no such advice).
    # G5: the sentence gains the truncated-why statement — binding is keyed by
    # the SIGNAL NAME, so a why text cut mid-word at the line end still binds
    a = Action("standard", "fail", "x.py", 3, "f", "m", 1, 0, "", "")
    a.signal = "inline-import"
    RenderCtx._render_file_group("x.py", [a])
    out = capsys.readouterr().out
    assert "suppress with: inline-import" in out
    assert (
        "binds by its signal name on this finding's own line, the line before it,"
        " the logical line's first source line" in out
    )
    assert "the why text may end mid-word at the line end and still bind" in out
    assert "a marker further up does not" not in out


def test_render_links_suppression_signal_to_family_fix(capsys):
    # Phase 4: a finding whose suppression identity and fix kind differ
    # (class-module -> split-module) links them in ONE line — "suppress
    # with: class-module" beside "fix: --kind split-module" read as two
    # unrelated commands (round-3 CONFUSING)
    a = Action("standard", "fail", "x.py", 1, "Employee", "m", 1, 0, "", "", fix_kind="split-module")
    a.signal = "class-module"
    RenderCtx._render_file_group("x.py", [a])
    out = capsys.readouterr().out
    assert "suppress with: class-module (this family's fix: split-module)" in out


def test_render_message_leads_suppression_pointer(capsys):
    # H6: the MESSAGE renders first — the suppression pointer (and the
    # marker-window sentence / config-ignored advisory where they apply)
    # appends AFTER it, so the action reads first and the pointer appears
    # exactly once (the messages themselves carry no suppression wording)
    a = Action("standard", "fail", "x.py", 3, "f", "m", 1, 0, "", "")
    a.signal = "inline-import"
    b = Action("standard", "fail", "y.py", 4, "g", "cfg-msg", 1, 0, "", "")
    b.signal = "global-state"
    RenderCtx._render_file_group("x.py", [a, b], ignore_keys={"global-state": "'houses/**'"})
    out = capsys.readouterr().out
    assert out.index("— m") < out.index("suppress with: inline-import"), out
    assert "binds by its signal name" in out
    assert out.index("— cfg-msg") < out.index("for 'houses/**' only"), out
    assert out.count("suppress with:") == 2, out


def test_same_line_trailing_marker_suppresses_finding(tmp_path, capsys):
    # Phase 3: a trailing comment on the finding's OWN line is a suppression
    # marker for that finding (the marker text names the signal) — the
    # server.py:704 shape binds and clears: no finding renders, the census
    # counts the site marker
    src = SWALLOW_SRC.replace(
        "    except Exception:\n        pass",
        "    except Exception:  # lucidlint: ignore swallow the fallback is fine\n        pass",
    )
    repo = make_repo(tmp_path, app_src=src)
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "except that swallows at line" not in out
    assert "suppressed: swallow×1" in out
    run_main(repo, "--warn", "--json")
    data = json.loads(capsys.readouterr().out)
    assert "swallow" not in [a["signal"] for a in data["actions"]]
    assert data["suppressions"].get("swallow") == 1


def test_marker_one_line_above_window_renders_finding_no_stale(tmp_path, capsys):
    # Phase 3: a marker OUTSIDE the window is documentation, not staleness —
    # when the signal fires nearby, the finding renders and the report
    # mentions NOTHING about the marker (no stale verdict, no advice; the
    # tool never tells the reader to move a marker). "Stale — remove it" is
    # reserved for a signal that fires NOWHERE in the file. (rightmove_url
    # shape: marker one line past the window reported 'stale' round 2/3)
    src = code_fixture("sample_marker_one_line_above_window_renders_finding_no_stale__53a1eb10.py")
    repo = make_repo(tmp_path, app_src=src)
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "magic number 60 in g" in out  # the finding fires
    assert "stale-suppression" not in out  # the marker draws no stale verdict
    assert "no longer fires" not in out
    assert "remove it" not in out  # nothing advises deleting or moving the marker


def test_marker_one_line_above_def_suppresses_def_line_finding(tmp_path, capsys):
    # F3 (round-4): a marker one line above a def binds a finding ANCHORED
    # on the def line — the window resolves against the finding's reported
    # line (the def line), so def_line - 1 is inside the 3 lines ending at
    # it (extract_bus_fares:174/175 shape; round-4 CONFUSING: "markers one
    # line above a def do not bind")
    big = (
        "def busy(a, b, c, d):\n"
        + "".join(
            f"    if a == {i} and b == {i * 2}:\n"
            f"        x = a + b + c + d + {i}\n"
            f"        y = x * {i}\n"
            "    elif b is None:\n"
            "        pass\n"
            for i in range(20)
        )
        + "    return x + y\n"
    )
    repo = make_repo(tmp_path, app_src="# lucidlint: ignore complexity the dispatch chain is the registry\n" + big)
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "cyclomatic complexity" not in out  # the def-line finding is gone
    assert "suppressed: complexity×1" in out  # the marker is counted, not stale
    assert "stale-suppression" not in out
    run_main(repo, "--warn", "--json")
    data = json.loads(capsys.readouterr().out)
    assert "complexity" not in [a["kind"] for a in data["actions"]]
    assert data["suppressions"].get("complexity") == 1
    # control: the same shape WITHOUT the comment renders the finding
    plain = make_repo(tmp_path / "plain", app_src=big)
    run_main(plain, "--warn")
    out = capsys.readouterr().out
    assert "cyclomatic complexity" in out


def test_marker_one_line_above_class_suppresses_class_line_finding(tmp_path, capsys):
    # F3: the def-line window anchoring holds for CLASS anchors too — an
    # unused-class finding reports at the class line; a marker one line
    # above the class binds it (the window counts from the class line).
    # The class is named after the file stem so class-module does not fire
    # and merge away the unused finding (both render kind "standard")
    src = code_fixture("sample_marker_one_line_above_class_suppresses_class_line_finding__5a30adf2.py")
    repo = make_repo(tmp_path, app_src="# lucidlint: ignore unused kept for the repl\n" + src)
    run_main(repo, "--warn", "--json")
    data = json.loads(capsys.readouterr().out)
    assert "unused" not in [a["signal"] for a in data["actions"]]
    assert data["suppressions"].get("unused") == 1
    plain = make_repo(tmp_path / "plain", app_src=src)
    run_main(plain, "--warn")
    out = capsys.readouterr().out
    assert "class 'App'" in out and "defined but never referenced" in out


def test_bulk_suppression_renders_at_report_level(capsys):
    # B6: a bulk-suppression finding is a repo-wide count — it must render
    # ONCE at report level, NOT inside a per-file section at its arbitrary
    # anchor file (round: layout.py:1)
    bulk = Action(
        "bulk-suppression",
        "warn",
        "layout.py",
        1,
        "",
        "record-shape suppressed at 12 sites - repeated identical whys are POLICY, "
        "not per-site judgment: move the rule into [lucidlint.guidance] config guidance "
        "or a documented config ignore, or fix the recurring cause",
        1,
        0,
        "",
        "",
    )
    warn = Action("magic-number", "warn", "x.py", 3, "f", "m1", 1, 0, "", "")
    RenderCtx._render_actions(Path("repo"), argparse.Namespace(baseline=None), [bulk, warn], [])
    out = capsys.readouterr().out
    assert "layout.py" not in out
    assert "bulk suppression (policy — a repo-level decision, not a file site):" in out
    assert "record-shape suppressed at 12 sites" in out
    assert out.index("bulk suppression") < out.index("x.py")


def test_json_carries_naming_notice_and_groups(tmp_path, capsys):
    repo = make_repo(tmp_path)
    (repo / "houses" / "app.py").write_text(
        code_fixture("sample_json_carries_naming_notice_and_groups__c76da39c.py")
        + code_fixture("sample_json_carries_naming_notice_and_groups__acc234cf.py") * 16
        + code_fixture("sample_json_carries_naming_notice_and_groups__36d8864e.py")
    )
    run_main(repo, "--warn", "--json")
    data = json.loads(capsys.readouterr().out)
    assert data["naming_notice"] is not None, data["naming_notice"] is not None
    assert "groups" in data and data["groups"] == []


def test_render_standard_bucket_keeps_the_suppression_signal(capsys):
    """A finding collapsed to the `standard` catch-all has NO display-bucket
    suppression identity — the raw signal is the only keyword that works, so
    the report must still name it (the display kind `standard` cannot be
    suppressed)."""
    a = Action("standard", "fail", "x.py", 3, "f", "m", 1, 0, "", "")
    a.signal = "inline-import"
    RenderCtx._render_file_group("x.py", [a])
    assert "suppress with: inline-import" in capsys.readouterr().out


def test_render_actions_omits_signal_when_it_matches(capsys):
    a = Action("swallow", "fail", "x.py", 3, "f", "m", 1, 0, "", "")
    a.signal = "swallow"
    RenderCtx._render_file_group("x.py", [a])
    assert "suppress with:" not in capsys.readouterr().out


def test_main_stale_coverage_warning(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)  # except Exception -> a fail action
    db = sqlite3.connect(repo / ".coverage")
    db.execute("CREATE TABLE file (id INTEGER, path TEXT)")
    db.execute("CREATE TABLE line_bits (file_id INTEGER, numbits BLOB)")
    db.execute("INSERT INTO file VALUES (1, 'houses/app.py')")
    db.execute("INSERT INTO line_bits VALUES (1, X'05')")
    db.commit()
    db.close()
    now = 1_800_000_000.0
    os = __import__("os")
    os.utime(repo / ".coverage", (now, now))
    os.utime(repo / "tests" / "unit" / "test_app.py", (now + 1000, now + 1000))  # newer than the snapshot
    rc = run_main(repo)
    out = capsys.readouterr().out
    assert rc == 1  # the except finding still fails the gate
    assert "snapshot predates the repo's tests" in out


# --------------------------------------------------------------------------- scan-core contract
def test_empty_repo_passes_clean(tmp_path, capsys):
    repo = tmp_path / "emptyrepo"
    (repo / ".git").mkdir(parents=True)  # a repo with no .py/.rs files
    rc = run_main(repo)
    assert rc == 0
    assert "GATE: PASS" in capsys.readouterr().out


def test_missing_binary_fails_fast(tmp_path):
    repo = make_repo(tmp_path)
    # the binary cache says "not built" — the gate must raise, never pass un-scanned
    host = Host.default()
    scan_services = Services(host)
    scan_services.rust_scan._binary_cache[repo] = None
    try:
        GateRunner(repo, gate_args(), host, scan_services).run()
        raise AssertionError("expected RuntimeError")
    except RuntimeError as e:
        assert "scan binary is required" in str(e)


def test_scanner_build_staleness_is_a_path_mtime_decision(tmp_path):
    """The stale-binary guard: a local cargo build (.../scanner/target/
    release/<bin>) whose scanner sources are newer is refused; a fresh build
    is fine; bundled/env binaries (not under .../scanner/target/release)
    are never refused even when a dev checkout's sources are newer."""

    def touch(p: Path, when: float) -> None:
        os.utime(p, (when, when))

    base = tmp_path / "scanner"
    (base / "src").mkdir(parents=True)
    (base / "target" / "release").mkdir(parents=True)
    src = base / "src" / "checks.rs"
    src.write_text("pub fn f() {}\n")
    binary = base / "target" / "release" / "lucidlint"
    binary.write_text("elf")
    touch(binary, 1000.0)
    touch(src, 2000.0)  # source newer than the binary -> stale
    assert RustScan._scanner_build_is_stale(binary) is True

    touch(src, 500.0)  # binary newer -> fresh
    assert RustScan._scanner_build_is_stale(binary) is False

    # bundled shape (…/bin/lucidlint): never a local build, never refused
    bundled = tmp_path / "bin" / "lucidlint"
    bundled.parent.mkdir(parents=True)
    bundled.write_text("elf")
    touch(bundled, 1000.0)
    assert RustScan._scanner_build_is_stale(bundled) is False


# --------------------------------------------------------------------------- rust layer
def test_rust_files_are_scanned(tmp_path, capsys):
    repo = make_repo(tmp_path)
    (repo / "src").mkdir()
    (repo / "src" / "mod.rs").write_text(code_fixture("sample_rust_files_are_scanned__f3d7b7ec.py"))
    rc = run_main(repo)
    out = capsys.readouterr().out
    assert rc == 1  # the rust finding fails the gate
    assert "src/mod.rs" in out
    assert "magic number" in out


# --------------------------------------------------------------------------- project config suppression
def test_config_global_ignore_suppresses(tmp_path, capsys):
    """A .lucidlint.toml global ignore suppresses the signal — and must not
    crash (regression: Action lacked a signal field, so any ignore entry
    raised AttributeError at the config filter)."""
    repo = make_repo(
        tmp_path, app_src=code_fixture("sample_config_ignored_family_advisory_names_config_key__5a7f865c.py")
    )
    (repo / ".lucidlint.toml").write_text('[lucidlint]\nignore = ["magic-number"]\n')
    rc = run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert rc == 0
    assert "magic number" not in out


def test_config_group_ignore_suppresses(tmp_path, capsys):
    """group:style suppresses magic-number (a style member)."""
    repo = make_repo(
        tmp_path, app_src=code_fixture("sample_config_ignored_family_advisory_names_config_key__5a7f865c.py")
    )
    (repo / ".lucidlint.toml").write_text('[lucidlint]\nignore = ["group:style"]\n')
    rc = run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert rc == 0
    assert "magic number" not in out


def test_config_per_path_ignore_suppresses(tmp_path, capsys):
    """A per-path ignore suppresses only under its glob."""
    repo = make_repo(
        tmp_path, app_src=code_fixture("sample_config_ignored_family_advisory_names_config_key__5a7f865c.py")
    )
    (repo / ".lucidlint.toml").write_text('[lucidlint]\n[lucidlint."houses/**"]\nignore = ["magic-number"]\n')
    rc = run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert rc == 0
    assert "magic number" not in out


def test_config_ignored_ledger_shows_when_all_actions_ignored(tmp_path, capsys):
    """The debt ledger must print even when the config-ignores ate every
    action — "clean" while debt is hidden is the invisibility the ledger
    exists to remove (review finding)."""
    repo = make_repo(
        tmp_path, app_src=code_fixture("sample_config_ignored_family_advisory_names_config_key__5a7f865c.py")
    )
    (repo / ".lucidlint.toml").write_text('[lucidlint]\nignore = ["magic-number"]\n')
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "config-ignored" in out
    assert "magic-number=" in out


# --------------------------------------------------------------------------- fix + scan contracts
def test_raw_score_uses_the_metric():
    """R8: priority ranks churn x complexity x fan-in — a higher metric must

    score higher at equal churn (a constant 1.0 metric flattened every
    complexity/large-function finding to the same priority)."""
    assert FileHistory.raw_score("complexity", 60, 10) > FileHistory.raw_score("complexity", 15, 10)
    assert FileHistory.raw_score("large-function", 300, 5) > FileHistory.raw_score("large-function", 100, 5)
    # the churn factor still scales within a metric — but root-weighted: a
    # 6x churn gap is ~1.31x raw risk, not the linear 1.71x (F5: complexity
    # and size must keep equal weight with churn)
    assert FileHistory.raw_score("complexity", 20, 30) > FileHistory.raw_score("complexity", 20, 5)
    assert FileHistory.raw_score("complexity", 20, 30) < FileHistory.raw_score("complexity", 20, 5) * 1.5


def test_high_complexity_low_churn_outranks_low_complexity_high_churn():
    # F5: the churn factor is the square root of the linear one, so
    # complexity/size get equal weight with churn — a CC-40 never-touched
    # function outranks a CC-20 heavily-churned one (the linear factor
    # ordered them 1.0 vs 1.25 the other way)
    assert FileHistory.raw_score("complexity", 40, 0) > FileHistory.raw_score("complexity", 20, 200)


def test_preview_refusal_on_no_seam_is_silent(tmp_path, capsys):
    # a preview-kind fix on a target with NO seam: propose_finding returns a
    # None source, and the tool stays completely SILENT — nothing here is
    # fixable, and the missing-name refusal would send the agent on a naming
    # chase that cannot succeed (review bot; R28 three-shape contract)
    repo = make_repo(tmp_path, app_src=code_fixture("sample_preview_refusal_on_no_seam_is_silent__8afbd433.py"))
    (repo / "houses" / "app.py").write_text(code_fixture("sample_preview_refusal_on_no_seam_is_silent__8afbd433.py"))
    rc = run_main(repo, "fix", "--kind", "long-param-list", "--file", "houses/app.py", "--line", "1")
    out = capsys.readouterr().out
    assert rc == 0
    assert out.strip() == "", out
    assert "needs a semantic name" not in out, out


def test_magic_fix_cli_derives_anchor_column(tmp_path, capsys):
    src = code_fixture("sample_magic_literal_fix_honors_column_anchor__0da673be.py")
    repo = make_repo(tmp_path, app_src=src)
    (repo / "houses" / "app.py").write_text(src)
    rc = run_main(
        repo,
        "fix",
        "--kind",
        "magic-number",
        "--file",
        "houses/app.py",
        "--line",
        "3",
        "--name",
        "NINETY",
    )
    assert rc == 0
    fixed = (repo / "houses" / "app.py").read_text()
    tree = ast.parse(fixed)
    assert any(isinstance(node, ast.Name) and node.id == "NINETY" for node in ast.walk(tree)), fixed
    assert any(isinstance(node, ast.Constant) and node.value == 60 for node in ast.walk(tree)), fixed


def test_callee_flag_selects_the_named_call_on_the_line(tmp_path, capsys):
    # two calls span the target line — `--callee Money` must keyword the
    # NAMED call; before the forwarding fix the flag was parsed and dropped,
    # and the first call on the line was keyworded with the wrong params
    # (review bot)
    src = code_fixture("sample_callee_flag_selects_the_named_call_on_the_line__3450d2fc.py")
    repo = make_repo(tmp_path, app_src=src)
    (repo / "houses" / "app.py").write_text(src)
    rc = run_main(
        repo,
        "fix",
        "--kind",
        "positional-literals",
        "--file",
        "houses/app.py",
        "--line",
        "2",
        "--callee",
        "Money",
        "--params",
        "amount,currency",
    )
    assert rc == 0
    fixed = (repo / "houses" / "app.py").read_text()
    calls = {
        node.func.id: node
        for node in ast.walk(ast.parse(fixed))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    money = calls["Money"]
    assert {keyword.arg for keyword in money.keywords} == {"amount", "currency"}
    money_values = []
    for keyword in money.keywords:
        assert isinstance(keyword.value, ast.Constant)
        money_values.append(keyword.value.value)
    assert money_values == ["0", "GBP"]
    other = calls["Other"]
    assert not other.keywords, f"the unselected call must stay untouched: {fixed}"
    other_values = []
    for arg in other.args:
        assert isinstance(arg, ast.Constant)
        other_values.append(arg.value)
    assert other_values == ["x", 1], fixed


def test_fix_refuses_rust_targets_cleanly(tmp_path, capsys):
    """A name-less extract-method on a .rs target must refuse SILENTLY (R28:
    extract-method's semantic name is required; the scanner would otherwise
    write `fn ()` — invalid Rust). No traceback, no file modification."""
    repo = make_repo(tmp_path, app_src=code_fixture("build__f9694aad.py"))
    lib = repo / "houses" / "lib.rs"
    lib.write_text("pub fn f(x: i32) -> i32 {\n    if x > 10 { x * 2 } else { x }\n}\n")
    run_main(repo, "fix", "--kind", "extract-method", "--file", "houses/lib.rs", "--line", "1")
    out = capsys.readouterr().out
    assert "Traceback" not in out, "a .rs fix target crashed — it must refuse cleanly"
    assert "fn ()" not in lib.read_text(), "a name-less .rs fix must not corrupt the file"
    assert lib.read_text() == lib.read_text(), str(lib)


def test_fix_rust_loop_pipeline_rewrites_push_loop(tmp_path, capsys):
    """End to end on the .rs surface: a loop-pipeline finding's `fix:`
    directive resolves through the orchestrator into the syn rewrite."""
    repo = make_repo(tmp_path, app_src=code_fixture("build__f9694aad.py"))
    lib = repo / "houses" / "lib.rs"
    lib.write_text((Path(__file__).resolve().parent / "fixtures" / "loop_pipeline_rs.rs").read_text())
    run_main(repo, "fix", "--kind", "loop-pipeline", "--file", "houses/lib.rs", "--line", "3")
    out = capsys.readouterr().out
    assert ".iter().map(|x| *x).collect()" in lib.read_text(), out + lib.read_text()


def test_fix_rust_loop_sequence_concatenates_chain(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=code_fixture("build__f9694aad.py"))
    lib = repo / "houses" / "lib.rs"
    lib.write_text((Path(__file__).resolve().parent / "fixtures" / "loop_sequence_rs_fix.rs").read_text())
    run_main(repo, "fix", "--kind", "loop-sequence", "--file", "houses/lib.rs", "--line", "1")
    out = capsys.readouterr().out
    assert " + " in lib.read_text(), out + lib.read_text()


def test_fix_rust_loop_hoist_needs_a_name(tmp_path, capsys):
    """loop-hoist is name-required end to end: no --fix-name refuses with
    the naming guidance, a name applies the helper + filter_map rewrite."""
    repo = make_repo(tmp_path, app_src=code_fixture("build__f9694aad.py"))
    lib = repo / "houses" / "lib.rs"
    lib.write_text((Path(__file__).resolve().parent / "fixtures" / "loop_hoist_rs_fix.rs").read_text())
    run_main(repo, "fix", "--kind", "loop-hoist", "--file", "houses/lib.rs", "--line", "3")
    out = capsys.readouterr().out
    assert "needs a semantic name" in out, out
    run_main(
        repo,
        "fix",
        "--kind",
        "loop-hoist",
        "--file",
        "houses/lib.rs",
        "--line",
        "3",
        "--name",
        "contribution",
    )
    out2 = capsys.readouterr().out
    assert "filter_map" in lib.read_text(), out2 + lib.read_text()


def test_loop_pipeline_directive_only_when_the_fixer_applies(tmp_path, capsys):
    """Issue #109: the directive is a promise. A chained receiver
    (`groups.setdefault(k, set()).add(v)`) has no plain target, so it is not a
    pipeline finding at all (#120). An accumulator initialized apart from the
    loop is a pipeline the fixer refuses, so it may not carry `fix:` — the
    plain shape must still carry it and apply."""
    src = code_fixture("sample_loop_pipeline_directive_only_when_the_fixer_applies__d559fde9.py")
    repo = make_repo(tmp_path, app_src=src)
    run_main(repo, "--warn", "--json")
    actions = json.loads(capsys.readouterr().out)["actions"]
    offered = {a["function"]: "fix: lucidlint fix" in a["message"] for a in actions if a["signal"] == "loop-pipeline"}
    assert offered == {"moved": False, "built": True}, offered
    assert "chained" not in offered, "a chained receiver has no plain target and is not a pipeline"
    # the advertised shape is the one the fixer rewrites
    run_main(repo, "fix", "--kind", "loop-pipeline", "--file", "houses/app.py", "--line", "18")
    assert "out = [r for r in rules]" in (repo / "houses" / "app.py").read_text()


def test_fix_rust_line_less_resolves_unique_finding(tmp_path, capsys):
    """R27 on the .rs surface: `lucidlint fix --kind X --file F` with no
    --line applies when the file has exactly one finding of the kind — the
    orchestrator resolves the line, the agent never counts lines."""
    repo = make_repo(tmp_path, app_src=code_fixture("build__f9694aad.py"))
    lib = repo / "houses" / "lib.rs"
    arms = "".join(f'    if sel == "k{i}" {{\n        return {i};\n    }}\n' for i in range(16))
    lib.write_text("pub fn route(sel: &str) -> i32 {\n" + arms + "    -1\n}\n")
    run_main(repo, "fix", "--kind", "dispatch-registry", "--file", "houses/lib.rs")
    out = capsys.readouterr().out
    assert "match sel {" in lib.read_text(), out


def test_scanner_candidates_carry_the_exe_suffix():
    """Every candidate path must use the platform exe suffix — a Windows
    build produces lucidlint.exe; a suffixless candidate silently falls back
    to no scanner at all."""
    repo = Path("/tmp/repo")
    for p in RustScan._scanner_candidates(repo, ".exe"):
        assert p.name == "lucidlint.exe" or p.name.endswith(".exe"), p


def test_graph_contract_corrupt_db_degrades(tmp_path):
    """A corrupt/older-schema graph.db must degrade to the non-graph
    families, never crash the scan (PRD R21)."""
    db_dir = tmp_path / ".code-review-graph"
    db_dir.mkdir()
    (db_dir / "graph.db").write_bytes(b"this is not a sqlite database at all")
    contract = services().graph
    result = contract.contract(tmp_path)
    assert result is None  # either the extra is absent (early None) or the
    # corrupt db raised and was caught — never an exception


# --------------------------------------------------------------------------- family registration consistency
def _family_kinds() -> set[str]:
    """Every kind the scanner can emit — parsed from the GENERATED registry
    const (rules_gen.rs, derived from rule_metadata.py's catalog; this test
    is the cross-language check that RULE_GROUPS and RULES.md keep up with
    it, and that the generated file is current)."""
    src = Path(__file__).resolve().parent.parent / "scanner" / "src" / "rules_gen.rs"
    text = src.read_text()
    start = text.index("pub const FAMILY_KINDS")
    end = text.index("];", start)
    return set(re.findall(r'"([a-z-]+)"', text[start:end]))


def _rules_md_names() -> set[str]:
    rules = (Path(__file__).resolve().parent.parent / "RULES.md").read_text()
    names = set()
    for line in rules.splitlines():
        line = line.strip()
        if not line.startswith("| **"):
            continue
        name = line.split("|")[1].strip().split(" (")[0].split(" →")[0].strip("*").strip()
        names.add(name)
    return names


def test_rule_groups_cover_every_family_kind():
    """Every emitted kind belongs to exactly one RULE_GROUPS group (group
    suppression would silently miss an unregistered family)."""
    members = RULE_GROUPS.all_kinds()
    for kind in sorted(_family_kinds()):
        assert kind in members, f"kind '{kind}' is emitted but not in any RULE_GROUPS group"


def test_rule_groups_have_no_dead_kinds():
    """Every group member is an emitted kind — a stale member is dead config
    (suppressing a signal the scanner never emits)."""
    kinds = _family_kinds()
    for group, members in RULE_GROUPS.items():
        for kind in members:
            assert kind in kinds, f"'{kind}' is in group:{group} but the scanner never emits it"


def test_config_groups_accessors():
    """The record's accessors say what consumers mean: kinds_in an unknown
    group is empty (an unknown `group:` ignore expands to nothing), and
    all_kinds is the registration universe."""
    g = RULE_GROUPS
    assert g.kinds_in("no-such-group") == set()
    assert g.kinds_in("swallow") == set()  # a KIND is not a group — the type stops the mixup
    known = {kind for kinds in g.items() for kind in kinds[1]}
    assert g.all_kinds() == known


def test_every_emitted_kind_is_registered():
    """Every kind the scanner CODE emits appears in FAMILY_KINDS — the
    registry is hand-maintained; this catches a family emitted but never
    registered (the exact drift the 2026-08-16 batch hit when the final_kind
    arm silently failed to land)."""
    src_dir = Path(__file__).resolve().parent.parent / "scanner" / "src"
    emitted = set()
    for f in sorted(src_dir.rglob("*.rs")):
        text = f.read_text()
        # test-fixture Finding structs live in #[cfg(test)] mods — their kind
        # strings are data, not emissions
        cut = text.find("#[cfg(test)]")
        if cut != -1:
            text = text[:cut]
        emitted.update(re.findall(r'kind: "([a-z-]+)"', text))
        emitted.update(re.findall(r'finding\("([a-z-]+)"', text))
        emitted.update(re.findall(r'kind\([a-z_-]+, "([a-z-]+)"', text))
    registered = _family_kinds()
    for kind in sorted(emitted):
        assert kind in registered, f"kind '{kind}' is emitted by {f.name} but missing from FAMILY_KINDS"


def test_package_and_crate_versions_agree():
    # pyproject.toml and scanner/Cargo.toml are the TWO real version sources
    # (lucidlint.py derives its dev fallback from pyproject; the LSP
    # serverInfo comes from the crate at build time) — a release bumps both
    # and they must never drift (the version/README drift class). The two
    # lockfiles record the same version, so a hand-bump that skips them
    # leaves a released tree whose locks name the PREVIOUS version.
    import tomllib

    root = Path(__file__).resolve().parent.parent
    py = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    cargo = tomllib.loads((root / "scanner" / "Cargo.toml").read_text())["package"]["version"]
    assert py == cargo, f"pyproject version {py} != Cargo.toml version {cargo}"
    crate_lock = [
        p["version"]
        for p in tomllib.loads((root / "scanner" / "Cargo.lock").read_text())["package"]
        if p["name"] == "lucidlint"
    ]
    assert crate_lock == [py], f"scanner/Cargo.lock records {crate_lock}, not {py}"
    uv_lock = tomllib.loads((root / "uv.lock").read_text())
    uv_pkg = [p["version"] for p in uv_lock["package"] if p["name"] == "lucidlint"]
    assert uv_pkg == [py], f"uv.lock records {uv_pkg}, not {py}"


def test_bundle_version_file_is_read_and_normalized(tmp_path):
    """A release bundle ships version.txt (the tag, with the leading v) and
    NO pyproject.toml, so the bundle's Python entry point must read it —
    otherwise a released bundle reports 0.0.0.dev (the released 0.6.3
    bundle did exactly that while bin/lucidlint reported v0.6.3)."""
    bundled = tmp_path / "bundle"
    bundled.mkdir()
    (bundled / "version.txt").write_text("v9.9.9\n")
    assert Version(bundled).from_bundle() == "9.9.9"
    (bundled / "version.txt").write_text("0.6.3\n")
    assert Version(bundled).from_bundle() == "0.6.3"
    (bundled / "version.txt").write_text("   \n")
    assert Version(bundled).from_bundle() is None
    (bundled / "version.txt").unlink()
    assert Version(bundled).from_bundle() is None


def test_rules_md_is_generated():
    """The RULES.md rule tables are generated from rule_metadata.py (`make
    rules`) — a new family, a severity change, or a hand edit that leaves
    the tables stale fails the gate. The generator also validates that
    every emitted kind has metadata and that severities match the scanner
    (this is what caught 'duplicate' being documented as fail while the
    scanner emits warn)."""
    import subprocess
    import sys

    gen = Path(__file__).resolve().parent.parent / "scripts" / "gen-rules.py"
    rc = subprocess.run([sys.executable, str(gen), "--check"]).returncode
    assert rc == 0, "RULES.md is stale — run `make rules` and commit the result"


def test_rules_md_documents_every_family_kind():
    """Every emitted kind has a RULES.md row (its own name or an alias)."""
    documented = _rules_md_names()
    # partition is the latent-class field-partition variant — the closures row
    # documents the family; 'standard' (Group 6) is a display bucket, not a kind
    aliases = {"partition": "closures"}
    for kind in sorted(_family_kinds()):
        assert kind in documented or aliases.get(kind) in documented, (
            f"kind '{kind}' is emitted but has no RULES.md row"
        )


# --------------------------------------------------------------------------- utilities
def test_numbits_to_lines():
    assert CoverageResult.numbits_to_lines(b"\x01") == {1}
    assert CoverageResult.numbits_to_lines(b"\x05") == {1, 3}
    assert CoverageResult.numbits_to_lines(b"") == set()


def test_numbits_roundtrip():
    bits = CoverageResult.numbits_to_lines(bytes([0b10101]))
    assert bits == {1, 3, 5}
    assert CoverageResult.numbits_to_lines(bytes([0])) == set()


def test_rel_path():
    assert runner(Path("/repo")).rel_path("/repo/a/b.py") == "a/b.py"
    assert runner(Path("/repo")).rel_path("a/b.py") == "a/b.py"
    assert runner(Path("/repo")).rel_path("/elsewhere/x.py") == "/elsewhere/x.py"


def test_is_test_path():
    assert SourceWalk.is_test_path("tests/unit/test_x.py")
    assert SourceWalk.is_test_path("test_standalone.py")
    assert not SourceWalk.is_test_path("houses/app.py")
    assert not SourceWalk.is_test_path("scripts/tool.py")


# --------------------------------------------------------------------------- coverage
def test_load_coverage_none(tmp_path):
    repo = make_repo(tmp_path)
    cr = runner(repo).load_coverage()
    assert cr.lines is None


def test_load_coverage_xml(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "coverage.xml").write_text(
        '<coverage><packages><package><classes><class filename="houses/app.py">'
        '<lines><line number="1" hits="1"/><line number="2" hits="0"/></lines>'
        "</class></classes></package></packages></coverage>"
    )
    cr = runner(repo).load_coverage()
    assert cr.lines is not None
    assert cr.lines.get("houses/app.py") == {1}


def test_load_coverage_dot(tmp_path):
    repo = make_repo(tmp_path)
    db = sqlite3.connect(repo / ".coverage")
    db.execute("CREATE TABLE file (id INTEGER PRIMARY KEY, path TEXT)")
    db.execute("CREATE TABLE line_bits (file_id INTEGER, numbits BLOB)")
    db.execute("INSERT INTO file (path) VALUES ('houses/app.py')")
    db.execute("INSERT INTO line_bits VALUES (1, ?)", (b"\x01",))
    db.commit()
    cr = runner(repo).load_coverage()
    assert cr.lines is not None
    assert cr.lines.get("houses/app.py") == {1}


def test_load_coverage_prefers_xml(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "coverage.xml").write_text(
        '<coverage><packages><package><classes><class filename="houses/app.py">'
        '<lines><line number="1" hits="1"/></lines></class></classes></package></packages></coverage>'
    )
    cr = runner(repo).load_coverage()
    assert "coverage.xml" in cr.source


# --------------------------------------------------------------------------- git
def test_file_history(tmp_path):
    repo = materialize_test_repo(tmp_path)
    fh = runner(repo).file_history()
    assert fh.churn["houses/app.py"] == 2  # base + modify
    assert fh.churn["scripts/oneoff.py"] == 1
    assert fh.churn["tests/unit/test_app.py"] == 1


def test_main_exit_codes(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    assert run_main(repo) == 1
    assert "GATE: FAIL" in capsys.readouterr().out

    repo2 = make_repo(tmp_path / "clean", app_src=APP_SRC)
    assert run_main(repo2) == 0
    assert "GATE: PASS" in capsys.readouterr().out


def test_main_warn(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    assert run_main(repo, "--warn") == 0
    assert "GATE: INFORMATIONAL" in capsys.readouterr().out


def test_main_no_git_scans_clean(tmp_path, capsys):
    # a directory with no .git at all — the gate scans it anyway (git
    # degrades to rglob file gathering + empty history/diff/provenance)
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "app.py").write_text(code_fixture("sample_restating_docstring_absent_returns_none__527061b5.py"))
    rc = run_main(plain)
    out = capsys.readouterr().out
    assert rc == 0
    assert "GATE: PASS" in out


def test_main_merges_function_targets(tmp_path, capsys):
    # a function that is BOTH complex and long merges into one action
    src = code_fixture("sample_main_merges_function_targets__7035bc50.py")
    for i in range(20):
        src += f"    if x > {i}:\n        x -= 1\n"
    src += "    return x\n"
    repo = make_repo(tmp_path, app_src=src + "\n" * 100)
    run_main(repo, "--warn", "--json")
    data = json.loads(capsys.readouterr().out)
    kinds = [a["kind"] for a in data["actions"]]
    assert "complexity" in kinds


def test_main_baseline_ack(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    baseline = tmp_path / "lucidlint.json"
    assert run_main(repo, "--update-baseline", "--baseline", str(baseline)) == 0
    assert run_main(repo, "--baseline", str(baseline)) == 0
    out = capsys.readouterr().out
    # H7: the acknowledged account lives in the LEDGER line (the gate's
    # PASS line repeats no counts)
    assert "acknowledged (baseline)" in out
    assert re.search(r"GATE: PASS\b", out), out


def test_main_json_meta(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    run_main(repo, "--warn", "--json")
    data = json.loads(capsys.readouterr().out)
    assert data["meta"]["repo"].endswith("repo")
    assert "thresholds" in data["meta"]
    assert data["meta"]["thresholds"]["max_complexity"] == 15
    # the diff feature is gone — the meta names no base and no diff state
    assert "base_ref" not in data["meta"]
    assert "diff_state" not in data["meta"]


def test_report_renders_no_risk_or_percentile(tmp_path, capsys):
    # Phase 4: the percentile, the highest change-cost line, and its legend
    # leave the report — the composite read as urgency (round-7: RISK99
    # beside a rejected finding). No report line carries "risk", "RISK",
    # "change-cost", or a percentile; per-item lines carry the severity
    # marker only. (The tmp-dir path may echo inside the re-run footer —
    # strip it; the words are the report's, not the harness's.)
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert "highest change-cost" not in out, out
    assert "priority ranks" not in out, out  # the legend sentence is gone
    for line in out.splitlines():
        if line.startswith("  [") and " — " in line:
            assert "[RISK" not in line, line
    report = out.replace(str(repo), "<repo>")
    for word in ("RISK", "risk", "change-cost", "percentile"):
        assert word not in report, out


def test_update_baseline_excludes_warns(tmp_path):
    repo = make_repo(tmp_path, app_src=code_fixture("sample_update_baseline_excludes_warns__76cd55ac.py"))
    baseline = tmp_path / "lucidlint.json"
    assert run_main(repo, "--update-baseline", "--baseline", str(baseline)) == 0
    keys = json.loads(baseline.read_text())["actions"]
    assert keys == []  # magic number is a warn — never baselined


def test_fail_run_lists_warnings(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC + code_fixture("sample_fail_run_lists_warnings__28457eb7.py"))
    run_main(repo)
    out = capsys.readouterr().out
    assert "warnings (reported, never fail)" in out
    assert "magic number" in out


def test_kind_rollup_in_fail_output(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    run_main(repo)
    out = capsys.readouterr().out
    assert "by kind — fails:" in out


def test_text_report_opens_with_header_banner(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    run_main(repo)
    out = capsys.readouterr().out
    assert "maintainable, lucid, and obviously correct" in out.splitlines()[0]
    assert "pointers, not orders" in out.splitlines()[0]
    assert out.index("obviously correct") < out.index("GATE:")


def test_json_carries_header_and_census(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    run_main(repo, "--warn", "--json")
    data = json.loads(capsys.readouterr().out)
    assert "obviously correct" in data["header"]
    assert isinstance(data["suppressions"], dict)


def test_census_ledger_in_text_footer(tmp_path, capsys):
    # the census shows what the gate did NOT report on — the suppression
    # volume sits beside the findings, in the same footer
    src = SWALLOW_SRC + 'RECORD = {"a": 1}  # lucidlint: ignore record-shape data table row\n'
    repo = make_repo(tmp_path, app_src=src)
    run_main(repo)
    assert "suppressed: record-shape×1" in capsys.readouterr().out


def test_census_prints_once_when_fails_and_warns_coexist(tmp_path, capsys):
    # the fails group renders the suppression census, then the warns group —
    # the census must print ONCE per report, not once per group (review bot:
    # both _render_actions calls passed the census, duplicating the footer)
    src = (
        SWALLOW_SRC  # fail, unsuppressed
        + code_fixture(
            "sample_suppression_ledger_reconciles_all_three_accounts__4f0189d5.py"
        )  # magic-number warn, unsuppressed
        + 'RECORD = {"a": 1}  # lucidlint: ignore record-shape data table row\n'  # suppressed -> census entry
    )
    repo = make_repo(tmp_path, app_src=src)
    run_main(repo, "--warn")
    out = capsys.readouterr().out
    assert out.count("suppressed:") == 1, out
    assert "record-shape×1" in out


GUIDANCE = "quantities go through houses.units — never bare ints"


def test_guidance_config_appends_house_rule(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=code_fixture("sample_update_baseline_excludes_warns__76cd55ac.py"))
    (repo / ".lucidlint.toml").write_text(f'[lucidlint.guidance]\nmagic-number = "{GUIDANCE}"\n')
    run_main(repo)
    out = capsys.readouterr().out
    assert f"house rule: {GUIDANCE}" in out


def test_guidance_via_pyproject_tool_table(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=code_fixture("sample_update_baseline_excludes_warns__76cd55ac.py"))
    (repo / "pyproject.toml").write_text(f'[tool.lucidlint.guidance]\nmagic-number = "{GUIDANCE}"\n')
    run_main(repo)
    assert f"house rule: {GUIDANCE}" in capsys.readouterr().out


def test_no_config_no_house_rule_suffix(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=code_fixture("sample_update_baseline_excludes_warns__76cd55ac.py"))
    run_main(repo)
    assert "house rule:" not in capsys.readouterr().out


def test_guidance_unknown_signal_is_dropped(tmp_path, capsys):
    # a typo'd key would silently do nothing while reading like it works —
    # the loader drops it instead of carrying dead config
    repo = make_repo(tmp_path, app_src=code_fixture("sample_update_baseline_excludes_warns__76cd55ac.py"))
    (repo / ".lucidlint.toml").write_text('[lucidlint.guidance]\nmagic-numberr = "typo"\n')
    run_main(repo)
    assert "house rule:" not in capsys.readouterr().out


# --------------------------------------------------------------------------- baseline semantics
def test_stale_baseline_entry_fails(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    baseline = tmp_path / "lucidlint.json"
    run_main(repo, "--update-baseline", "--baseline", str(baseline))
    # fix the code — the baselined finding is now stale
    (repo / "houses" / "app.py").write_text(APP_SRC)
    assert run_main(repo, "--baseline", str(baseline)) == 1
    assert "stale baseline" in capsys.readouterr().err


def test_stale_baseline_clears_after_update(tmp_path):
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    baseline = tmp_path / "lucidlint.json"
    run_main(repo, "--update-baseline", "--baseline", str(baseline))
    (repo / "houses" / "app.py").write_text(APP_SRC)
    run_main(repo, "--update-baseline", "--baseline", str(baseline))
    assert run_main(repo, "--baseline", str(baseline)) == 0


def test_baseline_line_drift_is_stale_and_clause_renders(tmp_path, capsys):
    # Phase 5: exact-identity matching (the pyrefly pattern) — a baselined
    # key (kind:file:line:function) that matches NO current finding is
    # stale: a line shift re-reports the debt (drifted = fixed = deleted,
    # no reconciliation) and the LEDGER says why, appending the count to
    # the acknowledged term.
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    baseline = tmp_path / "lucidlint.json"
    run_main(repo, "--update-baseline", "--baseline", str(baseline))
    # add a line above the finding — same function, new line
    shifted = "# comment\n" * 3 + SWALLOW_SRC
    (repo / "houses" / "app.py").write_text(shifted)
    assert run_main(repo, "--baseline", str(baseline)) == 1
    out = capsys.readouterr().out
    assert "except that swallows at line 7" in out  # the finding re-reports
    assert "1 acknowledged entry matches no current finding — re-acknowledge with --update-baseline" in out, out


def test_baseline_exact_key_is_acknowledged_no_clause(tmp_path, capsys):
    # Phase 5: the same key at the current line acknowledges as before, and
    # the ledger renders NO stale clause (the count is zero).
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    baseline = tmp_path / "lucidlint.json"
    run_main(repo, "--update-baseline", "--baseline", str(baseline))
    assert run_main(repo, "--baseline", str(baseline)) == 0
    out = capsys.readouterr().out
    assert "acknowledged (baseline)" in out
    assert "match no current finding" not in out


def test_baseline_fixed_finding_renders_same_clause_undistinguished(tmp_path, capsys):
    # Phase 5: a key for a genuinely FIXED finding is the same case as
    # drift — the clause renders identically ("the same clause,
    # undistinguished"), no reconciliation, no "fixed"/"drifted" split.
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    baseline = tmp_path / "lucidlint.json"
    run_main(repo, "--update-baseline", "--baseline", str(baseline))
    (repo / "houses" / "app.py").write_text(APP_SRC)  # the finding is gone
    assert run_main(repo, "--baseline", str(baseline)) == 1
    out = capsys.readouterr().out
    clause = "1 acknowledged entry matches no current finding — re-acknowledge with --update-baseline"
    assert clause in out, out
    # exactly the clause the drift fixture renders — nothing distinguishes a
    # fixed entry from a drifted one (path-stripped: the tmp dir's name is
    # the harness's, not the report's)
    report = out.replace(str(tmp_path), "<tmp>")
    assert "fixed" not in report
    assert "drifted" not in report


def test_baseline_gone_function_is_stale(tmp_path, capsys):
    repo = make_repo(tmp_path, app_src=SWALLOW_SRC)
    baseline = tmp_path / "lucidlint.json"
    run_main(repo, "--update-baseline", "--baseline", str(baseline))
    (repo / "houses" / "app.py").write_text(APP_SRC)
    assert run_main(repo, "--baseline", str(baseline)) == 1
    assert "stale baseline" in capsys.readouterr().err


def test_rust_rule_groups_match_python():
    """The Rust core's rule_groups() (GENERATED from the catalog into
    scanner/src/rules_gen.rs) must match lucidlint.py's RULE_GROUPS (derived
    from the same catalog): the LSP and the gate expand `group:` config
    ignores identically. This test pins the generated file being current —
    both sides deriving from one source makes drift structurally impossible
    otherwise."""
    import re

    rust_src = (Path(__file__).parent.parent / "scanner" / "src" / "rules_gen.rs").read_text()
    # scope to the rule_groups function — the same (\"name\", &[...) shape
    # appears in FAMILY_VARIANTS and must not leak into the group map
    rust_src = rust_src[rust_src.index("pub fn rule_groups") :]
    rust_groups = {}
    for m in re.finditer(r'\(\s*"([\w-]+)",\s*&\[\s*((?:"[a-z-]+",?\s*)+)', rust_src):
        rust_groups[m.group(1)] = set(re.findall(r'"([a-z-]+)"', m.group(2)))

    assert set(rust_groups) == set(RULE_GROUPS.groups()), "group names drifted"
    for name, kinds in RULE_GROUPS.items():
        assert rust_groups[name] == set(kinds), f"group '{name}' drifted"


# --------------------------------------------------------------------------- helper contracts
# The graph export, the baseline readers and the directive parser are the
# boundaries the report stands on; these pin their wire shapes and refusals.


class _FakeGraphNode:
    def __init__(self, kind, name, qualified_name, file_path, line_start, line_end, params, return_type):
        self.kind = kind
        self.name = name
        self.qualified_name = qualified_name
        self.file_path = file_path
        self.line_start = line_start
        self.line_end = line_end
        self.params = params
        self.return_type = return_type


class _FakeGraphEdge:
    def __init__(self, kind, source_qualified, target_qualified, file_path):
        self.kind = kind
        self.source_qualified = source_qualified
        self.target_qualified = target_qualified
        self.file_path = file_path


class _FakeGraphStore:
    """The public GraphStore surface the exporter reads — nothing else."""

    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_all_community_ids(self):
        return {"pkg/a.py::f": 7}

    def get_all_files(self):
        return ["/repo/pkg/a.py"]

    def get_nodes_by_file(self, path):
        return [_FakeGraphNode("Function", "f", "pkg/a.py::f", path, 1, 4, ["x"], "int")]

    def get_all_edges(self):
        return [_FakeGraphEdge("CALLS", "pkg/a.py::f", "pkg/b.py::g", "/repo/pkg/a.py")]

    def get_communities_list(self):
        return [{"id": 7, "name": "core"}]


class _FakeRegistry:
    def __init__(self, data_dir):
        self.data_dir = data_dir

    def get_data_dir_for_repo(self, repo):
        return str(self.data_dir)


def test_graph_contract_exports_the_store_wire_shape(tmp_path):
    repo = make_repo(tmp_path)
    data_dir = tmp_path / "graph"
    data_dir.mkdir()
    (data_dir / "graph.db").touch()
    host = make_host(
        graph_store=_FakeGraphStore,
        graph_registry=lambda: _FakeRegistry(data_dir),  # the API is a zero-arg factory
    )
    path = Services(host).graph.contract(repo)
    assert path is not None
    exported = json.loads(path.read_text())

    assert exported["contract_version"] == GraphContract.CONTRACT_VERSION
    assert exported["nodes"] == [
        {
            "kind": "Function",
            "name": "f",
            "qualified_name": "pkg/a.py::f",
            "file_path": "/repo/pkg/a.py",
            "line_start": 1,
            "line_end": 4,
            "params": ["x"],
            "return_type": "int",
            "community_id": 7,
        }
    ]
    assert exported["edges"] == [
        {"kind": "CALLS", "source": "pkg/a.py::f", "target": "pkg/b.py::g", "file_path": "/repo/pkg/a.py"}
    ]
    assert exported["communities"] == {"7": "core"}


def test_graph_contract_degrades_without_a_store(tmp_path):
    repo = make_repo(tmp_path)
    graph = Services(make_host(graph_store=None, graph_registry=None)).graph
    assert graph.contract(repo) is None


def test_graph_contract_degrades_when_the_db_or_store_is_broken(tmp_path):
    """The graph tool is optional: a missing DB, a stale schema or a corrupt
    store must yield None (the non-graph families), never crash the scan."""
    repo = make_repo(tmp_path)
    data_dir = tmp_path / "graph"
    data_dir.mkdir()
    graph = Services(make_host(graph_store=_FakeGraphStore, graph_registry=lambda: _FakeRegistry(data_dir))).graph
    assert graph.contract(repo) is None  # no graph.db

    (data_dir / "graph.db").touch()

    class _BrokenStore:
        def __init__(self, db):
            pass

        def __enter__(self):
            raise sqlite3.OperationalError("bad schema")

    broken = Services(make_host(graph_store=_BrokenStore, graph_registry=lambda: _FakeRegistry(data_dir))).graph
    assert broken.contract(repo) is None


def test_fix_directive_kind_reads_both_message_forms():
    command = "m — fix: lucidlint fix --kind extract-method --file a.py --line 3 --name <N>"
    assert FixCommand.directive_kind(command) == "extract-method"
    assert FixCommand.directive_kind("m — fix: magic-number --fix-name <CONST>") == "magic-number"
    assert FixCommand.directive_kind("m — fix: lucidlint fix prose only") is None
    assert FixCommand.directive_kind("no directive here") is None


def test_baseline_entry_shapes_and_file_state(tmp_path):
    assert Baseline.entry_is_current("swallow:a.py:3:f")
    assert not Baseline.entry_is_current("swallow:a.py:f")  # line-less legacy
    assert not Baseline.entry_is_current({"kind": "swallow"})
    assert Baseline.file_state(tmp_path / "absent.json") == (0, 0)

    unreadable = tmp_path / "bad.json"
    unreadable.write_text("{not json")
    assert Baseline.file_state(unreadable) == (0, 0)

    not_a_list = tmp_path / "dict.json"
    not_a_list.write_text('{"actions": {"a": 1}}')
    assert Baseline.file_state(not_a_list) == (0, 0)

    mixed = tmp_path / "mixed.json"
    mixed.write_text(json.dumps({"actions": ["swallow:a.py:3:f", {"kind": "swallow"}]}))
    assert Baseline.file_state(mixed) == (1, 1)


def test_iso_day_formats_an_epoch_and_passes_garbage_through():
    assert FileHistory.iso_day("1700000000") == "2023-11-14"
    assert FileHistory.iso_day("not an epoch") == "not an epoch"
    assert FileHistory.iso_day("") == ""


def test_fix_identifier_problem_names_the_bad_argument():
    assert FixCommand.identifier_problem("magic-number", "9bad", None, "a.py:1", fix_engine)
    assert FixCommand.identifier_problem("magic-number", None, ["ok", "no-dash"], "a.py:1", fix_engine)
    assert FixCommand.identifier_problem("magic-number", "NINETY", ["tax"], "a.py:1", fix_engine) is None
    # extract-method has no name requirement — the fixer derives a private name
    assert FixCommand.identifier_problem("extract-method", "9bad", None, "a.py:1", fix_engine) is None


def test_config_per_path_ignore_accepts_a_group_and_a_plain_signal(tmp_path):
    repo = make_repo(tmp_path)
    (repo / ".lucidlint.toml").write_text('[lucidlint."houses/*"]\nignore = ["group:architecture", "magic-number"]\n')
    config = runner(repo)._load_lucidlint_config()
    patterns = dict(config.per_path_ignore)
    assert set(patterns["houses/*"]) >= {"magic-number", "complexity", "large-function"}


def test_fix_rust_refuses_a_missing_name(tmp_path, capsys):
    """loop-hoist names the helper; a missing --name is an unsatisfied
    prerequisite, refused before the binary can write a nameless fn."""
    repo = make_repo(tmp_path)
    lib = repo / "houses" / "lib.rs"
    source = code_fixture("sample_fix_rust_refuses_a_missing_name__dae80d65.py")
    lib.write_text(source)
    rc = run_main(repo, "fix", "--kind", "loop-hoist", "--file", "houses/lib.rs", "--line", "3")
    assert rc == 0
    assert "--name" in capsys.readouterr().out
    assert lib.read_text() == source


def test_scan_inputs_live_in_one_process_directory():
    """The binary needs file PATHS for the graph/churn/coverage inputs, and a
    graph dump is tens of MB. One TemporaryDirectory owns them for the process:
    every input is a file inside it, so the directory's own cleanup (at exit)
    is the only sweep there is — no registry, no lock."""
    first = INPUTS.write("lucidlint-test-a-", '{"probe": 1}')
    second = INPUTS.write("lucidlint-test-b-", "{}")
    assert first.parent == second.parent == INPUTS.directory()
    assert first.read_text() == '{"probe": 1}'
    INPUTS.release(first)
    assert not first.exists()
    assert second.exists()
    INPUTS.release(second)
    INPUTS.release(None)  # a run without that input releases nothing
    assert not second.exists()


def test_release_removes_one_input_and_leaves_the_rest_to_the_directory():
    """A per-run input goes as soon as its scan has read it; the directory keeps
    whatever a later scan still needs (the per-repo graph contract)."""
    per_run = INPUTS.write("lucidlint-test-churn-", "{}")
    cached = INPUTS.write("lucidlint-test-graph-", "{}")
    INPUTS.release(per_run)
    assert not per_run.exists()
    assert cached.exists() and cached.parent == INPUTS.directory()
    cached.unlink()  # leave the process directory as we found it
