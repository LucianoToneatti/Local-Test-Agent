"""
Generador de reporte de resultados de tests.

Consume el dict final producido por autocorrector.autocorrect() y escribe
un reporte con un resumen de passed/failed/sin_resolver, tiempo total de
ejecucion y cobertura de codigo (si esta disponible).

Cada corrida se guarda sin sobrescribir en
reportes/<AAAA-MM-DD_HHMMSS>_<repo>_<proveedor>.md, y reporte.md (en la raiz
del agente) queda como copia del ultimo.
"""

import datetime
import pathlib
import re

_OUTPUT_PATH = pathlib.Path(__file__).parent.parent / "reporte.md"
_REPORTS_DIR = pathlib.Path(__file__).parent.parent / "reportes"

# Texto que se muestra en el reporte para cada motivo de 'sin_resolver'.
REASON_LABELS = {
    "omitido_por_volumen": "fuera del tope de autocorrección (no se intentó)",
    "import_error": "error de import (no se intentó)",
    "intentos_agotados": "intentos agotados",
    "no_localizable": "no se pudo localizar el test en el archivo (no se intentó)",
    "valor_esperado_modificado": "el modelo intentó cambiar el valor esperado",
    "autocorreccion_desactivada": "autocorrección desactivada (no se intentó)",
    "bug_tras_correccion": "la corrección arregló el error y el test ahora falla por valor (se conserva la corrección)",
}


def generate(
    results: dict,
    repo_name: str,
    elapsed: float,
    coverage_pct: float | None = None,
    *,
    provider: str | None = None,
    model: str | None = None,
    num_ctx: int | None = None,
    initial_passed: int | None = None,
    corrected: int | None = None,
    discarded_files: list | None = None,
    now: datetime.datetime | None = None,
    autocorrection: bool = True,
    coverage_passed_pct: float | None = None,
    coverage_warnings: list | None = None,
) -> pathlib.Path:
    """
    Genera el reporte de la corrida y lo guarda en reportes/ y en reporte.md.

    Args:
        results: Dict final producido por autocorrector.autocorrect().
                 Formato: {test_id: {'status': str, 'traceback': str|None, 'attempts': list}}
                 Tambien acepta el dict directo de test_runner.run() (sin campo 'attempts').
        repo_name: Nombre del repositorio analizado (e.g. "examples").
        elapsed: Tiempo total de ejecucion en segundos.
        coverage_pct: Porcentaje de cobertura de codigo, o None si no disponible.
        provider / model / num_ctx: Proveedor LLM, modelo y ventana de contexto usados.
        initial_passed: Tests aprobados en la primera ejecucion (antes de autocorregir).
        corrected: Tests que estaban fallidos y el autocorrector dejo aprobados.
        discarded_files: Archivos de test generados que se descartaron por no
                         contener ningun test. Lista de dicts {'file', 'reason'}.
        now: Fecha/hora de la corrida (para tests); por defecto, la actual.
        autocorrection: False si se corrió con --sin-autocorreccion (HU-24).
        coverage_passed_pct: cobertura dada solo por los tests aprobados (HU-23);
                             coverage_pct es la total (unit + integración, corrida inicial).
        coverage_warnings: avisos de la medición de cobertura de aprobados.

    Returns:
        Ruta del reporte guardado en reportes/.
    """
    now = now or datetime.datetime.now()
    passed = sum(1 for v in results.values() if v["status"] == "passed")
    failed_items = [
        (tid, v) for tid, v in results.items() if v["status"] in ("failed", "error")
    ]
    unresolved_items = [
        (tid, v) for tid, v in results.items() if v["status"] == "sin_resolver"
    ]
    possible_bug_items = [
        (tid, v) for tid, v in results.items() if v["status"] == "posible_bug"
    ]

    fecha = now.strftime("%Y-%m-%d %H:%M:%S")
    total = len(results)
    cov_str = f"{coverage_pct:.0f}%" if coverage_pct is not None else "N/A"
    cov_passed_str = f"{coverage_passed_pct:.0f}%" if coverage_passed_pct is not None else "N/A"

    lines = [
        f"# Reporte de tests — {repo_name}",
        "",
        f"**Fecha:** {fecha}",
    ]
    if provider or model:
        model_line = f"**Proveedor:** {provider or '?'} — **Modelo:** {model or '?'}"
        if num_ctx:
            model_line += f" — **num_ctx:** {num_ctx}"
        lines.append(model_line)
    lines += [
        f"**Tiempo total:** {elapsed:.1f}s",
        f"**Cobertura total (unit + integración, todos los tests generados):** {cov_str}",
        f"**Cobertura solo con tests aprobados:** {cov_passed_str}",
        "",
        "## Resumen",
        "",
        "| Estado | Cantidad |",
        "|--------|----------|",
        f"| Passed | {passed} |",
        f"| Failed | {len(failed_items)} |",
        f"| Sin resolver | {len(unresolved_items)} |",
        f"| Posible bug | {len(possible_bug_items)} |",
        f"| Cobertura total | {cov_str} |",
        f"| Cobertura (aprobados) | {cov_passed_str} |",
        "",
        f"**Total:** {total} tests",
    ]
    for warning in coverage_warnings or []:
        lines.append(f"> ⚠️ {warning}")
    if not autocorrection:
        lines.append(
            "**Autocorrección:** desactivada (`--sin-autocorreccion`): los fallidos se "
            "clasificaron sin LLM y los corregibles quedaron sin resolver."
        )
    elif initial_passed is not None:
        lines.append(
            f"**Aprobados antes de la autocorrección:** {initial_passed} — "
            f"**corregidos por el autocorrector:** {corrected or 0}"
        )

    if failed_items:
        lines += [
            "",
            "## Tests fallidos",
            "",
        ]
        for tid, v in failed_items:
            last_line = _last_traceback_line(v.get("traceback"))
            lines.append(f"- `{tid}`")
            lines.append(f"  `{last_line}`")

    if unresolved_items:
        lines += [
            "",
            "## Tests sin resolver",
            "",
        ]
        for tid, v in unresolved_items:
            n_attempts = len(v.get("attempts", []))
            tb = v.get("traceback")
            if not tb:
                attempts_list = v.get("attempts", [])
                if attempts_list and isinstance(attempts_list[0], dict):
                    tb = attempts_list[0].get("traceback")
            last_line = _last_traceback_line(tb)
            lines.append(f"- `{tid}`")
            lines.append(f"  Motivo: {reason_label(v)} — intentos con el LLM: {n_attempts}")
            lines.append(f"  `{last_line}`")

    if possible_bug_items:
        lines += [
            "",
            "## Posible bug detectado",
            "",
        ]
        for tid, v in possible_bug_items:
            lines.append(f"- `{tid}`")
            lines += [f"  {l}" for l in possible_bug_lines(v)]

    if discarded_files:
        lines += [
            "",
            "## Archivos de test descartados",
            "",
        ]
        for item in discarded_files:
            lines.append(f"- `{item['file']}`: {item['reason']}")

    content = "\n".join(lines) + "\n"
    _REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = _REPORTS_DIR / report_filename(now, repo_name, provider)
    report_path.write_text(content, encoding="utf-8")
    _OUTPUT_PATH.write_text(content, encoding="utf-8")
    return report_path


