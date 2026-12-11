"""
Clientes LLM para el agente: Ollama (local) y Groq (cloud).

OllamaClient conecta con la API REST local de Ollama.
GroqClient usa la API de Groq con formato OpenAI chat completions.
LLMClient es alias de OllamaClient para compatibilidad con el código existente.
"""

import json
import os
import re
import time
import urllib.request
import urllib.error
from typing import Optional


OLLAMA_BASE_URL = "http://localhost:11434"
DEFAULT_OLLAMA_MODEL = "deepseek-coder:6.7b"
# Modelo por defecto de Groq. llama-3.1-8b-instant fue retirado (404 desde 2026-12);
# gpt-oss-20b es el modelo de texto disponible más rápido y con límites más holgados.
DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"
# Ventana de contexto que se pide a Ollama en cada llamada. Sin fijarla, Ollama
# carga el modelo con 4096 y recorta en silencio los prompts más largos.
DEFAULT_OLLAMA_NUM_CTX = 8192
GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"


class OllamaConnectionError(Exception):
    pass


class GroqAPIError(Exception):
    pass


class OllamaClient:
    provider = "local"

    def __init__(
        self,
        model: str = DEFAULT_OLLAMA_MODEL,
        base_url: str = OLLAMA_BASE_URL,
        num_ctx: int = DEFAULT_OLLAMA_NUM_CTX,
    ):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.num_ctx = num_ctx
        # Uso de tokens: última llamada y máximo de la corrida (para el reporte).
        self.last_prompt_tokens: int | None = None
        self.last_output_tokens: int | None = None
        self.max_prompt_tokens = 0
        self.max_total_tokens = 0

    def generate(self, prompt: str, system: Optional[str] = None) -> str:
        """
        Envía un prompt al modelo y devuelve la respuesta completa como string.

        Usa stream=False para recibir la respuesta en un único JSON,
        evitando parseo de línea por línea.
        """
        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "options": {"num_ctx": self.num_ctx},
        }
        if system:
            payload["system"] = system

        data = json.dumps(payload).encode("utf-8")
        url = f"{self.base_url}/api/generate"
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        try:
            with urllib.request.urlopen(req) as resp:
                body = resp.read().decode("utf-8")
                result = json.loads(body)
                self._record_usage(result)
                return result["response"]
        except urllib.error.URLError as e:
            raise OllamaConnectionError(
                f"No se pudo conectar con Ollama en {self.base_url}. "
                "Verificá que el servicio esté corriendo (`ollama serve`)."
            ) from e

    def _record_usage(self, result: dict) -> None:
        """Guarda los tokens usados y avisa si la llamada llenó la ventana de contexto."""
        prompt_tokens = result.get("prompt_eval_count")
        output_tokens = result.get("eval_count")
        self.last_prompt_tokens = prompt_tokens
        self.last_output_tokens = output_tokens
        if prompt_tokens is None:
            return
        total = prompt_tokens + (output_tokens or 0)
        self.max_prompt_tokens = max(self.max_prompt_tokens, prompt_tokens)
        self.max_total_tokens = max(self.max_total_tokens, total)
        if total >= self.num_ctx * 0.95:
            print(
                f"[WARN] La llamada usó {total} de {self.num_ctx} tokens de contexto: "
                "el prompt pudo quedar recortado. Probá con --num-ctx mayor."
            )

    def is_available(self) -> bool:
        """Verifica que Ollama esté corriendo y el modelo esté cargado."""
        try:
            url = f"{self.base_url}/api/tags"
            with urllib.request.urlopen(url, timeout=5) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                models = [m["name"] for m in body.get("models", [])]
                return any(self.model in m for m in models)
        except Exception:
            return False


_GROQ_RETRY_PAT = re.compile(
    r"try again in (?:(\d+)m\s*)?([\d.]+)s",
    re.IGNORECASE,
)
_GROQ_RETRY_DEFAULT = 20


