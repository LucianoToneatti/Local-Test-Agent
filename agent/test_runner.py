"""
Runner de tests para Python (pytest), JavaScript/TypeScript (Jest) y Java (Maven).

Detecta automaticamente que tipos de tests hay en el directorio y ejecuta
pytest, Jest y/o Maven segun corresponda. Los resultados se combinan en el mismo
formato {test_id: {status, traceback}}.

Prerequisitos:
- Python: pytest instalado en el entorno activo.
- JavaScript: Node.js y Jest instalados.
- Java: Maven (mvn) instalado. Si no está disponible, el agente lo indica claramente.
"""

import importlib.util
import json
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def run(tests_dir: str, repo_path: str = "") -> tuple[dict, float | None]:
    """
    Ejecuta pytest y/o Jest sobre tests_dir y devuelve resultados y cobertura.

    Args:
        tests_dir: Ruta al directorio con los tests generados.
        repo_path: Ruta al repositorio analizado. Si se provee y pytest-cov
                   esta instalado, se agrega --cov al comando de pytest.

    Returns:
        Tupla (results, coverage_pct) donde results es un dict con formato
        {test_id: {'status': str, 'traceback': str|None}} y coverage_pct es
        el porcentaje de cobertura como float, o None si no esta disponible.
    """
    py_results, py_cov = _run_pytest(tests_dir, repo_path)
    js_results, js_cov = _run_jest(tests_dir)
    java_results, java_cov = _run_maven(tests_dir)
    coverage_pct = py_cov if py_cov is not None else (js_cov if js_cov is not None else java_cov)
    return {**py_results, **js_results, **java_results}, coverage_pct


def _run_pytest(tests_dir: str, repo_path: str = "") -> tuple[dict, float | None]:
    """Ejecuta pytest -v sobre tests_dir y devuelve (resultados, cobertura)."""
    if importlib.util.find_spec("pytest") is None:
        print("[ERROR] pytest no esta instalado. Ejecuta: pip install pytest")
        return {}, None

    tests_path = Path(tests_dir)
    if not tests_path.exists():
        print(f"[ERROR] El directorio de tests no existe: {tests_dir}")
        return {}, None

    cmd = [
        sys.executable, "-m", "pytest", "-v",
        "--continue-on-collection-errors",
        str(tests_path),
    ]

    has_cov = importlib.util.find_spec("pytest_cov") is not None
    if repo_path and has_cov:
        cmd += [f"--cov={repo_path}", "--cov-report=term-missing"]

    result = subprocess.run(cmd, capture_output=True, text=True)

    output = result.stdout + result.stderr
    coverage_pct = _parse_coverage(output) if (repo_path and has_cov) else None
    return _parse_output(output), coverage_pct


def _parse_coverage(output: str) -> float | None:
    """
    Extrae el porcentaje total de cobertura del output de pytest-cov.

    pytest-cov imprime una linea al final del estilo:
      TOTAL   120   30   75%
    """
    match = re.search(r"^TOTAL(?:\s+\d+)+\s+(\d+)%", output, re.MULTILINE)
    if match:
        return float(match.group(1))
    return None


