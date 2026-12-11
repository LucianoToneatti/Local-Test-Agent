import pathlib

import pytest

import agent.report_generator as rg
from agent.report_generator import _last_traceback_line


@pytest.fixture(autouse=True)
def _isolated_reports_dir(tmp_path, monkeypatch):
    """Ningún test escribe en reportes/ ni en reporte.md reales del agente."""
    monkeypatch.setattr(rg, "_REPORTS_DIR", tmp_path / "reportes")
    monkeypatch.setattr(rg, "_OUTPUT_PATH", tmp_path / "reporte.md")


# ---------------------------------------------------------------------------
# Tests de _last_traceback_line
# ---------------------------------------------------------------------------

def test_last_traceback_line_none():
    assert _last_traceback_line(None) == "sin mensaje de error"


def test_last_traceback_line_empty_string():
    assert _last_traceback_line("") == "sin mensaje de error"


def test_last_traceback_line_whitespace_only():
    assert _last_traceback_line("   \n  ") == "sin mensaje de error"


def test_last_traceback_line_single_line():
    assert _last_traceback_line("AssertionError: assert 1 == 2") == "AssertionError: assert 1 == 2"


def test_last_traceback_line_multiline():
    tb = (
        "Traceback (most recent call last):\n"
        "  File 'test_calc.py', line 5, in test_div\n"
        "    result = 1 / 0\n"
        "ZeroDivisionError: division by zero"
    )
    assert _last_traceback_line(tb) == "ZeroDivisionError: division by zero"


def test_last_traceback_line_trailing_newlines():
    tb = "AssertionError: assert 0 == 1\n\n\n"
    assert _last_traceback_line(tb) == "AssertionError: assert 0 == 1"


# ---------------------------------------------------------------------------
# Tests de generate() — usando monkeypatch para redirigir _OUTPUT_PATH
# ---------------------------------------------------------------------------