def _parse_groq_retry_seconds(body: str) -> float:
    """Parsea los segundos de espera del mensaje 429 de Groq y agrega 1s de margen.

    Groq usa dos formatos según la duración de la espera:
      - Segundos puros:    'Please try again in 17.29s'
      - Minutos+segundos: 'Please try again in 2m0.394s'
    Si no se puede parsear, retorna el valor por defecto de 20s.
    """
    match = _GROQ_RETRY_PAT.search(body)
    if match:
        minutes = float(match.group(1) or 0)
        seconds = float(match.group(2))
        return minutes * 60 + seconds + 1.0
    return float(_GROQ_RETRY_DEFAULT)


class GroqClient:
    provider = "groq"
    num_ctx = None

    def __init__(self, model: str = DEFAULT_GROQ_MODEL):
        self.model = model

    def generate(self, prompt: str, system: Optional[str] = None) -> str:
        """Envía prompt a Groq usando el formato OpenAI chat completions."""
        api_key = os.environ.get("GROQ_API_KEY")
        if not api_key:
            raise GroqAPIError(
                "GROQ_API_KEY no encontrada. "
                "Exportá la variable de entorno antes de usar --provider groq."
            )

        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        payload = {"model": self.model, "messages": messages}
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            GROQ_API_URL,
            data=data,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
                "User-Agent": "Mozilla/5.0",
            },
            method="POST",
        )

        last_exc: Exception = GroqAPIError("sin intentos")
        for attempt in range(10):
            try:
                with urllib.request.urlopen(req) as resp:
                    body = resp.read().decode("utf-8")
                    result = json.loads(body)
                    return result["choices"][0]["message"]["content"]
            except urllib.error.HTTPError as e:
                if e.code != 429:
                    body = e.read().decode("utf-8")
                    hint = ""
                    if e.code == 404 and "model" in body:
                        hint = (
                            f"\nEl modelo '{self.model}' no está disponible en Groq. "
                            "Elegí otro con --model (lista: https://console.groq.com/docs/models)."
                        )
                    raise GroqAPIError(f"Error de Groq API ({e.code}): {body}{hint}") from e
                body = e.read().decode("utf-8")
                wait = _parse_groq_retry_seconds(body)
                last_exc = GroqAPIError(
                    f"Error de Groq API (429): rate limit — intento {attempt + 1}/10"
                )
                if attempt < 9:
                    print(f"[INFO] Groq 429 (límite de tasa): esperando {wait:.1f}s (intento {attempt + 1}/10)")
                    time.sleep(wait)
            except urllib.error.URLError as e:
                raise GroqAPIError(f"No se pudo conectar con Groq: {e.reason}") from e
        raise last_exc

    def is_available(self) -> bool:
        """Verifica que GROQ_API_KEY esté seteada en el entorno."""
        return bool(os.environ.get("GROQ_API_KEY"))


# Alias para compatibilidad con todo el código existente
LLMClient = OllamaClient


def create_client(provider: str, model: Optional[str] = None, num_ctx: Optional[int] = None):
    """Retorna el cliente LLM correcto según el proveedor elegido.

    num_ctx solo aplica a Ollama (local); Groq usa la ventana fija de cada modelo.
    """
    if provider == "groq":
        return GroqClient(model=model or DEFAULT_GROQ_MODEL)
    return OllamaClient(model=model or DEFAULT_OLLAMA_MODEL, num_ctx=num_ctx or DEFAULT_OLLAMA_NUM_CTX)


if __name__ == "__main__":
    client = OllamaClient()

    if not client.is_available():
        print(f"[!] Ollama no disponible o modelo '{client.model}' no encontrado.")
        print("    Ejecutá: ollama pull deepseek-coder:6.7b")
    else:
        sample_code = """
def suma(a, b):
    return a + b
"""
        prompt = f"Generá un test unitario en Python con pytest para esta función:\n{sample_code}"
        print("[*] Enviando prompt al modelo...")
        response = client.generate(prompt)
        print("\n[Respuesta del modelo]\n")
        print(response)
