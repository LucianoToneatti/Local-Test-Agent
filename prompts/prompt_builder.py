"""
Construcción de prompts estructurados para generación de tests.

Diseño: cada lenguaje tiene su propia PromptTemplate. El PromptBuilder
actúa como factory y punto de entrada único. La respuesta se modela
como BuiltPrompt (system + user) para aprovechar el parámetro `system`
de la API de Ollama, que le da al modelo su rol de forma separada del
contenido.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


@dataclass
class BuiltPrompt:
    """Prompt listo para enviar al LLM, separado en rol (system) y tarea (user)."""
    system: str
    user: str


class PromptTemplate:
    """Clase base para templates específicos por lenguaje."""

    language: str = "generic"

    def build(
        self,
        code: str,
        function_name: Optional[str] = None,
        module_name: Optional[str] = None,
    ) -> BuiltPrompt:
        raise NotImplementedError(f"Template para '{self.language}' no implementado.")



# Regla común de GENERACIÓN (HU-19): los valores esperados salen de la especificación
# (nombre, docstring, comentarios, dominio), no de ejecutar mentalmente el código.
# Si el código tiene un bug, el test debe fallar y revelarlo.
_EXPECTED_FROM_SPEC_RULE = (
    "\n- Compute every expected value from what the function SHOULD do according to its name, "
    "its docstring or comments, and common domain knowledge (e.g. factorial(5) is 120; "
    "the year 2000 is a leap year). Do NOT derive expected values by mentally executing the "
    "implementation. If the name or documentation contradicts the implementation, the test "
    "must follow the name or documentation, so that it reveals the bug."
)

# Regla común de CORRECCIÓN (HU-19): el autocorrector no puede tocar los oráculos.
_KEEP_ORACLES_RULE = (
    "\n- NEVER change what the test checks: keep every expected value, every input value passed "
    "to the code under test, every numeric tolerance and every expected exception exactly as they are. "
    "Do NOT delete assertions. You may ONLY fix syntax, imports, setup (object creation, fixtures, "
    "variables) or the way the code under test is called. If the test cannot pass without changing "
    "an expected value, return it with the assertions unchanged."
)

class PythonPromptTemplate(PromptTemplate):
    """
    Template para generar tests pytest a partir de código Python.

    Instrucciones clave del system prompt:
    - Rol exclusivo: escritor de tests, no explicador de código.
    - Formato de salida: solo código Python válido, sin bloques markdown,
      sin comentarios explicativos, sin texto adicional.
    - Framework obligatorio: pytest.
    - Cobertura mínima: caso feliz, casos borde y caso de error esperado.
    """

    language = "python"

    _SYSTEM = (
        "You are a Python test-writing machine. "
        "You output ONLY raw Python code. Nothing else.\n"
        "ABSOLUTE RULES — never break these:\n"
        "- NO markdown. Never use triple backticks (```) under any circumstances.\n"
        "- NO explanations, NO introductory sentences, NO comments outside the code.\n"
        "- Your entire response must be valid Python that can be saved directly to a .py file.\n"
        "- Do NOT include any import statements. Output ONLY test functions (def test_...).\n"
        "- Do NOT include any comments (no # lines).\n"
        "- Use pytest. Cover: happy path, edge case, and expected exception.\n"
        "- Name tests as: test_<function_name>_<scenario>."
        + _EXPECTED_FROM_SPEC_RULE
    )

    _USER_TEMPLATE = (
        "Write pytest tests for this Python function:\n\n"
        "{code}\n\n"
        "Function under test: {function_name}\n"
        "Available as: from {module_name} import {function_name} "
        "(do NOT include this import in your output).\n\n"
        "OUTPUT RULES: raw Python code only. "
        "No markdown, no backticks, no explanations, no import statements. "
        "Start your response directly with 'def test_'."
    )

    _USER_TEMPLATE_METHOD = (
        "Write pytest tests for this Python method:\n\n"
        "{code}\n\n"
        "Method under test: {function_name} (instance method of class {class_name})\n"
        "Available as: from {module_name} import {class_name} "
        "(do NOT include this import in your output).\n"
        "Instantiate the class before calling the method.\n\n"
        "OUTPUT RULES: raw Python code only. "
        "No markdown, no backticks, no explanations, no import statements. "
        "Start your response directly with 'def test_'."
    )

    def build(
        self,
        code: str,
        function_name: Optional[str] = None,
        module_name: Optional[str] = None,
        class_name: Optional[str] = None,
    ) -> BuiltPrompt:
        resolved_name = function_name or _extract_function_name(code) or "la_funcion"
        if class_name:
            user = self._USER_TEMPLATE_METHOD.format(
                code=code.strip(),
                function_name=resolved_name,
                module_name=module_name or "module",
                class_name=class_name,
            )
        else:
            user = self._USER_TEMPLATE.format(
                code=code.strip(),
                function_name=resolved_name,
                module_name=module_name or "module",
            )
        return BuiltPrompt(system=self._SYSTEM, user=user)


class JsPromptTemplate(PromptTemplate):
    """
    Template para generar tests Jest a partir de código JavaScript/TypeScript.

    Instrucciones clave del system prompt:
    - Rol exclusivo: escritor de tests Jest, no explicador de código.
    - Formato de salida: solo código JavaScript válido, sin bloques markdown,
      sin comentarios explicativos, sin texto adicional.
    - Framework obligatorio: Jest.
    - Cobertura mínima: caso feliz, casos borde y caso de error esperado.
    - Imports: CommonJS require() — el agente los provee en el header.
    """

    language = "javascript"

    _SYSTEM = (
        "You are a JavaScript test-writing machine. "
        "You output ONLY raw JavaScript code. Nothing else.\n"
        "ABSOLUTE RULES — never break these:\n"
        "- NO markdown. Never use triple backticks (```) under any circumstances.\n"
        "- NO explanations, NO introductory sentences, NO comments outside the code.\n"
        "- Your entire response must be valid JavaScript that can be saved directly to a .test.js file.\n"
        "- Do NOT include any require() or import statements. Output ONLY test blocks.\n"
        "- Do NOT include any comments (no // lines).\n"
        "- Use Jest. Cover: happy path, edge case, and expected exception.\n"
        "- Use test() or describe()/it() blocks.\n"
        "- Name tests descriptively."
        + _EXPECTED_FROM_SPEC_RULE
    )

    _USER_TEMPLATE = (
        "Write Jest tests for this JavaScript function:\n\n"
        "{code}\n\n"
        "Function under test: {function_name}\n"
        "Available as: const {{ {function_name} }} = require('./{module_name}') "
        "(do NOT include this require in your output).\n\n"
        "OUTPUT RULES: raw JavaScript code only. "
        "No markdown, no backticks, no explanations, no require/import statements. "
        "Start your response directly with 'test(' or 'describe('."
    )

    _USER_TEMPLATE_METHOD = (
        "Write Jest tests for this JavaScript method:\n\n"
        "{code}\n\n"
        "Method under test: {function_name} (method of class {class_name})\n"
        "Available as: const {{ {class_name} }} = require('./{module_name}') "
        "(do NOT include this require in your output).\n"
        "Instantiate the class before calling the method.\n\n"
        "OUTPUT RULES: raw JavaScript code only. "
        "No markdown, no backticks, no explanations, no require/import statements. "
        "Start your response directly with 'test(' or 'describe('."
    )

    def build(
        self,
        code: str,
        function_name: Optional[str] = None,
        module_name: Optional[str] = None,
        class_name: Optional[str] = None,
    ) -> BuiltPrompt:
        resolved_name = function_name or "la_funcion"
        if class_name:
            user = self._USER_TEMPLATE_METHOD.format(
                code=code.strip(),
                function_name=resolved_name,
                module_name=module_name or "module",
                class_name=class_name,
            )
        else:
            user = self._USER_TEMPLATE.format(
                code=code.strip(),
                function_name=resolved_name,
                module_name=module_name or "module",
            )
        return BuiltPrompt(system=self._SYSTEM, user=user)


class JavaPromptTemplate(PromptTemplate):
    """
    Template para generar tests JUnit 5 a partir de código Java.

    Instrucciones clave del system prompt:
    - Rol exclusivo: escritor de tests JUnit 5, no explicador de código.
    - Formato de salida: solo métodos @Test, sin clase envolvente, sin imports,
      sin bloques markdown, sin texto adicional.
    - Framework obligatorio: JUnit 5 (org.junit.jupiter.api).
    - Cobertura mínima: caso feliz, casos borde y caso de error esperado.
    - El agente provee el wrapper de clase y los imports.
    """

    language = "java"

    _SYSTEM = (
        "You are a Java test-writing machine. "
        "You output ONLY raw Java test method bodies. Nothing else.\n"
        "ABSOLUTE RULES — never break these:\n"
        "- NO markdown. Never use triple backticks (```) under any circumstances.\n"
        "- NO explanations, NO introductory sentences.\n"
        "- Do NOT output import statements or class declarations.\n"
        "- Do NOT use long literals (e.g. 100L). Use int or double literals only.\n"
        "- Output ONLY @Test method(s) that can be pasted inside a JUnit 5 test class body.\n"
        "- Use JUnit 5 assertions: assertEquals, assertTrue, assertThrows, etc.\n"
        "- NEVER use JUnit 4 syntax. For exceptions always use assertThrows(), never @Test(expected=...).\n"
        "- NEVER use Int. — always use Integer. (e.g. Integer.MIN_VALUE, Integer.MAX_VALUE).\n"
        "- Do NOT add any comments inside the test methods. No // lines, no /* */ blocks, no # characters.\n"
        "- Never use DELTA or delta as a variable. For floating-point comparisons use assertEquals(expected, actual, 0.001) directly.\n"
        "- Never pass null to methods that expect primitive types like int, double, float.\n"
        "- Cover: happy path, edge case, and expected exception where applicable.\n"
        "- Always use the exact class name as provided. Never instantiate a different class.\n"
        "- Never use variables that are not declared within the same test method.\n"
        "- Instantiate the class under test inside each test method.\n"
        "- NEVER use Double.INFINITY — use Double.POSITIVE_INFINITY or Double.NEGATIVE_INFINITY instead.\n"
        "- NEVER use ExecutableAssert or any variable not declared in the current test method."
        + _EXPECTED_FROM_SPEC_RULE
    )

    _USER_TEMPLATE = (
        "Complete source code of the class under test:\n\n"
        "{class_source}\n\n"
        "---\n\n"
        "Write JUnit 5 test methods for this specific method:\n\n"
        "{code}\n\n"
        "Method under test: {function_name} (in class {class_name})\n\n"
        "STRICT RULES — read the source above and follow exactly:\n"
        "- ONLY call methods that are explicitly declared public in the source above.\n"
        "- Do NOT invent methods, getters, setters, or constructors that do not appear in the source.\n"
        "- Do NOT access private fields directly.\n"
        "- The only constructor available is: {class_name} obj = new {class_name}();\n"
        "  (unless a different constructor is visible in the source above)\n\n"
        "MANDATORY RULES for every @Test method:\n"
        "1. Declare the object INSIDE the method: {class_name} obj = new {class_name}();\n"
        "2. Never reference variables that are not declared in the same @Test method body.\n"
        "3. Use assertEquals/assertThrows/assertTrue directly (static import is already provided).\n"
        "4. Do NOT use Assertions.assertEquals — use assertEquals directly.\n\n"
        "OUTPUT RULES: output ONLY @Test void methods. "
        "No class declaration, no @BeforeEach, no fields, no imports, no markdown. "
        "Start your response directly with '@Test'."
    )

    def build(
        self,
        code: str,
        function_name: Optional[str] = None,
        module_name: Optional[str] = None,
        class_name: Optional[str] = None,
        class_source: str = "",
    ) -> BuiltPrompt:
        resolved_name = function_name or "metodo"
        resolved_class = class_name or module_name or "MiClase"
        user = self._USER_TEMPLATE.format(
            class_source=class_source.strip() if class_source else "(source not available)",
            code=code.strip(),
            function_name=resolved_name,
            class_name=resolved_class,
        )
        return BuiltPrompt(system=self._SYSTEM, user=user)


class IntegrationPromptTemplate(PromptTemplate):
    """
    Template para generar tests de integración entre pares de módulos Python.

    Se llama una vez por par (A importa B). Pasa al LLM:
    (1) código fuente completo de A, (2) firmas de funciones de B, (3) nombres de módulos.
    """

    language = "python_integration"

    _SYSTEM = (
        "You are a Python integration test-writing machine. "
        "You output ONLY raw Python code. Nothing else.\n"
        "ABSOLUTE RULES — never break these:\n"
        "- NO markdown. Never use triple backticks (```) under any circumstances.\n"
        "- NO explanations, NO introductory sentences, NO comments outside the code.\n"
        "- Your entire response must be valid Python that can be saved directly to a .py file.\n"
        "- First line of your response must be an import statement.\n"
        "- All imports must appear ONCE at the top of the file. Never repeat imports inside "
        "test functions or classes.\n"
        "- Use pytest. ONLY test functions from module A that internally depend on module B. "
        "NEVER test functions from module B in isolation.\n"
        "- No mocks. Tests must exercise the real interaction between A and B.\n"
        "- Assert with concrete expected values (e.g., assert promedio([1, 2, 3]) == 2.0).\n"
        "- Before including a test, verify: does it call a function from A? Does that function "
        "use B internally? If no → exclude it."
        + _EXPECTED_FROM_SPEC_RULE
    )

    _USER_TEMPLATE = (
        "Write pytest integration tests for module A, which depends on module B.\n\n"
        "# Module A (the module under test): {module_a_name}.py\n"
        "{module_a_source}\n\n"
        "# Module B function signatures (used internally by A): {module_b_name}.py\n"
        "{module_b_sigs}\n\n"
        "STRICT RULES:\n"
        "1. Test ONLY functions from {module_a_name}. "
        "Import them with: from {module_a_name} import <function>\n"
        "2. DO NOT write tests for functions from {module_b_name} in isolation.\n"
        "3. No mocks — let A call B for real.\n"
        "4. Define all imports once at the top of the file. "
        "Do not repeat import statements inside test functions.\n"
        "5. Assert with concrete expected values.\n\n"
        "OUTPUT RULES: raw Python code only. "
        "No markdown, no backticks, no explanations. "
        "Start your response directly with 'import'."
    )

    def build(
        self,
        code: str,
        function_name: Optional[str] = None,
        module_name: Optional[str] = None,
        class_name: Optional[str] = None,
        module_b_sigs: str = "",
    ) -> BuiltPrompt:
        user = self._USER_TEMPLATE.format(
            module_a_name=module_name or "module_a",
            module_a_source=code.strip(),
            module_b_name=class_name or "module_b",
            module_b_sigs=module_b_sigs or "(no signatures available)",
        )
        return BuiltPrompt(system=self._SYSTEM, user=user)


class JavaIntegrationPromptTemplate(PromptTemplate):
    """
    Template para generar tests de integración entre pares de clases Java.

    Se llama una vez por par (ClaseA usa ClaseB). Pasa al LLM:
    (1) código fuente completo de ClaseA, (2) firmas de métodos de ClaseB.
    El generador agrega el wrapper de clase e imports — el LLM genera solo @Test methods.
    """

    language = "java_integration"

    _SYSTEM = (
        "You are a Java integration test-writing machine. "
        "You output ONLY raw Java test method bodies. Nothing else.\n"
        "ABSOLUTE RULES — never break these:\n"
        "- NO markdown. Never use triple backticks (```) under any circumstances.\n"
        "- NO explanations, NO introductory sentences.\n"
        "- Do NOT output import statements or class declarations.\n"
        "- Do NOT use long literals (e.g. 100L). Use int or double literals only.\n"
        "- Output ONLY @Test method(s) that can be pasted inside a JUnit 5 test class body.\n"
        "- Use JUnit 5 assertions: assertEquals, assertTrue, assertFalse, assertThrows, etc.\n"
        "- NEVER use JUnit 4 syntax. For exceptions always use assertThrows(), never @Test(expected=...).\n"
        "- NEVER use Int. — always use Integer. (e.g. Integer.MIN_VALUE, Integer.MAX_VALUE).\n"
        "- Do NOT add any comments inside the test methods. No // lines, no /* */ blocks.\n"
        "- Never use DELTA or delta as a variable. For floating-point use assertEquals(expected, actual, 0.001).\n"
        "- No mocks. Tests must exercise the REAL interaction between ClassA and ClassB.\n"
        "- Instantiate ClassA inside each @Test method. Do NOT use @BeforeEach fields.\n"
        "- Never reference variables not declared in the same @Test method.\n"
        "- Cover: happy path and edge cases involving the interaction between the two classes.\n"
        "- Start your response directly with '@Test'."
        + _EXPECTED_FROM_SPEC_RULE
    )

    _USER_TEMPLATE = (
        "Write JUnit 5 integration tests for ClassA that uses ClassB internally.\n\n"
        "# ClassA (the class under test): {class_a_name}\n"
        "{class_a_source}\n\n"
        "# ClassB method signatures (used internally by ClassA): {class_b_name}\n"
        "{class_b_sigs}\n\n"
        "STRICT RULES:\n"
        "1. Test ONLY methods from {class_a_name} that internally use {class_b_name}.\n"
        "2. Instantiate {class_a_name} inside each @Test method: "
        "{class_a_name} obj = new {class_a_name}();\n"
        "3. No mocks — let {class_a_name} call {class_b_name} for real.\n"
        "4. Assert with concrete expected values.\n"
        "5. Do NOT write tests for {class_b_name} methods in isolation.\n"
        "6. Do NOT use Assertions.assertEquals — use assertEquals directly.\n\n"
        "OUTPUT RULES: output ONLY @Test void methods. "
        "No class declaration, no imports, no markdown. "
        "Start your response directly with '@Test'."
    )

    def build(
        self,
        code: str,
        function_name: Optional[str] = None,
        module_name: Optional[str] = None,
        class_name: Optional[str] = None,
        module_b_sigs: str = "",
    ) -> BuiltPrompt:
        user = self._USER_TEMPLATE.format(
            class_a_name=module_name or "ClassA",
            class_a_source=code.strip(),
            class_b_name=class_name or "ClassB",
            class_b_sigs=module_b_sigs or "(no method signatures available)",
        )
        return BuiltPrompt(system=self._SYSTEM, user=user)


class JsIntegrationPromptTemplate(PromptTemplate):
    """
    Template para generar tests de integración entre pares de módulos JavaScript/TypeScript.

    Se llama una vez por par (A importa B). Pasa al LLM:
    (1) código fuente completo de A, (2) firmas de funciones de B, (3) nombres de módulos.
    El generador agrega el header require() — el LLM solo genera bloques test/describe.
    """

    language = "javascript_integration"

    _SYSTEM = (
        "You are a JavaScript integration test-writing machine. "
        "You output ONLY raw JavaScript code. Nothing else.\n"
        "ABSOLUTE RULES — never break these:\n"
        "- NO markdown. Never use triple backticks (```) under any circumstances.\n"
        "- NO explanations, NO introductory sentences, NO comments outside the code.\n"
        "- Your entire response must be valid JavaScript that can be saved to a .test.js file.\n"
        "- Do NOT include any require() or import statements. Output ONLY test blocks.\n"
        "- Do NOT include any comments (no // lines).\n"
        "- Use Jest. ONLY test functions from module A that internally call module B.\n"
        "- NEVER test functions from module B in isolation.\n"
        "- No mocks. Tests must exercise the real interaction between A and B.\n"
        "- Assert with concrete expected values (e.g., expect(promedio([1,2,3])).toBe(2)).\n"
        "- Use describe()/test() blocks."
        + _EXPECTED_FROM_SPEC_RULE
    )

    _USER_TEMPLATE = (
        "Write Jest integration tests for module A, which depends on module B.\n\n"
        "# Module A (the module under test): {module_a_name}.js\n"
        "{module_a_source}\n\n"
        "# Module B function signatures (used internally by A): {module_b_name}.js\n"
        "{module_b_sigs}\n\n"
        "STRICT RULES:\n"
        "1. Test ONLY functions from {module_a_name}. "
        "They are already available via require (DO NOT add require yourself).\n"
        "2. DO NOT write tests for functions from {module_b_name} in isolation.\n"
        "3. No mocks — let A call B for real.\n"
        "4. Assert with concrete expected values.\n\n"
        "OUTPUT RULES: raw JavaScript code only. "
        "No markdown, no backticks, no explanations, no require/import statements. "
        "Start your response directly with 'describe(' or 'test('."
    )

    def build(
        self,
        code: str,
        function_name: Optional[str] = None,
        module_name: Optional[str] = None,
        class_name: Optional[str] = None,
        module_b_sigs: str = "",
    ) -> BuiltPrompt:
        user = self._USER_TEMPLATE.format(
            module_a_name=module_name or "module_a",
            module_a_source=code.strip(),
            module_b_name=class_name or "module_b",
            module_b_sigs=module_b_sigs or "(no signatures available)",
        )
        return BuiltPrompt(system=self._SYSTEM, user=user)


class CorrectionPromptTemplate(PromptTemplate):
    """
    Template para corregir una función de test pytest que falló.

    Envía al LLM: (1) código de la función fallida, (2) traceback del error,
    (3) firmas del módulo bajo test.
    """

    language = "python_correction"

    _SYSTEM = (
        "You are a Python test-fixing machine. "
        "You output ONLY the corrected test function as raw Python code. Nothing else.\n"
        "ABSOLUTE RULES — never break these:\n"
        "- NO markdown. Never use triple backticks (```) under any circumstances.\n"
        "- NO explanations, NO introductory sentences, NO comments outside the code.\n"
        "- Output ONLY the single corrected test function (def test_...).\n"
        "- Do NOT output the full test file — only the function.\n"
        "- The function must be valid pytest: start with 'def test_', use assert statements.\n"
        "- Return only the corrected test function, no explanations."
        + _KEEP_ORACLES_RULE
    )

    _USER_TEMPLATE = (
        "Fix the following failing pytest test function.\n\n"
        "# Failing test function:\n"
        "{test_function_code}\n\n"
        "# Error traceback:\n"
        "{traceback}\n\n"
        "# Module under test — function signatures:\n"
        "{module_signatures}\n\n"
        "OUTPUT RULES: return ONLY the corrected test function (def test_...). "
        "Raw Python code only. No markdown, no backticks, no explanations."
    )

    def build(
        self,
        code: str,
        function_name: Optional[str] = None,
        module_name: Optional[str] = None,
        traceback: str = "",
        module_signatures: str = "",
    ) -> BuiltPrompt:
        user = self._USER_TEMPLATE.format(
            test_function_code=code.strip(),
            traceback=traceback.strip() or "(no traceback available)",
            module_signatures=module_signatures.strip() or "(no signatures available)",
        )
        return BuiltPrompt(system=self._SYSTEM, user=user)


class JsCorrectionPromptTemplate(CorrectionPromptTemplate):
    """Template para corregir un bloque test()/it() de Jest que falló."""

    language = "javascript_correction"

    _SYSTEM = (
        "You are a JavaScript Jest test-fixing machine. "
        "You output ONLY the corrected test block as raw JavaScript code. Nothing else.\n"
        "ABSOLUTE RULES — never break these:\n"
        "- NO markdown. Never use triple backticks (```) under any circumstances.\n"
        "- NO explanations, NO introductory sentences, NO comments.\n"
        "- Output ONLY the single corrected test(...) or it(...) block, with the SAME title.\n"
        "- Do NOT wrap it in describe(). Do NOT output require() or import statements: "
        "the file header already provides them.\n"
        "- Use Jest expect() assertions."
        + _KEEP_ORACLES_RULE
    )

    _USER_TEMPLATE = (
        "Fix the following failing Jest test block.\n\n"
        "// Failing test block:\n"
        "{test_function_code}\n\n"
        "// Error message:\n"
        "{traceback}\n\n"
        "// Module under test — function signatures:\n"
        "{module_signatures}\n\n"
        "OUTPUT RULES: return ONLY the corrected test(...) / it(...) block with the same title. "
        "Raw JavaScript only. No markdown, no backticks, no explanations."
    )


class JavaCorrectionPromptTemplate(CorrectionPromptTemplate):
    """Template para corregir un método @Test de JUnit 5 que falló."""

    language = "java_correction"

    _SYSTEM = (
        "You are a Java JUnit 5 test-fixing machine. "
        "You output ONLY the corrected @Test method as raw Java code. Nothing else.\n"
        "ABSOLUTE RULES — never break these:\n"
        "- NO markdown. Never use triple backticks (```) under any circumstances.\n"
        "- NO explanations, NO introductory sentences, NO comments.\n"
        "- Output ONLY the single corrected method, starting with '@Test', with the SAME method name.\n"
        "- Do NOT output imports, the class declaration, fields or other methods.\n"
        "- Use JUnit 5 assertions (assertEquals, assertTrue, assertThrows, ...) via the static import "
        "already present. NEVER use JUnit 4 syntax.\n"
        "- Instantiate the class under test inside the method."
        + _KEEP_ORACLES_RULE
    )

    _USER_TEMPLATE = (
        "Fix the following failing JUnit 5 test method.\n\n"
        "// Failing test method:\n"
        "{test_function_code}\n\n"
        "// Error message:\n"
        "{traceback}\n\n"
        "// Source code of the class(es) under test:\n"
        "{module_signatures}\n\n"
        "OUTPUT RULES: return ONLY the corrected @Test method with the same name. "
        "Raw Java only. No markdown, no backticks, no explanations."
    )


_CORRECTION_TEMPLATES = {
    "python": CorrectionPromptTemplate(),
    "javascript": JsCorrectionPromptTemplate(),
    "java": JavaCorrectionPromptTemplate(),
}


def correction_template(language: str) -> "CorrectionPromptTemplate":
    """Template de corrección para el lenguaje del test ('python', 'javascript', 'java')."""
    return _CORRECTION_TEMPLATES[language]


# Registro de templates disponibles. Para agregar un nuevo lenguaje:
# 1. Crear una subclase de PromptTemplate con language="<nombre>"
# 2. Registrarla aquí.
_REGISTRY: dict[str, PromptTemplate] = {
    "python": PythonPromptTemplate(),
    "javascript": JsPromptTemplate(),
    "java": JavaPromptTemplate(),
    "python_integration": IntegrationPromptTemplate(),
    "javascript_integration": JsIntegrationPromptTemplate(),
    "java_integration": JavaIntegrationPromptTemplate(),
    "python_correction": CorrectionPromptTemplate(),
}


class PromptBuilder:
    """Factory que devuelve el prompt correcto según el lenguaje."""

    @staticmethod
    def build(
        code: str,
        language: str = "python",
        function_name: Optional[str] = None,
        module_name: Optional[str] = None,
        class_name: Optional[str] = None,
        class_source: str = "",
    ) -> BuiltPrompt:
        template = _REGISTRY.get(language.lower())
        if template is None:
            supported = ", ".join(_REGISTRY.keys())
            raise ValueError(
                f"Lenguaje '{language}' no soportado. Disponibles: {supported}"
            )
        if language.lower() == "java":
            return template.build(code, function_name, module_name, class_name, class_source=class_source)
        return template.build(code, function_name, module_name, class_name)

    @staticmethod
    def supported_languages() -> list[str]:
        return list(_REGISTRY.keys())


def clean_response(response: str, *, strip_imports: bool = False, language: str = "python") -> str:
    """
    Limpia el output del LLM eliminando bloques markdown y texto explicativo.

    Estrategia:
    0. Elimina tokens especiales del modelo (p.ej. marcadores BOS/EOS de DeepSeek).
    1. Si hay bloques ```...```, extrae solo su contenido (el modelo los incluyó igual).
    2. Para Java: extrae solo los métodos @Test con conteo de llaves (elimina class
       wrappers, líneas de lenguaje sueltas y basura de borde de contexto).
    2. Para otros lenguajes: descarta texto previo al código buscando el patrón de inicio.
    3. Elimina backticks sueltos residuales.
    4. Si strip_imports=True, elimina líneas de import según el lenguaje.
    """
    # Paso 0: eliminar tokens especiales del modelo (DeepSeek usa ｜ U+FF5C como delimitador)
    response = re.sub(r'<｜[^｜>]*｜>', '', response)

    # Paso 1: extraer contenido de bloques markdown si existen
    blocks = re.findall(
        r"```(?:python|javascript|js|ts|typescript|java)?\n?(.*?)```",
        response,
        flags=re.DOTALL,
    )
    if blocks:
        response = "\n\n".join(b.strip() for b in blocks)

    # Paso 2a: para Java, extraer solo métodos @Test con conteo de llaves
    if language == "java":
        return _extract_java_test_methods(response)

    # Paso 2b: descartar texto explicativo antes del código (lenguajes no-Java)
    if language == "javascript":
        match = re.search(r"^(test\s*\(|describe\s*\(|it\s*\()", response, re.MULTILINE)
    else:
        match = re.search(r"^(import |from |def test_)", response, re.MULTILINE)
    if match:
        response = response[match.start():]

    # Paso 3: eliminar backticks sueltos
    response = response.replace("`", "")

    # Paso 4: eliminar líneas de import/package si el agente provee el header
    if strip_imports:
        if language == "javascript":
            response = "\n".join(
                line for line in response.splitlines()
                if not _is_js_import_line(line)
            )
        else:
            response = "\n".join(
                line for line in response.splitlines()
                if not line.lstrip().startswith(("import ", "from "))
            )

    return response.strip()


def _extract_java_test_methods(code: str) -> str:
    """
    Extrae bloques de métodos @Test de código Java usando conteo de llaves.

    Elimina class wrappers, líneas de lenguaje sueltas ('java'), imports y
    cualquier texto que no forme parte de un método @Test.  Normaliza la
    indentación: los métodos quedan a 0 espacios para que _build_java_test_file
    les agregue exactamente 4.
    """
    methods: list[str] = []
    lines = code.splitlines()
    i = 0
    n = len(lines)

    # Reconoce @Test y @org.junit.jupiter.api.Test (forma fully-qualified que usan algunos LLMs)
    _JAVA_TEST_ANNO = re.compile(r'^\s*@(?:org\.junit\.jupiter\.api\.)?Test\b')

    while i < n:
        if not _JAVA_TEST_ANNO.match(lines[i]):
            i += 1
            continue

        # Indentación base del @Test (para preservar indentación relativa del cuerpo)
        base_indent = len(lines[i]) - len(lines[i].lstrip())
        method_lines = ['@Test']
        i += 1

        depth = 0
        in_body = False
        malformed = False

        while i < n:
            raw = lines[i]
            stripped = raw.strip()

            # @Test dentro de un método en progreso = brace faltante: descartar método actual
            # y dejar que el loop externo retome desde este @Test
            if in_body and _JAVA_TEST_ANNO.match(raw):
                malformed = True
                break  # NO incrementar i; el loop externo lo procesa

            i += 1
            if not stripped:
                if in_body:
                    method_lines.append('')
                continue
            # Preservar indentación relativa al @Test
            if len(raw) >= base_indent and raw[:base_indent] == ' ' * base_indent:
                normalized = raw[base_indent:]
            else:
                normalized = stripped
            opens = stripped.count('{')
            closes = stripped.count('}')
            depth += opens - closes
            method_lines.append(normalized)
            if opens > 0:
                in_body = True
            if in_body and depth <= 0:
                break

        if not malformed:
            joined = '\n'.join(method_lines).rstrip()
            if 'void' in joined and '{' in joined:
                methods.append(joined)

    return '\n\n'.join(methods) if methods else code


def _is_js_import_line(line: str) -> bool:
    stripped = line.lstrip()
    if stripped.startswith("import "):
        return True
    if stripped.startswith(("const ", "let ", "var ")) and "require(" in line:
        return True
    return False


def _extract_function_name(code: str) -> Optional[str]:
    """Extrae el nombre de la primera función definida en el fragmento de código."""
    match = re.search(r"^\s*def\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\(", code, re.MULTILINE)
    return match.group(1) if match else None


# ---------------------------------------------------------------------------
# Prueba de integración: prompt_builder + llm_client
# Ejecutar desde la raíz del proyecto:
#   python -m prompts.prompt_builder
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import sys

    from agent.llm_client import LLMClient, OllamaConnectionError

    SAMPLE_CODE = """
