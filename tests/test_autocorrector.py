import ast
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from agent.autocorrector import (
    autocorrect,
    _classify_error,
    _correct_test,
    _extract_assert_values,
    _extract_function,
    _mark_as_possible_bug,
    _replace_function,
    _rerun_test,
    _split_test_id,
)


def _make_test_file(tmp_path, content):
    f = tmp_path / "test_calc.py"
    f.write_text(content)
    return f


# ---------------------------------------------------------------------------
# Tests de _split_test_id
# ---------------------------------------------------------------------------

def test_split_test_id_valid(tmp_path):
    f = tmp_path / "test_calc.py"
    f.write_text("def test_suma(): pass\n")
    test_id = f"{f}::test_suma"
    result_file, result_func = _split_test_id(test_id)
    assert result_file == f
    assert result_func == "test_suma"


def test_split_test_id_no_separator():
    file_part, func_name = _split_test_id("tests/test_calc.py")
    assert file_part is None
    assert func_name is None


def test_split_test_id_file_not_exists():
    file_part, func_name = _split_test_id("nonexistent_xyz/test_calc.py::test_suma")
    assert file_part is None
    assert func_name is None


# ---------------------------------------------------------------------------
# Tests de _extract_function
# ---------------------------------------------------------------------------

def test_extract_function_found(tmp_path):
    f = _make_test_file(tmp_path, "def test_suma():\n    assert 1 + 1 == 2\n")
    result = _extract_function(f, "test_suma")
    assert result is not None
    assert "def test_suma" in result


def test_extract_function_not_found(tmp_path):
    f = _make_test_file(tmp_path, "def test_suma(): pass\n")
    result = _extract_function(f, "test_inexistente")
    assert result is None


def test_extract_function_invalid_syntax(tmp_path):
    f = _make_test_file(tmp_path, "def test_f(: INVALID SYNTAX\n")
    result = _extract_function(f, "test_f")
    assert result is None


# ---------------------------------------------------------------------------
# Tests de _replace_function
# ---------------------------------------------------------------------------

def test_replace_function_replaces_only_target(tmp_path):
    content = (
        "def test_suma():\n"
        "    assert 1 + 1 == 3\n"
        "\n"
        "def test_resta():\n"
        "    assert 2 - 1 == 1\n"
    )
    f = _make_test_file(tmp_path, content)
    new_code = "def test_suma():\n    assert 1 + 1 == 2"
    _replace_function(f, "test_suma", new_code)
    result = f.read_text()
    assert "assert 1 + 1 == 2" in result
    assert "def test_resta" in result


def test_replace_function_invalid_file(tmp_path):
    nonexistent = tmp_path / "nonexistent.py"
    _replace_function(nonexistent, "test_f", "def test_f(): pass")
    # No debe lanzar excepción


# ---------------------------------------------------------------------------
# Tests de _rerun_test (subprocess mockeado)
# ---------------------------------------------------------------------------

def test_rerun_test_passed(tmp_path):
    mock_result = MagicMock()
    mock_result.returncode = 0
    mock_result.stdout = ""
    mock_result.stderr = ""
    with patch("agent.autocorrector.subprocess.run", return_value=mock_result):
        result = _rerun_test("path/test_calc.py::test_suma")
    assert result == "passed"


def test_rerun_test_failed(tmp_path):
    mock_result = MagicMock()
    mock_result.returncode = 1
    mock_result.stdout = "FAILED test_suma"
    mock_result.stderr = ""
    with patch("agent.autocorrector.subprocess.run", return_value=mock_result):
        result = _rerun_test("path/test_calc.py::test_suma")
    assert result == "failed"


# ---------------------------------------------------------------------------
# Tests de autocorrect (integración con LLMClient mockeado)
# ---------------------------------------------------------------------------

def test_autocorrect_passes_already_passing():
    results = {
        "tests/test_calc.py::test_suma": {"status": "passed", "traceback": None},
        "tests/test_calc.py::test_resta": {"status": "passed", "traceback": None},
    }
    with patch("agent.autocorrector.LLMClient") as MockLLM:
        mock_client = MagicMock()
        MockLLM.return_value = mock_client
        final = autocorrect(results, "/fake/repo")
    mock_client.generate.assert_not_called()
    assert final["tests/test_calc.py::test_suma"]["status"] == "passed"