def report_filename(now: datetime.datetime, repo_name: str, provider: str | None) -> str:
    """Nombre del reporte: <AAAA-MM-DD_HHMMSS>_<repo>_<proveedor>.md (sin caracteres raros)."""
    def safe(text: str) -> str:
        return re.sub(r"[^\w.-]+", "-", text).strip("-") or "x"
    return f"{now.strftime('%Y-%m-%d_%H%M%S')}_{safe(repo_name)}_{safe(provider or 'sin-proveedor')}.md"


def possible_bug_lines(info: dict) -> list[str]:
    """Líneas de detalle de un posible bug (valores y, si corresponde, el cambio rechazado)."""
    lines = []
    if info.get("expected") or info.get("actual") or info.get("reason") is None:
        lines.append(f"Esperado: `{info.get('expected') or '?'}` — Obtenido: `{info.get('actual') or '?'}`")
    if info.get("reason") == "valor_esperado_modificado":
        lines.append(f"Motivo: {REASON_LABELS['valor_esperado_modificado']} (corrección rechazada, "
                     f"intento {len(info.get('attempts', []))})")
        lines.append(f"Aserción original: `{info.get('original_assertion')}`")
        lines.append(f"Propuesta del modelo: `{info.get('proposed_assertion')}`")
    elif info.get("reason") == "bug_tras_correccion":
        lines.append(f"Motivo: {REASON_LABELS['bug_tras_correccion']}, intento {len(info.get('attempts', []))}")
    return lines


def reason_label(info: dict) -> str:
    """Texto legible del motivo por el que un test quedo sin resolver."""
    reason = info.get("reason")
    if reason is None:
        # Compatibilidad: resultados sin 'reason' (version anterior del autocorrector).
        reason = "intentos_agotados" if info.get("attempts") else "no_localizable"
    return REASON_LABELS.get(reason, reason)


_STACK_FRAME_PAT = re.compile(r"^\s*at\s+\S")
_JEST_EXPECT_HEAD = re.compile(r"^(?:Error:\s*)?(expect\(.*)$")


def _last_traceback_line(traceback: str | None) -> str:
    """
    Resume un traceback en una linea para el reporte.

    - Python / JUnit: la ultima linea no vacia (comportamiento original).
    - Jest: se descartan los frames del stack ('    at ...'). Si es una
      asercion expect(...), se muestra la cabecera con Expected/Received;
      si la suite no pudo correr, la primera linea del motivo
      ('Cannot find module ...', 'SyntaxError: ...').

    Args:
        traceback: Texto completo del traceback, o None.

    Returns:
        Linea resumen, o 'sin mensaje de error' si no hay contenido.
    """
    if not traceback:
        return "sin mensaje de error"
    lines = [
        l.strip() for l in traceback.strip().splitlines()
        if l.strip() and not _STACK_FRAME_PAT.match(l)
    ]
    if not lines:
        return "sin mensaje de error"

    head = next((m.group(1) for l in lines if (m := _JEST_EXPECT_HEAD.match(l))), None)
    if head:
        details = [l for l in lines if l.startswith(("Expected", "Received"))]
        return " — ".join([head] + details[:2])

    for i, line in enumerate(lines):
        if "Test suite failed to run" in line and i + 1 < len(lines):
            return lines[i + 1]

    return lines[-1]
