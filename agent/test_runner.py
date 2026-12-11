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
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

TESTS_ROOT = Path("tests_generados")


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

    result = subprocess.run(cmd, capture_output=True, text=True, env=_coverage_env(tests_path))

    output = result.stdout + result.stderr
    coverage_pct = _parse_coverage(output) if (repo_path and has_cov) else None
    return _parse_output(output), coverage_pct


def _coverage_env(tests_path: Path, name: str = ".coverage") -> dict:
    """Entorno de pytest con el archivo de datos de coverage dentro de tests_generados/
    (se borra con cada corrida; nunca se lee uno de una corrida anterior)."""
    data_file = tests_path.resolve() / name
    data_file.unlink(missing_ok=True)
    return {**os.environ, "COVERAGE_FILE": str(data_file)}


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

    # HU-23: config única en la raíz de tests_generados (unit + integración en una sola
    # corrida, cobertura total unida). Las configs por carpeta quedan como compatibilidad.
    if (tests_path / "jest.config.js").exists():
        config_dirs = [tests_path]

    results = {}
    coverage_pct: float | None = None
    for cwd in config_dirs:
        shutil.rmtree(cwd / "coverage", ignore_errors=True)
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


def write_jest_config(repo: Path, tests_root: Path = TESTS_ROOT) -> Path:
    """
    Escribe el jest.config.js único de tests_generados/ (HU-23), para unit e integración.

    - rootDir: carpeta común a tests_generados/ y al repo. Jest solo instrumenta archivos
      bajo rootDir: con el repo fuera de la carpeta del agente, la config vieja
      (rootDir '../..') daba cobertura 'Unknown' (N/A).
    - roots: solo tests_generados/ y el repo, para que Jest no recorra toda la carpeta común.
    - testMatch: solo los tests generados (nunca los tests propios del repo).
    - coverageDirectory: tests_generados/coverage, que se borra antes de cada ejecución.
    """
    tests_abs = tests_root.resolve()
    repo_abs = Path(repo).resolve()
    common = Path(os.path.commonpath([tests_abs, repo_abs]))
    rel_tests = os.path.relpath(tests_abs, common)
    rel_repo = os.path.relpath(repo_abs, common)
    rel_repo_glob = "" if rel_repo == "." else rel_repo + "/"
    q = json.dumps
    config = (
        "module.exports = {\n"
        f"  rootDir: {q(str(common))},\n"
        f"  roots: [{q(str(tests_abs))}, {q(str(repo_abs))}],\n"
        f"  testMatch: [{q('<rootDir>/' + rel_tests + '/**/*.test.{js,ts}')}],\n"
        f"  modulePaths: [{q(str(repo_abs))}],\n"
        "  coverageProvider: 'v8',\n"
        f"  collectCoverageFrom: [{q(rel_repo_glob + '**/*.{js,ts}')}, "
        "'!**/node_modules/**', '!**/*.test.{js,ts}', '!**/jest.config.js'],\n"
        f"  coverageDirectory: {q(str(tests_abs / 'coverage'))},\n"
        "};\n"
    )
    tests_root.mkdir(parents=True, exist_ok=True)
    path = tests_root / "jest.config.js"
    path.write_text(config, encoding="utf-8")
    return path


def _parse_jest_coverage(cwd: Path) -> float | None:
    """
    Lee coverage/coverage-summary.json generado por Jest y extrae cobertura de lineas.

    Jest escribe el archivo cuando se usa --coverage --coverageReporters=json-summary.
    La config del agente fija coverageDirectory en <cwd>/coverage, que se borra antes
    de cada ejecución: nunca se lee la cobertura de una corrida anterior.
    Retorna None si el archivo no existe o no puede parsearse.
    """
    summary_path = cwd / "coverage" / "coverage-summary.json"
    if not summary_path.exists():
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
    for pom_path in pom_files:
        maven_root = pom_path.parent
        _clean_jacoco(maven_root)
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

    # HU-23: unit e integración son proyectos Maven distintos sobre las mismas fuentes:
    # la cobertura total es la unión de las líneas cubiertas de todos los jacoco.xml.
    return results, _jacoco_union([p.parent for p in pom_files])


def _clean_jacoco(maven_root: Path) -> None:
    """Borra el reporte y los datos de JaCoCo de una ejecución anterior."""
    shutil.rmtree(maven_root / "target" / "site" / "jacoco", ignore_errors=True)
    (maven_root / "target" / "jacoco.exec").unlink(missing_ok=True)


def _jacoco_lines(maven_root: Path) -> dict | None:
    """{(paquete, archivo, línea): cubierta} de target/site/jacoco/jacoco.xml, o None."""
    jacoco_xml = maven_root / "target" / "site" / "jacoco" / "jacoco.xml"
    if not jacoco_xml.exists():
        return None
    try:
        root = ET.parse(jacoco_xml).getroot()
    except ET.ParseError:
        return None
    lines = {}
    for pkg in root.iter("package"):
        for sf in pkg.findall("sourcefile"):
            for line in sf.findall("line"):
                key = (pkg.get("name", ""), sf.get("name", ""), int(line.get("nr", 0)))
                covered = int(line.get("ci", 0)) > 0
                lines[key] = lines.get(key, False) or covered
    return lines


def _jacoco_union(maven_roots: list) -> float | None:
    """Cobertura de líneas de la unión de los jacoco.xml (una línea cuenta si algún proyecto la cubre)."""
    union: dict = {}
    found = False
    for root in maven_roots:
        lines = _jacoco_lines(root)
        if lines is None:
            continue
        found = True
        for key, covered in lines.items():
            union[key] = union.get(key, False) or covered
    if not found or not union:
        return _parse_jacoco_coverage(maven_roots[0]) if found else None
    return sum(union.values()) / len(union) * 100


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