def test_generate_creates_reporte_md(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    rg.generate({}, "myrepo", 5.0)
    assert output_file.exists()


def test_generate_header_contains_repo_name(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    rg.generate({}, "myrepo", 5.0)
    content = output_file.read_text()
    assert "# Reporte de tests — myrepo" in content


def test_generate_elapsed_formatted_one_decimal(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    rg.generate({}, "myrepo", 47.3)
    content = output_file.read_text()
    assert "**Tiempo total:** 47.3s" in content


def test_generate_elapsed_rounds_correctly(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    rg.generate({}, "myrepo", 47.0)
    content = output_file.read_text()
    assert "47.0s" in content


def test_generate_summary_table_counts(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    results = {
        "t1": {"status": "passed", "traceback": None},
        "t2": {"status": "passed", "traceback": None},
        "t3": {"status": "failed", "traceback": "AssertionError"},
        "t4": {"status": "sin_resolver", "traceback": None, "attempts": [1, 2, 3]},
    }
    rg.generate(results, "myrepo", 10.0)
    content = output_file.read_text()
    assert "| Passed | 2 |" in content
    assert "| Failed | 1 |" in content
    assert "| Sin resolver | 1 |" in content
    assert "**Total:** 4 tests" in content


def test_generate_no_failed_section_when_empty(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    results = {
        "t1": {"status": "passed", "traceback": None},
    }
    rg.generate(results, "myrepo", 1.0)
    content = output_file.read_text()
    assert "## Tests fallidos" not in content


def test_generate_no_unresolved_section_when_empty(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    results = {
        "t1": {"status": "passed", "traceback": None},
    }
    rg.generate(results, "myrepo", 1.0)
    content = output_file.read_text()
    assert "## Tests sin resolver" not in content


def test_generate_failed_section_shows_test_id(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    results = {
        "tests/test_calc.py::test_suma": {"status": "failed", "traceback": "AssertionError"},
    }
    rg.generate(results, "myrepo", 1.0)
    content = output_file.read_text()
    assert "`tests/test_calc.py::test_suma`" in content


def test_generate_failed_section_shows_last_traceback_line(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    tb = (
        "Traceback (most recent call last):\n"
        "  File 'test_calc.py', line 5\n"
        "ZeroDivisionError: division by zero"
    )
    results = {
        "tests/test_calc.py::test_div": {"status": "failed", "traceback": tb},
    }
    rg.generate(results, "myrepo", 1.0)
    content = output_file.read_text()
    assert "`ZeroDivisionError: division by zero`" in content


def test_generate_unresolved_section_shows_attempt_count(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    results = {
        "tests/test_calc.py::test_raiz": {
            "status": "sin_resolver",
            "traceback": None,
            "attempts": [{"traceback": None, "generated_code": "a"}, {"traceback": None, "generated_code": "b"}, {"traceback": None, "generated_code": "c"}],
        },
    }
    rg.generate(results, "myrepo", 1.0)
    content = output_file.read_text()
    assert "Motivo: intentos agotados — intentos con el LLM: 3" in content


def test_generate_passed_not_listed_individually(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    results = {
        "tests/test_calc.py::test_suma": {"status": "passed", "traceback": None},
    }
    rg.generate(results, "myrepo", 1.0)
    content = output_file.read_text()
    # El test_id no debe aparecer en el cuerpo del reporte (solo cuenta en la tabla)
    assert "tests/test_calc.py::test_suma" not in content


def test_generate_empty_results(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    rg.generate({}, "myrepo", 0.0)
    content = output_file.read_text()
    assert output_file.exists()
    assert "**Total:** 0 tests" in content


def test_generate_unresolved_section_shows_traceback_from_attempts(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    tb = (
        "Traceback (most recent call last):\n"
        "  File 'test_calc.py', line 8\n"
        "AssertionError: expected 4 got 5"
    )
    results = {
        "tests/test_calc.py::test_raiz": {
            "status": "sin_resolver",
            "traceback": None,
            "attempts": [{"traceback": tb, "generated_code": "a"}],
        },
    }
    rg.generate(results, "myrepo", 1.0)
    content = output_file.read_text()
    assert "`AssertionError: expected 4 got 5`" in content


def test_generate_error_status_counts_as_failed(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    results = {
        "tests/test_calc.py::test_suma": {"status": "error", "traceback": "ImportError: no module"},
    }
    rg.generate(results, "myrepo", 1.0)
    content = output_file.read_text()
    assert "| Failed | 1 |" in content
    assert "## Tests fallidos" in content


# ---------------------------------------------------------------------------
# Tests de coverage_pct en generate()
# ---------------------------------------------------------------------------

def test_generate_coverage_shown_when_provided(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    rg.generate({}, "myrepo", 5.0, coverage_pct=78.0)
    content = output_file.read_text()
    assert "**Cobertura total (unit + integración, todos los tests generados):** 78%" in content
    assert "**Cobertura solo con tests aprobados:** N/A" in content


def test_generate_coverage_na_when_none(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    rg.generate({}, "myrepo", 5.0, coverage_pct=None)
    content = output_file.read_text()
    assert "N/A" in content


def test_generate_coverage_in_summary_table(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    rg.generate({}, "myrepo", 5.0, coverage_pct=65.0)
    content = output_file.read_text()
    assert "| Cobertura total | 65% |" in content


def test_generate_coverage_default_is_na(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    rg.generate({}, "myrepo", 5.0)
    content = output_file.read_text()
    assert "| Cobertura total | N/A |" in content
    assert "| Cobertura (aprobados) | N/A |" in content


# ---------------------------------------------------------------------------
# Tests de posible_bug en generate()
# ---------------------------------------------------------------------------

def test_generate_possible_bug_row_in_table(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    results = {
        "t1": {"status": "posible_bug", "traceback": "AssertionError: assert 4 == 5",
               "expected": "4", "actual": "5"},
    }
    rg.generate(results, "myrepo", 1.0)
    content = output_file.read_text()
    assert "| Posible bug | 1 |" in content


def test_generate_possible_bug_section_heading(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    results = {
        "tests/test_calc.py::test_suma": {
            "status": "posible_bug", "traceback": "AssertionError: assert 4 == 5",
            "expected": "4", "actual": "5",
        },
    }
    rg.generate(results, "myrepo", 1.0)
    content = output_file.read_text()
    assert "## Posible bug detectado" in content


def test_generate_possible_bug_shows_expected_actual(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    results = {
        "tests/test_calc.py::test_suma": {
            "status": "posible_bug", "traceback": "AssertionError: assert 4 == 5",
            "expected": "4", "actual": "5",
        },
    }
    rg.generate(results, "myrepo", 1.0)
    content = output_file.read_text()
    assert "Esperado: `4`" in content
    assert "Obtenido: `5`" in content


def test_generate_no_possible_bug_section_when_empty(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    results = {"t1": {"status": "passed", "traceback": None}}
    rg.generate(results, "myrepo", 1.0)
    content = output_file.read_text()
    assert "## Posible bug detectado" not in content


def test_generate_summary_counts_possible_bug(tmp_path, monkeypatch):
    output_file = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", output_file)
    results = {
        "t1": {"status": "passed", "traceback": None},
        "t2": {"status": "posible_bug", "traceback": "AssertionError: assert 4 == 5",
               "expected": "4", "actual": "5"},
        "t3": {"status": "sin_resolver", "traceback": None, "attempts": []},
    }
    rg.generate(results, "myrepo", 1.0)
    content = output_file.read_text()
    assert "| Passed | 1 |" in content
    assert "| Posible bug | 1 |" in content
    assert "| Sin resolver | 1 |" in content
    assert "**Total:** 3 tests" in content


# ---------------------------------------------------------------------------
# HU-21: reporte por corrida, modelo, motivos e intentos reales
# ---------------------------------------------------------------------------

import datetime  # noqa: E402

_NOW = datetime.datetime(2026, 12, 10, 21, 5, 9)


def test_generate_saves_timestamped_report_and_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(rg, "_OUTPUT_PATH", tmp_path / "reporte.md")
    path = rg.generate({}, "examples_js", 1.0, provider="groq", model="openai/gpt-oss-20b", now=_NOW)
    assert path == tmp_path / "reportes" / "2026-12-10_210509_examples_js_groq.md"
    assert path.read_text() == (tmp_path / "reporte.md").read_text()


def test_generate_does_not_overwrite_previous_reports(tmp_path, monkeypatch):
    monkeypatch.setattr(rg, "_OUTPUT_PATH", tmp_path / "reporte.md")
    p1 = rg.generate({}, "repo", 1.0, provider="local", now=_NOW)
    p2 = rg.generate({}, "repo", 2.0, provider="local", now=_NOW + datetime.timedelta(seconds=1))
    assert p1 != p2 and p1.exists() and p2.exists()


def test_report_filename_sanitizes_names():
    name = rg.report_filename(_NOW, "mi repo/raro", None)
    assert name == "2026-12-10_210509_mi-repo-raro_sin-proveedor.md"


def test_generate_header_shows_provider_model_and_num_ctx(tmp_path, monkeypatch):
    out = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", out)
    rg.generate({}, "repo", 1.0, provider="local", model="deepseek-coder:6.7b", num_ctx=8192, now=_NOW)
    assert "**Proveedor:** local — **Modelo:** deepseek-coder:6.7b — **num_ctx:** 8192" in out.read_text()


def test_generate_shows_initial_passed_and_corrected(tmp_path, monkeypatch):
    out = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", out)
    rg.generate({}, "repo", 1.0, initial_passed=10, corrected=3, now=_NOW)
    assert "**Aprobados antes de la autocorrección:** 10 — **corregidos por el autocorrector:** 3" in out.read_text()


@pytest.mark.parametrize("reason, n, label", [
    ("omitido_por_volumen", 0, "fuera del tope de autocorrección (no se intentó)"),
    ("import_error", 0, "error de import (no se intentó)"),
    ("intentos_agotados", 3, "intentos agotados"),
    ("no_localizable", 0, "no se pudo localizar el test en el archivo (no se intentó)"),
])
def test_generate_unresolved_shows_reason_and_real_attempts(tmp_path, monkeypatch, reason, n, label):
    out = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", out)
    attempts = [{"traceback": "E", "generated_code": "x"}] * n
    results = {"t::a": {"status": "sin_resolver", "traceback": "boom", "reason": reason, "attempts": attempts}}
    rg.generate(results, "repo", 1.0, now=_NOW)
    assert f"Motivo: {label} — intentos con el LLM: {n}" in out.read_text()


def test_generate_lists_discarded_files(tmp_path, monkeypatch):
    out = tmp_path / "reporte.md"
    monkeypatch.setattr(rg, "_OUTPUT_PATH", out)
    rg.generate({}, "repo", 1.0, discarded_files=[{"file": "unit/test_x.py", "reason": "no contiene ningún test"}], now=_NOW)
    content = out.read_text()
    assert "## Archivos de test descartados" in content
    assert "- `unit/test_x.py`: no contiene ningún test" in content


# ---------------------------------------------------------------------------
# HU-20: resumen de una línea para mensajes de Jest (sin frames del stack)
# ---------------------------------------------------------------------------

def test_last_traceback_line_jest_expect_shows_expected_received():
    tb = ("Error: expect(received).toBe(expected) // Object.is equality\n\nExpected: 3\nReceived: 2\n"
          "    at Object.toBe (/x/a.test.js:2:45)\n    at runTest (/n/jest-runner/build/runTest.js:444:34)")
    assert _last_traceback_line(tb) == (
        "expect(received).toBe(expected) // Object.is equality — Expected: 3 — Received: 2"
    )


def test_last_traceback_line_jest_type_error_skips_stack():
    tb = "TypeError: t.match is not a function\n    at Object.match (/x/a.test.js:9:44)\n    at runTest (/n/r.js:1:1)"
    assert _last_traceback_line(tb) == "TypeError: t.match is not a function"


def test_last_traceback_line_jest_suite_failed_to_run():
    tb = ("  ● Test suite failed to run\n\n    Cannot find module 'lodash' from 'repo/util.js'\n\n"
          "    > 1 | const _ = require('lodash');\n      at Resolver._throwModNotFoundError (/n/r.js:1:1)")
    assert _last_traceback_line(tb) == "Cannot find module 'lodash' from 'repo/util.js'"


def test_last_traceback_line_python_unchanged():
    tb = "E       assert 4 == 5\n\ntests/test_x.py:3: AssertionError"
    assert _last_traceback_line(tb) == "tests/test_x.py:3: AssertionError"


def test_possible_bug_lines_oracle_and_bug_after_fix():
    guard = {"status": "posible_bug", "reason": "valor_esperado_modificado", "attempts": [{}],
             "original_assertion": "expect(f(5)).toBe(120)", "proposed_assertion": "expect(f(5)).toBe(24)"}
    lines = rg.possible_bug_lines(guard)
    assert any("intentó cambiar el valor esperado" in l and "intento 1" in l for l in lines)
    assert "Aserción original: `expect(f(5)).toBe(120)`" in lines
    after = {"status": "posible_bug", "reason": "bug_tras_correccion", "attempts": [{}, {}],
             "expected": "120", "actual": "24"}
    lines = rg.possible_bug_lines(after)
    assert lines[0] == "Esperado: `120` — Obtenido: `24`"
    assert "se conserva la corrección" in lines[1] and "intento 2" in lines[1]


def test_report_sin_autocorreccion(tmp_path, monkeypatch):
    results = {"t::b": {"status": "sin_resolver", "traceback": "NameError: x",
                        "reason": "autocorreccion_desactivada", "attempts": []}}
    path = rg.generate(results, "repo", 1.0, provider="groq", model="m",
                       initial_passed=0, corrected=0, autocorrection=False)
    text = pathlib.Path(path).read_text()
    assert "**Autocorrección:** desactivada" in text
    assert "corregidos por el autocorrector" not in text
    assert "Motivo: autocorrección desactivada (no se intentó) — intentos con el LLM: 0" in text



def test_generate_total_and_passed_coverage_with_warning(tmp_path):
    path = rg.generate({}, "myrepo", 5.0, coverage_pct=80.0, coverage_passed_pct=55.4,
                       coverage_warnings=["2 nombre(s) de test repetido(s)"])
    content = pathlib.Path(path).read_text()
    assert "| Cobertura total | 80% |" in content
    assert "| Cobertura (aprobados) | 55% |" in content
    assert "**Cobertura solo con tests aprobados:** 55%" in content
    assert "> ⚠️ 2 nombre(s) de test repetido(s)" in content