def _run_jest(tests_dir: str) -> tuple[dict, float | None]:
    """
    Ejecuta Jest sobre *.test.js y *.test.ts en tests_dir si los hay.

    Corre Jest una vez por cada subdirectorio que tenga su propio jest.config.js,
    para que unit/ e integration/ puedan tener configuraciones independientes.
    Genera coverage/coverage-summary.json via --coverage --coverageReporters=json-summary.
    """
    tests_path = Path(tests_dir)
    if not tests_path.exists():
        return {}, None

    js_files = list(tests_path.rglob("*.test.js")) + list(tests_path.rglob("*.test.ts"))
    if not js_files:
        return {}, None

    if not shutil.which("node"):
        print("[ERROR] Node.js no esta instalado. Jest requiere Node.js para ejecutar tests JavaScript.")
        print("    Instala Node.js desde https://nodejs.org")
        return {}, None

    # Recolectar los directorios con jest.config.js, en orden de aparicion
    config_dirs: list[Path] = []
    seen: set[Path] = set()
    for f in js_files:
        d = f.parent
        if d not in seen and (d / "jest.config.js").exists():
            config_dirs.append(d)
            seen.add(d)

    if not config_dirs:
        config_dirs = [js_files[0].parent]

    results = {}
    coverage_pct: float | None = None
    for cwd in config_dirs:
        result = subprocess.run(
            ["npx", "jest", "--json", "--coverage", "--coverageReporters=json-summary"],
            capture_output=True,
            text=True,
            cwd=str(cwd),
        )
        results.update(_parse_jest_output(result.stdout))
        if coverage_pct is None:
            coverage_pct = _parse_jest_coverage(cwd)

    return results, coverage_pct


def _parse_jest_coverage(cwd: Path) -> float | None:
    """
    Lee coverage/coverage-summary.json generado por Jest y extrae cobertura de lineas.

    Jest escribe el archivo cuando se usa --coverage --coverageReporters=json-summary.
    Con rootDir: '../..', Jest escribe en rootDir/coverage/ (dos niveles arriba de cwd).
    Se prueban ambas ubicaciones para soportar ambas configuraciones.
    Retorna None si el archivo no existe o no puede parsearse.
    """
    candidates = [
        cwd / "coverage" / "coverage-summary.json",
        cwd.parent.parent / "coverage" / "coverage-summary.json",
    ]
    summary_path = next((p for p in candidates if p.exists()), None)
    if summary_path is None:
        return None
    try:
        data = json.loads(summary_path.read_text(encoding="utf-8"))
        return float(data["total"]["lines"]["pct"])
    except (KeyError, ValueError, OSError):
        return None


def _run_maven(tests_dir: str) -> tuple[dict, float | None]:
    """
    Ejecuta mvn test sobre proyectos Maven encontrados dentro de tests_dir.

    Busca *Test.java recursivamente (no solo en src/test/java/ directo) para
    soportar el caso en que tests_dir sea el directorio raíz de salida
    (tests_generados/) y el proyecto Maven esté en un subdirectorio (unit/).
    Para cada pom.xml encontrado corre Maven y parsea los XMLs de Surefire.
    """
    tests_path = Path(tests_dir).resolve()

    java_files = list(tests_path.rglob("*Test.java"))
    if not java_files:
        return {}, None

    if not shutil.which("mvn"):
        print("[INFO] Maven (mvn) no está instalado.")
        print("    Los tests Java fueron generados pero no se pueden ejecutar.")
        print("    Para instalar Maven:")
        print("    sudo apt install maven")
        pom_files = list(tests_path.rglob("pom.xml"))
        if pom_files:
            print("    Una vez instalado, ejecutá:")
            print(f"    cd {pom_files[0].parent} && mvn test")
        return {}, None

    pom_files = list(tests_path.rglob("pom.xml"))
    if not pom_files:
        print("[ERROR] pom.xml no encontrado. Regenerá los tests.")
        return {}, None

    results = {}
    coverage_pct: float | None = None
    for pom_path in pom_files:
        maven_root = pom_path.parent
        subprocess.run(
            ["mvn", "test", "--batch-mode", "-fae"],
            text=True,
            cwd=str(maven_root),
        )
        subprocess.run(
            ["mvn", "jacoco:report", "--batch-mode"],
            text=True,
            cwd=str(maven_root),
        )
        surefire_dir = maven_root / "target" / "surefire-reports"
        results.update(_parse_surefire_reports(surefire_dir))
        if coverage_pct is None:
            coverage_pct = _parse_jacoco_coverage(maven_root)

    return results, coverage_pct


