import os
import uuid
import hmac
import hashlib
import logging
import threading
import time
from decimal import Decimal, InvalidOperation

import requests
import psycopg2
from psycopg2.extras import RealDictCursor
from flask import Flask, request, jsonify

app = Flask(__name__)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s | %(levelname)s | %(message)s",
)
log = logging.getLogger("vortex-games")

# ============================================================
# CONFIGURACAO
# ============================================================

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
TELEGRAM_API = (
    f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"
    if TELEGRAM_TOKEN else ""
)
TELEGRAM_WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()

MP_ACCESS_TOKEN = os.getenv("MP_ACCESS_TOKEN", "").strip()
MP_WEBHOOK_SECRET = os.getenv("MP_WEBHOOK_SECRET", "").strip()

ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID", "").strip()
BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
if not BASE_URL:
    BASE_URL = os.getenv("BASE_URL", "").strip().rstrip("/")

CHANNEL_URL = os.getenv(
    "CHANNEL_URL", "https://t.me/GTA5MobileDownloads"
).strip()
CHANNEL_CHAT_ID = os.getenv(
    "CHANNEL_CHAT_ID", "@GTA5MobileDownloads"
).strip()
STORAGE_CHAT_ID = os.getenv("STORAGE_CHAT_ID", "").strip()

GTA_FULL_MESSAGE_ID = os.getenv("GTA_FULL_MESSAGE_ID", "").strip()
GTA_LITE_MESSAGE_ID = os.getenv("GTA_LITE_MESSAGE_ID", "").strip()
EXTRA_FILE_MESSAGE_ID = os.getenv("EXTRA_FILE_MESSAGE_ID", "").strip()
INSTALL_VIDEO_MESSAGE_ID = os.getenv("INSTALL_VIDEO_MESSAGE_ID", "").strip()

PRODUCT_NAME = "Pacote GTA 5 Mobile"
PRODUCT_PRICE = Decimal("15.00")
HTTP_TIMEOUT = 25
REMINDER_AFTER_SECONDS = 20 * 60

DELIVERIES = [
    ("GTA 5 Mobile Completo - 64 GB", GTA_FULL_MESSAGE_ID, "delivered_full"),
    ("GTA 5 Mobile Lite - 31 GB", GTA_LITE_MESSAGE_ID, "delivered_lite"),
    ("Arquivo extra", EXTRA_FILE_MESSAGE_ID, "delivered_extra"),
    ("Vídeo de instalação", INSTALL_VIDEO_MESSAGE_ID, "delivered_video"),
]

# ============================================================
# BANCO DE DADOS
# ============================================================

def get_db_connection():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL não está configurada.")
    return psycopg2.connect(
        DATABASE_URL,
        cursor_factory=RealDictCursor,
        connect_timeout=15,
        sslmode="require",
    )


