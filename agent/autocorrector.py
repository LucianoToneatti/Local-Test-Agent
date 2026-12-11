"""
Autocorrector de tests fallidos.

Itera los tests con status 'failed' o 'error' del dict producido por test_runner.run(),
clasifica cada error como corregible o posible_bug, y para los corregibles llama al LLM
hasta 3 veces por test_id. Los posible_bug se registran sin intentar corrección.

Clasificación:
  posible_bug  — AssertionError con dos valores distintos extraíbles (el test es
                 correcto pero el código falla).
  corregible   — cualquier otro error (sintaxis, imports, NameError, TypeError, etc.)
"""

import ast
import re
import subprocess
import sys
from pathlib import Path

from agent.ast_extractor import extract
from agent.correction_targets import JavaTarget, JsTarget
from agent.llm_client import LLMClient
from agent.oracles import find_violation
from agent.repo_explorer import explore
from prompts.prompt_builder import clean_response, correction_template
_MAX_ATTEMPTS = 3
_MAX_AUTOCORRECT = 30

# Patrones para detectar comparaciones de valores en AssertionError.
# Cada patrón indica qué grupo es el valor esperado y cuál el obtenido:
#   "pytest_assert"  -> assert <obtenido> == <esperado> (convención assert f(x) == valor;
#                       se invierte si el traceback muestra que la llamada está a la derecha)
#   "actual_first"   -> grupo 1 = obtenido, grupo 2 = esperado
#   "expected_first" -> grupo 1 = esperado, grupo 2 = obtenido
_JEST_EXPECTED_RECEIVED = re.compile(
    r'^\s*Expected:\s*(?!not\s)(\S.*?)\s*\n\s*Received:\s*(\S.*?)\s*$', re.MULTILINE
)

_ASSERT_VALUE_PATTERNS = [
    # pytest línea de detalle: "E       assert 12 == 11"
    (re.compile(r'^E\s+assert\s+(.+?)\s*==\s*(.+)$', re.MULTILINE), "pytest_assert"),
    # pytest inline: "AssertionError: assert 4 == 5"
    (re.compile(r'AssertionError:\s*assert\s+(.+?)\s*==\s*(.+)', re.IGNORECASE), "pytest_assert"),
    # pytest con 'is' entre literales: "E       assert False is True"
    (re.compile(r'^E\s+assert\s+(True|False|None)\s+is\s+(True|False|None)\s*$', re.MULTILINE), "pytest_assert"),
    (re.compile(r'AssertionError:\s*assert\s+(True|False|None)\s+is\s+(True|False|None)\b'), "pytest_assert"),
    # Jest (toBe, toEqual con valores simples, toBeCloseTo): "Expected: 3" + "Received: 2".
    # Se excluye ".not" ("Expected: not 3"), que no tiene un valor esperado concreto.
    (_JEST_EXPECTED_RECEIVED, "expected_first"),
    # JUnit assertEquals(expected, actual): "expected: <4> but was: <5>"
    (re.compile(r'expected:\s*<([^>]+)>\s*but was:\s*<([^>]+)>', re.IGNORECASE), "expected_first"),
    # pytest approx: "Obtained: 50.0" + "Expected: 25.0"
    (re.compile(r'Obtained:\s*(.+?)\n\s*Expected:\s*(.+)', re.IGNORECASE), "actual_first"),
    # genérico: "expected 4 but was 5" / "expected 4 got 5"
    (re.compile(r'expected:?\s+(.+?)\s+(?:but was|got|actual):?\s+(.+)', re.IGNORECASE), "expected_first"),
    # AssertionError con !=: "AssertionError: 4 != 5" (unittest assertEqual(first, second))
    (re.compile(r'AssertionError:\s*(.+?)\s*!=\s*(.+)', re.IGNORECASE), "expected_first"),
]