def _parse_jacoco_coverage(maven_root: Path) -> float | None:
    """
    Lee target/site/jacoco/jacoco.xml generado por el plugin JaCoCo y extrae
    cobertura de lineas: covered / (covered + missed) * 100.

    JaCoCo escribe el XML cuando el pom.xml incluye el plugin con goals
    prepare-agent (fase initialize) y report (fase test).
    Retorna None si el archivo no existe o no puede parsearse.
    """
    jacoco_xml = maven_root / "target" / "site" / "jacoco" / "jacoco.xml"
    if not jacoco_xml.exists():
        return None
    try:
        root = ET.parse(jacoco_xml).getroot()
        for counter in root.findall("counter"):
            if counter.get("type") == "LINE":
                missed = int(counter.get("missed", 0))
                covered = int(counter.get("covered", 0))
                total = covered + missed
                if total > 0:
                    return covered / total * 100
    except ET.ParseError:
        pass
    return None


def _parse_surefire_reports(reports_dir: Path) -> dict:
    """Parsea los XMLs de Surefire y devuelve {test_id: {status, traceback}}."""
    results = {}
    if not reports_dir.exists():
        return results

    for xml_file in reports_dir.glob("TEST-*.xml"):
        try:
            tree = ET.parse(xml_file)
            root = tree.getroot()
            suite_name = root.get("name", xml_file.stem)
            for testcase in root.findall("testcase"):
                method_name = testcase.get("name", "unknown")
                test_id = f"{suite_name}::{method_name}"
                failure = testcase.find("failure")
                error = testcase.find("error")
                skipped = testcase.find("skipped")
                if skipped is not None:
                    results[test_id] = {"status": "skipped", "traceback": None}
                elif failure is not None:
                    results[test_id] = {
                        "status": "failed",
                        "traceback": failure.get("message", failure.text or ""),
                    }
                elif error is not None:
                    results[test_id] = {
                        "status": "error",
                        "traceback": error.get("message", error.text or ""),
                    }
                else:
                    results[test_id] = {"status": "passed", "traceback": None}
        except ET.ParseError:
            pass

    return results


_ANSI_PAT = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(text: str) -> str:
    """Quita los códigos de color ANSI que Jest puede incluir en los mensajes."""
    return _ANSI_PAT.sub("", text)


def _parse_jest_output(stdout: str) -> dict:
    """
    Parsea el JSON de `jest --json` y devuelve {test_id: {status, traceback}}.

    Jest usa la clave 'assertionResults' (no 'testResults') para los tests
    individuales dentro de cada suite, y la ruta del archivo en 'name'
    (versiones viejas usaban 'testFilePath').

    test_id = '<ruta relativa al cwd>::<describe> > <titulo>'. Si un mismo
    nombre completo se repite dentro del archivo, se agrega ' [2]', ' [3]'...
    para que no se pisen. Cada entrada guarda tambien 'js_file' (ruta),
    'js_titles' (describe... + titulo) y 'js_occurrence' (1, 2, ...).

    Si un archivo no llega a ejecutar ningun test (p. ej. 'Cannot find module'
    o un error de sintaxis), Jest devuelve la suite fallida sin assertionResults:
    se registra una entrada con la ruta del archivo como id (sin '::'), status
    'error' y el mensaje de la suite como traceback, igual que los errores de
    coleccion de pytest.
    """
    json_start = stdout.find('{')
    if json_start == -1:
        return {}
    try:
        data = json.loads(stdout[json_start:])
    except (json.JSONDecodeError, ValueError):
        return {}

    results = {}
    cwd = Path.cwd()

    for suite in data.get("testResults", []):
        abs_file = suite.get("name") or suite.get("testFilePath", "")
        try:
            rel_path = str(Path(abs_file).relative_to(cwd))
        except ValueError:
            rel_path = abs_file

        assertions = suite.get("assertionResults", [])
        if not assertions and suite.get("status") == "failed":
            results[rel_path] = {
                "status": "error",
                "traceback": strip_ansi(suite.get("message") or "") or None,
                "js_file": rel_path,
            }
            continue

        seen: dict[str, int] = {}
        for test in assertions:
            title = test.get("title", "unknown")
            titles = list(test.get("ancestorTitles") or []) + [title]
            full_name = " > ".join(titles)
            seen[full_name] = seen.get(full_name, 0) + 1
            occurrence = seen[full_name]
            status_raw = test.get("status", "failed")
            status = "passed" if status_raw == "passed" else "failed"
            failure_msgs = test.get("failureMessages", [])
            traceback = strip_ansi("\n".join(failure_msgs)) if failure_msgs else None
            test_id = f"{rel_path}::{full_name}"
            if occurrence > 1:
                test_id += f" [{occurrence}]"
            results[test_id] = {
                "status": status,
                "traceback": traceback,
                "js_file": rel_path,
                "js_titles": titles,
                "js_occurrence": occurrence,
            }

    return results


