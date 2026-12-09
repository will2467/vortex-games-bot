import os
import uuid
import hmac
import hashlib
import logging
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
SUPPORT_GROUP_URL = os.getenv("SUPPORT_GROUP_URL", "").strip()
STORAGE_CHAT_ID = os.getenv("STORAGE_CHAT_ID", "").strip()

GTA_FULL_MESSAGE_ID = os.getenv("GTA_FULL_MESSAGE_ID", "").strip()
GTA_LITE_MESSAGE_ID = os.getenv("GTA_LITE_MESSAGE_ID", "").strip()
EXTRA_FILE_MESSAGE_ID = os.getenv("EXTRA_FILE_MESSAGE_ID", "").strip()
INSTALL_VIDEO_MESSAGE_ID = os.getenv("INSTALL_VIDEO_MESSAGE_ID", "").strip()

PRODUCT_NAME = "Pacote GTA 5 Mobile"
PRODUCT_PRICE = Decimal("15.00")
HTTP_TIMEOUT = 25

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
                    delivered_video BOOLEAN NOT NULL DEFAULT FALSE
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
        raise RuntimeError(
            f"Telegram {method}: {data.get('description', response.text)}"
        )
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
    buttons = [
        [{"text": "🛒 Comprar pacote — R$ 15,00", "callback_data": "buy:bundle"}],
        [{"text": "📢 Nosso canal", "url": CHANNEL_URL}],
        [{"text": "🆘 Suporte", "callback_data": "menu:support"}],
    ]
    return {"inline_keyboard": buttons}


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
    if not chat_id or not text:
        return

    command = text.split()[0].split("@")[0].lower()
    first_name = (message.get("from") or {}).get("first_name", "")

    if command in ("/start", "/menu"):
        send_welcome(chat_id, first_name)
    elif command == "/suporte":
        reply = "🆘 Suporte VORTEX GAMES\n\nEnvie sua dúvida por esta conversa."
        if SUPPORT_GROUP_URL:
            reply += f"\n\nGrupo de suporte: {SUPPORT_GROUP_URL}"
        send_message(chat_id, reply)
    elif command == "/publicar":
        user_id = str((message.get("from") or {}).get("id", ""))
        if ADMIN_CHAT_ID and user_id == ADMIN_CHAT_ID:
            publish_channel_post()
            send_message(chat_id, "✅ Publicação enviada para o canal.")
        else:
            send_message(chat_id, "⛔ Comando disponível apenas para o administrador.")
    else:
        send_message(chat_id, "Use /start para abrir o menu da VORTEX GAMES.")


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
                "UPDATE orders SET mp_preference_id = %s WHERE external_reference = %s",
                (data.get("id"), external_reference),
            )
        conn.commit()

    return data["init_point"]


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

    missing = [
        label for label, message_id, _ in DELIVERIES
        if not message_id
    ]
    if missing:
        raise RuntimeError(
            "Faltam IDs de mensagens no Render: " + ", ".join(missing)
        )

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM orders WHERE external_reference = %s FOR UPDATE",
                (external_reference,),
            )
            order = cur.fetchone()
            if not order:
                raise RuntimeError("Pedido não encontrado.")
            if order["status"] != "approved":
                return
            telegram_id = order["telegram_id"]
        conn.commit()

    send_message(
        telegram_id,
        "🎉 Pagamento aprovado! Obrigado pela compra na VORTEX GAMES. "
        "Estou enviando seus quatro itens agora.",
    )

    for label, message_id, flag in DELIVERIES:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT {flag} AS done FROM orders WHERE external_reference = %s",
                    (external_reference,),
                )
                row = cur.fetchone()
            conn.commit()

        if row and row["done"]:
            continue

        telegram_call("copyMessage", {
            "chat_id": telegram_id,
            "from_chat_id": STORAGE_CHAT_ID,
            "message_id": int(message_id),
        })

        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"UPDATE orders SET {flag} = TRUE WHERE external_reference = %s",
                    (external_reference,),
                )
            conn.commit()
        log.info("Item entregue: %s", label)

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE orders
                SET delivered_at = NOW()
                WHERE external_reference = %s
                  AND delivered_full = TRUE
                  AND delivered_lite = TRUE
                  AND delivered_extra = TRUE
                  AND delivered_video = TRUE
            """, (external_reference,))
        conn.commit()

    send_message(telegram_id, "✅ Entrega concluída! Os quatro itens foram enviados.")
    if ADMIN_CHAT_ID:
        try:
            send_message(
                ADMIN_CHAT_ID,
                "💰 Venda confirmada e entregue!\n"
                "Produto: Pacote GTA 5 Mobile\n"
                "Valor: R$ 15,00\n"
                f"Cliente Telegram: {telegram_id}",
            )
        except Exception:
            log.exception("Não foi possível avisar o administrador.")


def process_mp_notification(payment_id):
    if not MP_ACCESS_TOKEN:
        raise RuntimeError("MP_ACCESS_TOKEN não está configurado.")

    payment = get_mp_payment(payment_id)
    if payment.get("status") != "approved":
        log.info("Pagamento %s ainda não aprovado.", payment_id)
        return

    try:
        amount = Decimal(str(payment.get("transaction_amount", "0"))).quantize(
            Decimal("0.01")
        )
    except (InvalidOperation, TypeError):
        log.error("Valor inválido no pagamento %s.", payment_id)
        return

    if amount != PRODUCT_PRICE or payment.get("currency_id") != "BRL":
        log.error("Valor ou moeda divergente no pagamento %s.", payment_id)
        return

    external_reference = payment.get("external_reference")
    if not external_reference:
        log.error("Pagamento sem external_reference: %s", payment_id)
        return

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE orders
                SET status = 'approved',
                    mp_payment_id = %s,
                    paid_at = COALESCE(paid_at, NOW())
                WHERE external_reference = %s
                  AND amount = %s
                  AND status IN ('pending', 'approved')
                RETURNING id
            """, (str(payment_id), external_reference, PRODUCT_PRICE))
            updated = cur.fetchone()
        conn.commit()

    if not updated:
        log.warning("Pedido não encontrado ou não elegível: %s", external_reference)
        return

    deliver_order(external_reference)


