import importlib.util
import pathlib
import sys
from unittest.mock import MagicMock, patch

import pytest

# Load agent.py by path to avoid conflict with agent/ package
# `import agent` resolves to agent/__init__.py, NOT agent.py
_AGENT_PATH = pathlib.Path(__file__).parent.parent / "agent.py"
_spec = importlib.util.spec_from_file_location("agent_main", _AGENT_PATH)
_agent_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_agent_module)
# Register in sys.modules so that patch("agent_main.*") can resolve it
sys.modules["agent_main"] = _agent_module
main = _agent_module.main
_real_clean_previous_run = _agent_module._clean_previous_run  # antes del patch autouse


@pytest.fixture(autouse=True)
def _no_real_cleanup():
    """main() borra tests_generados/ al inicio: en los tests nunca se toca el real."""
    with patch("agent_main._clean_previous_run") as mock_clean:
        yield mock_clean


@pytest.fixture(autouse=True)
def _no_real_coverage_rerun():
    """La re-ejecución de cobertura de aprobados (HU-23) nunca corre de verdad en estos tests."""
    with patch("agent_main.coverage_of_passed", return_value=(55.0, ["aviso"])) as mock_cov:
        yield mock_cov


def _make_mocks(tmp_path):
    """Context managers to isolate main() from external dependencies.

    Patch paths use "agent_main.*" because agent.py was loaded with
    spec_from_file_location("agent_main", ...). patch() must target the
    module name where the symbol was imported — here "agent_main".
    """
    llm_mock = MagicMock()
    llm_mock.return_value.is_available.return_value = True
    return {
        "llm": patch("agent_main.create_client", llm_mock),
        "explore": patch("agent_main.explore", return_value=[]),
        "extract": patch("agent_main.extract", return_value={}),
        "generate_unit": patch("agent_main.generate_unit"),
        "generate_integration": patch("agent_main.generate_integration"),
        "run_tests": patch("agent_main.run_tests", return_value=({}, None)),
        "report_generate": patch("agent_main.report_generator"),
    }


def test_main_calls_report_generator(tmp_path):
    mocks = _make_mocks(tmp_path)
    with mocks["llm"], mocks["explore"], mocks["extract"], \
         mocks["generate_unit"], mocks["generate_integration"], \
         mocks["run_tests"], mocks["report_generate"] as mock_rg:
        sys.argv = ["agent.py", "--repo", str(tmp_path)]
        main()
        mock_rg.generate.assert_called_once()


def test_main_measures_elapsed_time(tmp_path):
    mocks = _make_mocks(tmp_path)
    with mocks["llm"], mocks["explore"], mocks["extract"], \
         mocks["generate_unit"], mocks["generate_integration"], \
         mocks["run_tests"], mocks["report_generate"]:
        with patch("agent_main.time") as mock_time:
            mock_time.time.side_effect = [0.0, 10.0]
            sys.argv = ["agent.py", "--repo", str(tmp_path)]
            main()
            assert mock_time.time.call_count >= 2


def test_main_exits_on_invalid_repo(tmp_path):
    sys.argv = ["agent.py", "--repo", str(tmp_path / "no_existe")]
    with pytest.raises(SystemExit) as exc_info:
        main()
    assert exc_info.value.code == 1


def test_main_no_process_file_function():
    assert not hasattr(_agent_module, "process_file")


def test_main_no_extract_functions_function():
    assert not hasattr(_agent_module, "extract_functions")


def test_main_report_called_with_repo_name(tmp_path):
    mocks = _make_mocks(tmp_path)
    with mocks["llm"], mocks["explore"], mocks["extract"], \
         mocks["generate_unit"], mocks["generate_integration"], \
         mocks["run_tests"], mocks["report_generate"] as mock_rg:
        sys.argv = ["agent.py", "--repo", str(tmp_path)]
        main()
        call_args = mock_rg.generate.call_args
        assert call_args[0][1] == tmp_path.name


def test_main_report_called_with_elapsed_float(tmp_path):
    mocks = _make_mocks(tmp_path)
    with mocks["llm"], mocks["explore"], mocks["extract"], \
         mocks["generate_unit"], mocks["generate_integration"], \
         mocks["run_tests"], mocks["report_generate"] as mock_rg:
        sys.argv = ["agent.py", "--repo", str(tmp_path)]
        main()
        call_args = mock_rg.generate.call_args
        assert isinstance(call_args[0][2], float)


# ---------------------------------------------------------------------------
# HU-21: limpieza de tests_generados/, conteo de corregidos, datos del reporte
# ---------------------------------------------------------------------------

def test_main_cleans_previous_run(tmp_path, _no_real_cleanup):
    mocks = _make_mocks(tmp_path)
    with mocks["llm"], mocks["explore"], mocks["extract"], \
         mocks["generate_unit"], mocks["generate_integration"], \
         mocks["run_tests"], mocks["report_generate"]:
        sys.argv = ["agent.py", "--repo", str(tmp_path)]
        main()
    _no_real_cleanup.assert_called_once()


def test_clean_previous_run_removes_only_tests_generados(tmp_path):
    target = tmp_path / "tests_generados"
    (target / "unit").mkdir(parents=True)
    (target / "unit" / "test_viejo.py").write_text("def test_x(): pass\n")
    other = tmp_path / "otra_carpeta"
    other.mkdir()
    _real_clean_previous_run(target)
    _real_clean_previous_run(other)  # nombre distinto: no se toca
    assert not target.exists()
    assert other.exists()