def test_autocorrect_corrects_failing_test(tmp_path):
    test_content = "def test_suma():\n    assert sumar(1, 1) == 2\n"
    f = _make_test_file(tmp_path, test_content)
    test_id = f"{f}::test_suma"

    results = {test_id: {"status": "failed", "traceback": "AssertionError"}}

    fixed_code = "def test_suma():\n    resultado = sumar(1, 1)\n    assert resultado == 2"
    mock_run_result = MagicMock()
    mock_run_result.returncode = 0
    mock_run_result.stdout = ""
    mock_run_result.stderr = ""

    with patch("agent.autocorrector.LLMClient") as MockLLM, \
         patch("agent.autocorrector.subprocess.run", return_value=mock_run_result):
        mock_client = MagicMock()
        mock_client.generate.return_value = fixed_code
        MockLLM.return_value = mock_client
        final = autocorrect(results, str(tmp_path))

    assert final[test_id]["status"] == "passed"
    assert len(final[test_id]["attempts"]) == 1
    assert final[test_id]["attempts"][0]["generated_code"] == fixed_code


def test_autocorrect_marks_unresolved_after_3_attempts(tmp_path):
    test_content = "def test_suma():\n    assert sumar(1, 1) == 2\n"
    f = _make_test_file(tmp_path, test_content)
    test_id = f"{f}::test_suma"

    results = {test_id: {"status": "failed", "traceback": "AssertionError"}}

    fixed_code = "def test_suma():\n    resultado = sumar(1, 1)\n    assert resultado == 2"
    mock_run_result = MagicMock()
    mock_run_result.returncode = 1
    mock_run_result.stdout = "FAILED"
    mock_run_result.stderr = ""

    with patch("agent.autocorrector.LLMClient") as MockLLM, \
         patch("agent.autocorrector.subprocess.run", return_value=mock_run_result):
        mock_client = MagicMock()
        mock_client.generate.return_value = fixed_code
        MockLLM.return_value = mock_client
        final = autocorrect(results, str(tmp_path))

    assert final[test_id]["status"] == "sin_resolver"
    assert mock_client.generate.call_count == 3
    assert len(final[test_id]["attempts"]) == 3


def test_autocorrect_skips_invalid_llm_output(tmp_path):
    test_content = "def test_suma():\n    assert sumar(1, 1) == 2\n"
    f = _make_test_file(tmp_path, test_content)
    test_id = f"{f}::test_suma"

    results = {test_id: {"status": "failed", "traceback": "AssertionError"}}

    invalid_code = "def test_f(: SYNTAX ERROR"

    with patch("agent.autocorrector.LLMClient") as MockLLM:
        mock_client = MagicMock()
        mock_client.generate.return_value = invalid_code
        MockLLM.return_value = mock_client
        # No debe lanzar excepción
        final = autocorrect(results, str(tmp_path))

    assert final[test_id]["status"] == "sin_resolver"


def test_autocorrect_returns_same_format_as_runner(tmp_path):
    test_content = "def test_suma():\n    assert sumar(1, 1) == 2\n"
    f = _make_test_file(tmp_path, test_content)
    test_id = f"{f}::test_suma"

    results = {test_id: {"status": "failed", "traceback": "AssertionError"}}

    with patch("agent.autocorrector.LLMClient") as MockLLM:
        mock_client = MagicMock()
        mock_client.generate.return_value = "def test_f(: INVALID"
        MockLLM.return_value = mock_client
        final = autocorrect(results, str(tmp_path))

    for tid, info in final.items():
        assert "status" in info
        assert "traceback" in info
        assert "attempts" in info
        assert isinstance(info["attempts"], list)


def test_autocorrect_attempts_record_traceback_and_code(tmp_path):
    test_content = "def test_suma():\n    assert sumar(1, 1) == 2\n"
    f = _make_test_file(tmp_path, test_content)
    test_id = f"{f}::test_suma"

    results = {test_id: {"status": "failed", "traceback": "NameError: name 'suma' is not defined"}}

    generated = "def test_suma():\n    resultado = sumar(1, 1)\n    assert resultado == 2"
    mock_run_result = MagicMock()
    mock_run_result.returncode = 1
    mock_run_result.stdout = "FAILED"
    mock_run_result.stderr = ""

    with patch("agent.autocorrector.LLMClient") as MockLLM, \
         patch("agent.autocorrector.subprocess.run", return_value=mock_run_result):
        mock_client = MagicMock()
        mock_client.generate.return_value = generated
        MockLLM.return_value = mock_client
        final = autocorrect(results, str(tmp_path))

    entry = final[test_id]["attempts"][0]
    assert entry["traceback"] == "NameError: name 'suma' is not defined"
    assert entry["generated_code"] == generated
    assert "traceback" in entry
    assert "generated_code" in entry