def dividir(dividendo, divisor):
    if divisor == 0:
        raise ValueError("El divisor no puede ser cero.")
    return dividendo / divisor
"""

    print("=== Prompt Builder — prueba de integración ===\n")

    prompt = PromptBuilder.build(SAMPLE_CODE, language="python")

    print("[SYSTEM PROMPT]\n")
    print(prompt.system)
    print("\n[USER PROMPT]\n")
    print(prompt.user)
    print("\n" + "=" * 50)

    client = LLMClient()
    if not client.is_available():
        print("\n[!] Ollama no disponible. Verificá que esté corriendo y el modelo descargado.")
        print("    ollama serve  /  ollama pull deepseek-coder:6.7b")
        sys.exit(1)

    print("\n[*] Enviando al modelo...\n")
    try:
        response = client.generate(prompt.user, system=prompt.system)
    except OllamaConnectionError as e:
        print(f"[ERROR] {e}")
        sys.exit(1)

    cleaned = clean_response(response)

    if cleaned != response:
        print("[!] Output del modelo limpiado (se encontró markdown o texto extra)\n")

    print("[TESTS GENERADOS]\n")
    print(cleaned)

    print("\n[*] Validando estructura básica de pytest...")
    checks = {
        "import pytest": "import pytest" in cleaned,
        "def test_": "def test_" in cleaned,
        "sin bloques markdown": "```" not in cleaned,
        "empieza con import/from": cleaned.lstrip().startswith(("import ", "from ")),
    }
    for check, passed in checks.items():
        status = "OK" if passed else "FALLO"
        print(f"  [{status}] {check}")