def init_db():
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS orders (
                    id SERIAL PRIMARY KEY,
                    external_reference VARCHAR(100) UNIQUE NOT NULL,
                    telegram_id BIGINT NOT NULL,
                    product VARCHAR(200) NOT NULL,
                    amount NUMERIC(10,2) NOT NULL,
                    status VARCHAR(30) NOT NULL DEFAULT 'pending',
                    mp_preference_id VARCHAR(120),
                    mp_payment_id VARCHAR(120) UNIQUE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    paid_at TIMESTAMPTZ,
                    delivered_at TIMESTAMPTZ,
                    delivered_full BOOLEAN NOT NULL DEFAULT FALSE,
                    delivered_lite BOOLEAN NOT NULL DEFAULT FALSE,
                    delivered_extra BOOLEAN NOT NULL DEFAULT FALSE,
                    delivered_video BOOLEAN NOT NULL DEFAULT FALSE,
                    checkout_url TEXT,
                    reminder_sent BOOLEAN NOT NULL DEFAULT FALSE
                )
            """)
            migrations = [
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS delivered_full BOOLEAN NOT NULL DEFAULT FALSE",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS delivered_lite BOOLEAN NOT NULL DEFAULT FALSE",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS delivered_extra BOOLEAN NOT NULL DEFAULT FALSE",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS delivered_video BOOLEAN NOT NULL DEFAULT FALSE",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS delivered_at TIMESTAMPTZ",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS paid_at TIMESTAMPTZ",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS mp_payment_id VARCHAR(120)",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS mp_preference_id VARCHAR(120)",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS checkout_url TEXT",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS reminder_sent BOOLEAN NOT NULL DEFAULT FALSE",
            ]
            for sql in migrations:
                cur.execute(sql)
        conn.commit()
    log.info("Banco de dados inicializado.")


# ============================================================
# TELEGRAM
# ============================================================

def telegram_call(method, payload=None):
    if not TELEGRAM_API:
        raise RuntimeError("TELEGRAM_TOKEN não está configurado.")
    response = requests.post(
        f"{TELEGRAM_API}/{method}",
        json=payload or {},
        timeout=HTTP_TIMEOUT,
    )
    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError(
            f"Resposta inválida do Telegram (HTTP {response.status_code})."
        ) from exc
    if not response.ok or not data.get("ok"):
        description = data.get("description", response.text)
        raise RuntimeError(f"Telegram {method}: {description}")
    return data.get("result")


def send_message(chat_id, text, reply_markup=None):
    payload = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return telegram_call("sendMessage", payload)


def answer_callback(callback_id, text=""):
    payload = {"callback_query_id": callback_id}
    if text:
        payload["text"] = text
    try:
        return telegram_call("answerCallbackQuery", payload)
    except Exception:
        log.exception("Falha ao responder botão do Telegram.")
        return None


def main_menu():
    return {
        "inline_keyboard": [
            [{"text": "🛒 Comprar pacote — R$ 15,00", "callback_data": "buy:bundle"}],
            [{"text": "💳 Consultar meu pagamento", "callback_data": "menu:payment"}],
            [{"text": "📥 Acessar meu download", "callback_data": "menu:download"}],
            [{"text": "🆘 Falar com atendimento", "callback_data": "menu:support"}],
            [{"text": "📢 Nosso canal", "url": CHANNEL_URL}],
        ]
    }


def send_welcome(chat_id, first_name=""):
    greeting = f"Olá, {first_name}! 👋\n\n" if first_name else "Olá! 👋\n\n"
    message = (
        greeting
        + "Bem-vindo à VORTEX GAMES!\n\n"
        + "🎮 Pacote GTA 5 Mobile — R$ 15,00\n\n"
        + "Você recebe:\n"
        + "• GTA 5 Mobile Completo — 64 GB\n"
        + "• GTA 5 Mobile Lite — 31 GB\n"
        + "• Um arquivo extra\n"
        + "• Vídeo de instalação\n\n"
        + "Pagamento único. A entrega é feita aqui no Telegram "
        + "após a confirmação do Mercado Pago.\n\n"
        + "Escolha uma opção abaixo:"
    )
    return send_message(chat_id, message, main_menu())


def publish_channel_post():
    bot_link = "https://t.me/GTAMobileDownloadsBR_bot?start=comprar"
    message = (
        "🎮 VORTEX GAMES — GTA 5 MOBILE\n\n"
        "Adquira o pacote por apenas R$ 15,00!\n\n"
        "📦 GTA 5 Mobile Completo — 64 GB\n"
        "📦 GTA 5 Mobile Lite — 31 GB\n"
        "🎁 Arquivo extra\n"
        "🎬 Vídeo de instalação\n\n"
        "Toque no botão para comprar:"
    )
    return send_message(
        CHANNEL_CHAT_ID,
        message,
        {"inline_keyboard": [[
            {"text": "🛒 Comprar agora — R$ 15,00", "url": bot_link}
        ]]},
    )


def handle_message(message):
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    text = (message.get("text") or "").strip()
    sender = message.get("from") or {}
    telegram_id = sender.get("id")
    first_name = sender.get("first_name", "Cliente")
    username = sender.get("username", "")

    if not chat_id or not text:
        return

    command = text.split()[0].split("@")[0].lower()

    if command in ("/start", "/menu"):
        send_welcome(chat_id, first_name)
    elif command == "/suporte":
        send_message(
            chat_id,
            "🆘 Atendimento VORTEX GAMES\n\n"
            "Envie sua dúvida nesta conversa. Nossa equipe receberá sua mensagem.",
        )
    elif command == "/pagamento":
        show_payment_status(chat_id, telegram_id)
    elif command == "/minha_compra":
        show_download_access(chat_id, telegram_id)
    elif command == "/publicar":
        if ADMIN_CHAT_ID and str(telegram_id) == ADMIN_CHAT_ID:
            publish_channel_post()
            send_message(chat_id, "✅ Publicação enviada para o canal.")
        else:
            send_message(chat_id, "⛔ Comando disponível apenas para o administrador.")
    else:
        if ADMIN_CHAT_ID and str(chat_id) != ADMIN_CHAT_ID:
            safe_text = text[:3500]
            username_text = f" (@{username})" if username else ""
            send_message(
                ADMIN_CHAT_ID,
                "🆘 NOVA MENSAGEM DE ATENDIMENTO\n\n"
                f"Cliente: {first_name}{username_text}\n"
                f"Telegram ID: {telegram_id}\n"
                f"Mensagem: {safe_text}",
            )
            send_message(
                chat_id,
                "✅ Sua mensagem foi encaminhada para o atendimento da VORTEX GAMES. "
                "Nossa equipe responderá assim que possível.",
            )
        elif str(chat_id) != str(ADMIN_CHAT_ID):
            send_message(
                chat_id,
                "No momento, o atendimento está indisponível. Tente novamente mais tarde.",
            )
        else:
            send_message(chat_id, "Use /start para abrir o menu da VORTEX GAMES.")


def handle_callback(callback):
    callback_id = callback.get("id")
    data = callback.get("data", "")
    sender = callback.get("from") or {}
    telegram_id = sender.get("id")
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")

    answer_callback(callback_id)

    if not chat_id or not telegram_id:
        return

    if data == "buy:bundle":
        try:
            checkout_url, reference = create_payment(telegram_id)
            send_message(
                chat_id,
                "🛒 Pedido criado com sucesso!\n\n"
                "Produto: Pacote GTA 5 Mobile\n"
                "Valor: R$ 15,00\n"
                f"Pedido: {reference}\n\n"
                "Toque no botão abaixo para pagar pelo Mercado Pago. "
                "Os arquivos serão enviados automaticamente após a aprovação.",
                {"inline_keyboard": [[
                    {"text": "💳 Pagar R$ 15,00", "url": checkout_url}
                ]]},
            )
        except Exception:
            log.exception("Erro ao iniciar compra.")
            send_message(
                chat_id,
                "Não consegui criar seu pagamento agora. Tente novamente em alguns minutos.",
            )
    elif data == "menu:payment":
        show_payment_status(chat_id, telegram_id)
    elif data == "menu:download":
        show_download_access(chat_id, telegram_id)
    elif data == "menu:support":
        send_message(
            chat_id,
            "🆘 Atendimento VORTEX GAMES\n\n"
            "Escreva sua dúvida nesta conversa. Nossa equipe receberá sua mensagem.",
        )


def show_payment_status(chat_id, telegram_id):
    if not telegram_id:
        send_message(chat_id, "Não consegui identificar sua conta do Telegram.")
        return
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT external_reference, amount, status, created_at
                   FROM orders WHERE telegram_id = %s
                   ORDER BY created_at DESC LIMIT 1""",
                (telegram_id,),
            )
            order = cur.fetchone()
    if not order:
        send_message(
            chat_id,
            "Você ainda não tem pedidos registrados.\n\n"
            "Toque em Comprar pacote para iniciar sua compra.",
            main_menu(),
        )
        return
    status = order["status"]
    status_text = (
        "✅ Pagamento aprovado"
        if status == "approved"
        else "⏳ Aguardando pagamento"
        if status == "pending"
        else f"Status: {status}"
    )
    message = (
        "💳 CONSULTA DE PAGAMENTO\n\n"
        f"Pedido: {order['external_reference']}\n"
        f"Valor: R$ {Decimal(str(order['amount'])):.2f}\n"
        f"Status: {status_text}"
    )
    if status == "pending":
        message += (
            "\n\nAssim que o Mercado Pago confirmar, seus arquivos "
            "serão enviados automaticamente."
        )
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT checkout_url FROM orders WHERE external_reference = %s",
                    (order["external_reference"],),
                )
                checkout = cur.fetchone()
        if checkout and checkout.get("checkout_url"):
            send_message(
                chat_id,
                message,
                {"inline_keyboard": [[
                    {"text": "💳 Continuar pagamento", "url": checkout["checkout_url"]}
                ]]},
            )
            return
    elif status == "approved":
        message += (
            "\n\nSeu pagamento foi confirmado. Use “Acessar meu download” "
            "se precisar verificar a entrega."
        )
    send_message(chat_id, message)