# ---------------------------------------------------------------------------
# Tests de _classify_error
# ---------------------------------------------------------------------------

def test_classify_error_assert_with_values_is_possible_bug():
    assert _classify_error("AssertionError: assert 4 == 5") == "posible_bug"


def test_classify_error_assert_junit_style_is_possible_bug():
    assert _classify_error("expected: <4> but was: <5>") == "posible_bug"


def test_classify_error_assert_no_values_is_corregible():
    assert _classify_error("AssertionError") == "corregible"


def test_classify_error_name_error_is_corregible():
    assert _classify_error("NameError: name 'suma' is not defined") == "corregible"


def test_classify_error_import_error_is_corregible():
    assert _classify_error("ImportError: cannot import name 'foo'") == "corregible"


def test_classify_error_type_error_is_corregible():
    assert _classify_error("TypeError: unsupported operand type(s)") == "corregible"


def test_classify_error_none_is_corregible():
    assert _classify_error(None) == "corregible"


def test_classify_error_assert_equal_values_is_corregible():
    # Si expected == actual no hay discrepancia real
    assert _classify_error("AssertionError: assert 5 == 5") == "corregible"


# ---------------------------------------------------------------------------
# Tests de _extract_assert_values
# ---------------------------------------------------------------------------

def test_extract_assert_values_pytest_style():
    # assert <obtenido> == <esperado>: sumar(2,3) devolvió 4, el test esperaba 5
    tb = "def test_f():\n>       assert sumar(2,3) == 5\nE       assert 4 == 5\n\ntest.py:1: AssertionError"
    expected, actual = _extract_assert_values(tb)
    assert expected == "5"
    assert actual == "4"


def test_extract_assert_values_junit_style():
    expected, actual = _extract_assert_values("expected: <hello> but was: <world>")
    assert expected == "hello"
    assert actual == "world"


def test_extract_assert_values_no_match():
    expected, actual = _extract_assert_values("NameError: name 'x' is not defined")
    assert expected is None
    assert actual is None


def test_extract_assert_values_not_equal_style():
    expected, actual = _extract_assert_values("AssertionError: 10 != 7")
    assert expected == "10"
    assert actual == "7"


# ---------------------------------------------------------------------------
# Tests de autocorrect con posible_bug
# ---------------------------------------------------------------------------

def test_autocorrect_detects_possible_bug(tmp_path):
    test_content = "def test_suma():\n    assert suma(2, 2) == 5\n"
    f = _make_test_file(tmp_path, test_content)
    test_id = f"{f}::test_suma"
    results = {test_id: {"status": "failed", "traceback": "AssertionError: assert 4 == 5"}}

    with patch("agent.autocorrector.LLMClient") as MockLLM:
        mock_client = MagicMock()
        MockLLM.return_value = mock_client
        final = autocorrect(results, str(tmp_path))

    assert final[test_id]["status"] == "posible_bug"
    mock_client.generate.assert_not_called()


def test_autocorrect_possible_bug_stores_expected_actual(tmp_path):
    f = _make_test_file(tmp_path, "def test_f(): pass\n")
    test_id = f"{f}::test_f"
    results = {test_id: {"status": "failed", "traceback": "AssertionError: assert 4 == 5"}}

    with patch("agent.autocorrector.LLMClient"):
        final = autocorrect(results, str(tmp_path))

    # "assert 4 == 5" de pytest: 4 es lo obtenido, 5 lo esperado
    assert final[test_id]["expected"] == "5"
    assert final[test_id]["actual"] == "4"


def test_autocorrect_possible_bug_not_attempted(tmp_path):
    f = _make_test_file(tmp_path, "def test_f(): pass\n")
    test_id = f"{f}::test_f"
    results = {test_id: {"status": "failed", "traceback": "expected: <10> but was: <7>"}}

    with patch("agent.autocorrector.LLMClient") as MockLLM:
        mock_client = MagicMock()
        MockLLM.return_value = mock_client
        final = autocorrect(results, str(tmp_path))

    assert final[test_id]["status"] == "posible_bug"
    mock_client.generate.assert_not_called()


