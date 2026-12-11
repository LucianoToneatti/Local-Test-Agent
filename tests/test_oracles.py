"""Tests de la protección de oráculos (HU-19): find_violation por lenguaje."""

import pytest

from agent.oracles import extract_oracles, find_violation


# (lenguaje, original, corrección, ¿viola?)
CASES = [
    # --- Python ---
    ("python",
     "def test_f():\n    assert factorial(5) == 120\n",
     "def test_f():\n    r = factorial(5)\n    assert r == 120.0\n", False),
    ("python",
     "def test_f():\n    assert factorial(5) == 120\n",
     "def test_f():\n    assert factorial(5) == 24\n", True),
    ("python",
     "def test_f():\n    assert factorial(5) == 120\n",
     "def test_f():\n    assert factorial(4) == 120\n", True),          # cambia la entrada
    ("python",
     "def test_b():\n    assert es_bisiesto(2000)\n",
     "def test_b():\n    assert not es_bisiesto(2000)\n", True),       # da vuelta la veracidad
    ("python",
     "def test_b():\n    assert es_bisiesto(2000)\n",
     "def test_b():\n    pass\n", True),                               # borra la aserción
    ("python",
     "def test_p():\n    assert media([1, 2]) == pytest.approx(1.5, rel=1e-3)\n",
     "def test_p():\n    assert media([1, 2]) == pytest.approx(1.5, rel=0.5)\n", True),  # tolerancia
    ("python",
     "def test_e():\n    with pytest.raises(ValueError):\n        dividir(1, 0)\n",
     "def test_e():\n    with pytest.raises(ZeroDivisionError):\n        dividir(1, 0)\n", True),
    ("python",
     "def test_s():\n    esperado = 'hola'\n    assert saludar() == esperado\n",
     "def test_s():\n    assert saludar() == \"hola\"\n", False),      # variable con literal
    # --- JavaScript ---
    ("javascript",
     "test('f', () => { expect(factorial(5)).toBe(120); });",
     "test('f', () => {\n  const r = factorial(5);\n  expect(r).toEqual(120);\n});", False),
    ("javascript",
     "test('f', () => { expect(factorial(5)).toBe(120); });",
     "test('f', () => { expect(factorial(5)).toBe(24); });", True),
    ("javascript",
     "test('b', () => { expect(esBisiesto(2000)).toBeTruthy(); });",
     "test('b', () => { expect(esBisiesto(2000)).toBeFalsy(); });", True),
    ("javascript",
     "test('p', () => { expect(media([1, 2])).toBeCloseTo(1.5, 2); });",
     "test('p', () => { expect(media([1, 2])).toBeCloseTo(1.5, 0); });", True),
    ("javascript",
     "test('e', () => { expect(() => dividir(1, 0)).toThrow('cero'); });",
     "test('e', () => { expect(() => dividir(1, 0)).toThrow(\"cero\"); });", False),
    # --- Java ---
    ("java",
     "@Test\nvoid f() { assertEquals(120, Mat.factorial(5)); }",
     "@Test\nvoid f() {\n    long r = Mat.factorial(5);\n    assertEquals(120L, r);\n}", False),
    ("java",
     "@Test\nvoid f() { assertEquals(120, Mat.factorial(5)); }",
     "@Test\nvoid f() { assertEquals(24, Mat.factorial(5)); }", True),
    ("java",
     "@Test\nvoid b() { assertTrue(Calendario.esBisiesto(2000)); }",
     "@Test\nvoid b() { assertFalse(Calendario.esBisiesto(2000)); }", True),
    ("java",
     "@Test\nvoid p() { assertEquals(1.5, Est.media(a), 0.001); }",
     "@Test\nvoid p() { assertEquals(1.5, Est.media(a), 0.5); }", True),
    ("java",
     "@Test\nvoid e() { assertThrows(IllegalArgumentException.class, () -> Mat.factorial(-1)); }",
     "@Test\nvoid e() { assertThrows(ArithmeticException.class, () -> Mat.factorial(-1)); }", True),
]


@pytest.mark.parametrize("language,original,corrected,violates", CASES)
def test_find_violation(language, original, corrected, violates):
    result = find_violation(original, corrected, language)
    assert (result is not None) == violates, result


def test_violation_reports_original_and_proposed_assertion():
    orig = "test('f', () => { expect(factorial(5)).toBe(120); });"
    corr = "test('f', () => { expect(factorial(5)).toBe(24); });"
    original_assert, proposed = find_violation(orig, corr, "javascript")
    assert "120" in original_assert and "24" in proposed


