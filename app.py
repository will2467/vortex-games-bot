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
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
log = logging.getLogger("vortex-games")

# ============================================================
# CONFIGURACOES
# ============================================================

DATABASE_URL = os.getenv("DATABASE_URL")
MP_ACCESS_TOKEN = os.getenv("MP_ACCESS_TOKEN")
MP_WEBHOOK_SECRET = os.getenv("MP_WEBHOOK_SECRET")

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
TELEGRAM_WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET")

ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID")
BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")

CHANNEL_URL = os.getenv("CHANNEL_URL", "").strip()
SUPPORT_GROUP_URL = os.getenv("SUPPORT_GROUP_URL", "").strip()

CHANNEL_CHAT_ID = "@GTA5MobileDownloads"
BOT_URL = "https://t.me/GTAMobileDownloadsBR_bot"
PRICE = Decimal("15.00")

# Canal PRIVADO onde os quatro itens ficam armazenados.
STORAGE_CHAT_ID = os.getenv("STORAGE_CHAT_ID")

# Cada variavel recebe o ID da mensagem correspondente no canal privado.
GTA_FULL_MESSAGE_ID = os.getenv("GTA_FULL_MESSAGE_ID")  # GTA Completo 64 GB
GTA_LITE_MESSAGE_ID = os.getenv("GTA_LITE_MESSAGE_ID")  # GTA Lite 31 GB
EXTRA_FILE_MESSAGE_ID = os.getenv("EXTRA_FILE_MESSAGE_ID")  # Arquivo extra
INSTALL_VIDEO_MESSAGE_ID = os.getenv("INSTALL_VIDEO_MESSAGE_ID")  # Video

DELIVERY_LOCK_MINUTES = 10


# ============================================================
# BANCO DE DADOS
# ============================================================

def get_db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL nao configurada")

    return psycopg2.connect(
        DATABASE_URL,
        cursor_factory=RealDictCursor,
        connect_timeout=15
    )