def test_autocorrect_assert_no_values_still_corrected(tmp_path):
    test_content = "def test_suma():\n    assert sumar(1, 1) == 2\n"
    f = _make_test_file(tmp_path, test_content)
    test_id = f"{f}::test_suma"
    results = {test_id: {"status": "failed", "traceback": "AssertionError"}}

    fixed_code = "def test_suma():\n    resultado = sumar(1, 1)\n    assert resultado == 2"
    mock_run = MagicMock()
    mock_run.returncode = 0
    mock_run.stdout = ""
    mock_run.stderr = ""

    with patch("agent.autocorrector.LLMClient") as MockLLM, \
         patch("agent.autocorrector.subprocess.run", return_value=mock_run):
        mock_client = MagicMock()
        mock_client.generate.return_value = fixed_code
        MockLLM.return_value = mock_client
        final = autocorrect(results, str(tmp_path))

    assert final[test_id]["status"] == "passed"


# ---------------------------------------------------------------------------
# HU-21: etiquetas Esperado/Obtenido en pytest, tope después de clasificar, motivos
# ---------------------------------------------------------------------------

import agent.autocorrector as ac  # noqa: E402


def test_extract_assert_values_real_case_restar():
    # Caso real de la validación: restar(-1,-5) devuelve 4, el test esperaba -4
    tb = (
        "    def test_restar_negative():\n"
        ">       assert restar(-1, -5) == -4\n"
        "E       assert 4 == -4\n"
        "E        +  where 4 = restar(-1, -5)\n"
    )
    assert _extract_assert_values(tb) == ("-4", "4")


def test_extract_assert_values_call_on_right_uses_where():
    tb = (
        ">       assert -4 == restar(-1, -5)\n"
        "E       assert -4 == 4\n"
        "E        +  where 4 = restar(-1, -5)\n"
    )
    assert _extract_assert_values(tb) == ("-4", "4")


def test_extract_assert_values_call_on_right_uses_source_line():
    tb = ">       assert 5 == sumar(2, 3)\nE       assert 5 == 4\n"
    assert _extract_assert_values(tb) == ("5", "4")


def test_extract_assert_values_approx_obtained_expected():
    tb = "AssertionError\nObtained: 50.0\nExpected: 25.0 ± 2.5e-05"
    expected, actual = _extract_assert_values(tb)
    assert actual == "50.0"
    assert expected.startswith("25.0")


def _failing(tb):
    return {"status": "failed", "traceback": tb}


def test_cap_applies_after_classification(monkeypatch):
    """Los de import y los posibles bugs no ocupan lugar del tope."""
    monkeypatch.setattr(ac, "_MAX_AUTOCORRECT", 2)
    corrected = []
    monkeypatch.setattr(
        ac, "_correct_test",
        lambda client, tid, info, repo: corrected.append(tid) or {"status": "passed", "traceback": None, "attempts": [{}]},
    )
    results = {
        "a::imp1": _failing("ModuleNotFoundError: No module named 'x'"),
        "a::imp2": _failing("ImportError: cannot import name 'y'"),
        "a::bug": _failing("expected: <4> but was: <5>"),
        "a::c1": _failing("NameError: name 'z' is not defined"),
        "a::c2": _failing("TypeError: bad"),
        "a::c3": _failing("TypeError: worse"),
    }
    final = autocorrect(results, ".", client=MagicMock())
    assert corrected == ["a::c1", "a::c2"]
    assert final["a::imp1"]["reason"] == "import_error"
    assert final["a::bug"]["status"] == "posible_bug"
    assert final["a::c3"] == {
        "status": "sin_resolver", "traceback": "TypeError: worse",
        "reason": "omitido_por_volumen", "attempts": [],
    }


def test_unlocatable_test_has_reason_and_zero_attempts():
    client = MagicMock()
    final = autocorrect({"no/existe.py::test_x": _failing("NameError: q")}, ".", client=client)
    assert final["no/existe.py::test_x"]["reason"] == "no_localizable"
    assert final["no/existe.py::test_x"]["attempts"] == []
    client.generate.assert_not_called()