# Forma de veracidad (HU-19): el valor calculado es falsy/truthy y el test esperaba lo contrario.
#   pytest: "E       assert False" + "E        +  where False = es_bisiesto(2000)"
#   pytest: "E       assert not True" + "E        +  where True = f(1)"
#   Jest:   "expect(received).toBeTruthy()" ... "Received: false"
# (JUnit assertTrue ya da "expected: <true> but was: <false>".)
_TRUTHINESS_PATTERNS = [
    (re.compile(r'^E\s+assert\s+(False|None|0|\'\'|""|\[\]|\{\})\s*\n(?:E.*\n)*?E\s+\+\s+where\s+\1\s+=\s+\S',
                re.MULTILINE), "True"),
    (re.compile(r'^E\s+assert\s+not\s+(\S.*?)\s*\n(?:E.*\n)*?E\s+\+\s+where\s+\1\s+=\s+\S', re.MULTILINE), "False"),
    (re.compile(r'expect\(received\)\.toBeTruthy\(\)\s*\n(?:\s*\n)*\s*Received:\s*(\S.*?)\s*$', re.MULTILINE), "truthy"),
    (re.compile(r'expect\(received\)\.toBeFalsy\(\)\s*\n(?:\s*\n)*\s*Received:\s*(\S.*?)\s*$', re.MULTILINE), "falsy"),
]

# pytest explica de dónde sale cada valor: "+  where 4 = restar(-1, -5)"
_PYTEST_WHERE_PAT = re.compile(r'^E?\s*\+\s*where\s+(.+?)\s+=\s+\S', re.MULTILINE)
# Línea fuente del assert que falló: ">       assert restar(-1, -5) == -4"
_PYTEST_SOURCE_PAT = re.compile(r'^>\s+assert\s+(.+?)\s*==\s*(.+)$', re.MULTILINE)

# Motivos por los que un test queda sin_resolver (se muestran en el reporte).
REASON_OUT_OF_CAP = "omitido_por_volumen"
REASON_IMPORT = "import_error"
REASON_EXHAUSTED = "intentos_agotados"
REASON_NOT_LOCATED = "no_localizable"
REASON_ORACLE_CHANGED = "valor_esperado_modificado"
REASON_BUG_AFTER_FIX = "bug_tras_correccion"
REASON_DISABLED = "autocorreccion_desactivada"


def autocorrect(results: dict, repo_path: str, client=None, enabled: bool = True) -> dict:
    """
    Clasifica y corrige tests fallidos hasta 3 intentos por test_id.

    Args:
        results: Dict producido por test_runner.run().
                 Formato: {test_id: {'status': str, 'traceback': str|None}}
        repo_path: Ruta al repositorio analizado.
        client: Cliente LLM a usar. Si es None crea OllamaClient() por defecto.
        enabled: False con --sin-autocorreccion (HU-24): se clasifica igual (import /
                 posible bug, sin LLM) y el resto queda 'sin_resolver' con motivo
                 'autocorreccion_desactivada'. No se llama al LLM ni se toca ningún test.

    Returns:
        Dict con mismo formato que results. Posibles status finales:
        - 'passed':       corregido exitosamente (incluye 'attempts').
        - 'sin_resolver': no se pudo corregir. Incluye 'reason' (ver REASON_*)
                          y 'attempts' (intentos reales con el LLM, puede ser []).
        - 'posible_bug':  AssertionError con valores concretos — no se intenta
                          corrección. Incluye campos 'expected' y 'actual'.
        No modifica tests que ya tenían status 'passed'.

    Orden: primero se clasifica cada fallido (error de import / posible bug /
    corregible) y recién después se aplica el tope de _MAX_AUTOCORRECT, solo
    sobre los corregibles. Los de import y los posibles bugs no ocupan lugar.
    """
    if client is None and enabled:
        client = LLMClient()
    final = dict(results)

    correctable = []
    for test_id, info in results.items():
        if info["status"] not in ("failed", "error"):
            continue
        if _is_import_error(info.get("traceback")):
            final[test_id] = {
                "status": "sin_resolver",
                "traceback": info.get("traceback"),
                "reason": REASON_IMPORT,
                "attempts": [],
            }
        elif _classify_error(info.get("traceback")) == "posible_bug":
            final[test_id] = _mark_as_possible_bug(info)
        else:
            correctable.append(test_id)

    if not enabled:
        for test_id in correctable:
            final[test_id] = {
                "status": "sin_resolver",
                "traceback": results[test_id].get("traceback"),
                "reason": REASON_DISABLED,
                "attempts": [],
            }
        return final

    for test_id in correctable[_MAX_AUTOCORRECT:]:
        final[test_id] = {
            "status": "sin_resolver",
            "traceback": results[test_id].get("traceback"),
            "reason": REASON_OUT_OF_CAP,
            "attempts": [],
        }

    for test_id in correctable[:_MAX_AUTOCORRECT]:
        final[test_id] = _correct_test(client, test_id, results[test_id], repo_path)

    return final


