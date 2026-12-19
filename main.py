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

MODELO_PRINCIPAL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
MODELOS_RESPALDO = os.getenv(
    "GEMINI_FALLBACKS", "gemini-2.5-flash-lite"
).split(",")
MODELOS_GEMINI = [MODELO_PRINCIPAL] + [
    m.strip() for m in MODELOS_RESPALDO if m.strip() and m.strip() != MODELO_PRINCIPAL
]

OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "qwen/qwen2.5-vl-32b-instruct:free")
GROQ_MODEL = os.getenv("GROQ_MODEL", "meta-llama/llama-4-scout-17b-16e-instruct")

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


def consultar_gemini(contenido, intentos_por_modelo=1):
    config = types.GenerateContentConfig(system_instruction=PROMPT_SISTEMA)
    for modelo in MODELOS_GEMINI:
        for intento in range(intentos_por_modelo):
            try:
                r = client.models.generate_content(
                    model=modelo,
                    contents=contenido,
                    config=config,
                )
                if r.text:
                    return r.text
                log.warning("Respuesta vacia de %s", modelo)
                break
            except errors.APIError as e:
                log.warning("Gemini %s fallo (intento %d): %s %s", modelo, intento + 1, e.code, e.message)
                if e.code in CODIGOS_REINTENTABLES:
                    time.sleep(1)
                    continue
                if e.code == 404:
                    break
                break
            except Exception as e:
                log.warning("Excepcion Gemini %s: %s", modelo, e)
                break
    return None


def consultar_groq(texto_usuario, imagen_bytes=None):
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
                "messages": [
                    {"role": "system", "content": PROMPT_SISTEMA},
                    {"role": "user", "content": user_content},
                ],
            },
            timeout=25,
        )
        if r.status_code == 200:
            data = r.json()
            return data["choices"][0]["message"]["content"]
        log.warning("Groq fallo: %s %s", r.status_code, r.text[:200])
    except Exception as e:
        log.warning("Excepcion en Groq: %s", e)
    return None


def consultar_openrouter(texto_usuario, imagen_bytes=None):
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
                "messages": [
                    {"role": "system", "content": PROMPT_SISTEMA},
                    {"role": "user", "content": user_content},
                ],
            },
            timeout=25,
        )
        if r.status_code == 200:
            data = r.json()
            return data["choices"][0]["message"]["content"]
        log.warning("OpenRouter fallo: %s %s", r.status_code, r.text[:200])
    except Exception as e:
        log.warning("Excepcion en OpenRouter: %s", e)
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
        contenido_gemini = []
        imagen_bytes = None

        if texto_usuario:
            contenido_gemini.append(f"Nota del usuario: {texto_usuario}")

        if message.content_type == "photo":
            file_info = bot.get_file(message.photo[-1].file_id)
            imagen_bytes = bot.download_file(file_info.file_path)
            img = Image.open(BytesIO(imagen_bytes))
            img.load()
            contenido_gemini.append(img)

        if not contenido_gemini:
            contenido_gemini.append("Analiza y responde.")

        # 1. Groq primero SIEMPRE (texto o imagen con visión)
        respuesta = consultar_groq(texto_usuario, imagen_bytes=imagen_bytes)

        # 2. Si Groq falla -> Gemini (soporta texto e imagen)
        if respuesta is None:
            respuesta = consultar_gemini(contenido_gemini)

        # 3. Si ambos fallan -> OpenRouter (soporta texto e imagen)
        if respuesta is None:
            respuesta = consultar_openrouter(texto_usuario, imagen_bytes=imagen_bytes)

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
            bot.infinity_polling(
                skip_pending=True,
                timeout=20,
                long_polling_timeout=20,
                threaded=True,
            )
        except Exception as e:
            log.warning("Polling cayo: %s. Reintentando en 10s", e)
            time.sleep(10)