def test_exhausted_attempts_reason(tmp_path):
    f = _make_test_file(tmp_path, "def test_suma():\n    assert 1 + 1 == 3\n")
    test_id = f"{f}::test_suma"
    client = MagicMock()
    client.generate.return_value = "def test_suma(:"  # siempre inválido
    final = autocorrect({test_id: _failing("NameError: q")}, str(tmp_path), client=client)
    assert final[test_id]["reason"] == "intentos_agotados"
    assert len(final[test_id]["attempts"]) == 3


# ---------------------------------------------------------------------------
# HU-20: diagnóstico JS (Expected/Received de Jest, Cannot find module) y
#        pytest 'assert <literal> is <literal>'. Mensajes reales de Jest 29.7.
# ---------------------------------------------------------------------------

from agent.autocorrector import _is_import_error  # noqa: E402

_JEST_TOBE = (
    "Error: expect(received).toBe(expected) // Object.is equality\n\n"
    "Expected: 3\nReceived: 2\n    at Object.toBe (/x/fmt.test.js:2:45)\n"
)
_JEST_BOOL = "Error: expect(received).toBe(expected) // Object.is equality\n\nExpected: true\nReceived: false\n    at x"
_JEST_STRING = 'Error: expect(received).toEqual(expected) // deep equality\n\nExpected: "abc"\nReceived: "ab"\n    at x'
_JEST_CLOSE = (
    "Error: expect(received).toBeCloseTo(expected, precision)\n\nExpected: 3.3\nReceived: 3.2\n\n"
    "Expected precision:    2\nExpected difference: < 0.005\nReceived difference:   0.0999\n    at x"
)
_JEST_NOT = "Error: expect(received).not.toBe(expected) // Object.is equality\n\nExpected: not 3\n    at x"
_JEST_ARRAY = (
    "Error: expect(received).toEqual(expected) // deep equality\n\n- Expected  - 1\n+ Received  + 1\n\n"
    "  Array [\n    1,\n-   3,\n+   2,\n  ]\n    at x"
)
_JEST_THROW = 'Error: expect(received).toThrow(expected)\n\nExpected substring: "x"\n\nReceived function did not throw\n    at x'
_JEST_TYPEERROR = "TypeError: t.match is not a function\n    at Object.match (/x/fmt.test.js:9:44)"
_JEST_NULL = "Error: expect(received).toBeNull()\n\nReceived: 5\n    at x"
_JEST_NO_MODULE = (
    "  ● Test suite failed to run\n\n    Cannot find module 'modulo-que-no-existe' from 'falta.test.js'\n\n"
    "    > 1 | const x = require('modulo-que-no-existe');\n"
)


@pytest.mark.parametrize("tb, expected, actual", [
    (_JEST_TOBE, "3", "2"),
    (_JEST_BOOL, "true", "false"),
    (_JEST_STRING, '"abc"', '"ab"'),
    (_JEST_CLOSE, "3.3", "3.2"),
])
def test_jest_expected_received_is_possible_bug(tb, expected, actual):
    assert _classify_error(tb) == "posible_bug"
    assert _extract_assert_values(tb) == (expected, actual)


@pytest.mark.parametrize("tb", [_JEST_NOT, _JEST_ARRAY, _JEST_THROW, _JEST_TYPEERROR, _JEST_NULL])
def test_jest_without_concrete_values_is_correctable(tb):
    assert _classify_error(tb) == "corregible"


def test_jest_cannot_find_module_is_import_error():
    assert _is_import_error(_JEST_NO_MODULE)
    assert not _is_import_error(_JEST_TYPEERROR)


def test_autocorrect_marks_jest_cannot_find_module_without_llm():
    client = MagicMock()
    results = {"tests_generados/unit/falta.test.js": {"status": "error", "traceback": _JEST_NO_MODULE}}
    final = autocorrect(results, ".", client=client)
    assert final["tests_generados/unit/falta.test.js"]["reason"] == "import_error"
    client.generate.assert_not_called()


def test_autocorrect_marks_jest_value_mismatch_as_possible_bug_without_llm():
    client = MagicMock()
    final = autocorrect({"u/a.test.js::factorial": {"status": "failed", "traceback": _JEST_TOBE}}, ".", client=client)
    assert final["u/a.test.js::factorial"]["status"] == "posible_bug"
    assert (final["u/a.test.js::factorial"]["expected"], final["u/a.test.js::factorial"]["actual"]) == ("3", "2")
    client.generate.assert_not_called()


