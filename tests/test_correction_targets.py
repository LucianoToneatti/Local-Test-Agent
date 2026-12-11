"""Tests de los adaptadores JS/Java del autocorrector y de la protección de oráculos (HU-19)."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from agent.autocorrector import (
    REASON_BUG_AFTER_FIX,
    REASON_EXHAUSTED,
    REASON_ORACLE_CHANGED,
    _correct_test,
)
from agent.correction_targets import JavaTarget, JsTarget, _js_regex_escape


JS_FILE = """\
const { esBisiesto } = require('../src/calendario');

describe('esBisiesto', () => {
  test('2000 es bisiesto', () => {
    expect(esBisiesto(2000)).toBeTruthy();
  });

  test('1900 no es bisiesto', () => {
    expect(esBisiesto(1900)).toBeFalsy();
  });
});
"""

JAVA_FILE = """\
package demo;

import static org.junit.jupiter.api.Assertions.*;
import org.junit.jupiter.api.Test;

class CalendarioTest {
    @Test
    void esBisiesto2000() {
        assertTrue(Calendario.esBisiesto(2000));
    }

    @Test
    void factorialDeCinco() {
        assertEquals(120, Calendario.factorial(5));
    }
}
"""


@pytest.fixture
def js_file(tmp_path):
    f = tmp_path / "calendario.test.js"
    f.write_text(JS_FILE)
    return f


@pytest.fixture
def java_file(tmp_path):
    d = tmp_path / "tests_generados" / "unit" / "src" / "test" / "java" / "demo"
    d.mkdir(parents=True)
    f = d / "CalendarioTest.java"
    f.write_text(JAVA_FILE)
    return f


# ---------------------------------------------------------------------------
# JsTarget
# ---------------------------------------------------------------------------

def test_js_from_result_parses_id(js_file):
    t = JsTarget.from_result(f"{js_file}::esBisiesto > 2000 es bisiesto [1]", {})
    assert t.titles == ["esBisiesto", "2000 es bisiesto"] and t.occurrence == 1
    assert "esBisiesto(2000)" in t.read_block()


def test_js_from_result_missing_file():
    assert JsTarget.from_result("no/existe.test.js::a", {}) is None


def test_js_clean_keeps_only_block_and_title(js_file):
    t = JsTarget(js_file, ["esBisiesto", "2000 es bisiesto"])
    raw = ("```javascript\nconst x = require('y');\n"
           "test('otro titulo', () => {\n  expect(esBisiesto(2000)).toBe(true);\n});\n```")
    cleaned = t.clean(raw)
    assert cleaned.startswith("test('2000 es bisiesto'")
    assert "require" not in cleaned


def test_js_syntax_ok(js_file):
    t = JsTarget(js_file, ["esBisiesto", "2000 es bisiesto"])
    assert t.syntax_ok("test('a', () => { expect(1).toBe(1); });")
    assert not t.syntax_ok("const a = 1;")  # no hay bloque test()


def test_js_replace_block_only_touches_target(js_file):
    t = JsTarget(js_file, ["esBisiesto", "2000 es bisiesto"])
    t.replace_block("test('2000 es bisiesto', () => {\n  const r = esBisiesto(2000);\n  expect(r).toBeTruthy();\n});")
    src = js_file.read_text()
    assert "    const r = esBisiesto(2000);" in src      # re-indentado dentro del describe
    assert "expect(esBisiesto(1900)).toBeFalsy();" in src
    assert src.count("test(") == 2


def test_js_rerun_uses_jest_with_title_pattern(js_file):
    (js_file.parent / "jest.config.js").write_text("module.exports = {};")
    t = JsTarget(js_file, ["esBisiesto", "2000 es bisiesto"])
    fake = MagicMock(stdout="{}", stderr="", returncode=0)
    parsed = {"x": {"status": "passed", "js_titles": ["esBisiesto", "2000 es bisiesto"], "js_occurrence": 1}}
    with patch("agent.correction_targets.subprocess.run", return_value=fake) as run, \
         patch("agent.correction_targets._parse_jest_output", return_value=parsed):
        assert t.rerun() == ("passed", None)
    cmd = run.call_args.args[0]
    assert cmd[:2] == ["npx", "jest"] and cmd[-1] == "^esBisiesto 2000 es bisiesto$"
    assert run.call_args.kwargs["cwd"] == str(js_file.parent.resolve())


def test_js_regex_escape():
    assert _js_regex_escape("f(x) [1]") == r"f\(x\) \[1\]"


# ---------------------------------------------------------------------------
# JavaTarget
# ---------------------------------------------------------------------------

def test_java_from_result_finds_suite(java_file, tmp_path):
    t = JavaTarget.from_result("demo.CalendarioTest::factorialDeCinco", {},
                               tests_root=tmp_path / "tests_generados")
    assert t.file == java_file and t.method == "factorialDeCinco"
    assert "assertEquals(120" in t.read_block()


def test_java_from_result_missing(tmp_path):
    assert JavaTarget.from_result("demo.NoExisteTest::m", {}, tests_root=tmp_path) is None


def test_java_clean_renames_method(java_file):
    t = JavaTarget(java_file, "demo.CalendarioTest", "factorialDeCinco")
    raw = "```java\n@Test\nvoid otroNombre() {\n    long r = Calendario.factorial(5);\n    assertEquals(120, r);\n}\n```"
    cleaned = t.clean(raw)
    assert "void factorialDeCinco()" in cleaned and cleaned.startswith("@Test")
    assert t.syntax_ok(cleaned)


def test_java_replace_block_keeps_other_methods(java_file):
    t = JavaTarget(java_file, "demo.CalendarioTest", "factorialDeCinco")
    t.replace_block("@Test\nvoid factorialDeCinco() {\n    assertEquals(120, (long) Calendario.factorial(5));\n}")
    src = java_file.read_text()
    assert "        assertEquals(120, (long) Calendario.factorial(5));" in src
    assert "assertTrue(Calendario.esBisiesto(2000));" in src


def test_java_rerun_builds_maven_command(java_file, tmp_path):
    (tmp_path / "tests_generados" / "unit" / "pom.xml").write_text("<project/>")
    t = JavaTarget(java_file, "demo.CalendarioTest", "factorialDeCinco")
    fake = MagicMock(stdout="[ERROR] CalendarioTest.java:[14,9] cannot find symbol\n", stderr="")
    with patch("agent.correction_targets.subprocess.run", return_value=fake) as run, \
         patch("agent.correction_targets._parse_surefire_reports", return_value={}):
        status, tb = t.rerun()
    assert status == "error" and "cannot find symbol" in tb
    cmd = run.call_args.args[0]
    assert "-Dtest=CalendarioTest#factorialDeCinco" in cmd and "-Djacoco.skip=true" in cmd


# ---------------------------------------------------------------------------
# Protección de oráculos con un LLM simulado que da vuelta la aserción
# ---------------------------------------------------------------------------

def _client(*responses):
    c = MagicMock()
    c.generate.side_effect = list(responses)
    return c


def _assert_oracle_guard(result, original_text, path, run):
    assert result["status"] == "posible_bug"
    assert result["reason"] == REASON_ORACLE_CHANGED
    assert len(result["attempts"]) == 1              # corte al primer intento
    assert result["original_assertion"] and result["proposed_assertion"]
    assert path.read_text() == original_text          # archivo intacto
    run.assert_not_called()                           # no se re-ejecutó nada


def test_guard_python_flipped_truthiness(tmp_path):
    f = tmp_path / "test_cal.py"
    original = "def test_bisiesto():\n    assert es_bisiesto(2000)\n"
    f.write_text(original)
    client = _client("def test_bisiesto():\n    assert not es_bisiesto(2000)\n")
    with patch("agent.autocorrector.subprocess.run") as run:
        r = _correct_test(client, f"{f}::test_bisiesto",
                          {"status": "failed", "traceback": "assert False"}, str(tmp_path))
    _assert_oracle_guard(r, original, f, run)
    assert "not es_bisiesto(2000)" in r["proposed_assertion"]


def test_guard_js_flipped_truthiness(js_file, tmp_path):
    client = _client("test('2000 es bisiesto', () => {\n  expect(esBisiesto(2000)).toBeFalsy();\n});")
    info = {"status": "failed", "traceback": "Expected: truthy\nReceived: false",
            "js_file": str(js_file), "js_titles": ["esBisiesto", "2000 es bisiesto"]}
    with patch.object(JsTarget, "rerun") as run:
        r = _correct_test(client, f"{js_file}::esBisiesto > 2000 es bisiesto", info, str(tmp_path))
    _assert_oracle_guard(r, JS_FILE, js_file, run)
    assert "toBeFalsy" in r["proposed_assertion"]


def test_guard_java_flipped_truthiness(java_file, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    client = _client("@Test\nvoid esBisiesto2000() {\n    assertFalse(Calendario.esBisiesto(2000));\n}")
    with patch.object(JavaTarget, "rerun") as run:
        r = _correct_test(client, "demo.CalendarioTest::esBisiesto2000",
                          {"status": "failed", "traceback": "expected: <true> but was: <false>"},
                          str(tmp_path))
    _assert_oracle_guard(r, JAVA_FILE, java_file, run)
    assert "assertFalse" in r["proposed_assertion"]


def test_guard_after_failed_attempt_restores_original(java_file, tmp_path, monkeypatch):
    """1.er intento legítimo pero sigue con un error corregible; el 2.º cambia el esperado -> se restaura el original."""
    monkeypatch.chdir(tmp_path)
    client = _client(
        "@Test\nvoid factorialDeCinco() {\n    long r = Calendario.factorial(5);\n    assertEquals(120, r);\n}",
        "@Test\nvoid factorialDeCinco() {\n    assertEquals(24, Calendario.factorial(5));\n}",
    )
    npe = "java.lang.NullPointerException: Cannot invoke \"Object.toString()\""
    with patch.object(JavaTarget, "rerun", return_value=("error", npe)) as rerun:
        r = _correct_test(client, "demo.CalendarioTest::factorialDeCinco",
                          {"status": "error", "traceback": "java.lang.NullPointerException"},
                          str(tmp_path))
    assert r["status"] == "posible_bug" and r["reason"] == REASON_ORACLE_CHANGED
    assert len(r["attempts"]) == 2 and rerun.call_count == 1
    assert java_file.read_text() == JAVA_FILE
    # El 2.º prompt recibió el traceback de la re-ejecución
    assert r["attempts"][1]["traceback"] == npe
    assert npe in client.generate.call_args_list[1].args[0]


def test_value_mismatch_after_fix_stops_and_keeps_fix(java_file, tmp_path, monkeypatch):
    """La corrección arregla el NPE y el test pasa a fallar por valor: posible bug, se conserva la corrección."""
    monkeypatch.chdir(tmp_path)
    fix = "@Test\nvoid factorialDeCinco() {\n    long r = Calendario.factorial(5);\n    assertEquals(120, r);\n}"
    client = _client(fix)
    with patch.object(JavaTarget, "rerun", return_value=("failed", "expected: <120> but was: <24>")):
        r = _correct_test(client, "demo.CalendarioTest::factorialDeCinco",
                          {"status": "error", "traceback": "java.lang.NullPointerException"},
                          str(tmp_path))
    assert r["status"] == "posible_bug" and r["reason"] == REASON_BUG_AFTER_FIX
    assert (r["expected"], r["actual"]) == ("120", "24")
    assert len(r["attempts"]) == 1 and client.generate.call_count == 1
    assert "long r = Calendario.factorial(5);" in java_file.read_text()


def test_exhausted_attempts_restore_original(js_file, tmp_path):
    fix = "test('2000 es bisiesto', () => {\n  const r = esBisiesto(2000);\n  expect(r).toBeTruthy();\n});"
    client = _client(fix, fix, fix)
    info = {"status": "failed", "traceback": "ReferenceError: x is not defined",
            "js_file": str(js_file), "js_titles": ["esBisiesto", "2000 es bisiesto"]}
    with patch.object(JsTarget, "rerun", return_value=("failed", "ReferenceError: y")):
        r = _correct_test(client, f"{js_file}::esBisiesto > 2000 es bisiesto", info, str(tmp_path))
    assert r["status"] == "sin_resolver" and r["reason"] == REASON_EXHAUSTED
    assert len(r["attempts"]) == 3
    assert js_file.read_text() == JS_FILE


def test_legit_js_correction_passes(js_file, tmp_path):
    fix = "test('2000 es bisiesto', () => {\n  const r = esBisiesto(2000);\n  expect(r).toBeTruthy();\n});"
    info = {"status": "failed", "traceback": "ReferenceError: x is not defined",
            "js_file": str(js_file), "js_titles": ["esBisiesto", "2000 es bisiesto"]}
    with patch.object(JsTarget, "rerun", return_value=("passed", None)):
        r = _correct_test(_client(fix), f"{js_file}::esBisiesto > 2000 es bisiesto", info, str(tmp_path))
    assert r["status"] == "passed"
    assert "const r = esBisiesto(2000);" in js_file.read_text()
