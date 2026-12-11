"""
Punto de entrada del agente local de generación de tests.

Uso:
    python3 agent.py --repo ./examples
"""

import argparse
import pathlib
import shutil
import sys
import time

from agent import report_generator, terminal_ui
from agent.ast_extractor import extract
from agent.autocorrector import autocorrect
from agent.integration_generator import generate as generate_integration
from agent.llm_client import (
    DEFAULT_GROQ_MODEL,
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OLLAMA_NUM_CTX,
    OllamaConnectionError,
    create_client,
)
from agent.repo_explorer import explore
from agent.test_generator import generate as generate_unit
from agent.test_runner import coverage_of_passed, run as run_tests


_AGENT_ROOT = pathlib.Path(__file__).parent
_TESTS_DIR = _AGENT_ROOT / "tests_generados"


def _clean_previous_run(tests_dir: pathlib.Path = _TESTS_DIR) -> None:
    """Borra tests_generados/ de la corrida anterior para no mezclar tests entre corridas."""
    if tests_dir.name == "tests_generados" and tests_dir.is_dir():
        shutil.rmtree(tests_dir)


def main() -> None:
    start = time.time()

    terminal_ui.print_title("Local-Test-Agent", "v1.0")

    parser = argparse.ArgumentParser(
        description="Genera tests unitarios con un LLM para los archivos del repositorio dado."
    )
    parser.add_argument(
        "--repo",
        required=True,
        metavar="DIR",
        help="Carpeta con los archivos a testear.",
    )
    parser.add_argument(
        "--provider",
        choices=["local", "groq"],
        default="local",
        help="Proveedor LLM: 'local' usa Ollama (default), 'groq' usa Groq cloud.",
    )
    parser.add_argument(
        "--model",
        default=None,
        metavar="NOMBRE",
        help=f"Nombre del modelo a usar. Default: {DEFAULT_OLLAMA_MODEL} (local) o {DEFAULT_GROQ_MODEL} (groq).",
    )
    parser.add_argument(
        "--num-ctx",
        type=int,
        default=DEFAULT_OLLAMA_NUM_CTX,
        metavar="TOKENS",
        help=f"Ventana de contexto de Ollama (solo --provider local). Default: {DEFAULT_OLLAMA_NUM_CTX}.",
    )
    parser.add_argument(
        "--sin-autocorreccion",
        action="store_true",
        help="No corregir tests con el LLM: los fallidos se clasifican (error de import / "
             "posible bug) y el resto queda sin resolver.",
    )
    args = parser.parse_args()
    autocorrection = not args.sin_autocorreccion

    repo = pathlib.Path(args.repo).expanduser().resolve()
    if not repo.is_dir():
        terminal_ui.print_error(f"'{repo}' no es un directorio valido.")
        sys.exit(1)

    client = create_client(args.provider, args.model, num_ctx=args.num_ctx)
    ctx_info = f", num_ctx={client.num_ctx}" if client.num_ctx else ""
    terminal_ui.print_step(f"Proveedor: {args.provider} — modelo: {client.model}{ctx_info}")
    if not client.is_available():
        if args.provider == "groq":
            terminal_ui.print_error(
                "GROQ_API_KEY no encontrada. "
                "Exportá la variable de entorno antes de usar --provider groq."
            )
        else:
            terminal_ui.print_error(
                f"Ollama no disponible o modelo '{client.model}' no encontrado."
            )
            print(f"    Ejecuta: ollama serve && ollama pull {client.model}")
        sys.exit(1)

    _clean_previous_run()

    terminal_ui.print_step(f"Analizando repositorio '{repo.name}'...")
    ast_result = extract(explore(str(repo)), str(repo))

    total_files = len(ast_result)
    terminal_ui.print_step(f"Generando tests unitarios ({total_files} archivo(s))...")
    discarded = list(generate_unit(str(repo), ast_result, progress_callback=terminal_ui.print_progress, client=client) or [])
    terminal_ui.print_ok("tests_generados/unit/\n")

    terminal_ui.print_step("Generando tests de integracion...")
    discarded += generate_integration(str(repo), ast_result, progress_callback=terminal_ui.print_progress, client=client) or []
    terminal_ui.print_ok("tests_generados/integration/\n")

    terminal_ui.print_step("Ejecutando tests generados...")
    tests_dir = str(_TESTS_DIR)
    results, coverage_pct = run_tests(tests_dir, str(repo))
    initial_passed = sum(1 for v in results.values() if v["status"] == "passed")
    corrected = 0

    if results:
        passed = sum(1 for v in results.values() if v["status"] == "passed")
        failed = sum(1 for v in results.values() if v["status"] in ("failed", "error"))

        for test_id, info in results.items():
            terminal_ui.print_result_line(test_id, info["status"])
        print()

        if failed > 0 and not autocorrection:
            terminal_ui.print_step(f"Clasificando {failed} test(s) fallido(s) (autocorreccion desactivada)...")
            final = autocorrect(results, str(repo), client=client, enabled=False)
            unresolved = sum(1 for v in final.values() if v["status"] == "sin_resolver")
            bugs = sum(1 for v in final.values() if v["status"] == "posible_bug")
            terminal_ui.print_ok(
                f"Clasificacion: {unresolved} sin resolver, {bugs} posible(s) bug (sin autocorreccion)\n"
            )
        elif failed > 0:
            terminal_ui.print_step(f"Autocorrigiendo {failed} test(s) fallido(s) (hasta 3 intentos)...")
            final = autocorrect(results, str(repo), client=client)
            corrected = _count_corrected(results, final)
            unresolved = sum(1 for v in final.values() if v["status"] == "sin_resolver")
            bugs = sum(1 for v in final.values() if v["status"] == "posible_bug")
            terminal_ui.print_ok(
                f"Autocorreccion: {corrected} resuelto(s), {unresolved} sin resolver, {bugs} posible(s) bug\n"
            )
        else:
            final = results
            terminal_ui.print_ok("Todos los tests pasaron\n")
    else:
        final = {}

    coverage_passed_pct, coverage_warnings = None, []
    if final:
        if all(v["status"] == "passed" for v in results.values()):
            coverage_passed_pct = coverage_pct  # mismos tests: no hace falta re-ejecutar
        else:
            terminal_ui.print_step("Midiendo cobertura de los tests aprobados...")
            coverage_passed_pct, coverage_warnings = coverage_of_passed(final, str(repo), tests_dir)
            for warning in coverage_warnings:
                print(f"[WARN] {warning}")

    elapsed = time.time() - start

    terminal_ui.print_step("Generando reporte...")
    report_path = report_generator.generate(
        final, repo.name, elapsed, coverage_pct=coverage_pct,
        provider=args.provider, model=client.model, num_ctx=client.num_ctx,
        initial_passed=initial_passed, corrected=corrected,
        discarded_files=discarded, autocorrection=autocorrection,
        coverage_passed_pct=coverage_passed_pct, coverage_warnings=coverage_warnings,
    )
    terminal_ui.print_ok(f"Reporte generado: {report_path} (copia en reporte.md)")
    terminal_ui.print_report_preview(final)

    passed_final = sum(1 for v in final.values() if v["status"] == "passed")
    failed_final = sum(1 for v in final.values() if v["status"] in ("failed", "error"))
    unresolved_final = sum(1 for v in final.values() if v["status"] == "sin_resolver")
    possible_bugs_final = sum(1 for v in final.values() if v["status"] == "posible_bug")
    terminal_ui.print_summary(
        passed_final, failed_final, unresolved_final, elapsed, coverage_pct,
        possible_bugs=possible_bugs_final, coverage_passed_pct=coverage_passed_pct,
    )


def _count_corrected(before: dict, after: dict) -> int:
    """Tests que fallaban en la primera ejecucion y quedaron aprobados tras autocorregir."""
    return sum(
        1 for tid, info in before.items()
        if info["status"] in ("failed", "error") and after.get(tid, {}).get("status") == "passed"
    )


if __name__ == "__main__":
    main()