# Python: ModuleNotFoundError / ImportError. Jest: "Cannot find module 'x' from 'y'".
_IMPORT_ERROR_PAT = re.compile(r'\b(ModuleNotFoundError|ImportError)\b|Cannot find module\b')

_JUNIT_ASSERT_PAT = re.compile(r'expected:\s*<[^>]+>\s*but was:\s*<[^>]+>', re.IGNORECASE)


def _is_import_error(traceback: str | None) -> bool:
    if not traceback:
        return False
    return bool(_IMPORT_ERROR_PAT.search(traceback))


def _classify_error(traceback: str | None) -> str:
    """
    Clasifica el error como 'posible_bug' o 'corregible'.

    Es 'posible_bug' cuando el traceback indica una discrepancia de valores
    concreta (expected ≠ actual): AssertionError de pytest con valores extraíbles
    (incluye 'assert False is True'), el formato JUnit 'expected: <X> but was: <Y>'
    o el formato Jest 'Expected: X / Received: Y'.
    Cualquier otro error (NameError, TypeError, ImportError, etc.) es 'corregible'.
    """
    if not traceback:
        return "corregible"
    has_assert = "AssertionError" in traceback
    has_junit = bool(_JUNIT_ASSERT_PAT.search(traceback))
    has_jest = bool(_JEST_EXPECTED_RECEIVED.search(traceback)) or "expect(received).toBe" in traceback
    if not has_assert and not has_junit and not has_jest:
        return "corregible"
    expected, actual = _extract_assert_values(traceback)
    if expected is not None and actual is not None and expected != actual:
        return "posible_bug"
    return "corregible"


def _extract_assert_values(traceback: str) -> tuple[str | None, str | None]:
    """
    Intenta extraer (expected, actual) de un traceback con AssertionError.
    Retorna (None, None) si no encuentra el patrón.
    """
    for pattern, expected in _TRUTHINESS_PATTERNS:
        m = pattern.search(traceback)
        if m:
            return expected, m.group(1).strip()
    for pattern, order in _ASSERT_VALUE_PATTERNS:
        m = pattern.search(traceback)
        if not m:
            continue
        first, second = m.group(1).strip(), m.group(2).strip()
        if order == "expected_first":
            return first, second
        if order == "actual_first":
            return second, first
        # pytest_assert: por convención "assert <obtenido> == <esperado>"
        if _pytest_call_is_on_right(traceback, first, second):
            return first, second
        return second, first
    return None, None


def _pytest_call_is_on_right(traceback: str, left_val: str, right_val: str) -> bool:
    """
    Decide si en 'assert A == B' el valor calculado (la llamada) es B.

    1. pytest agrega '+  where <valor> = <expresión>' para los valores calculados:
       si solo el valor derecho aparece ahí, la llamada está a la derecha.
    2. Si no hay 'where', mira la línea fuente '>   assert ... == ...': la llamada
       está a la derecha si solo el lado derecho contiene paréntesis.
    """
    where_vals = {v.strip() for v in _PYTEST_WHERE_PAT.findall(traceback)}
    if where_vals:
        if right_val in where_vals and left_val not in where_vals:
            return True
        if left_val in where_vals:
            return False
    src = _PYTEST_SOURCE_PAT.search(traceback)
    if src:
        left_src, right_src = src.group(1), src.group(2)
        return "(" in right_src and "(" not in left_src
    return False


def _mark_as_possible_bug(info: dict) -> dict:
    """Construye el dict de resultado para un test clasificado como posible_bug."""
    tb = info.get("traceback") or ""
    expected, actual = _extract_assert_values(tb)
    return {
        "status": "posible_bug",
        "traceback": tb,
        "expected": expected,
        "actual": actual,
    }