def test_pytest_is_literal_is_possible_bug_real_case_bisiesto():
    # Caso real de HU-21: es_bisiesto(2000) devuelve False (bug), el test esperaba True
    tb = (
        "    def test_es_bisiesto_edge_case():\n"
        ">       assert es_bisiesto(2000) is True\n"
        "E       assert False is True\n"
        "E        +  where False = es_bisiesto(2000)\n\n"
        "tests_generados/unit/test_calculadora.py:26: AssertionError"
    )
    assert _classify_error(tb) == "posible_bug"
    assert _extract_assert_values(tb) == ("True", "False")


def test_pytest_is_none_is_possible_bug():
    tb = ">       assert buscar(3) is None\nE       assert 5 is None\nE        +  where 5 = buscar(3)\nx.py:1: AssertionError"
    # 5 no es un literal True/False/None: no se clasifica por este patrón
    assert _classify_error(tb) == "corregible"


def test_pytest_is_literal_inline_format():
    assert _classify_error("AssertionError: assert False is True") == "posible_bug"


# ---------------------------------------------------------------------------
# Forma de veracidad (HU-19): assert f(x) / toBeTruthy() / assertTrue(...)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("tb,expected,actual", [
    (">       assert es_bisiesto(2000)\nE       assert False\nE        +  where False = es_bisiesto(2000)\n\ntest_c.py:25: AssertionError",
     "True", "False"),
    (">       assert not f(1)\nE       assert not True\nE        +  where True = f(1)\n\ntest_c.py:8: AssertionError", "False", "True"),
    ("expect(received).toBeTruthy()\n\nReceived: false", "truthy", "false"),
    ("expect(received).toBeFalsy()\n\nReceived: 1", "falsy", "1"),
    ("org.opentest4j.AssertionFailedError: expected: <true> but was: <false>", "true", "false"),
])
def test_truthiness_failures_are_possible_bugs(tb, expected, actual):
    assert _classify_error(tb) == "posible_bug"
    assert _extract_assert_values(tb) == (expected, actual)


def test_literal_assert_false_is_not_a_possible_bug():
    # 'assert False' escrito a mano (sin '+ where') no compara un valor calculado
    assert _classify_error("E       assert False\nAssertionError") == "corregible"


# ---------------------------------------------------------------------------
# HU-24: --sin-autocorreccion
# ---------------------------------------------------------------------------

def test_autocorrect_disabled_classifies_without_llm(tmp_path):
    f = _make_test_file(tmp_path, "def test_suma():\n    assert sumar(1, 1) == 2\n")
    results = {
        "ok": {"status": "passed", "traceback": None},
        "imp": {"status": "error", "traceback": "ModuleNotFoundError: No module named 'x'"},
        "bug": {"status": "failed", "traceback": "E       assert 3 == 2\nAssertionError"},
        f"{f}::test_suma": {"status": "failed", "traceback": "NameError: name 'sumar' is not defined"},
    }
    client = MagicMock()
    with patch("agent.autocorrector.LLMClient") as MockLLM, \
         patch("agent.autocorrector.subprocess.run") as run:
        final = autocorrect(results, str(tmp_path), client=client, enabled=False)
        final_no_client = autocorrect(results, str(tmp_path), enabled=False)
    client.generate.assert_not_called()
    MockLLM.assert_not_called()
    run.assert_not_called()
    assert final_no_client == final
    assert final["ok"]["status"] == "passed"
    assert final["imp"]["reason"] == "import_error"
    assert final["bug"]["status"] == "posible_bug"
    t = final[f"{f}::test_suma"]
    assert (t["status"], t["reason"], t["attempts"]) == ("sin_resolver", "autocorreccion_desactivada", [])
    assert f.read_text() == "def test_suma():\n    assert sumar(1, 1) == 2\n"


def test_autocorrect_disabled_has_no_cap(tmp_path):
    results = {f"x{i}": {"status": "failed", "traceback": "NameError"} for i in range(40)}
    final = autocorrect(results, str(tmp_path), client=MagicMock(), enabled=False)
    assert {v["reason"] for v in final.values()} == {"autocorreccion_desactivada"}