# ============================================================
# CALLBACKS E WEBHOOKS
# ============================================================

def handle_callback(callback):
    callback_id = callback.get("id")
    data = callback.get("data", "")
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    telegram_id = (callback.get("from") or {}).get("id")

    if data == "menu:support":
        answer_callback(callback_id)
        if chat_id:
            send_message(chat_id, "🆘 Suporte VORTEX GAMES\n\nEnvie sua dúvida por aqui.")
        return

    if data == "menu:home":
        answer_callback(callback_id)
        if chat_id:
            send_welcome(chat_id)
        return

    if data == "buy:bundle":
        answer_callback(callback_id, "Gerando seu pagamento...")
        if not chat_id or not telegram_id:
            return
        try:
            checkout_url = create_payment(telegram_id)
            send_message(
                chat_id,
                "✅ Seu pagamento foi criado!\n\n"
                "Valor: R$ 15,00\n"
                "Após a confirmação do Mercado Pago, enviarei os quatro itens aqui.",
                {"inline_keyboard": [[
                    {"text": "💳 Pagar R$ 15,00", "url": checkout_url}
                ], [
                    {"text": "↩️ Voltar ao menu", "callback_data": "menu:home"}
                ]]},
            )
        except Exception:
            log.exception("Erro ao iniciar compra.")
            send_message(
                chat_id,
                "Não consegui gerar o pagamento agora. Tente novamente em alguns minutos.",
            )
        return

    answer_callback(callback_id, "Opção não reconhecida.")


@app.get("/")
def home():
    return "VORTEX GAMES online", 200


@app.get("/health")
def health():
    return jsonify({"status": "online"}), 200


@app.post("/telegram-webhook")
def telegram_webhook():
    if not TELEGRAM_WEBHOOK_SECRET:
        return "TELEGRAM_WEBHOOK_SECRET não configurado", 500

    received_secret = request.headers.get(
        "X-Telegram-Bot-Api-Secret-Token", ""
    )
    if not hmac.compare_digest(received_secret, TELEGRAM_WEBHOOK_SECRET):
        return "Não autorizado", 401

    update = request.get_json(silent=True) or {}
    try:
        if update.get("message"):
            handle_message(update["message"])
        elif update.get("callback_query"):
            handle_callback(update["callback_query"])
    except Exception:
        log.exception("Erro ao processar atualização do Telegram.")
        return "Erro interno", 500

    return "OK", 200


@app.post("/webhook/mercadopago")
def mercadopago_webhook():
    if not verify_mp_signature():
        return "Assinatura inválida", 401

    payload = request.get_json(silent=True) or {}
    payment_id = (
        request.args.get("data.id")
        or request.args.get("id")
        or (payload.get("data") or {}).get("id")
    )
    event_type = payload.g
