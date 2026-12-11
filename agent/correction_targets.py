"""
Adaptadores del autocorrector para JavaScript (Jest) y Java (JUnit 5) — HU-19.

Cada adaptador sabe, para un test fallido:
  - read_block():        extraer el bloque test()/it() o el método @Test,
  - clean(raw):          quedarse con el bloque de la respuesta del LLM (con el
                         mismo título / nombre que el original),
  - syntax_ok(code):     validar la sintaxis antes de tocar el archivo,
  - replace_block(code): reemplazar solo ese bloque en el archivo,
  - rerun():             re-ejecutar solo ese test -> (status, traceback),
  - signatures(repo):    contexto del código bajo prueba para el prompt.
El adaptador de Python está en autocorrector.py.
"""

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from agent.ast_extractor import extract
from agent.code_scanner import (
    find_java_methods,
    find_js_test_blocks,
    locate_js_test,
    reindent,
)
from agent.repo_explorer import explore
from agent.test_runner import _parse_jest_output, _parse_surefire_reports
from prompts.prompt_builder import clean_response


def _line_start(src: str, idx: int) -> int:
    return src.rfind("\n", 0, idx) + 1


class JsTarget:
    language = "javascript"

    def __init__(self, test_file: Path, titles: list, occurrence: int = 1):
        self.file = test_file
        self.titles = list(titles)
        self.occurrence = occurrence

    @classmethod
    def from_result(cls, test_id: str, info: dict):
        file_part = info.get("js_file") or test_id.split("::", 1)[0]
        titles = info.get("js_titles")
        occurrence = info.get("js_occurrence", 1)
        if not titles:
            if "::" not in test_id:
                return None
            name = test_id.split("::", 1)[1]
            m = re.match(r"^(.*) \[(\d+)\]$", name)
            if m:
                name, occurrence = m.group(1), int(m.group(2))
            titles = name.split(" > ")
        path = Path(file_part)
        return cls(path, titles, occurrence) if path.is_file() else None

    def _locate(self):
        src = self.file.read_text(encoding="utf-8")
        return src, locate_js_test(src, self.titles, self.occurrence)

    def read_block(self) -> str | None:
        src, block = self._locate()
        if block is None:
            return None
        return src[_line_start(src, block.start):block.end]

    def clean(self, raw: str) -> str:
        code = clean_response(raw, strip_imports=True, language="javascript")
        blocks = find_js_test_blocks(code)
        if not blocks:
            return code
        chosen = next((b for b in blocks if b.titles[-1] == self.titles[-1]), blocks[0])
        block = code[chosen.start:chosen.end]
        if chosen.titles[-1] != self.titles[-1]:
            block = _replace_js_title(block, self.titles[-1])
        return block

    def syntax_ok(self, code: str) -> bool:
        if not find_js_test_blocks(code):
            return False
        if not shutil.which("node"):
            return True
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tmp:
            tmp.write(code)
        try:
            return subprocess.run(["node", "--check", tmp.name], capture_output=True, text=True).returncode == 0
        finally:
            os.unlink(tmp.name)

    def replace_block(self, code: str) -> None:
        src, block = self._locate()
        if block is None:
            return
        start = _line_start(src, block.start)
        indent = src[start:block.start]
        indent = indent if not indent.strip() else ""
        new_src = src[:start] + reindent(code, indent) + src[block.end:]
        self.file.write_text(new_src, encoding="utf-8")

    def _jest_cwd(self) -> Path:
        for parent in self.file.resolve().parents:
            if (parent / "jest.config.js").exists():
                return parent
        return self.file.resolve().parent

    def rerun(self) -> tuple[str, str | None]:
        pattern = "^" + _js_regex_escape(" ".join(self.titles)) + "$"
        result = subprocess.run(
            ["npx", "jest", "--json", "--coverage=false", "--runTestsByPath",
             str(self.file.resolve()), "-t", pattern],
            capture_output=True, text=True, cwd=str(self._jest_cwd()),
        )
        parsed = _parse_jest_output(result.stdout)
        for tid, info in parsed.items():
            if info.get("js_titles") == self.titles and info.get("js_occurrence", 1) == self.occurrence:
                return info["status"], info.get("traceback")
        for tid, info in parsed.items():
            if "js_titles" not in info:  # la suite no pudo correr (p. ej. error de sintaxis)
                return "error", info.get("traceback")
        return "error", (result.stderr or result.stdout)[-2000:] or None

    def signatures(self, repo_path: str) -> str:
        stem = self.file.name.split(".test.")[0]
        wanted = {stem, *stem.split("_")}
        try:
            ast_result = extract(explore(repo_path), repo_path)
        except Exception:
            return ""
        lines = []
        for rel_path, info in ast_result.items():
            if Path(rel_path).suffix in (".js", ".ts") and Path(rel_path).stem in wanted:
                for func in info.get("functions", []):
                    lines.append(f"function {func['name']}({', '.join(func.get('params', []))}) {{ ... }}")
                for cls in info.get("classes", []):
                    for m in cls.get("methods", []):
                        lines.append(f"{cls['name']}.{m['name']}({', '.join(m.get('params', []))})")
        return "\n".join(lines)