def test_deleted_assertion_is_reported():
    orig = "def test_b():\n    assert es_bisiesto(2000)\n"
    _, proposed = find_violation(orig, "def test_b():\n    pass\n", "python")
    assert proposed == "(aserción eliminada)"


def test_adding_assertions_is_allowed():
    orig = "def test_f():\n    assert f(1) == 2\n"
    corr = "def test_f():\n    assert f(1) == 2\n    assert f(2) == 3\n"
    assert find_violation(orig, corr, "python") is None


def test_extract_oracles_unknown_language_and_unparseable():
    assert extract_oracles("x", "cobol") == []
    assert extract_oracles("def test_(: ", "python") == []


# Corrección tautológica: el test fabrica la excepción que espera (visto en la corrida JS de HU-19)
@pytest.mark.parametrize("language,original,corrected", [
    ("javascript",
     "it('t', () => { expect(() => esBisiesto('2000')).toThrow(TypeError); });",
     "it('t', () => { expect(() => { esBisiesto('2000'); throw new TypeError(); }).toThrow(TypeError); });"),
    ("java",
     "@Test\nvoid t() { assertThrows(IllegalArgumentException.class, () -> Mat.factorial(-1)); }",
     "@Test\nvoid t() { assertThrows(IllegalArgumentException.class, () -> { Mat.factorial(-1); throw new IllegalArgumentException(); }); }"),
    ("python",
     "def test_t():\n    with pytest.raises(ValueError):\n        dividir(1, 0)\n",
     "def test_t():\n    with pytest.raises(ValueError):\n        dividir(1, 0)\n        raise ValueError()\n"),
])
def test_added_throw_is_a_violation(language, original, corrected):
    orig, proposed = find_violation(original, corrected, language)
    assert proposed.startswith("(el test lanza la excepción por su cuenta)")


def test_throw_in_string_or_already_present_is_not_a_violation():
    orig = "test('t', () => { expect(() => f()).toThrow('x'); });"
    corr = "test('t', () => {\n  // throw new Error() no\n  const m = 'throw';\n  expect(() => f()).toThrow('x');\n});"
    assert find_violation(orig, corr, "javascript") is None
    orig2 = "test('t', () => { const g = () => { throw new Error('x'); }; expect(g).toThrow('x'); });"
    assert find_violation(orig2, orig2, "javascript") is None


# La corrección redefine la función bajo prueba dentro del test (visto con Groq en Python)
@pytest.mark.parametrize("language,original,corrected", [
    ("python",
     "def test_b():\n    assert es_bisiesto(2000)\n",
     "def test_b():\n    def es_bisiesto(anio):\n        return anio % 400 == 0\n    assert es_bisiesto(2000)\n"),
    ("python",
     "def test_b():\n    assert es_bisiesto(2000)\n",
     "def test_b():\n    es_bisiesto = lambda a: True\n    assert es_bisiesto(2000)\n"),
    ("javascript",
     "test('b', () => { expect(esBisiesto(2000)).toBeTruthy(); });",
     "test('b', () => {\n  const esBisiesto = (a) => a % 400 === 0;\n  expect(esBisiesto(2000)).toBeTruthy();\n});"),
    ("javascript",
     "test('b', () => { expect(esBisiesto(2000)).toBeTruthy(); });",
     "test('b', () => {\n  function esBisiesto(a) { return true; }\n  expect(esBisiesto(2000)).toBeTruthy();\n});"),
])
def test_shadowing_function_under_test_is_a_violation(language, original, corrected):
    _, proposed = find_violation(original, corrected, language)
    assert proposed.startswith("(el test redefine la función bajo prueba")


def test_local_helpers_and_comparisons_are_not_shadowing():
    orig = "def test_b():\n    assert es_bisiesto(2000)\n"
    corr = "def test_b():\n    anio = 2000\n    ok = es_bisiesto(anio) == True\n    assert es_bisiesto(2000)\n"
    assert find_violation(orig, corr, "python") is None
    orig_js = "test('f', () => { const r = factorail(0); expect(r).toBe(1); });"
    corr_js = "test('f', () => { const r = factorial(0); expect(r).toBe(1); });"
    assert find_violation(orig_js, corr_js, "javascript") is None


def test_receiver_variable_is_not_an_input():
    # Regresión (reproceso Java de HU-19): 'obj = null' no es una entrada de obj.esBisiesto(2020)
    orig = "@Test\nvoid t() {\n    Calendario obj = null; obj.toString();\n    assertEquals(true, obj.esBisiesto(2020));\n}"
    corr = "@Test\nvoid t() {\n    Calendario obj = new Calendario();\n    assertEquals(true, obj.esBisiesto(2020));\n}"
    assert find_violation(orig, corr, "java") is None