def init_db():
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS orders (
                    id SERIAL PRIMARY KEY,
                    external_reference TEXT UNIQUE NOT NULL,
                    telegram_id BIGINT NOT NULL,
                    product TEXT NOT NULL,
                    amount NUMERIC(10,2) NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    mp_preference_id TEXT,
                    mp_payment_id TEXT UNIQUE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    paid_at TIMESTAMP,
                    delivered_at TIMESTAMP,
                    delivery_started_at TIMESTAMP
                )
            """)

            migrations = [
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS delivered_full BOOLEAN NOT NULL DEFAULT FALSE",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS delivered_lite BOOLEAN NOT NULL DEFAULT FALSE",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS delivered_extra BOOLEAN NOT NULL DEFAULT FALSE",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS delivered_video BOOLEAN NOT NULL DEFAULT FALSE",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS delivered_at TIMESTAMP",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS delivery_started_at TIMESTAMP",
            ]
            for sql in migrations:
                cur.execute(sql)

        conn.commit()


# ============================================================
# TELEGRAM
# ============================================================

def telegram(method, data):
    if not TELEGRAM_TOKEN:
        raise RuntimeError("TELEGRAM_TOKEN nao configurado")

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}"
    response = requests.post(url, json=data, timeout=30)
    response.raise_for_status()

    result = response.json()
    if not result.get("ok"):
        raise RuntimeError(
            "Erro na API do Telegram: " +
            result.get("description", "erro desconhecido")
        )
    return result


def send_message(chat_id, message, keyboard=None):
    payload = {
        "chat_id": chat_id,
        "text": message,
        "disable_web_page_preview": True
    }
    if keyboard:
        payload["reply_markup"] = keyboard
    return telegram("sendMessage", payload)


def answer_callback(callback_id, message=None):
    payload = {"callback_query_id": callback_id}
    if message:
        payload["text"] = message
    return telegram("answerCallbackQuery", payload)


def copy_product_file(chat_id, message_id):
    if not STORAGE_CHAT_ID:
        raise RuntimeError("STORAGE_CHAT_ID nao configurado")
    if not message_id:
        raise RuntimeError("ID de mensagem de arquivo nao configurado")

    return telegram("copyMessage", {
        "chat_id": chat_id,
        "from_chat_id": STORAGE_CHAT_ID,
        "message_id": int(message_id)
    })


def configured_files():
    required = [
        ("GTA 5 Mobile Completo - 64 GB", GTA_FULL_MESSAGE_ID, "delivered_full"),
        ("GTA 5 Mobile Lite - 31 GB", GTA_LITE_MESSAGE_ID, "delivered_lite"),
        ("Arquivo extra", EXTRA_FILE_MESSAGE_ID, "delivered_extra"),
        ("Video de instalacao", INSTALL_VIDEO_MESSAGE_ID, "delivered_video"),
    ]

    missing = []
    for label, message_id, column in required:
        if not message_id:
            missing.append(column)

    if not STORAGE_CHAT_ID:
        missing.append("STORAGE_CHAT_ID")

    if missing:
        raise RuntimeError(
            "Configuracoes de entrega ausentes: " + ", ".join(missing)
        )

    try:
        for _, message_id, _ in required:
            int(message_id)
    except (TypeError, ValueError):
        raise RuntimeError("Os IDs das quatro mensagens precisam ser numericos")

    return required


def show_menu(chat_id):
    keyboard = {
        "inline_keyboard": [[{
            "text": "💜 COMPRAR PACOTE - R$ 15,00",
            "callback_data": "buy:bundle"
        }]]
    }

    if CHANNEL_URL:
        keyboard["inline_keyboard"].append([{
            "text": "📢 CANAL OFICIAL",
            "url": CHANNEL_URL
        }])

    if SUPPORT_GROUP_URL:
        keyboard["inline_keyboard"].append([{
            "text": "💬 GRUPO DE SUPORTE",
            "url": SUPPORT_GROUP_URL
        }])

    send_message(
        chat_id,
        "💜 VORTEX GAMES\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Bem-vindo a nossa loja digital!\n\n"
        "🎮 PACOTE GTA 5 MOBILE\n\n"
        "📦 GTA Completo - 64 GB\n"
        "📦 GTA Lite - 31 GB\n"
        "🎁 Um arquivo extra\n"
        "🎬 Video de instalacao\n\n"
        "💰 PAGAMENTO UNICO: R$ 15,00\n\n"
        "Os quatro itens serao enviados aqui no Telegram "
        "apos a confirmacao do Mercado Pago.\n\n"
        "💳 PIX ou cartao, conforme as opcoes liberadas "
        "no checkout.\n"
        "⚡ Entrega automatica apos a aprovacao.\n\n"
        "Escolha abaixo para comprar:",
        keyboard
    )


# ============================================================
# MERCADO PAGO
# ============================================================

def create_payment(telegram_id):
    if not MP_ACCESS_TOKEN:
        raise RuntimeError("MP_ACCESS_TOKEN nao configurado")
    if not BASE_URL:
        raise RuntimeError("RENDER_EXTERNAL_URL nao configurada")

    external_reference = "vortex_" + uuid.uuid4().hex

    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO orders (
                    external_reference, telegram_id, product, amount, status
                )
                VALUES (%s, %s, %s, %s, 'pending')
            """, (external_reference, telegram_id, "bundle", PRICE))
        conn.commit()

    payload = {
        "items": [{
            "title": "Pacote VORTEX GAMES - GTA 5 Mobile",
            "description": (
                "GTA Completo 64 GB, GTA Lite 31 GB, "
                "um arquivo extra e video de instalacao"
            ),
            "quantity": 1,
            "currency_id": "BRL",
            "unit_price": float(PRICE)
        }],
        "external_reference": external_reference,
        "notification_url": BASE_URL + "/webhook/mercadopago",
        "back_urls": {
            "success": BASE_URL + "/pagamento/sucesso",
            "failure": BASE_URL + "/pagamento/erro",
            "pending": BASE_URL + "/pagamento/pendente"
        },
        "auto_return": "approved",
        "payment_methods": {
            "excluded_payment_types": [
                {"id": "ticket"},
                {"id": "debit_card"},
                {"id": "prepaid_card"},
                {"id": "atm"},
                {"id": "digital_currency"}
            ],
            "installments": 12
        }
    }

    response = requests.post(
        "https://api.mercadopago.com/checkout/preferences",
        headers={
            "Authorization": f"Bearer {MP_ACCESS_TOKEN}",
            "Content-Type": "application/json"
        },
        json=payload,
        timeout=30
    )

    if not response.ok:
        log.error("Erro Mercado Pago: %s", response.text)
        raise RuntimeError("Falha ao gerar pagamento no Mercado Pago")

    result = response.json()
    checkout_url = result.get("init_point")
    preference_id = result.get("id")

    if not checkout_url or not preference_id:
        raise RuntimeError("Resposta invalida do Mercado Pago")

    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE orders
                SET mp_preference_id = %s
                WHERE external_reference = %s
            """, (preference_id, external_reference))
        conn.commit()

    return checkout_url


def validate_mp_signature():
    if not MP_WEBHOOK_SECRET:
        log.error("MP_WEBHOOK_SECRET nao configurada")
        return False

    signature = request.headers.get("x-signature", "")
    request_id = request.headers.get("x-request-id", "")
    data_id = request.args.get("data.id", "")

    parts = {}
    for item in signature.split(","):
        if "=" in item:
            key, value = item.strip().split("=", 1)
            parts[key.strip()] = value.strip()

    timestamp = parts.get("ts")
    received_hash = parts.get("v1")

    if not timestamp or not received_hash or not data_id or not request_id:
        return False

    manifest = f"id:{data_id};request-id:{request_id};ts:{timestamp};"
    calculated_hash = hmac.new(
        MP_WEBHOOK_SECRET.encode(),
        manifest.encode(),
        hashlib.sha256
    ).hexdigest()

    return hmac.compare_digest(calculated_hash, received_hash)


# ============================================================
# ENTREGA AUTOMATICA
# ============================================================

def mark_file_delivered(external_reference, column_name):
    allowed = {
        "delivered_full", "delivered_lite",
        "delivered_extra", "delivered_video"
    }
    if column_name not in allowed:
        raise RuntimeError("Coluna de entrega invalida")

    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"UPDATE orders SET {column_name} = TRUE "
                "WHERE external_reference = %s",
                (external_reference,)
            )
        conn.commit()


def process_payment(payment_id):
    if not MP_ACCESS_TOKEN:
        raise RuntimeError("MP_ACCESS_TOKEN nao configurado")

    response = requests.get(
        f"https://api.mercadopago.com/v1/payments/{payment_id}",
        headers={"Authorization": f"Bearer {MP_ACCESS_TOKEN}"},
        timeout=30
    )

    if not response.ok:
        log.error("Falha ao consultar pagamento: %s", response.text)
        raise RuntimeError("Nao foi possivel consultar o pagamento")

    payment = response.json()

    if payment.get("status") != "approved":
        log.info("Pagamento %s ainda nao aprovado", payment_id)
        return

    if payment.get("currency_id") != "BRL":
        log.warning("Pagamento com moeda diferente de BRL")
        return

    try:
        paid_amount = Decimal(str(payment.get("transaction_amount", "0")))
    except (InvalidOperation, TypeError):
        log.warning("Valor de pagamento invalido")
        return

    if paid_amount != PRICE:
        log.warning("Valor de pagamento diferente de R$ 15,00")
        return

    external_reference = payment.get("external_reference")
    if not external_reference:
        log.warning("Pagamento sem referencia externa")
        return

    files_to_deliver = configured_files()
    telegram_id = None
    should_deliver = False
    already_delivered = False

    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT telegram_id, product, status, amount,
                       delivered_at, delivered_full, delivered_lite,
                       delivered_extra, delivered_video
                FROM orders
                WHERE external_reference = %s
                FOR UPDATE
            """, (external_reference,))
            order = cur.fetchone()

            if not order:
                log.warning("Pedido nao encontrado: %s", external_reference)
                return

            if order["product"] != "bundle":
                log.warning("Produto do pedido invalido")
                return

            if Decimal(str(order["amount"])) != PRICE:
                log.warning("Valor registrado no pedido invalido")
                return

            if order["status"] not in ("pending", "paid"):
                log.warning("Status do pedido nao permite entrega")
                return

            if order["status"] == "pending":
                cur.execute("""
                    UPDATE orders
                    SET status = 'paid',
                        mp_payment_id = %s,
                        paid_at = CURRENT_TIMESTAMP
                    WHERE external_reference = %s
                      AND status = 'pending'
                """, (str(payment_id), external_reference))

            if order["delivered_at"] is not None:
                already_delivered = True
            else:
                cur.execute("""
                    UPDATE orders
                    SET delivery_started_at = CURRENT_TIMESTAMP
                    WHERE external_reference = %s
                      AND (
                        delivery_started_at IS NULL
                        OR delivery_started_at <
                           CURRENT_TIMESTAMP - (%s * INTERVAL '1 minute')
                      )
                    RETURNING telegram_id
                """, (external_reference, DELIVERY_LOCK_MINUTES))
                reservation = cur.fetchone()

                if reservation:
                    telegram_id = reservation["telegram_id"]
                    should_deliver = True

        conn.commit()

    if already_delivered:
        log.info("Pedido ja entregue: %s", external_reference)
        return

    if not should_deliver:
        log.info("Entrega ja esta em andamento: %s", external_reference)
        return

    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT delivered_full, delivered_lite,
                           delivered_extra, delivered_video
                    FROM orders
                    WHERE external_reference = %s
                """, (external_reference,))
                progress = cur.fetchone()

        for label, message_id, progress_column in files_to_deliver:
            if progress[progress_column]:
                log.info("Item ja enviado anteriormente: %s", label)
                continue

            copy_product_file(telegram_id, message_id)
            mark_file_delivered(external_reference, progress_column)
            progress[progress_column] = True
            log.info("Item enviado: %s", label)

        send_message(
            telegram_id,
            "✅ PAGAMENTO CONFIRMADO!\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "💜 VORTEX GAMES\n"
            "🎮 SEU PACOTE ESTA LIBERADO!\n\n"
            "📦 GTA 5 Mobile Completo - 64 GB\n"
            "📦 GTA 5 Mobile Lite - 31 GB\n"
            "🎁 Arquivo extra\n"
            "🎬 Video de instalacao\n\n"
            "Os quatro itens foram enviados acima.\n\n"
            "Obrigado por comprar na VORTEX GAMES! 💜"
        )

        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE orders
                    SET delivered_at = CURRENT_TIMESTAMP,
                        delivery_started_at = NULL
                    WHERE external_reference = %s
                """, (external_reference,))
            conn.commit()

    except Exception:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE orders
                    SET delivery_started_at = NULL
                    WHERE external_reference = %s
                      AND delivered_at IS NULL
                """, (external_reference,))
            conn.commit()
        log.exception("Falha na entrega dos arquivos")
        raise

    if ADMIN_CHAT_ID:
        try:
            send_message(
                ADMIN_CHAT_ID,
                "💰 NOVA VENDA CONFIRMADA\n"
                "Produto: Pacote VORTEX GAMES\n"
                "Conteudo: GTA Completo + Lite + arquivo extra + video\n"
                "Valor: R$ 15,00\n"
                f"Cliente Telegram: {telegram_id}\n"
                f"Pagamento: {payment_id}\n"
                "Entrega: concluida"
            )
        except Exception:
            log.exception("Nao foi possivel notificar o administrador")


# ============================================================
# WEBHOOK DO TELEGRAM
# ============================================================

@app.route("/telegram-webhook", methods=["POST"])
def telegram_webhook():
    if not TELEGRAM_WEBHOOK_SECRET:
        return "TELEGRAM_WEBHOOK_SECRET nao configurado", 500

    received_secret = request.headers.get(
        "X-Telegram-Bot-Api-Secret-Token", ""
    )
    if not hmac.compare_digest(received_secret, TELEGRAM_WEBHOOK_SECRET):
        return "Nao autorizado", 401

    update = request.get_json(silent=True) or {}

    try:
        message = update.get("message")
        if message:
            chat_id = message["chat"]["id"]
            message_text = (message.get("text") or "").strip()

            if message_text in ("/start", "/start@GTAMobileDownloadsBR_bot",
                                "/menu", "/menu@GTAMobileDownloadsBR_bot"):
                show_menu(chat_id)

            elif message_text.startswith("/suporte"):
                if SUPPORT_GROUP_URL:
                    send_message(
                        chat_id,
                        "💬 Para falar com o suporte, acesse:\n" +
                        SUPPORT_GROUP_URL
                    )
                else:
                    send_message(
                        chat_id,
                        "💬 Entre em contato pelo canal oficial da VORTEX GAMES."
                    )

            elif message_text.startswith("/publicar"):
                result = publish_channel_post()
                send_message(chat_id, "✅ Publicacao enviada ao canal.")

        callback = update.get("callback_query")
        if callback:
            callback_id = callback["id"]
            data = callback.get("data", "")
            chat_id = callback["message"]["chat"]["id"]
            telegram_id = callback["from"]["id"]

            if data == "buy:bundle":
                answer_callback(callback_id, "Gerando seu pagamento...")
                try:
                    checkout_url = create_payment(telegram_id)
                    send_message
