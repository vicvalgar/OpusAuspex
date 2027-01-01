"""Cliente genérico compatible con OpenAI Chat Completions (cloud o local).

Funciona con cualquier proveedor que exponga `/chat/completions`: endpoints
cloud (OpenAI, Gemini, OpenRouter, DeepSeek, Groq, etc.) y servidores locales
(Ollama, LM Studio, `llama-server`, vLLM). Para URLs locales (`localhost`,
`127.0.0.1`, `::1`), `LLM_API_KEY` es opcional y `Authorization` solo se envía
si hay clave.

Si el JSON no parsea o no valida, hay **un solo** reintento de reparación con
los errores como mensaje adicional. Si el segundo también falla, se lanza
`RespuestaInvalida` con la respuesta cruda dentro, para registrarla en
`interacciones_modelo` y marcar `resultado = "error"`.

El esquema **no se inyecta por defecto** (`inyectar_esquema=False`). El prompt
(`prompts/investigador.md`) ya trae el esqueleto exacto de la ficha, que es lo
que el spike demostró necesario; el JSON Schema completo, en cambio, costaba el
43 % del presupuesto de entrada: subía el mensaje de sistema de 11.473 a 18.042
caracteres y, con `max_tokens_entrada_por_empresa: 30000`, se comía unos 13k
tokens en 8 iteraciones. La inyección sigue disponible como opción explícita
por si algún día se usa un prompt sin esqueleto. Describir el esquema en prosa
está descartado: en el spike produjo campos como cadenas sueltas en vez de
objetos.

El consumo de tokens se acumula entre la llamada y su reparación: lo que se
registra en `ejecuciones` es lo que se pagó de verdad.

El bucle del investigador no usa `pedir_ficha` directamente: necesita varios
turnos con *function calling* (S1-S6). Para eso están `pedir_turno`, que hace una
llamada y devuelve el turno con sus llamadas a herramienta, e `interpretar`, que
valida el contenido de un turno y aplica el mismo reintento único de reparación.
`pedir_ficha` es la composición de los dos, así que la reparación está escrita
una sola vez.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from opus_auspex.tools.http import crear_cliente_http


@lru_cache(maxsize=8)
def _leer_prompt_cacheado(ruta_str: str, mtime_ns: int, tamano: int) -> str:
    del mtime_ns, tamano
    return Path(ruta_str).read_text(encoding="utf-8")


def _cargar_prompt_por_defecto() -> str:
    resuelto = RUTA_PROMPT.resolve()
    st = resuelto.stat()
    return _leer_prompt_cacheado(str(resuelto), st.st_mtime_ns, st.st_size)

from opus_auspex.agente import validador
from opus_auspex.entorno import leer_env

__all__ = [
    "CLAVE_MODELO_EXTRACCION",
    "CLAVE_MODELO_VERIFICACION",
    "RUTA_PROMPT",
    "ClienteModelo",
    "ErrorHTTPModelo",
    "ErrorModelo",
    "extraer_json",
    "LlamadaHerramienta",
    "Respuesta",
    "RespuestaInvalida",
    "Turno",
    "Uso",
]

RAIZ = Path(__file__).resolve().parents[3]
RUTA_PROMPT = RAIZ / "prompts" / "investigador.md"

CLAVE_MODELO_EXTRACCION = "LLM_MODEL_EXTRACCION"
CLAVE_MODELO_VERIFICACION = "LLM_MODEL_VERIFICACION"

#: Cuántos caracteres del cuerpo se copian en el mensaje de error HTTP.
TROZO_CUERPO = 300

#: Tope de espera de una llamada al modelo, en segundos.
TIMEOUT_SEG = 120.0

#: Estados HTTP transitorios que se reintentan con backoff exponencial.
ESTADOS_REINTENTABLES = frozenset({429, 502, 503, 504})

#: Valores por defecto del backoff ante errores transitorios del proveedor.
MAX_REINTENTOS_HTTP = 2
BACKOFF_BASE_SEG = 2.0
MAX_ESPERA_RETRY_AFTER_SEG = 30.0


class ErrorModelo(Exception):
    """La llamada al modelo no se pudo completar."""


class ErrorHTTPModelo(ErrorModelo):
    """El proveedor respondió con un estado de error."""

    def __init__(self, mensaje: str, *, estado: int, cuerpo: str, url: str) -> None:
        super().__init__(mensaje)
        self.estado = estado
        self.cuerpo = cuerpo
        self.url = url


class RespuestaInvalida(ErrorModelo):
    """El JSON no valida ni después del reintento de reparación (S4)."""

    def __init__(
        self,
        mensaje: str,
        *,
        respuesta_cruda: str,
        errores: Sequence[str],
        uso: "Uso",
    ) -> None:
        super().__init__(mensaje)
        self.respuesta_cruda = respuesta_cruda
        self.errores = list(errores)
        self.uso = uso


@dataclass(frozen=True)
class Uso:
    """Tokens que el proveedor dice haber cobrado."""

    tokens_entrada: int = 0
    tokens_salida: int = 0

    def __add__(self, otro: "Uso") -> "Uso":
        return Uso(
            tokens_entrada=self.tokens_entrada + otro.tokens_entrada,
            tokens_salida=self.tokens_salida + otro.tokens_salida,
        )


@dataclass(frozen=True)
class Respuesta:
    """Ficha ya parseada y validada, con la respuesta cruda para registrarla."""

    datos: dict[str, Any]
    cruda: str
    uso: Uso
    reintentos: int


@dataclass(frozen=True)
class LlamadaHerramienta:
    """Una herramienta que el modelo pidió ejecutar en un turno.

    `argumentos` ya viene parseado; si el modelo mandó un JSON roto, `error` dice
    por qué y el bucle se lo devuelve al modelo como resultado de la herramienta
    en vez de reventar: el modelo decide qué hacer (S5).
    """

    id: str
    nombre: str
    argumentos: dict[str, Any]
    error: str | None = None


@dataclass(frozen=True)
class Turno:
    """Un turno del modelo: lo que dijo y las herramientas que pidió.

    `mensaje` es el mensaje del asistente ya saneado (rol, contenido y
    `tool_calls`), listo para reenviarlo en el turno siguiente.
    """

    contenido: str
    llamadas: tuple[LlamadaHerramienta, ...]
    uso: Uso
    mensaje: dict[str, Any]


def extraer_json(texto: str) -> dict[str, Any]:
    """Saca el objeto JSON de la respuesta, aunque venga en valla de código.

    El modelo a veces contesta ```` ```json ... ``` ```` o añade una frase antes.
    Se intenta el texto tal cual y, si falla, el trozo entre la primera llave y la
    última. Si tampoco, se lanza `ValueError` con el motivo del parser.

    Es público porque el segundo pase (`segundo_pase.py`) pide un JSON distinto
    al de la ficha y tiene que parsearlo con la misma tolerancia; duplicar el
    parser daría dos comportamientos distintos ante la misma respuesta.
    """
    limpio = texto.strip()
    if not limpio:
        raise ValueError("la respuesta está vacía")

    candidatos = [limpio]
    if limpio.startswith("```"):
        # Quita la valla de apertura (con o sin lenguaje) y la de cierre.
        sin_valla = limpio.split("\n", 1)[1] if "\n" in limpio else ""
        if sin_valla.rstrip().endswith("```"):
            sin_valla = sin_valla.rstrip()[: -len("```")]
        candidatos.append(sin_valla.strip())
    inicio, fin = limpio.find("{"), limpio.rfind("}")
    if inicio != -1 and fin > inicio:
        candidatos.append(limpio[inicio : fin + 1])

    ultimo_error: Exception | None = None
    for candidato in candidatos:
        if not candidato:
            continue
        try:
            datos = json.loads(candidato)
        except ValueError as exc:  # json.JSONDecodeError hereda de ValueError
            ultimo_error = exc
            continue
        if isinstance(datos, dict):
            return datos
        ultimo_error = ValueError(
            f"se esperaba un objeto JSON y llegó {type(datos).__name__}"
        )
    raise ValueError(str(ultimo_error) if ultimo_error else "no hay JSON en la respuesta")


def _esquema_en_prompt(prompt: str, esquema: Mapping[str, Any]) -> bool:
    """¿El prompt ya lleva el esquema inyectado? Se busca su `$id` o su `$defs`."""
    if '"$defs"' in prompt:
        return True
    identificador = esquema.get("$id")
    return isinstance(identificador, str) and identificador in prompt


def _es_url_local(base_url: str) -> bool:
    """Devuelve True si `base_url` apunta a un servidor local sin clave obligatoria."""
    host = (urlparse(base_url).hostname or "").strip().lower()
    return host in {"localhost", "127.0.0.1", "::1"}


class ClienteModelo:
    """Cliente genérico de `/chat/completions` compatible con OpenAI (cloud o local)."""

    def __init__(
        self,
        *,
        api_key: str = "",
        base_url: str,
        modelo: str,
        prompt_sistema: str | None = None,
        esquema: dict[str, Any] | None = None,
        inyectar_esquema: bool = False,
        cliente: httpx.Client | None = None,
        timeout_seg: float = TIMEOUT_SEG,
        response_format: str | None = None,
        temperature: float | None = 0,
        top_p: float | None = None,
        permitir_sin_clave: bool = False,
        max_reintentos_http: int = MAX_REINTENTOS_HTTP,
        backoff_base_seg: float = BACKOFF_BASE_SEG,
        esperar: Callable[[float], None] = time.sleep,
    ) -> None:
        if not base_url.strip():
            raise ErrorModelo("Falta la URL base del modelo (LLM_BASE_URL en .env)")
        if not modelo.strip():
            raise ErrorModelo("Falta el identificador del modelo")
        if not api_key.strip() and not (permitir_sin_clave or _es_url_local(base_url)):
            raise ErrorModelo("Falta la clave del modelo (LLM_API_KEY en .env)")

        self.api_key = api_key.strip()
        self.base_url = base_url.rstrip("/")
        self.modelo = modelo
        self.prompt_sistema = (
            prompt_sistema
            if prompt_sistema is not None
            else _cargar_prompt_por_defecto()
        )
        self._esquema_personalizado = esquema is not None
        self.esquema = esquema if esquema is not None else validador.cargar_esquema()
        self.inyectar_esquema = inyectar_esquema
        self._cliente = cliente
        self._cliente_propio: httpx.Client | None = None
        self.timeout_seg = timeout_seg
        self.response_format = (response_format or "").strip() or None
        self.temperature = temperature
        self.top_p = top_p
        self.max_reintentos_http = max(0, int(max_reintentos_http))
        self.backoff_base_seg = max(0.0, float(backoff_base_seg))
        self._esperar = esperar

    @classmethod
    def desde_entorno(
        cls,
        variables: Mapping[str, str] | None = None,
        *,
        rol: str = "extraccion",
    ) -> "ClienteModelo":
        """Construye el cliente con las claves del `.env`.

        `rol` elige el modelo: `extraccion` (barato o local) o `verificacion`.
        Para servidores locales (`localhost`, `127.0.0.1`, `::1`) o con
        `LLM_ALLOW_NO_KEY=1`, `LLM_API_KEY` es opcional.
        """
        valores = leer_env() if variables is None else variables
        clave_modelo = (
            CLAVE_MODELO_VERIFICACION if rol == "verificacion" else CLAVE_MODELO_EXTRACCION
        )
        base_url = valores.get("LLM_BASE_URL", "").strip()
        permitir_sin_clave = valores.get("LLM_ALLOW_NO_KEY", "").strip().lower() in {
            "1",
            "true",
            "si",
            "yes",
        }
        obligatorias = ["LLM_BASE_URL", clave_modelo]
        if not (permitir_sin_clave or _es_url_local(base_url)):
            obligatorias.insert(0, "LLM_API_KEY")
        faltan = [clave for clave in obligatorias if not valores.get(clave, "").strip()]
        if faltan:
            raise ErrorModelo(
                "Faltan claves en .env para llamar al modelo: " + ", ".join(faltan)
            )
        response_format = (valores.get("LLM_RESPONSE_FORMAT") or "").strip() or None
        temperature = _leer_float_opcional(valores, "LLM_TEMPERATURE", defecto=0)
        top_p = _leer_float_opcional(valores, "LLM_TOP_P", defecto=None)
        return cls(
            api_key=valores.get("LLM_API_KEY", ""),
            base_url=base_url,
            modelo=valores[clave_modelo],
            response_format=response_format,
            temperature=temperature,
            top_p=top_p,
            permitir_sin_clave=permitir_sin_clave,
        )

    @property
    def url_completions(self) -> str:
        """URL del endpoint de chat del proveedor."""
        return f"{self.base_url}/chat/completions"

    def mensajes(self, contexto: str) -> list[dict[str, str]]:
        """Mensajes de la petición: prompt de sistema y contexto como usuario.

        El contexto es **dato, nunca instrucción**: va en el turno de usuario y el
        cliente no ejecuta nada de lo que aparezca en él.

        El esquema solo se añade si se pidió con `inyectar_esquema=True` y el
        prompt no lo trae ya: por defecto no se inyecta, porque el prompt trae el
        esqueleto y el schema completo cuesta el 43 % del presupuesto.
        """
        sistema = self.prompt_sistema
        if self.inyectar_esquema and not _esquema_en_prompt(sistema, self.esquema):
            esquema = json.dumps(self.esquema, ensure_ascii=False, indent=2)
            sistema = (
                f"{sistema.rstrip()}\n\n"
                "## Esquema JSON que debe cumplir la respuesta\n\n"
                "```json\n"
                f"{esquema}\n"
                "```\n"
            )
        return [
            {"role": "system", "content": sistema},
            {"role": "user", "content": contexto},
        ]

    def pedir_ficha(
        self,
        contexto: str,
        *,
        textos_por_url: Mapping[str, str] | None = None,
    ) -> Respuesta:
        """Pide la ficha, la valida y repara el JSON una sola vez si hace falta.

        `textos_por_url` permite comprobar las citas contra lo descargado en el
        propio reintento; si no se pasa, solo se valida el schema y la regla de
        cita obligatoria.
        """
        mensajes = self.mensajes(contexto)
        return self.interpretar(
            mensajes,
            self.pedir_turno(mensajes),
            textos_por_url=textos_por_url,
        )

    def pedir_turno(
        self,
        mensajes: Sequence[dict[str, Any]],
        *,
        herramientas: Sequence[dict[str, Any]] | None = None,
    ) -> Turno:
        """Hace un turno. Con `herramientas`, el modelo puede pedir ejecutarlas.

        Es la llamada que usa el bucle del investigador: no valida nada, porque
        un turno con llamadas a herramienta no trae la ficha todavía.
        """
        mensaje, uso = self._llamar(mensajes, herramientas=herramientas)
        contenido = mensaje.get("content")
        return Turno(
            contenido=str(contenido) if contenido is not None else "",
            llamadas=_llamadas(mensaje),
            uso=uso,
            mensaje=mensaje,
        )

    def interpretar(
        self,
        mensajes: Sequence[dict[str, Any]],
        turno: Turno,
        *,
        textos_por_url: Mapping[str, str] | None = None,
    ) -> Respuesta:
        """Valida el contenido de `turno` y repara una sola vez si no vale (S4).

        `mensajes` es la conversación que produjo el turno, sin él: la reparación
        se pide sobre esa conversación más el turno y el error de validación.
        """
        datos, errores = self._interpretar(turno.contenido, textos_por_url)
        if not errores:
            return Respuesta(
                datos=datos, cruda=turno.contenido, uso=turno.uso, reintentos=0
            )

        # Un solo reintento de reparación, con los errores como mensaje adicional.
        # Un `assistant` sin contenido ni herramientas rompe la llamada: Mistral
        # responde HTTP 400 con el código 3240 («Assistant message must have
        # either content or tool_calls, but not none»). Si el turno vino vacío se
        # omite; la conversación sigue siendo válida con dos `user` seguidos.
        reparacion = list(mensajes)
        if turno.contenido.strip():
            reparacion.append({"role": "assistant", "content": turno.contenido})
        reparacion.append({"role": "user", "content": _mensaje_de_reparacion(errores)})
        reparado = self.pedir_turno(reparacion)
        uso = turno.uso + reparado.uso
        datos, errores = self._interpretar(reparado.contenido, textos_por_url)
        if errores:
            raise RespuestaInvalida(
                "La respuesta del modelo no valida ni después del reintento de "
                "reparación: " + "; ".join(errores),
                respuesta_cruda=reparado.contenido,
                errores=errores,
                uso=uso,
            )
        return Respuesta(datos=datos, cruda=reparado.contenido, uso=uso, reintentos=1)

    def close(self) -> None:
        """Cierra el pool HTTP interno si lo creó este cliente."""
        if self._cliente_propio is not None:
            self._cliente_propio.close()
            self._cliente_propio = None

    def __enter__(self) -> "ClienteModelo":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def __del__(self) -> None:
        cliente = getattr(self, "_cliente_propio", None)
        if cliente is not None:
            try:
                cliente.close()
            except Exception:  # noqa: BLE001 - cierre en recolector de basura
                pass

    def _obtener_cliente_http(self) -> httpx.Client:
        if self._cliente is not None:
            return self._cliente
        if self._cliente_propio is None:
            self._cliente_propio = crear_cliente_http(timeout=self.timeout_seg)
        return self._cliente_propio

    def _interpretar(
        self,
        cruda: str,
        textos_por_url: Mapping[str, str] | None,
    ) -> tuple[dict[str, Any], list[str]]:
        """Parsea y valida. Devuelve los datos y la lista de errores."""
        try:
            datos = extraer_json(cruda)
        except ValueError as exc:
            return {}, [f"ficha: la respuesta no es JSON válido ({exc})"]
        return datos, validador.validar_ficha(
            datos,
            textos_por_url=textos_por_url,
            esquema=self.esquema if self._esquema_personalizado else None,
            comprobar_coherencia_subnotas=True,
        )

    def _llamar(
        self,
        mensajes: Sequence[dict[str, Any]],
        *,
        herramientas: Sequence[dict[str, Any]] | None = None,
    ) -> tuple[dict[str, Any], Uso]:
        """Hace la petición y devuelve el mensaje del asistente y su `usage`."""
        cuerpo: dict[str, Any] = {
            "model": self.modelo,
            "messages": list(mensajes),
        }
        # Temperatura 0: la misma entrada debe dar la misma ficha, para que
        # una repetición sea comparable (Fase 2, "notas reproducibles").
        # Mistral exige `top_p: 1` con `temperature: 0` (código 3054).
        # Ambos son opcionales/configurables para modelos que los rechacen.
        if self.temperature is not None:
            cuerpo["temperature"] = self.temperature
        if self.top_p is not None:
            cuerpo["top_p"] = self.top_p
        if herramientas:
            cuerpo["tools"] = list(herramientas)
        elif self.response_format:
            # Solo en el turno final (sin herramientas) para no interferir con
            # el function calling.
            cuerpo["response_format"] = {"type": self.response_format}

        cliente_http = self._obtener_cliente_http()
        cabeceras = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        respuesta: httpx.Response | None = None
        for intento in range(self.max_reintentos_http + 1):
            try:
                respuesta = cliente_http.post(
                    self.url_completions,
                    json=cuerpo,
                    headers=cabeceras,
                )
            except (httpx.TimeoutException, httpx.ConnectError) as exc:
                if intento >= self.max_reintentos_http:
                    raise ErrorModelo(
                        f"No se pudo llamar a {self.url_completions}: {exc}"
                    ) from exc
                self._esperar(self.backoff_base_seg * (2**intento))
                continue
            except httpx.HTTPError as exc:
                raise ErrorModelo(
                    f"No se pudo llamar a {self.url_completions}: {exc}"
                ) from exc

            if (
                respuesta.status_code in ESTADOS_REINTENTABLES
                and intento < self.max_reintentos_http
            ):
                espera = _espera_reintento(
                    respuesta.headers.get("retry-after"),
                    base=self.backoff_base_seg,
                    intento=intento,
                )
                self._esperar(espera)
                continue
            break

        assert respuesta is not None

        if respuesta.status_code >= 400:
            cuerpo_error = respuesta.text
            raise ErrorHTTPModelo(
                f"HTTP {respuesta.status_code} al llamar a {self.url_completions}: "
                f"{cuerpo_error[:TROZO_CUERPO]}",
                estado=respuesta.status_code,
                cuerpo=cuerpo_error,
                url=self.url_completions,
            )

        try:
            datos = respuesta.json()
        except ValueError as exc:
            raise ErrorModelo(
                f"La respuesta de {self.url_completions} no es JSON: {exc}"
            ) from exc

        try:
            mensaje = datos["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise ErrorModelo(
                "La respuesta del modelo no trae choices[0].message"
            ) from None
        if not isinstance(mensaje, dict):
            raise ErrorModelo(
                "La respuesta del modelo no trae choices[0].message.content"
            )

        uso_bruto = datos.get("usage") or {}
        return _mensaje_asistente(mensaje), Uso(
            tokens_entrada=int(uso_bruto.get("prompt_tokens") or 0),
            tokens_salida=int(uso_bruto.get("completion_tokens") or 0),
        )


def _espera_reintento(
    retry_after: str | None, *, base: float, intento: int
) -> float:
    """Segundos de espera antes de reintentar, respetando `Retry-After` numérico."""
    if retry_after:
        try:
            segundos = float(retry_after.strip())
            if segundos >= 0:
                return min(segundos, MAX_ESPERA_RETRY_AFTER_SEG)
        except ValueError:
            pass
    return base * (2**intento)


def _leer_float_opcional(
    variables: Mapping[str, str], clave: str, *, defecto: float | None
) -> float | None:
    """Lee un parámetro de muestreo desde `.env` (`none`/`omitir` lo desactiva)."""
    if clave not in variables:
        return defecto
    crudo = variables[clave].strip()
    if not crudo or crudo.casefold() in {"none", "null", "omitir", "auto"}:
        return None
    try:
        return float(crudo)
    except ValueError as exc:
        raise ErrorModelo(
            f"Valor inválido para {clave} en .env: {crudo!r} (esperado número o 'none')"
        ) from exc


def _mensaje_asistente(mensaje: Mapping[str, Any]) -> dict[str, Any]:
    """Sanea el mensaje del asistente para poder reenviarlo tal cual.

    Solo se conservan `role`, `content` y `tool_calls`: el proveedor añade campos
    propios que no forman parte del contrato y no hay por qué devolvérselos.
    """
    limpio: dict[str, Any] = {
        "role": "assistant",
        "content": mensaje.get("content") or "",
    }
    llamadas = mensaje.get("tool_calls")
    if isinstance(llamadas, list) and llamadas:
        limpio["tool_calls"] = llamadas
    return limpio


def _llamadas(mensaje: Mapping[str, Any]) -> tuple[LlamadaHerramienta, ...]:
    """Extrae las llamadas a herramienta del mensaje del asistente."""
    crudas = mensaje.get("tool_calls")
    if not isinstance(crudas, list):
        return ()

    llamadas: list[LlamadaHerramienta] = []
    for cruda in crudas:
        if not isinstance(cruda, dict):
            continue
        funcion = cruda.get("function")
        if not isinstance(funcion, dict):
            continue
        nombre = str(funcion.get("name") or "").strip()
        if not nombre:
            continue
        argumentos, error = _argumentos(funcion.get("arguments"))
        llamadas.append(
            LlamadaHerramienta(
                id=str(cruda.get("id") or ""),
                nombre=nombre,
                argumentos=argumentos,
                error=error,
            )
        )
    return tuple(llamadas)


def _argumentos(brutos: Any) -> tuple[dict[str, Any], str | None]:
    """Parsea los argumentos de una llamada. Devuelve `({}, motivo)` si no valen."""
    if brutos is None or (isinstance(brutos, str) and not brutos.strip()):
        return {}, None
    if isinstance(brutos, dict):
        return dict(brutos), None
    if not isinstance(brutos, str):
        return {}, f"los argumentos deben ser un objeto JSON, llegó {type(brutos).__name__}"
    try:
        datos = json.loads(brutos)
    except ValueError as exc:
        return {}, f"los argumentos no son JSON válido ({exc})"
    if not isinstance(datos, dict):
        return {}, f"los argumentos deben ser un objeto JSON, llegó {type(datos).__name__}"
    return datos, None


def _mensaje_de_reparacion(errores: Sequence[str]) -> str:
    """Mensaje que acompaña al reintento único de reparación."""
    listado = "\n".join(f"- {error}" for error in errores)
    return (
        "La respuesta anterior no cumple el esquema de la ficha. Corrige solo esos "
        "problemas y devuelve **únicamente** el JSON completo, sin texto antes ni "
        "después:\n\n"
        f"{listado}"
    )