# ---------------------------------------------------------------------------
# HU-23: cobertura solo de los tests aprobados (re-ejecución final)
# ---------------------------------------------------------------------------

def coverage_of_passed(final: dict, repo_path: str, tests_dir: str = str(TESTS_ROOT)) -> tuple[float | None, list[str]]:
    """
    Re-ejecuta SOLO los tests que terminaron 'passed' (después de la autocorrección)
    y mide la cobertura que dan: pytest con los ids, Jest con -t (alternancia de los
    nombres completos) y Maven con -Dtest=Suite#m1+m2. Unit e integración se unen
    igual que en la cobertura total.

    Returns:
        (cobertura, avisos). Para cada lenguaje con tests generados, si ninguno
        quedó aprobado la cobertura es 0. Se devuelve la del primer lenguaje con
        tests (Python, JS, Java), igual que run(). None si no hay tests.
    """
    warnings: list[str] = []
    tests_path = Path(tests_dir)
    py, js, java = {}, {}, {}
    for tid, info in final.items():
        if tid.split("::", 1)[0].endswith(".py"):
            py[tid] = info
        elif "js_file" in info:
            js[tid] = info
        elif "::" in tid:
            java[tid] = info
    for pct in (
        _passed_cov_pytest(py, repo_path, tests_path),
        _passed_cov_jest(js, tests_path, warnings),
        _passed_cov_maven(java, tests_path),
    ):
        if pct is not None:
            return pct, warnings
    return None, warnings


def _passed(group: dict) -> list:
    return [tid for tid, info in group.items() if info.get("status") == "passed"]


def _passed_cov_pytest(group: dict, repo_path: str, tests_path: Path) -> float | None:
    if not group or not repo_path or importlib.util.find_spec("pytest_cov") is None:
        return None
    ids = _passed(group)
    if not ids:
        return 0.0
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *ids,
           f"--cov={repo_path}", "--cov-report=term-missing"]
    result = subprocess.run(cmd, capture_output=True, text=True,
                            env=_coverage_env(tests_path, ".coverage_aprobados"))
    return _parse_coverage(result.stdout + result.stderr)


def _jest_regex_escape(text: str) -> str:
    return re.sub(r"([.*+?^${}()|\[\]\\/])", r"\\\1", text)


def _passed_cov_jest(group: dict, tests_path: Path, warnings: list) -> float | None:
    if not group or not (tests_path / "jest.config.js").exists():
        return None
    ids = _passed(group)
    if not ids:
        return 0.0
    files = sorted({group[t]["js_file"] for t in ids})
    names = {" ".join(group[t]["js_titles"]) for t in ids if group[t].get("js_titles")}
    # Jest -t filtra por nombre completo: un test no aprobado con el mismo nombre
    # en uno de esos archivos también se ejecutaría.
    clashes = sorted({
        " ".join(info["js_titles"]) for t, info in group.items()
        if info.get("status") != "passed" and info.get("js_titles")
        and info["js_file"] in files and " ".join(info["js_titles"]) in names
    })
    if clashes:
        warnings.append(
            f"Cobertura de aprobados (Jest): {len(clashes)} nombre(s) de test repetido(s) entre "
            f"aprobados y no aprobados; la medición incluye también estos últimos: "
            + "; ".join(clashes[:5])
        )
    cmd = ["npx", "jest", "--json", "--coverage", "--coverageReporters=json-summary",
           "--runTestsByPath", *[str(Path(f).resolve()) for f in files]]
    suite_level = [t for t in ids if not group[t].get("js_titles")]
    if not suite_level:
        cmd += ["-t", "^(" + "|".join(_jest_regex_escape(n) for n in sorted(names)) + ")$"]
    shutil.rmtree(tests_path / "coverage", ignore_errors=True)
    subprocess.run(cmd, capture_output=True, text=True, cwd=str(tests_path))
    return _parse_jest_coverage(tests_path)


def _passed_cov_maven(group: dict, tests_path: Path) -> float | None:
    if not group or not shutil.which("mvn"):
        return None
    poms = [p.parent for p in tests_path.resolve().rglob("pom.xml")]
    if not poms:
        return None
    for root in poms:
        _clean_jacoco(root)
    ids = _passed(group)
    if not ids:
        return 0.0
    # Agrupar Suite#metodo por proyecto Maven (unit/, integration/)
    per_root: dict = {}
    for tid in ids:
        suite, method = tid.split("::", 1)
        simple = suite.split(".")[-1]
        for root in poms:
            if any(root.joinpath("src", "test", "java").rglob(f"{simple}.java")):
                per_root.setdefault(root, {}).setdefault(simple, []).append(method)
                break
    for root, suites in per_root.items():
        selector = ",".join(f"{s}#{'+'.join(ms)}" for s, ms in sorted(suites.items()))
        subprocess.run(["mvn", "test", "--batch-mode", "-fae", f"-Dtest={selector}",
                        "-Dsurefire.failIfNoSpecifiedTests=false"],
                       capture_output=True, text=True, cwd=str(root))
        subprocess.run(["mvn", "jacoco:report", "--batch-mode"],
                       capture_output=True, text=True, cwd=str(root))
    pct = _jacoco_union(list(per_root)) if per_root else None
    return pct if pct is not None else 0.0
