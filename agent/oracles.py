"""
Oráculos de un test (HU-19): qué exige cada aserción.

Un oráculo es (tipo, entradas, esperado):
  - tipo:     la clase de comparación, canonizada por lenguaje
              (eq, ne, lt, ..., truthy, falsy, none, approx, raises, ...).
  - entradas: los literales que el test le pasa al código bajo prueba
              (en orden), p. ej. factorial(5) -> (5,).
  - esperado: el valor esperado normalizado (más la tolerancia, si la hay).

Regla del autocorrector: todo oráculo del test original debe seguir presente en
la corrección. Si falta alguno, el modelo cambió un valor esperado, una entrada,
una tolerancia o una excepción esperada (o borró la aserción), y la corrección
se rechaza. Los valores se comparan normalizados: 120 == 120.0, 'a' == "a".
Si un esperado es una variable asignada con un literal en el mismo test, se usa
ese literal.
"""

import ast
import re
from collections import Counter
from dataclasses import dataclass, field

from agent.code_scanner import (
    find_matching,
    skip_non_code,
    split_top_level_args,
    unquote_js_string,
)


@dataclass(frozen=True)
class Oracle:
    kind: str
    inputs: tuple
    expected: tuple
    text: str = field(compare=False, hash=False, default="")

    @property
    def key(self):
        return (self.kind, self.inputs, self.expected)


def extract_oracles(code: str, language: str) -> list[Oracle]:
    """Extrae los oráculos de un bloque de test. [] si no puede analizarlo."""
    if language == "python":
        return _python_oracles(code)
    if language == "javascript":
        return _js_oracles(code)
    if language == "java":
        return _java_oracles(code)
    return []


def find_violation(original: str, corrected: str, language: str) -> tuple[str, str] | None:
    """
    Compara los oráculos del test original con los de la corrección.

    Returns:
        None si todos los oráculos del original siguen presentes. Si no,
        (aserción original, aserción propuesta) para el primero que falta;
        la propuesta es la aserción nueva más parecida o '(aserción eliminada)'.
    """
    before = extract_oracles(original, language)
    after = extract_oracles(corrected, language)
    shadowed = _shadowed_callee(before, original, corrected, language)
    if shadowed is not None:
        name, line = shadowed
        anchor = next((o.text for o in before if re.search(r"\b" + re.escape(name) + r"\s*\(", o.text)),
                      before[0].text)
        return anchor, f"(el test redefine la función bajo prueba '{name}') {line}"
    available = Counter(o.key for o in after)
    unmatched_after = list(after)
    for o in before:
        if available[o.key] > 0:
            available[o.key] -= 1
            for k, a in enumerate(unmatched_after):
                if a.key == o.key:
                    del unmatched_after[k]
                    break
            continue
        return o.text, _closest(o, unmatched_after)
    added = _added_throw(original, corrected, language)
    if added is not None:
        anchor = before[0].text if before else "(sin aserciones)"
        return anchor, f"(el test lanza la excepción por su cuenta) {added}"
    return None


_NOT_CALLEES = {
    "assert", "expect", "pytest", "approx", "raises", "isinstance", "len", "str", "int", "float",
    "list", "dict", "set", "tuple", "sorted", "round", "abs", "not", "Math", "String", "Number",
    "Boolean", "Array", "Object", "JSON",
}