def _correct_test(client: LLMClient, test_id: str, info: dict, repo_path: str) -> dict:
    """
    Intenta corregir un test fallido (Python, JS o Java) hasta _MAX_ATTEMPTS veces.

    Cada intento: prompt de corrección del lenguaje (con el traceback más reciente)
    -> limpiar la respuesta -> validar sintaxis -> verificar oráculos -> reemplazar
    solo ese bloque en el archivo -> re-ejecutar solo ese test.

    Protección de oráculos: si la corrección cambia un valor esperado, una entrada,
    una tolerancia o una excepción esperada del test ORIGINAL (o borra la aserción),
    se rechaza en el acto, no se toca el archivo y el test queda 'posible_bug' con
    motivo 'valor_esperado_modificado'. Si tras una corrección el test falla por
    valor (esperado != obtenido), se conserva la corrección y queda 'posible_bug'
    con motivo 'bug_tras_correccion'. Si se agotan los intentos, se restaura el
    bloque original.
    """
    attempts = []
    target = _target_for(test_id, info)
    original = target.read_block() if target is not None else None
    if original is None:
        return {
            "status": "sin_resolver",
            "traceback": info.get("traceback"),
            "reason": REASON_NOT_LOCATED,
            "attempts": attempts,
        }

    template = correction_template(target.language)
    signatures = target.signatures(repo_path)
    traceback = info.get("traceback") or ""
    current = original
    status = info["status"]
    replaced = False

    for _ in range(_MAX_ATTEMPTS):
        prompt = template.build(code=current, traceback=traceback, module_signatures=signatures)
        raw = client.generate(prompt.user, system=prompt.system)
        corrected_code = target.clean(raw)
        attempts.append({"traceback": traceback or None, "generated_code": corrected_code})

        if not target.syntax_ok(corrected_code):
            continue

        violation = find_violation(original, corrected_code, target.language)
        if violation is not None:
            if replaced:
                target.replace_block(original)
            orig_assert, proposed_assert = violation
            expected, actual = _extract_assert_values(info.get("traceback") or "")
            return {
                "status": "posible_bug",
                "traceback": info.get("traceback"),
                "reason": REASON_ORACLE_CHANGED,
                "expected": expected,
                "actual": actual,
                "original_assertion": orig_assert,
                "proposed_assertion": proposed_assert,
                "attempts": attempts,
            }

        target.replace_block(corrected_code)
        replaced = True
        status, new_traceback = target.rerun()
        if status == "passed":
            return {"status": "passed", "traceback": None, "attempts": attempts}
        if _classify_error(new_traceback) == "posible_bug":
            # La corrección arregló el error (p. ej. ReferenceError) sin tocar los oráculos
            # y ahora el test falla por valor: misma regla que en la clasificación inicial.
            # Se conserva la corrección y no se le vuelve a pedir nada al LLM.
            expected, actual = _extract_assert_values(new_traceback)
            return {
                "status": "posible_bug",
                "traceback": new_traceback,
                "reason": REASON_BUG_AFTER_FIX,
                "expected": expected,
                "actual": actual,
                "attempts": attempts,
            }
        traceback = new_traceback or traceback
        current = corrected_code

    if replaced:
        target.replace_block(original)
    return {
        "status": "sin_resolver",
        "traceback": traceback or info.get("traceback"),
        "reason": REASON_EXHAUSTED if attempts else REASON_NOT_LOCATED,
        "attempts": attempts,
    }


def _target_for(test_id: str, info: dict):
    """Elige el adaptador según el test: Python (.py), JS (.js/.ts) o Java (Suite::metodo)."""
    file_part = info.get("js_file") or test_id.split("::", 1)[0]
    suffix = Path(file_part).suffix
    if suffix == ".py":
        return PythonTarget.from_result(test_id)
    if suffix in (".js", ".ts") or "js_titles" in info:
        return JsTarget.from_result(test_id, info)
    # Java: 'paquete.Suite::metodo' (el "sufijo" de Path sería '.Suite', no una extensión)
    if "::" in test_id and suffix not in (".py", ".js", ".ts", ".mjs", ".cjs"):
        return JavaTarget.from_result(test_id, info)
    return None


class PythonTarget:
    """Adaptador de pytest: función test_* en un archivo .py."""

    language = "python"

    def __init__(self, test_file: Path, func_name: str, test_id: str):
        self.file = test_file
        self.func = func_name
        self.test_id = test_id

    @classmethod
    def from_result(cls, test_id: str):
        test_file, func_name = _split_test_id(test_id)
        return None if test_file is None else cls(test_file, func_name, test_id)

    def read_block(self) -> str | None:
        return _extract_function(self.file, self.func)

    def clean(self, raw: str) -> str:
        code = clean_response(raw, strip_imports=True)
        try:
            tree = ast.parse(code)
        except SyntaxError:
            return code
        funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
        if not funcs:
            return code
        chosen = next((f for f in funcs if f.name == self.func), funcs[0])
        block = "\n".join(code.splitlines()[chosen.lineno - 1 - len(chosen.decorator_list):chosen.end_lineno])
        if chosen.name != self.func:
            block = re.sub(r"\bdef\s+" + re.escape(chosen.name) + r"\s*\(", f"def {self.func}(", block, count=1)
        return block

    def syntax_ok(self, code: str) -> bool:
        try:
            ast.parse(code)
            return True
        except SyntaxError:
            return False

    def replace_block(self, code: str) -> None:
        _replace_function(self.file, self.func, code)

    def rerun(self) -> tuple[str, str | None]:
        return _rerun_test_with_traceback(self.test_id)

    def signatures(self, repo_path: str) -> str:
        return _get_module_signatures(self.file, repo_path)


