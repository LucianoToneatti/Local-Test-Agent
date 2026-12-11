"""Tests del escáner léxico JS/Java (HU-19)."""

from agent.code_scanner import (
    find_java_methods,
    find_js_test_blocks,
    find_matching,
    locate_js_test,
    reindent,
    split_top_level_args,
    unquote_js_string,
)


JS_SRC = """\
const { factorial } = require('../src/mat');

describe('factorial', () => {
  test('caso base', () => {
    expect(factorial(0)).toBe(1); // test('falso', ...) en comentario
  });
  it("usa } dentro de string", () => {
    const s = "}) test('x'";
    expect(s.length).toBe(11);
  });
  describe('anidado', () => {
    test('caso base', () => {
      expect(/[)}]/.test(')')).toBe(true);
    });
  });
});

test('caso base', () => { expect(1).toBe(1); });
"""


def test_js_blocks_with_describe_ancestors():
    blocks = find_js_test_blocks(JS_SRC)
    assert [b.titles for b in blocks] == [
        ["factorial", "caso base"],
        ["factorial", "usa } dentro de string"],
        ["factorial", "anidado", "caso base"],
        ["caso base"],
    ]
    assert [b.call for b in blocks] == ["test", "it", "test", "test"]


def test_js_blocks_skip_strings_comments_and_regex():
    blocks = find_js_test_blocks(JS_SRC)
    second = JS_SRC[blocks[1].start:blocks[1].end]
    assert second.startswith("it(") and second.endswith("});")
    third = JS_SRC[blocks[2].start:blocks[2].end]
    assert "/[)}]/" in third and third.endswith("});")


def test_js_block_at_position_zero():
    # Regresión: la respuesta del LLM suele empezar justo con 'test(' (prev == "")
    code = "test('a', () => { expect(1).toBe(1); });"
    blocks = find_js_test_blocks(code)
    assert len(blocks) == 1 and blocks[0].start == 0 and blocks[0].end == len(code)


def test_js_ignores_member_calls_and_identifiers():
    code = "obj.test('a', () => {});\ncontest('b', () => {});\n"
    assert find_js_test_blocks(code) == []


def test_locate_js_test_by_titles_and_occurrence():
    src = "test('t', () => { a(); });\ntest('t', () => { b(); });\n"
    second = locate_js_test(src, ["t"], 2)
    assert "b()" in src[second.start:second.end]
    assert locate_js_test(src, ["t"], 3) is None
    assert locate_js_test(JS_SRC, ["factorial", "anidado", "caso base"]) is not None


def test_split_top_level_args_and_unquote():
    args = split_top_level_args("f(1, 2), 'a,b', [3, 4], {x: 5}", "javascript")
    assert args == ["f(1, 2)", "'a,b'", "[3, 4]", "{x: 5}"]
    assert unquote_js_string("'hola'") == "hola"
    assert unquote_js_string('"di \\"x\\""') == 'di "x"'
    assert unquote_js_string("titulo") is None


def test_find_matching_skips_strings():
    src = "f(\")\", g(1))"
    assert find_matching(src, 1, "javascript") == len(src) - 1


JAVA_SRC = """\
class CalendarioTest {
    @Test
    @DisplayName("bisiesto (2000)")
    void esBisiesto2000() {
        String s = "void falso() {";
        assertTrue(Calendario.esBisiesto(2000));
    }

    @Test
    void factorialDeCinco() throws Exception {
        // void comentado() { }
        assertEquals(120, Calendario.factorial(5));
    }
}
"""


def test_find_java_methods_includes_annotations():
    methods = find_java_methods(JAVA_SRC)
    assert list(methods) == ["esBisiesto2000", "factorialDeCinco"]
    block = JAVA_SRC[methods["esBisiesto2000"].start:methods["esBisiesto2000"].end]
    assert block.lstrip().startswith("@Test\n    @DisplayName")
    assert block.rstrip().endswith("}")
    assert methods["esBisiesto2000"].indent == "    "
    block2 = JAVA_SRC[methods["factorialDeCinco"].start:methods["factorialDeCinco"].end]
    assert "throws Exception" in block2 and "assertEquals(120" in block2


def test_reindent():
    code = "    a();\n      b();\n\n    c();"
    assert reindent(code, "  ") == "  a();\n    b();\n\n  c();"