def show_download_access(chat_id, telegram_id):
    if not telegram_id:
        send_message(chat_id, "Não consegui identificar sua conta do Telegram.")
        return
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT external_reference, status, delivered_full,
                          delivered_lite, delivered_extra, delivered_video
                   FROM orders WHERE telegram_id = %s
                   ORDER BY created_at DESC LIMIT 1""",
                (telegram_id,),
            )
            order = cur.fetchone()
    if not order:
        send_message(chat_id, "Você ainda não tem uma compra registrada.")
        return
    if order["status"] != "approved":
        send_message(
            chat_id,
            "⏳ Seu pagamento ainda não foi confirmado.\n\n"
            "Os downloads serão liberados automaticamente após a aprovação do Mercado Pago.",
        )
        return
    if all(order[field] for field in (
        "delivered_full", "delivered_lite", "delivered_extra", "delivered_video"
    )):
        send_message(
            chat_id,
            "✅ Sua compra está aprovada e os quatro itens já foram enviados nesta conversa.",
        )
        return
    send_message(chat_id, "📥 Sua compra está aprovada. Vou enviar os itens que ainda faltam.")
    deliver_order(order["external_reference"])


# ============================================================
# MERCADO PAGO
# ============================================================

def create_payment(telegram_id):
    if not MP_ACCESS_TOKEN:
        raise RuntimeError("MP_ACCESS_TOKEN não está configurado.")
    if not BASE_URL:
        raise RuntimeError("RENDER_EXTERNAL_URL não está configurada.")

    external_reference = "vortex_" + uuid.uuid4().hex

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO orders
                    (external_reference, telegram_id, product, amount, status)
                VALUES (%s, %s, %s, %s, 'pending')
            """, (external_reference, telegram_id, PRODUCT_NAME, PRODUCT_PRICE))
        conn.commit()

    preference = {
        "items": [{
            "title": PRODUCT_NAME,
            "description": (
                "GTA Completo 64 GB, GTA Lite 31 GB, "
                "arquivo extra e vídeo de instalação."
            ),
            "quantity": 1,
            "currency_id": "BRL",
            "unit_price": float(PRODUCT_PRICE),
        }],
        "external_reference": external_reference,
        "notification_url": f"{BASE_URL}/webhook/mercadopago",
        "back_urls": {
            "success": f"{BASE_URL}/pagamento/sucesso",
            "failure": f"{BASE_URL}/pagamento/erro",
            "pending": f"{BASE_URL}/pagamento/pendente",
        },
        "auto_return": "approved",
        "metadata": {"telegram_id": str(telegram_id)},
    }

    response = requests.post(
        "https://api.mercadopago.com/checkout/preferences",
        headers={
            "Authorization": f"Bearer {MP_ACCESS_TOKEN}",
            "Content-Type": "application/json",
        },
        json=preference,
        timeout=HTTP_TIMEOUT,
    )
    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError("Resposta inválida do Mercado Pago.") from exc

    if not response.ok or not data.get("init_point"):
        log.error("Erro ao criar pagamento: %s", data)
        raise RuntimeError(data.get("message", "Não foi possível criar o pagamento."))

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE orders SET mp_preference_id = %s, checkout_url = %s "
                "WHERE external_reference = %s",
                (data.get("id"), data["init_point"], external_reference),
            )
        conn.commit()

    return data["init_point"], external_reference