def _parse_output(output: str) -> dict:
    """
    Parsea el stdout de pytest -v y extrae resultados por test_id.

    El formato de una linea de resultado en pytest -v es:
      path/test_file.py::test_nombre STATUS
    donde STATUS es PASSED, FAILED o ERROR.

    Tambien captura collection errors (ImportError, ModuleNotFoundError al
    importar el modulo de test), que pytest reporta como:
      ERROR path/test_file.py
    sin ::nombre de funcion. Estos se registran con el path del archivo como key.
    """
    results = {}

    line_re = re.compile(
        r"^([\w/\\.:-]+::\w+)\s+(PASSED|FAILED|ERROR)", re.MULTILINE
    )
    for match in line_re.finditer(output):
        test_id = match.group(1)
        status = match.group(2).lower()
        results[test_id] = {"status": status, "traceback": None}

    # Collection errors: el archivo no pudo importarse; pytest no llega a
    # enumerar tests individuales. El key es la ruta del archivo (sin ::nombre).
    coll_re = re.compile(r"^ERROR\s+([\w/\\. :-]+\.py)", re.MULTILINE)
    for match in coll_re.finditer(output):
        file_path = match.group(1)
        if file_path not in results:
            results[file_path] = {"status": "error", "traceback": None}

    _attach_tracebacks(output, results)
    _attach_collection_tracebacks(output, results)

    return results


def _attach_collection_tracebacks(output: str, results: dict) -> None:
    """
    Captura bloques de error de coleccion (ERROR collecting path/file.py)
    y los adjunta al test_id correspondiente (ruta del archivo, sin ::nombre).
    """
    block_re = re.compile(
        r"_{5,}\s+ERROR collecting\s+([\w/\\. :-]+\.py)\s+_{5,}\n(.*?)(?=_{5,}|={5,}|\Z)",
        re.DOTALL,
    )
    for match in block_re.finditer(output):
        file_path = match.group(1)
        traceback_text = match.group(2).strip()
        if file_path in results:
            results[file_path]["traceback"] = traceback_text


def _attach_tracebacks(output: str, results: dict) -> None:
    """
    Busca los bloques de traceback en el output de pytest y los asigna
    al test_id correspondiente en el dict results (modifica in-place).

    pytest -v genera bloques con el patron:
      _________________________ test_nombre _________________________
      ...traceback...
      ========================= short test summary ===================
    """
    # Captura: header _____func_____ seguido del cuerpo hasta el proximo separador
    block_re = re.compile(
        r"_{5,}\s+(\w+)\s+_{5,}\n(.*?)(?=_{5,}|={5,}|\Z)",
        re.DOTALL,
    )
    for match in block_re.finditer(output):
        func_name = match.group(1)
        traceback_text = match.group(2).strip()
        for test_id in results:
            if test_id.endswith(f"::{func_name}"):
                results[test_id]["traceback"] = traceback_text
                break