def test_count_corrected_only_counts_fixed_tests():
    before = {
        "a": {"status": "passed"},
        "b": {"status": "failed"},
        "c": {"status": "error"},
        "d": {"status": "failed"},
    }
    after = {
        "a": {"status": "passed"},
        "b": {"status": "passed"},
        "c": {"status": "sin_resolver"},
        "d": {"status": "posible_bug"},
    }
    assert _agent_module._count_corrected(before, after) == 1


def test_main_passes_run_metadata_to_report(tmp_path):
    mocks = _make_mocks(tmp_path)
    results = {"t::a": {"status": "passed", "traceback": None},
               "t::b": {"status": "failed", "traceback": "NameError"}}
    final = {"t::a": {"status": "passed", "traceback": None},
             "t::b": {"status": "passed", "traceback": None, "attempts": [{}]}}
    with mocks["llm"] as llm, mocks["explore"], mocks["extract"], \
         patch("agent_main.generate_unit", return_value=[{"file": "u", "reason": "r"}]), \
         patch("agent_main.generate_integration", return_value=[]), \
         patch("agent_main.run_tests", return_value=(results, None)), \
         patch("agent_main.autocorrect", return_value=final), \
         mocks["report_generate"] as mock_rg:
        llm.return_value.model = "m"
        llm.return_value.num_ctx = 8192
        sys.argv = ["agent.py", "--repo", str(tmp_path), "--provider", "groq"]
        main()
    kwargs = mock_rg.generate.call_args.kwargs
    assert kwargs["provider"] == "groq"
    assert kwargs["model"] == "m"
    assert kwargs["initial_passed"] == 1
    assert kwargs["corrected"] == 1
    assert kwargs["discarded_files"] == [{"file": "u", "reason": "r"}]
    assert kwargs["autocorrection"] is True


def test_main_sin_autocorreccion_classifies_without_llm(tmp_path):
    """HU-24: con --sin-autocorreccion se llama a autocorrect(enabled=False) y el reporte lo indica."""
    mocks = _make_mocks(tmp_path)
    results = {"t::b": {"status": "failed", "traceback": "NameError"}}
    final = {"t::b": {"status": "sin_resolver", "traceback": "NameError",
                      "reason": "autocorreccion_desactivada", "attempts": []}}
    with mocks["llm"] as llm, mocks["explore"], mocks["extract"], \
         patch("agent_main.generate_unit", return_value=[]), \
         patch("agent_main.generate_integration", return_value=[]), \
         patch("agent_main.run_tests", return_value=(results, None)), \
         patch("agent_main.autocorrect", return_value=final) as ac, \
         mocks["report_generate"] as mock_rg:
        llm.return_value.model = "m"
        llm.return_value.num_ctx = None
        sys.argv = ["agent.py", "--repo", str(tmp_path), "--provider", "groq", "--sin-autocorreccion"]
        main()
    assert ac.call_args.kwargs["enabled"] is False
    kwargs = mock_rg.generate.call_args.kwargs
    assert kwargs["autocorrection"] is False
    assert kwargs["corrected"] == 0



def test_main_measures_coverage_of_passed_when_some_failed(tmp_path, _no_real_coverage_rerun):
    """HU-23: con fallidos se re-ejecutan los aprobados; la total y la de aprobados van al reporte."""
    mocks = _make_mocks(tmp_path)
    results = {"t::a": {"status": "passed", "traceback": None},
               "t::b": {"status": "failed", "traceback": "NameError"}}
    with mocks["llm"] as llm, mocks["explore"], mocks["extract"], \
         patch("agent_main.generate_unit", return_value=[]), \
         patch("agent_main.generate_integration", return_value=[]), \
         patch("agent_main.run_tests", return_value=(results, 80.0)), \
         patch("agent_main.autocorrect", return_value=dict(results)), \
         mocks["report_generate"] as mock_rg:
        llm.return_value.model = "m"
        llm.return_value.num_ctx = None
        sys.argv = ["agent.py", "--repo", str(tmp_path), "--provider", "groq"]
        main()
    _no_real_coverage_rerun.assert_called_once()
    kwargs = mock_rg.generate.call_args.kwargs
    assert kwargs["coverage_pct"] == 80.0
    assert kwargs["coverage_passed_pct"] == 55.0
    assert kwargs["coverage_warnings"] == ["aviso"]


def test_main_all_passed_reuses_total_coverage(tmp_path, _no_real_coverage_rerun):
    mocks = _make_mocks(tmp_path)
    results = {"t::a": {"status": "passed", "traceback": None}}
    with mocks["llm"] as llm, mocks["explore"], mocks["extract"], \
         patch("agent_main.generate_unit", return_value=[]), \
         patch("agent_main.generate_integration", return_value=[]), \
         patch("agent_main.run_tests", return_value=(results, 80.0)), \
         mocks["report_generate"] as mock_rg:
        llm.return_value.model = "m"
        llm.return_value.num_ctx = None
        sys.argv = ["agent.py", "--repo", str(tmp_path), "--provider", "groq"]
        main()
    _no_real_coverage_rerun.assert_not_called()
    assert mock_rg.generate.call_args.kwargs["coverage_passed_pct"] == 80.0
