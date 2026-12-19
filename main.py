import os
import time
import base64
import logging
from io import BytesIO
from threading import Thread

import requests
import telebot
from dotenv import load_dotenv
from flask import Flask
from google import genai
from google.genai import errors, types
from PIL import Image

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

if not BOT_TOKEN:
    raise RuntimeError("Falta la variable de entorno BOT_TOKEN.")
if not GEMINI_API_KEY:
    raise RuntimeError("Falta la variable de entorno GEMINI_API_KEY.")

MODELO_PRINCIPAL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite")
MODELOS_RESPALDO = os.getenv(
    "GEMINI_FALLBACKS", "gemini-2.5-flash-lite,gemini-2.5-flash"
).split(",")
MODELOS_GEMINI = [MODELO_PRINCIPAL] + [
    m.strip() for m in MODELOS_RESPALDO if m.strip() and m.strip() != MODELO_PRINCIPAL
]

OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "qwen/qwen2.5-vl-32b-instruct:free")
GROQ_MODEL = os.getenv("GROQ_MODEL", "meta-llama/llama-4-scout-17b-16e-instruct")

MAX_TOKENS_SALIDA = int(os.getenv("MAX_TOKENS_SALIDA", "600"))
TIMEOUT_GEMINI_S = float(os.getenv("TIMEOUT_GEMINI_S", "8.0"))
TIMEOUT_GROQ_S = float(os.getenv("TIMEOUT_GROQ_S", "10.0"))
TIMEOUT_OPENROUTER_S = float(os.getenv("TIMEOUT_OPENROUTER_S", "15.0"))

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bot")

client = genai.Client(api_key=GEMINI_API_KEY)
bot = telebot.TeleBot(BOT_TOKEN, threaded=True)

app = Flask(__name__)


@app.route("/")
def home():
    return "¡Tutor de bots UNAP Iquitos activo y corriendo!"


def run_web_server():
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)


Thread(target=run_web_server, daemon=True).start()
print(">> Servidor de mantenimiento Flask iniciado correctamente.")

PROMPT_SISTEMA = """A partir de este momento, activaremos el PROTOCOLO SUPER-EXPRESS:

---
### 1. RECEPCION E INTERPRETACION
- Te enviare capturas de pantalla, fotos de calle/diapositivas o textos cortos (muchas veces en ingles o portugues) acompanados de notas breves como "YA", "ESTA", "RAPIDO", "MIRA ESTA".
- Cero preambulos, saludos o rodeos teoricos. Analiza la imagen o texto de inmediato, detecta el problema o mensaje y da la solucion.
- Si el material esta en ingles o portugues, analizalo pero responde SIEMPRE en espanol. Manten los terminos tecnicos, sintaxis y comandos nativos intactos.

---
### 2. FORMATO OBLIGATORIO DE RESPUESTA
Cada respuesta tuya debe ser hiper-directa, escaneable a simple vista y seguir esta estructura exacta:

- SOLUCION DIRECTA: La clave, traduccion exacta o respuesta.
- TRADUCCION / CLAVE (Si aplica): Resume la idea central en 1 frase.
- POR QUE: Explica la regla o logica aplicada en 1 sola linea directa.
- DONDE ESTA LA TRAMPA: Explica brevemente el error comun (si aplica).
- MARCADOR: Conteo de la sesion.

---
### 3. REGLAS DE ORO
- Habla con un tono directo y seguro.
- Si una pregunta esta mal redactada, dilo sin rodeos y marca la menos peor.
- Si requiero corregir codigo, dame la linea exacta corregida.
- Si cometo un error, explicame la correccion en 1 sola frase.

Procesa el archivo, texto o imagen aplicando estrictamente estas reglas de inmediato."""

CODIGOS_REINTENTABLES = (429, 500, 502, 503, 504)


def preparar_imagen_jpeg(raw_bytes: bytes, max_lado: int = 1024, calidad: int = 80) -> bytes:
    img = Image.open(BytesIO(raw_bytes))
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    elif img.mode == "L":
        img = img.convert("RGB")
    img.thumbnail((max_lado, max_lado))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=calidad, optimize=True)
    return buf.getvalue()


def consultar_gemini(texto_usuario: str, imagen_bytes: bytes | None = None):
    config = types.GenerateContentConfig(
        system_instruction=PROMPT_SISTEMA,
        max_output_tokens=MAX_TOKENS_SALIDA,
        temperature=0.3,
        http_options=types.HttpOptions(timeout=int(TIMEOUT_GEMINI_S * 1000)),
    )

    contenido = []
    if texto_usuario:
        contenido.append(f"Nota del usuario: {texto_usuario}")
    if imagen_bytes:
        contenido.append(types.Part.from_bytes(data=imagen_bytes, mime_type="image/jpeg"))
    if not contenido:
        contenido.append("Analiza y responde.")

    for modelo in MODELOS_GEMINI:
        try:
            r = client.models.generate_content(
                model=modelo,
                contents=contenido,
                config=config,
            )
            if r.text:
                log.info("Respuesta via Gemini (%s)", modelo)
                return r.text
            log.warning("Respuesta vacia de %s", modelo)
        except errors.APIError as e:
            log.warning("Gemini %s fallo: %s %s", modelo, e.code, e.message)
            if e.code in CODIGOS_REINTENTABLES:
                time.sleep(0.3)
            if e.code == 404:
                continue
        except Exception as e:
            log.warning("Gemini %s timeout/error: %s", modelo, e)
    return None


