"""
Escáner léxico mínimo para código JavaScript y Java (HU-19).

No es un parser completo: recorre el texto saltando strings, template literals,
comentarios y (en JS) literales de expresión regular, para poder:
  - encontrar el paréntesis / llave que cierra uno dado,
  - ubicar los bloques test()/it() de Jest (con sus describe() ancestros),
  - ubicar un método de JUnit por nombre (con sus anotaciones),
  - partir argumentos por comas de primer nivel.

Todas las posiciones son índices de caracteres sobre el texto original.
"""

import re
from dataclasses import dataclass

_OPEN_TO_CLOSE = {"(": ")", "{": "}", "[": "]"}

# Caracteres tras los cuales un '/' en JS empieza un literal de regex (y no es división).
_JS_REGEX_PREV = set("(,=:[!&|?{};+-*%<>~^") | {""}


def _skip_string(src: str, i: int) -> int:
    """i apunta a una comilla (', ", `). Devuelve el índice siguiente al cierre."""
    quote = src[i]
    j = i + 1
    n = len(src)
    while j < n:
        c = src[j]
        if c == "\\":
            j += 2
            continue
        if c == quote:
            return j + 1
        if quote != "`" and c == "\n":
            return j  # string sin cerrar: cortar en el fin de línea
        j += 1
    return n


def _skip_regex(src: str, i: int) -> int:
    """i apunta al '/' inicial de un literal de regex JS. Devuelve el índice tras flags."""
    j = i + 1
    n = len(src)
    in_class = False
    while j < n:
        c = src[j]
        if c == "\\":
            j += 2
            continue
        if c == "\n":
            return j
        if c == "[":
            in_class = True
        elif c == "]":
            in_class = False
        elif c == "/" and not in_class:
            j += 1
            while j < n and src[j].isalpha():
                j += 1
            return j
        j += 1
    return n


def _prev_significant(src: str, i: int) -> str:
    j = i - 1
    while j >= 0 and src[j] in " \t\r\n":
        j -= 1
    return src[j] if j >= 0 else ""


def skip_non_code(src: str, i: int, language: str) -> int:
    """
    Si en i empieza un string, comentario o regex, devuelve el índice donde termina.
    Si no, devuelve i sin cambios.
    """
    c = src[i]
    nxt = src[i + 1] if i + 1 < len(src) else ""
    if c == "/" and nxt == "/":
        end = src.find("\n", i)
        return len(src) if end == -1 else end
    if c == "/" and nxt == "*":
        end = src.find("*/", i + 2)
        return len(src) if end == -1 else end + 2
    if c in "\"'" or (c == "`" and language == "javascript"):
        if language == "java" and src.startswith('"""', i):
            end = src.find('"""', i + 3)
            return len(src) if end == -1 else end + 3
        return _skip_string(src, i)
    if c == "/" and language == "javascript" and _prev_significant(src, i) in _JS_REGEX_PREV:
        return _skip_regex(src, i)
    return i


def find_matching(src: str, open_idx: int, language: str) -> int:
    """
    Dado el índice de un '(', '{' o '[', devuelve el índice del que lo cierra,
    ignorando los que aparecen dentro de strings y comentarios. -1 si no cierra.
    """
    stack = [_OPEN_TO_CLOSE[src[open_idx]]]
    i = open_idx + 1
    n = len(src)
    while i < n:
        j = skip_non_code(src, i, language)
        if j != i:
            i = j
            continue
        c = src[i]
        if c in _OPEN_TO_CLOSE:
            stack.append(_OPEN_TO_CLOSE[c])
        elif c in ")}]":
            if not stack or c != stack[-1]:
                return -1
            stack.pop()
            if not stack:
                return i
        i += 1
    return -1