def verify_mp_signature():
    if not MP_WEBHOOK_SECRET:
        log.error("MP_WEBHOOK_SECRET não está configurada.")
        return False

    signature = request.headers.get("x-signature", "")
    request_id = request.headers.get("x-request-id", "")
    data_id = request.args.get("data.id") or request.args.get("id") or ""
    parts = {}
    for item in signature.split(","):
        if "=" in item:
            key, value = item.strip().split("=", 1)
            parts[key.strip()] = value.strip()

    timestamp = parts.get("ts")
    received_hash = parts.get("v1")
    if not timestamp or not received_hash or not data_id or not request_id:
        return False

    manifest = (
        f"id:{str(data_id).lower()};request-id:{request_id};ts:{timestamp};"
    )
    calculated = hmac.new(
        MP_WEBHOOK_SECRET.encode("utf-8"),
        manifest.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(calculated, received_hash)


def get_mp_payment(payment_id):
    if not MP_ACCESS_TOKEN:
        raise RuntimeError("MP_ACCESS_TOKEN não está configurado.")
    response = requests.get(
        f"https://api.mercadopago.com/v1/payments/{payment_id}",
        headers={"Authorization": f"Bearer {MP_ACCESS_TOKEN}"},
        timeout=HTTP_TIMEOUT,
    )
    response.raise_for_status()
    return response.json()


# ============================================================
# ENTREGA DOS QUATRO ITENS
# ============================================================

def deliver_order(external_reference):
    if not STORAGE_CHAT_ID:
        raise RuntimeError("STORAGE_CHAT_ID não está configurado.")

    missing = [label for label, message_id, _ in DELIVERIES if not message_id]
    if missing:
        raise RuntimeError(
            "Faltam IDs de mensagens no Render: " + ", ".join(missing)
        )

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM orders WHERE external_reference = %s",
                (external_ref