def _shadowed_callee(before: list, original: str, corrected: str, language: str):
    """
    Si la corrección define localmente (def / function / const / asignación) una función que
    las aserciones del original llaman, devuelve (nombre, línea). Es otra forma de vaciar el
    oráculo: el test deja de probar el código real (visto con Groq: el modelo reescribió
    es_bisiesto() dentro del test, con la regla del 400, y el test pasó).
    """
    if language == "python":
        defs = r"^\s*(?:async\s+)?def\s+{n}\b|^\s*{n}\s*(?::[^=]*)?=(?!=)|\bas\s+{n}\b"
    elif language == "javascript":
        defs = r"\bfunction\s+{n}\b|\b(?:const|let|var)\s+{n}\s*=|(?<![\w$.=!<>]){n}\s*=(?![=>])"
    else:
        return None
    callees = set()
    for o in before:
        callees.update(re.findall(r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*\(", o.text))
    callees -= _NOT_CALLEES
    for name in sorted(callees):
        pat = re.compile(defs.format(n=re.escape(name)))
        orig_hits = sum(1 for l in _code_lines(original, language) if pat.search(l))
        new_lines = [l for l in _code_lines(corrected, language) if pat.search(l)]
        if len(new_lines) > orig_hits:
            raw = [l.strip() for l in corrected.splitlines() if pat.search(l)]
            return name, (raw[0] if raw else new_lines[0].strip())
    return None


def _code_lines(code: str, language: str) -> list[str]:
    """Líneas de código sin strings ni comentarios (para buscar throw/raise)."""
    if language == "python":
        try:
            import io
            import tokenize
            out, buf, last = [], [], None
            for tok in tokenize.generate_tokens(io.StringIO(code).readline):
                if tok.type in (tokenize.STRING, tokenize.COMMENT):
                    continue
                if tok.type in (tokenize.NEWLINE, tokenize.NL):
                    out.append(" ".join(buf)); buf = []
                elif tok.string.strip():
                    buf.append(tok.string)
            out.append(" ".join(buf))
            return out
        except (tokenize.TokenError, IndentationError, SyntaxError):
            return code.splitlines()
    chars, i = [], 0
    while i < len(code):
        j = skip_non_code(code, i, language)
        if j != i:
            chars.append("\n" * code.count("\n", i, j))
            i = j
            continue
        chars.append(code[i])
        i += 1
    return "".join(chars).splitlines()


_THROW_PAT = {
    "python": re.compile(r"(?<![\w.])raise\b"),
    "javascript": re.compile(r"(?<![\w$.])throw\b"),
    "java": re.compile(r"(?<![\w$.])throw\b"),
}


def _added_throw(original: str, corrected: str, language: str) -> str | None:
    """
    Si la corrección agrega un throw/raise que el original no tenía, devuelve esa línea.
    Es la forma tautológica de "arreglar" un test que espera una excepción:
    expect(() => { f(x); throw new TypeError(); }).toThrow(TypeError).
    """
    pat = _THROW_PAT.get(language)
    if pat is None:
        return None
    count = lambda code: sum(len(pat.findall(l)) for l in _code_lines(code, language))
    if count(corrected) <= count(original):
        return None
    lines = [l.strip() for l in corrected.splitlines() if pat.search(l)]
    return lines[0] if lines else "throw"


def _closest(o: Oracle, candidates: list[Oracle]) -> str:
    if not candidates:
        return "(aserción eliminada)"
    def score(c: Oracle) -> int:
        return (c.inputs == o.inputs) * 2 + (c.kind == o.kind) + (c.expected == o.expected)
    return max(candidates, key=score).text


# ---------------------------------------------------------------------------
# Normalización de literales
# ---------------------------------------------------------------------------

def _norm_value(v):
    if isinstance(v, bool) or v is None:
        return ("lit", repr(v))
    if isinstance(v, (int, float)):
        return ("num", float(v))
    if isinstance(v, str):
        return ("str", v)
    if isinstance(v, (list, tuple)):
        return ("seq", tuple(_norm_value(x) for x in v))
    if isinstance(v, (set, frozenset)):
        return ("set", tuple(sorted(map(repr, (_norm_value(x) for x in v)))))
    if isinstance(v, dict):
        return ("map", tuple(sorted((repr(_norm_value(k)), _norm_value(x)) for k, x in v.items())))
    return ("expr", repr(v))


_NUM_TOKEN = re.compile(r"^[+-]?(\d[\d_]*\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)[dDfFlL]?$")


def _norm_c_like(token: str, env: dict, language: str):
    """Normaliza un literal JS/Java ('120', '120.0d', "'a'", 'true', variable de env)."""
    t = token.strip()
    while t.startswith("(") and t.endswith(")") and find_matching(t, 0, language) == len(t) - 1:
        t = t[1:-1].strip()
    if t in env:
        return env[t]
    if _NUM_TOKEN.match(t):
        try:
            return ("num", float(re.sub(r"[dDfFlL_]", "", t)))
        except ValueError:
            pass
    s = unquote_js_string(t) if language == "javascript" else (
        t[1:-1] if len(t) >= 2 and t[0] == t[-1] == '"' else None
    )
    if s is not None:
        return ("str", s)
    if t in ("true", "false"):
        return ("lit", "True" if t == "true" else "False")
    if t in ("null", "undefined"):
        return ("lit", "None")
    return ("expr", re.sub(r"\s+", "", t).replace('"', "'"))


_C_LITERAL_TOKENS = re.compile(
    r"""(?<![\w$.])(?:[+-]?\d[\d_]*\.?\d*(?:[eE][+-]?\d+)?[dDfFlL]?|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|true|false|null|undefined)(?![\w$])"""
)


def _c_inputs(subject: str, env: dict, language: str, _depth: int = 0) -> tuple:
    """Literales (y variables con valor literal) del sujeto de la aserción, en orden.
    Una variable asignada con una expresión (const r = f(5)) aporta las entradas de esa expresión."""
    values = []
    exprs = env.get("__exprs__", {})
    for m in re.finditer(r"""[A-Za-z_$][\w$]*|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|[+-]?\d[\w.]*""", subject):
        tok = m.group(0)
        if subject[m.end():m.end() + 1] == "." and re.match(r"[A-Za-z_$]", tok):
            continue  # receptor de un método (obj.f(2020)): no es una entrada
        if tok in exprs and _depth < 3:
            values.extend(_c_inputs(exprs[tok], env, language, _depth + 1))
        elif tok in env:
            values.append(env[tok])
        elif _C_LITERAL_TOKENS.fullmatch(tok):
            values.append(_norm_c_like(tok, {}, language))
    return tuple(values)


def _c_env(code: str, language: str) -> dict:
    """Variables asignadas una sola vez con un literal: const esperado = 120; double e = 1.5;"""
    if language == "javascript":
        pat = re.compile(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*([^;\n]+)")
    else:
        pat = re.compile(r"\b(?:final\s+)?[A-Za-z_][\w<>\[\]]*\s+([A-Za-z_$][\w$]*)\s*=\s*([^;\n]+);")
    counts = Counter(m.group(1) for m in pat.finditer(code))
    env = {}
    exprs = {}
    for m in pat.finditer(code):
        name, value = m.group(1), m.group(2).strip()
        if counts[name] != 1:
            continue
        if _C_LITERAL_TOKENS.fullmatch(value):
            env[name] = _norm_c_like(value, {}, language)
        else:
            exprs[name] = value
    env["__exprs__"] = exprs
    return env


# ---------------------------------------------------------------------------
# Python (ast)
# ---------------------------------------------------------------------------

def _python_oracles(code: str) -> list[Oracle]:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    env = _python_env(tree)
    oracles: list[Oracle] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            oracles.append(_python_assert(node.test, env))
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                ctx = item.context_expr
                if isinstance(ctx, ast.Call) and _call_name(ctx) in ("pytest.raises", "raises"):
                    expected = tuple(_py_value(a, env) for a in ctx.args) + tuple(
                        (kw.arg, _py_value(kw.value, env)) for kw in ctx.keywords
                    )
                    body_inputs = tuple(v for st in node.body for v in _py_inputs(st, env))
                    oracles.append(Oracle("raises", body_inputs, expected, _src(node, code)))
    return oracles


def _src(node, code: str) -> str:
    seg = ast.get_source_segment(code, node) or ast.unparse(node)
    return seg.splitlines()[0].strip() if isinstance(node, (ast.With, ast.AsyncWith)) else seg.strip()


_PY_EXPRS: dict = {}


def _python_env(tree) -> dict:
    """Variables asignadas una vez con un literal. También llena _PY_EXPRS con las
    asignadas una vez con una expresión (resultado = f(5)), para heredar sus entradas."""
    counts = Counter()
    values = {}
    exprs = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            counts[name] += 1
            try:
                values[name] = _norm_value(ast.literal_eval(node.value))
            except (ValueError, SyntaxError, TypeError):
                values.pop(name, None)
                exprs[name] = node.value
    _PY_EXPRS.clear()
    _PY_EXPRS.update({k: v for k, v in exprs.items() if counts[k] == 1})
    return {k: v for k, v in values.items() if counts[k] == 1}


def _call_name(call: ast.Call) -> str:
    try:
        return ast.unparse(call.func)
    except Exception:
        return ""


def _py_value(node, env):
    """Valor normalizado de una expresión 'esperada' (literal, variable literal, approx)."""
    try:
        return _norm_value(ast.literal_eval(node))
    except (ValueError, SyntaxError, TypeError):
        pass
    if isinstance(node, ast.Name) and node.id in env:
        return env[node.id]
    if isinstance(node, ast.Call) and _call_name(node) in ("pytest.approx", "approx"):
        return ("approx",) + tuple(_py_value(a, env) for a in node.args) + tuple(
            (kw.arg, _py_value(kw.value, env)) for kw in node.keywords
        )
    return ("expr", ast.unparse(node).replace('"', "'"))


def _show(value) -> str:
    kind, v = value[0], value[1] if len(value) > 1 else ""
    if kind == "num":
        return str(int(v)) if float(v).is_integer() else str(v)
    if kind == "str":
        return repr(v)
    return str(v)


def _is_literalish(node, env) -> bool:
    return _py_value(node, env)[0] != "expr"


def _py_inputs(node, env, _depth: int = 0) -> tuple:
    """Literales que aparecen como argumentos de llamadas dentro de node, en orden de fuente.
    Una variable asignada con una expresión (resultado = f(5)) aporta las entradas de esa expresión."""
    if isinstance(node, ast.Name) and node.id in _PY_EXPRS and _depth < 3:
        return _py_inputs(_PY_EXPRS[node.id], env, _depth + 1)
    found = []
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and sub.id in _PY_EXPRS and sub is not node and _depth < 3:
            for v in _py_inputs(_PY_EXPRS[sub.id], env, _depth + 1):
                found.append((getattr(sub, "lineno", 0), getattr(sub, "col_offset", 0), v))
        if isinstance(sub, ast.Call):
            for arg in list(sub.args) + [kw.value for kw in sub.keywords]:
                v = _py_value(arg, env)
                if v[0] != "expr":
                    found.append((getattr(arg, "lineno", 0), getattr(arg, "col_offset", 0), v))
    return tuple(v for _, _, v in sorted(found, key=lambda x: (x[0], x[1])))


_PY_OPS = {
    ast.Eq: "eq", ast.NotEq: "ne", ast.Lt: "lt", ast.LtE: "le", ast.Gt: "gt", ast.GtE: "ge",
    ast.Is: "eq", ast.IsNot: "ne", ast.In: "in", ast.NotIn: "notin",
}


def _python_assert(test, env) -> Oracle:
    text = "assert " + ast.unparse(test)
    shown = sorted({n.id for n in ast.walk(test) if isinstance(n, ast.Name) and n.id in env})
    if shown:
        text += "  [" + ", ".join(f"{n} = {_show(env[n])}" for n in shown) + "]"
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return Oracle("falsy", _py_inputs(test.operand, env), (), text)
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        left, right = test.left, test.comparators[0]
        kind = _PY_OPS.get(type(test.ops[0]), "cmp")
        l_lit, r_lit = _is_literalish(left, env), _is_literalish(right, env)
        if r_lit and not l_lit:
            subject, expected = left, right
        elif l_lit and not r_lit:
            subject, expected = right, left
        else:
            return Oracle(kind, _py_inputs(test, env), (_py_value(left, env), _py_value(right, env)), text)
        exp = _py_value(expected, env)
        if kind in ("eq", "ne") and exp in (("lit", "True"), ("lit", "False")):
            truthy = (exp == ("lit", "True")) == (kind == "eq")
            return Oracle("truthy" if truthy else "falsy", _py_inputs(subject, env), (), text)
        if kind in ("eq", "ne") and exp == ("lit", "None"):
            return Oracle("none" if kind == "eq" else "notnone", _py_inputs(subject, env), (), text)
        if exp[0] == "approx":
            return Oracle("approx", _py_inputs(subject, env), exp[1:], text)
        return Oracle(kind, _py_inputs(subject, env), (exp,), text)
    if isinstance(test, ast.Call) and _call_name(test) == "isinstance":
        return Oracle("isinstance", _py_inputs(test.args[0], env) if test.args else (),
                      tuple(ast.unparse(a) for a in test.args[1:]), text)
    if isinstance(test, ast.Compare | ast.BoolOp):
        return Oracle("expr", (), (ast.unparse(test).replace('"', "'"),), text)
    return Oracle("truthy", _py_inputs(test, env), (), text)


# ---------------------------------------------------------------------------
# JavaScript (Jest expect)
# ---------------------------------------------------------------------------

_JEST_KIND = {
    "toBe": "eq", "toEqual": "eq", "toStrictEqual": "eq",
    "toBeTruthy": "truthy", "toBeFalsy": "falsy",
    "toBeNull": "none", "toBeUndefined": "none", "toBeDefined": "notnone",
    "toBeCloseTo": "approx",
    "toThrow": "raises", "toThrowError": "raises",
    "toBeGreaterThan": "gt", "toBeGreaterThanOrEqual": "ge",
    "toBeLessThan": "lt", "toBeLessThanOrEqual": "le",
    "toContain": "in", "toContainEqual": "in", "toHaveLength": "len",
    "toMatch": "match", "toBeInstanceOf": "isinstance", "toHaveProperty": "prop",
    "toBeNaN": "nan",
}
_NEGATED = {"eq": "ne", "truthy": "falsy", "falsy": "truthy", "none": "notnone",
            "notnone": "none", "raises": "noraise"}


def _js_oracles(code: str) -> list[Oracle]:
    env = _c_env(code, "javascript")
    oracles = []
    i = 0
    n = len(code)
    pat = re.compile(r"expect\s*\(")
    while i < n:
        j = skip_non_code(code, i, "javascript")
        if j != i:
            i = j
            continue
        m = pat.match(code, i)
        if not m or (i > 0 and (code[i - 1].isalnum() or code[i - 1] in "_$.")):
            i += 1
            continue
        paren = m.end() - 1
        close = find_matching(code, paren, "javascript")
        if close == -1:
            break
        subject = code[paren + 1:close]
        chain = re.match(r"((?:\s*\.\s*(?:not|resolves|rejects))*)\s*\.\s*(\w+)\s*\(", code[close + 1:])
        if not chain:
            i = close + 1
            continue
        mods, matcher = chain.group(1), chain.group(2)
        m_paren = close + 1 + chain.end() - 1
        m_close = find_matching(code, m_paren, "javascript")
        if m_close == -1:
            break
        args = split_top_level_args(code[m_paren + 1:m_close], "javascript")
        kind, expected = _js_kind(matcher, args, env)
        if re.search(r"\bnot\b", mods):
            kind = _NEGATED.get(kind, "not_" + kind)
        if "rejects" in mods:
            kind = "rejects_" + kind
        text = re.sub(r"\s+", " ", code[i:m_close + 1])
        oracles.append(Oracle(kind, _c_inputs(subject, env, "javascript"), expected, text))
        i = m_close + 1
    return oracles


def _js_kind(matcher: str, args: list, env: dict):
    kind = _JEST_KIND.get(matcher, matcher)
    values = tuple(_norm_c_like(a, env, "javascript") for a in args)
    if kind == "eq" and values in ((("lit", "True"),), (("lit", "False"),)):
        return ("truthy" if values[0] == ("lit", "True") else "falsy"), ()
    if kind == "eq" and values == (("lit", "None"),):
        return "none", ()
    if kind in ("truthy", "falsy", "none", "notnone", "nan"):
        return kind, ()
    return kind, values


# ---------------------------------------------------------------------------
# Java (JUnit 5)
# ---------------------------------------------------------------------------

_JAVA_ASSERT_PAT = re.compile(r"(?:Assertions\s*\.\s*)?(assert[A-Z]\w*)\s*\(")
_JAVA_KIND = {
    "assertEquals": "eq", "assertArrayEquals": "eq", "assertIterableEquals": "eq",
    "assertNotEquals": "ne", "assertSame": "eq", "assertNotSame": "ne",
    "assertTrue": "truthy", "assertFalse": "falsy",
    "assertNull": "none", "assertNotNull": "notnone",
    "assertThrows": "raises", "assertDoesNotThrow": "noraise",
}


def _java_oracles(code: str) -> list[Oracle]:
    env = _c_env(code, "java")
    oracles = []
    i = 0
    n = len(code)
    while i < n:
        j = skip_non_code(code, i, "java")
        if j != i:
            i = j
            continue
        m = _JAVA_ASSERT_PAT.match(code, i)
        if not m or (i > 0 and (code[i - 1].isalnum() or code[i - 1] in "_$")):
            i += 1
            continue
        paren = m.end() - 1
        close = find_matching(code, paren, "java")
        if close == -1:
            break
        name = m.group(1)
        args = split_top_level_args(code[paren + 1:close], "java")
        kind = _JAVA_KIND.get(name, name)
        text = re.sub(r"\s+", " ", code[i:close + 1])
        if kind in ("eq", "ne") and len(args) >= 2:
            expected = (_norm_c_like(args[0], env, "java"),)
            # Tercer argumento: delta numérico (oráculo) o mensaje String (se ignora)
            extras = tuple(_norm_c_like(a, env, "java") for a in args[2:])
            extras = tuple(e for e in extras if e[0] != "str")
            if kind == "eq" and expected in ((("lit", "True"),), (("lit", "False"),)) and not extras:
                kind = "truthy" if expected[0] == ("lit", "True") else "falsy"
                oracles.append(Oracle(kind, _c_inputs(args[1], env, "java"), (), text))
            else:
                oracles.append(Oracle("approx" if extras else kind, _c_inputs(args[1], env, "java"),
                                      expected + extras, text))
        elif kind == "raises" and args:
            oracles.append(Oracle(kind, _c_inputs(",".join(args[1:]), env, "java"),
                                  (_norm_c_like(args[0], env, "java"),), text))
        elif args:
            oracles.append(Oracle(kind, _c_inputs(args[0], env, "java"), (), text))
        i = close + 1
    return oracles