def split_top_level_args(text: str, language: str) -> list[str]:
    """Parte 'a, f(b, c), [d, e]' en ['a', 'f(b, c)', '[d, e]'] (comas de primer nivel)."""
    args = []
    depth = 0
    start = 0
    i = 0
    n = len(text)
    while i < n:
        j = skip_non_code(text, i, language)
        if j != i:
            i = j
            continue
        c = text[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "," and depth == 0:
            args.append(text[start:i].strip())
            start = i + 1
        i += 1
    last = text[start:].strip()
    if last:
        args.append(last)
    return args


def unquote_js_string(literal: str) -> str | None:
    """'abc' / "abc" / `abc` (sin ${}) -> abc. None si no es un string literal simple."""
    literal = literal.strip()
    if len(literal) < 2 or literal[0] not in "'\"`" or literal[-1] != literal[0]:
        return None
    body = literal[1:-1]
    if literal[0] == "`" and "${" in body:
        return None
    return re.sub(r"\\(.)", r"\1", body)


# ---------------------------------------------------------------------------
# Jest: bloques test()/it() y describe()
# ---------------------------------------------------------------------------

_JS_CALL_PAT = re.compile(r"(describe|test|it)(?:\.(?:only|skip|concurrent))?\s*\(")


@dataclass
class JsTestBlock:
    start: int          # inicio de 'test(' / 'it('
    end: int            # índice siguiente al cierre (incluye ';' final si lo hay)
    titles: list        # títulos de los describe() ancestros + título del test
    call: str           # 'test' o 'it'


def find_js_test_blocks(src: str) -> list[JsTestBlock]:
    """Lista los bloques test()/it() del archivo, en orden, con sus describe() ancestros."""
    blocks: list[JsTestBlock] = []
    _scan_js(src, 0, len(src), [], blocks)
    return blocks


def _scan_js(src: str, lo: int, hi: int, ancestors: list, out: list) -> None:
    i = lo
    while i < hi:
        j = skip_non_code(src, i, "javascript")
        if j != i:
            i = j
            continue
        m = _JS_CALL_PAT.match(src, i)
        prev = src[i - 1] if i > 0 else ""
        if not m or (prev and (prev.isalnum() or prev in "_$.")):
            i += 1
            continue
        paren = m.end() - 1
        close = find_matching(src, paren, "javascript")
        if close == -1 or close > hi:
            i += 1
            continue
        args = split_top_level_args(src[paren + 1:close], "javascript")
        title = unquote_js_string(args[0]) if args else None
        if title is None:
            i = close + 1
            continue
        if m.group(1) == "describe":
            _scan_js(src, paren + 1, close, ancestors + [title], out)
            i = close + 1
            continue
        end = close + 1
        k = end
        while k < len(src) and src[k] in " \t":
            k += 1
        if k < len(src) and src[k] == ";":
            end = k + 1
        out.append(JsTestBlock(start=i, end=end, titles=ancestors + [title], call=m.group(1)))
        i = end


def locate_js_test(src: str, titles: list, occurrence: int = 1) -> JsTestBlock | None:
    """Ubica el bloque cuyo describe...título coincide (occurrence-ésimo si se repite)."""
    matches = [b for b in find_js_test_blocks(src) if b.titles == list(titles)]
    if len(matches) >= occurrence:
        return matches[occurrence - 1]
    return None


# ---------------------------------------------------------------------------
# JUnit: método por nombre, con sus anotaciones
# ---------------------------------------------------------------------------

@dataclass
class JavaMethod:
    start: int    # inicio de la línea de la primera anotación (o de la firma)
    end: int      # índice siguiente a la '}' de cierre del cuerpo
    indent: str   # indentación de la primera línea


_JAVA_ANNOTATION_LINE = re.compile(r"^[ \t]*@[\w.]+(\(.*\))?[ \t]*$")


def find_java_methods(src: str) -> dict[str, JavaMethod]:
    """Devuelve {nombre: JavaMethod} para los métodos 'void nombre(...) {...}' del archivo."""
    methods: dict[str, JavaMethod] = {}
    pat = re.compile(r"\bvoid\s+([A-Za-z_$][\w$]*)\s*\(")
    i = 0
    n = len(src)
    while i < n:
        j = skip_non_code(src, i, "java")
        if j != i:
            i = j
            continue
        m = pat.match(src, i)
        if not m or (i > 0 and (src[i - 1].isalnum() or src[i - 1] in "_$")):
            i += 1
            continue
        paren = m.end() - 1
        close_paren = find_matching(src, paren, "java")
        brace = src.find("{", close_paren) if close_paren != -1 else -1
        if brace == -1 or src[close_paren + 1:brace].strip().split(" ")[0] not in ("", "throws"):
            i += 1
            continue
        close = find_matching(src, brace, "java")
        if close == -1:
            i += 1
            continue
        line_start = src.rfind("\n", 0, i) + 1
        start = line_start
        # Incluir las líneas de anotaciones (@Test, @DisplayName(...)) inmediatamente arriba
        while start > 0:
            prev_start = src.rfind("\n", 0, start - 1) + 1
            prev_line = src[prev_start:start - 1]
            if _JAVA_ANNOTATION_LINE.match(prev_line):
                start = prev_start
            else:
                break
        first_line = src[start:src.find("\n", start) if "\n" in src[start:] else n]
        indent = first_line[: len(first_line) - len(first_line.lstrip())]
        methods.setdefault(m.group(1), JavaMethod(start=start, end=close + 1, indent=indent))
        i = close + 1
    return methods


def reindent(code: str, indent: str) -> str:
    """Quita la indentación común de code y le antepone indent a cada línea no vacía."""
    lines = code.strip("\n").splitlines()
    non_empty = [l for l in lines if l.strip()]
    common = min((len(l) - len(l.lstrip()) for l in non_empty), default=0)
    return "\n".join((indent + l[common:]) if l.strip() else "" for l in lines)