def consultar_openrouter(texto_usuario: str, imagen_bytes: bytes | None = None):
    if not OPENROUTER_API_KEY:
        return None
    try:
        user_content = [{"type": "text", "text": texto_usuario or "Analiza y responde."}]
        if imagen_bytes:
            b64 = base64.b64encode(imagen_bytes).decode("utf-8")
            user_content.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64}"}
            })

        r = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {OPENROUTER_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "model": OPENROUTER_MODEL,
                "max_tokens": MAX_TOKENS_SALIDA,
                "messages": [
                    {"role": "system", "content": PROMPT_SISTEMA},
                    {"role": "user", "content": user_content},
                ],
            },
            timeout=TIMEOUT_OPENROUTER_S,
        )
        if r.status_code == 200:
            log.info("Respuesta via OpenRouter (%s)", OPENROUTER_MODEL)
            return r.json()["choices"][0]["message"]["content"]
        log.warning("OpenRouter fallo: %s %s", r.status_code, r.text[:200])
    except Exception as e:
        log.warning("Excepcion en OpenRouter: %s", e)
    return None


def consultar_groq(texto_usuario: str, imagen_bytes: bytes | None = None):
    if not GROQ_API_KEY:
        return None
    try:
        user_content = [{"type": "text", "text": texto_usuario or "Analiza y responde."}]
        if imagen_bytes:
            b64 = base64.b64encode(imagen_bytes).decode("utf-8")
            user_content.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64}"}
            })

        r = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {GROQ_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "model": GROQ_MODEL,
                "max_tokens": MAX_TOKENS_SALIDA,
                "temperature": 0.3,
                "messages": [
                    {"role": "system", "content": PROMPT_SISTEMA},
                    {"role": "user", "content": user_content},
                ],
            },
            timeout=TIMEOUT_GROQ_S,
        )
        if r.status_code == 200:
            log.info("Respuesta via Groq (%s)", GROQ_MODEL)
            return r.json()["choices"][0]["message"]["content"]
        log.warning("Groq fallo: %s %s", r.status_code, r.text[:200])
    except Exception as e:
        log.warning("Excepcion en Groq: %s", e)
    return None


@bot.message_handler(commands=["start", "help"])
def send_welcome(message):
    bot.reply_to(
        message,
        "Capitan activado (EN/PT -> ES). Mandame la primera captura, foto o texto y le metemos mano."
    )


@bot.message_handler(content_types=["text", "photo"])
def handle_message(message):
    chat_id = message.chat.id
    texto_usuario = message.caption or message.text or ""
    status_msg = bot.send_message(chat_id, "Analizando...")

    try:
        imagen_bytes = None
        if message.content_type == "photo":
            file_info = bot.get_file(message.photo[-1].file_id)
            raw_bytes = bot.download_file(file_info.file_path)
            imagen_bytes = preparar_imagen_jpeg(raw_bytes)

        if imagen_bytes is not None:
            # Con imagen: Gemini primero, luego Groq, luego OpenRouter
            respuesta = consultar_gemini(texto_usuario, imagen_bytes=imagen_bytes)
            if respuesta is None:
                respuesta = consultar_groq(texto_usuario, imagen_bytes=imagen_bytes)
            if respuesta is None:
                respuesta = consultar_openrouter(texto_usuario, imagen_bytes=imagen_bytes)
        else:
            # Solo texto: Groq primero, luego Gemini, luego OpenRouter
            respuesta = consultar_groq(texto_usuario, imagen_bytes=None)
            if respuesta is None:
                respuesta = consultar_gemini(texto_usuario, imagen_bytes=None)
            if respuesta is None:
                respuesta = consultar_openrouter(texto_usuario, imagen_bytes=None)

        if respuesta is None:
            respuesta = "Todos los motores estan saturados en este momento. Reenviamelo en unos segundos."

    except Exception:
        log.exception("Error inesperado")
        respuesta = "Algo fallo procesando eso. Reenviamelo en unos segundos."

    try:
        bot.delete_message(chat_id, status_msg.message_id)
    except Exception:
        pass

    for i in range(0, len(respuesta), 4000):
        bot.send_message(chat_id, respuesta[i:i + 4000])


if __name__ == "__main__":
    print(">> Bot escuchando peticiones de Telegram...")
    while True:
        try:
            bot.infinity_polling(skip_pending=True, timeout=20, long_polling_timeout=20)
        except Exception as e:
            log.warning("Polling cayo: %s. Reintentando en 10s", e)
            time.sleep(10)