def _js_regex_escape(text: str) -> str:
    return re.sub(r"([.*+?^${}()|\[\]\\/])", r"\\\1", text)


def _replace_js_title(block: str, title: str) -> str:
    m = re.match(r"(\s*(?:test|it)(?:\.\w+)?\s*\(\s*)(['\"`])((?:\\.|(?!\2).)*)\2", block, re.DOTALL)
    if not m:
        return block
    escaped = title.replace("\\", "\\\\").replace("'", "\\'")
    return block[:m.start(2)] + "'" + escaped + "'" + block[m.end():]


class JavaTarget:
    language = "java"

    def __init__(self, test_file: Path, suite: str, method: str):
        self.file = test_file
        self.suite = suite
        self.method = method

    @classmethod
    def from_result(cls, test_id: str, info: dict, tests_root: Path = Path("tests_generados")):
        if "::" not in test_id:
            return None
        suite, method = test_id.split("::", 1)
        simple = suite.split(".")[-1]
        if not tests_root.is_dir():
            return None
        for candidate in sorted(tests_root.rglob(f"{simple}.java")):
            if "src/test/java" in candidate.as_posix():
                return cls(candidate, suite, method)
        return None

    @property
    def maven_root(self) -> Path:
        for parent in self.file.resolve().parents:
            if (parent / "pom.xml").exists():
                return parent
        return self.file.resolve().parent

    def _locate(self):
        src = self.file.read_text(encoding="utf-8")
        return src, find_java_methods(src).get(self.method)

    def read_block(self) -> str | None:
        src, m = self._locate()
        return None if m is None else src[m.start:m.end]

    def clean(self, raw: str) -> str:
        code = clean_response(raw, language="java")
        methods = find_java_methods(code)
        if not methods:
            return code
        name = self.method if self.method in methods else next(iter(methods))
        m = methods[name]
        block = code[m.start:m.end]
        if name != self.method:
            block = re.sub(r"\bvoid\s+" + re.escape(name) + r"\s*\(", f"void {self.method}(", block, count=1)
        return block

    def syntax_ok(self, code: str) -> bool:
        from agent.test_generator import _is_embeddable_java_block
        return _is_embeddable_java_block(code) and self.method in find_java_methods(code)

    def replace_block(self, code: str) -> None:
        src, m = self._locate()
        if m is None:
            return
        self.file.write_text(src[:m.start] + reindent(code, m.indent) + src[m.end:], encoding="utf-8")

    def rerun(self) -> tuple[str, str | None]:
        simple = self.suite.split(".")[-1]
        reports = self.maven_root / "target" / "surefire-reports"
        for stale in reports.glob(f"TEST-*{simple}.xml") if reports.exists() else []:
            stale.unlink()
        result = subprocess.run(
            ["mvn", "test", "--batch-mode", f"-Dtest={simple}#{self.method}",
             "-Dsurefire.failIfNoSpecifiedTests=false", "-Djacoco.skip=true"],
            capture_output=True, text=True, cwd=str(self.maven_root),
        )
        parsed = _parse_surefire_reports(reports)
        for tid, info in parsed.items():
            if tid.split("::", 1)[0].split(".")[-1] == simple and tid.endswith(f"::{self.method}"):
                return info["status"], info.get("traceback")
        errors = [l for l in result.stdout.splitlines() if "[ERROR]" in l and ".java" in l]
        return "error", "\n".join(errors[:20]) or result.stdout[-2000:] or None

    def signatures(self, repo_path: str) -> str:
        """Código fuente de las clases bajo prueba (las que aparecen en el nombre de la suite)."""
        simple = self.suite.split(".")[-1]
        sources = []
        for java in sorted(Path(repo_path).rglob("*.java")):
            if java.stem in simple:
                try:
                    sources.append(java.read_text(encoding="utf-8"))
                except OSError:
                    pass
        return "\n\n".join(sources)[:8000]