def _split_test_id(test_id: str):
    """
    Separa 'path/test_file.py::test_nombre' en (Path('path/test_file.py'), 'test_nombre').
    Retorna (None, None) si el formato no es válido.
    """
    if "::" not in test_id:
        return None, None
    file_part, func_name = test_id.rsplit("::", 1)
    test_file = Path(file_part)
    if not test_file.exists():
        return None, None
    return test_file, func_name


def _extract_function(test_file: Path, func_name: str) -> str | None:
    """
    Extrae el código fuente de la función `func_name` en `test_file` usando AST.
    Retorna None si no se puede leer o la función no existe.
    """
    try:
        source = test_file.read_text(encoding="utf-8")
    except OSError:
        return None

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None

    lines = source.splitlines()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            return "\n".join(lines[node.lineno - 1 : node.end_lineno])
    return None


def _replace_function(test_file: Path, func_name: str, new_code: str) -> None:
    """
    Reemplaza la función `func_name` en `test_file` con `new_code`.
    Solo modifica las líneas de esa función — el resto del archivo no cambia.
    """
    try:
        source = test_file.read_text(encoding="utf-8")
        tree = ast.parse(source)
    except (OSError, SyntaxError):
        return

    lines = source.splitlines(keepends=True)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            start = node.lineno - 1
            end = node.end_lineno
            new_lines = [line + "\n" for line in new_code.splitlines()]
            lines[start:end] = new_lines
            test_file.write_text("".join(lines), encoding="utf-8")
            return


def _get_module_signatures(test_file: Path, repo_path: str) -> str:
    """
    Infiere el módulo bajo test desde el nombre del archivo de test.
    Convención: test_calculadora.py → buscar calculadora.py en repo_path.
    Retorna las firmas de funciones como string, o '' si no se encuentra.
    """
    stem = test_file.stem  # e.g. "test_calculadora"
    if not stem.startswith("test_"):
        return ""
    module_stem = stem[len("test_"):]  # e.g. "calculadora"

    matches = list(Path(repo_path).rglob(f"{module_stem}.py"))
    if not matches:
        return ""

    try:
        files = explore(repo_path)
        ast_result = extract(files, repo_path)
    except Exception:
        return ""

    for rel_path, file_info in ast_result.items():
        if Path(rel_path).stem == module_stem:
            lines = []
            for func in file_info.get("functions", []):
                params = ", ".join(func.get("params", []))
                lines.append(f"def {func['name']}({params}): ...")
            return "\n".join(lines)
    return ""


def _rerun_test_with_traceback(test_id: str) -> tuple[str, str | None]:
    """Re-corre solo test_id con pytest. Retorna (status, traceback del nuevo fallo)."""
    from agent.test_runner import _parse_output

    cmd = [sys.executable, "-m", "pytest", "-v", test_id]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode == 0:
        return "passed", None
    output = (result.stdout or "") + (result.stderr or "")
    parsed = _parse_output(output)
    info = parsed.get(test_id) or next(iter(parsed.values()), None)
    status = "error" if "error" in output.lower() and not info else (info or {}).get("status", "failed")
    return status, (info or {}).get("traceback") or output[-3000:] or None


def _rerun_test(test_id: str) -> str:
    """
    Re-corre solo el test_id específico con pytest.
    Retorna 'passed', 'failed' o 'error'.
    """
    cmd = [sys.executable, "-m", "pytest", "-v", test_id]
    result = subprocess.run(cmd, capture_output=True, text=True)

    if result.returncode == 0:
        return "passed"
    if "error" in result.stdout.lower() or "error" in result.stderr.lower():
        return "error"
    return "failed"
