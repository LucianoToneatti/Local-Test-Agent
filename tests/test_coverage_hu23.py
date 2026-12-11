"""HU-23: cobertura total unida (unit + integración) y cobertura solo de aprobados."""

from pathlib import Path
from unittest.mock import MagicMock, patch

from agent import test_runner as tr


def _jacoco(root: Path, lines: dict):
    d = root / "target" / "site" / "jacoco"
    d.mkdir(parents=True)
    body = "".join(f'<line nr="{nr}" mi="{0 if c else 1}" ci="{1 if c else 0}" mb="0" cb="0"/>'
                   for nr, c in lines.items())
    (d / "jacoco.xml").write_text(
        f'<report name="x"><package name="p"><sourcefile name="A.java">{body}</sourcefile></package>'
        '<counter type="LINE" missed="9" covered="1"/></report>')


def test_jacoco_union_counts_a_line_if_any_project_covers_it(tmp_path):
    unit, integ = tmp_path / "unit", tmp_path / "integration"
    _jacoco(unit, {1: True, 2: False, 3: False, 4: False})
    _jacoco(integ, {1: False, 2: True, 3: False, 4: False})
    assert tr._jacoco_union([unit, integ]) == 50.0
    assert tr._jacoco_union([unit]) == 25.0
    assert tr._jacoco_union([tmp_path / "nada"]) is None


def test_clean_jacoco_removes_stale_report(tmp_path):
    _jacoco(tmp_path, {1: True})
    (tmp_path / "target" / "jacoco.exec").write_text("x")
    tr._clean_jacoco(tmp_path)
    assert tr._jacoco_union([tmp_path]) is None
    assert not (tmp_path / "target" / "jacoco.exec").exists()


def test_parse_jest_coverage_never_reads_parent_dirs(tmp_path):
    # Regresión: antes se leía también ../../coverage (la raíz del agente), que podía ser vieja
    old = tmp_path / "coverage"
    old.mkdir()
    (old / "coverage-summary.json").write_text('{"total": {"lines": {"pct": 99}}}')
    cwd = tmp_path / "a" / "b"
    cwd.mkdir(parents=True)
    assert tr._parse_jest_coverage(cwd) is None


def test_write_jest_config_single_config_with_common_root(tmp_path):
    tests_root = tmp_path / "agente" / "tests_generados"
    repo = tmp_path / "repos" / "mi_repo"
    repo.mkdir(parents=True)
    path = tr.write_jest_config(repo, tests_root)
    text = path.read_text()
    assert path == tests_root / "jest.config.js"
    assert f'rootDir: "{tmp_path.resolve()}"' in text
    assert f'roots: ["{tests_root.resolve()}", "{repo.resolve()}"]' in text
    assert 'testMatch: ["<rootDir>/agente/tests_generados/**/*.test.{js,ts}"]' in text
    assert 'collectCoverageFrom: ["repos/mi_repo/**/*.{js,ts}", \'!**/node_modules/**\'' in text
    assert f'coverageDirectory: "{(tests_root / "coverage").resolve()}"' in text


def _run_mock():
    return patch("agent.test_runner.subprocess.run", return_value=MagicMock(stdout="", stderr=""))


def test_coverage_of_passed_pytest_runs_only_passed_ids(tmp_path):
    final = {"tests_generados/unit/test_a.py::test_ok": {"status": "passed"},
             "tests_generados/unit/test_a.py::test_bug": {"status": "posible_bug"}}
    with _run_mock() as run, patch("agent.test_runner._parse_coverage", return_value=40.0):
        pct, warnings = tr.coverage_of_passed(final, str(tmp_path), str(tmp_path))
    assert pct == 40.0 and warnings == []
    cmd = run.call_args.args[0]
    assert "tests_generados/unit/test_a.py::test_ok" in cmd
    assert "tests_generados/unit/test_a.py::test_bug" not in cmd
    assert run.call_args.kwargs["env"]["COVERAGE_FILE"].endswith(".coverage_aprobados")


def test_coverage_of_passed_zero_when_nothing_passed(tmp_path):
    final = {"tests_generados/unit/test_a.py::test_bug": {"status": "posible_bug"}}
    with _run_mock() as run:
        pct, _ = tr.coverage_of_passed(final, str(tmp_path), str(tmp_path))
    assert pct == 0.0
    run.assert_not_called()


def test_coverage_of_passed_jest_alternation_and_clash_warning(tmp_path):
    (tmp_path / "jest.config.js").write_text("module.exports = {};")
    f = "tests_generados/unit/m.test.js"
    final = {
        f"{f}::f > caso (1)": {"status": "passed", "js_file": f, "js_titles": ["f", "caso (1)"]},
        f"{f}::g": {"status": "passed", "js_file": f, "js_titles": ["g"]},
        f"{f}::g [2]": {"status": "posible_bug", "js_file": f, "js_titles": ["g"], "js_occurrence": 2},
        f"{f}::h": {"status": "sin_resolver", "js_file": f, "js_titles": ["h"]},
    }
    with _run_mock() as run, patch("agent.test_runner._parse_jest_coverage", return_value=70.0):
        pct, warnings = tr.coverage_of_passed(final, "", str(tmp_path))
    assert pct == 70.0
    cmd = run.call_args.args[0]
    assert cmd[cmd.index("-t") + 1] == r"^(f caso \(1\)|g)$"
    assert run.call_args.kwargs["cwd"] == str(tmp_path)
    assert len(warnings) == 1 and "1 nombre(s)" in warnings[0] and "g" in warnings[0]


def test_coverage_of_passed_maven_selector_per_project(tmp_path):
    unit = tmp_path / "unit"
    (unit / "src" / "test" / "java").mkdir(parents=True)
    (unit / "pom.xml").write_text("<project/>")
    (unit / "src" / "test" / "java" / "CalcTest.java").write_text("class CalcTest {}")
    final = {"CalcTest::a": {"status": "passed"}, "CalcTest::b": {"status": "passed"},
             "CalcTest::c": {"status": "posible_bug"}}
    with _run_mock() as run, patch("agent.test_runner.shutil.which", return_value="/usr/bin/mvn"), \
         patch("agent.test_runner._jacoco_union", return_value=33.0):
        pct, _ = tr.coverage_of_passed(final, "", str(tmp_path))
    assert pct == 33.0
    test_cmd = run.call_args_list[0].args[0]
    assert "-Dtest=CalcTest#a+b" in test_cmd
