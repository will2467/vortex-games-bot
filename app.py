import os
import uuid
import hmac
import hashlib
import logging
import json
import time
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qs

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
# CONFIGURAÇÃO
# ============================================================

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
TELEGRAM_API = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}" if TELEGRAM_TOKEN else ""
TELEGRAM_WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
MP_ACCESS_TOKEN = os.getenv("MP_ACCESS_TOKEN", "").strip()
MP_WEBHOOK_SECRET = os.getenv("MP_WEBHOOK_SECRET", "").strip()

ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID", "").strip()
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/GTA5MobileDownloads").strip()
CHANNEL_CHAT_ID = os.getenv("CHANNEL_CHAT_ID", "@GTA5MobileDownloads").strip()
STORAGE_CHAT_ID = os.getenv("STORAGE_CHAT_ID", "").strip()

GTA_FULL_MESSAGE_ID = os.getenv("GTA_FULL_MESSAGE_ID", "").strip()
GTA_LITE_MESSAGE_ID = os.getenv("GTA_LITE_MESSAGE_ID", "").strip()
EXTRA_FILE_MESSAGE_ID = os.getenv("EXTRA_FILE_MESSAGE_ID", "").strip()
INSTALL_VIDEO_MESSAGE_ID = os.getenv("INSTALL_VIDEO_MESSAGE_ID", "").strip()

BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
if not BASE_URL:
    BASE_URL = os.getenv("BASE_URL", "").strip().rstrip("/")

PRODUCT_NAME = "Pacote GTA 5 Mobile"
PRODUCT_PRICE = Decimal("15.00")
DELIVERIES = [
    ("GTA 5 Mobile Completo 64 GB", GTA_FULL_MESSAGE_ID, "delivered_full"),
    ("GTA 5 Mobile Lite 31 GB", GTA_LITE_MESSAGE_ID, "delivered_lite"),
    ("Arquivo extra", EXTRA_FILE_MESSAGE_ID, "delivered_extra"),
    ("Vídeo de instalação", INSTALL_VIDEO_MESSAGE_ID, "delivered_video"),
]

HTTP_TIMEOUT = 25


# ============================================================
# BANCO DE DADOS
# ============================================================

def get_db_connection():
    if not DATABASE_URL:
        raise RuntimeError("A variável DATABASE_URL não está configurada.")
    return psycopg2.connect(DATABASE_URL, cursor_factory=RealDictCursor)


def init_db():
    """Cria a tabela e adiciona as colunas de controle de entrega."""
    try:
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
                        delivery_started_at TIMESTAMPTZ
                    )
                """)
                for column in (
                    "delivered_full",
                    "delivered_lite",
                    "delivered_extra",
                    "delivered_video",
                ):
                    cur.execute(
                        f"ALTER TABLE orders ADD COLUMN IF NOT EXISTS {column} BOOLEAN NOT NULL DEFAULT FALSE"
                    )
            conn.commit()
        log.info("Banco de dados inicializado.")
    except Exception:
        log.exception("Não foi possível inicializar o banco agora.")


def update_order_preference(external_reference, preference_id):
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE orders SET mp_preference_id = %s WHERE external_reference = %s",
                (preference_id, external_reference),
            )
        conn.commit()


def create_order(telegram_id):
    external_reference = str(uuid.uuid4())
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO orders
                    (external_reference, telegram_id, product, amount, status)
                VALUES (%s, %s, %s, %s, 'pending')
                RETURNING id
            """, (external_reference, telegram_id, PRODUCT_NAME, PRODUCT_PRICE))
            cur.fetchone()
        conn.commit()
    return external_reference


def set_order_failed(external_reference):
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE orders SET status = 'payment_error' WHERE external_reference = %s AND status = 'pending'",
                (external_reference,),
            )
        conn.commit()


# ============================================================
# TELEGRAM
# ============================================================

def telegram_call(method, payload=None):
    if not TELEGRAM_API:
        raise RuntimeError("A variável TELEGRAM_TOKEN não está configurada.")
    response = requests.post(
        f"{TELEGRAM_API}/{method}",
        json=payload or {},
        timeout=HTTP_TIMEOUT,
    )
    try:
        data = response.json()
    except ValueError:
        raise RuntimeError(f"Resposta inválida do Telegram: HTTP {response.status_code}")
    if not response.ok or not data.get("ok"):
        raise RuntimeError(f"Telegram {method}: {data.get('description', response.text)}")
    return data.get("result")


def send_message(chat_id, text, reply_markup=None):
    payload = {"chat_id": chat_id, "text": text}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return telegram_call("sendMessage", payload)


def answer_callback(callback_id, text=""):
    try:
        return telegram_call("answerCallbackQuery", {
            "callback_query_id": callback_id,
            "text": text,
            "show_alert": False,
        })
    except Exception:
        log.exception("Falha ao responder callback do Telegram.")
        return None


def main_menu():
    return {
        "inline_keyboard": [
            [{"text": "🛒 Comprar pacote — R$ 15,00", "callback_data": "buy:bundle"}],
            [{"text": "📢 Nosso canal", "url": CHANNEL_URL}],
            [{"text": "🆘 Suporte", "callback_data": "menu:support"}],
        ]
    }


def send_welcome(chat_id, first_name=""):
    greeting = f"Olá, {first_name}! 👋\n\n" if first_name else "Olá! 👋\n\n"
    text = (
        greeting
        + "Bem-vindo à VORTEX GAMES!\n\n"
        + "🎮 *Pacote GTA 5 Mobile — R$ 15,00*\n"
        + "Você recebe:\n"
        + "• GTA 5 Mobile Completo — 64 GB\n"
        + "• GTA 5 Mobile Lite — 31 GB\n"
        + "• Um arquivo extra\n"
        + "• Vídeo de instalação\n\n"
        + "Escolha uma opção abaixo:"
    )
    # Telegram parse_mode Markdown permite os destaques simples usados acima.
    payload = {
        "chat_id": chat_id,
        "text": text,
        "reply_markup": main_menu(),
        "parse_mode": "Markdown",
    }
    return telegram_call("sendMessage", payload)


def create_payment(telegram_id):
    if not MP_ACCESS_TOKEN:
        raise RuntimeError("A variável MP_ACCESS_TOKEN não está configurada.")
    missing = [
        label for label, message_id, _ in DELIVERIES
        if not STORAGE_CHAT_ID or not message_id
    ]
    if missing:
        raise RuntimeError(
            "Configure STORAGE_CHAT_ID e os quatro IDs de mensagens no Render: "
            + ", ".join(missing)
        )
    if not BASE_URL:
        raise RuntimeError("A URL pública do Render não está configurada.")

    external_reference = create_order(telegram_id)
    preference = {
        "items": [{
            "title": PRODUCT_NAME,
            "description": "Entrega digital do pacote GTA 5 Mobile com quatro itens.",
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
    except ValueError:
        set_order_failed(external_reference)
        raise RuntimeError("O Mercado Pago retornou uma resposta inválida.")
    if not response.ok or not data.get("init_point"):
        set_order_failed(external_reference)
        log.error("Erro ao criar preferência Mercado Pago: %s", data)
        raise RuntimeError(data.get("message", "Não foi possível criar o pagamento."))
    update_order_preference(external_reference, data.get("id"))
    return data["init_point"]


def publish_channel_post():
    """Publica a oferta no canal público, mantendo o comando /publicar."""
    bot_link = "https://t.me/GTAMobileDownloadsBR_bot?start=comprar"
    text = (
        "🎮 *VORTEX GAMES — GTA 5 MOBILE*\n\n"
        "Adquira o pacote por apenas *R$ 15,00*!\n\n"
        "📦 Você recebe:\n"
        "✅ GTA 5 Mobile Completo — 64 GB\n"
        "✅ GTA 5 Mobile Lite — 31 GB\n"
        "✅ Arquivo extra\n"
        "✅ Vídeo de instalação\n\n"
        "👇 Toque no botão para comprar:"
    )
    return telegram_call("sendMessage", {
        "chat_id": CHANNEL_CHAT_ID,
        "text": text,
        "parse_mode": "Markdown",
        "reply_markup": {
            "inline_keyboard": [[{"text": "🛒 Comprar agora — R$ 15,00", "url": bot_link}]]
        },
    })


def handle_message(message):
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    text = (message.get("text") or "").strip()
    first_name = (message.get("from") or {}).get("first_name", "")

    if not chat_id or not text:
        return

    command = text.split()[0].split("@")[0].lower()
    if command in ("/start", "/menu"):
        send_welcome(chat_id, first_name)
    elif command == "/suporte":
        send_message(
            chat_id,
            "🆘 *Suporte VORTEX GAMES*\n\n"
            "Envie sua dúvida por esta conversa e informe o comprovante/ID da compra, "
            "se já tiver realizado o pagamento.",
            reply_markup={"inline_keyboard": [[
                {"text": "📢 Acessar canal", "url": CHANNEL_URL}
            ]]},
        )
    elif command == "/publicar":
        user_id = str((message.get("from") or {}).get("id", ""))
        if ADMIN_CHAT_ID and user_id == ADMIN_CHAT_ID:
            publish_channel_post()
            send_message(chat_id, "✅ Publicação enviada para o canal.")
        else:
            send_message(chat_id, "⛔ Comando disponível apenas para o administrador.")
    else:
        send_message(chat_id, "Use /start para abrir o menu da VORTEX GAMES.")


def handle_callback(callback):
    callback_id = callback.get("id")
    data = callback.get("data", "")
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    telegram_id = (callback.get("from") or {}).get("id")

    if data == "menu:support":
        answer_callback(callback_id)
        if chat_id:
            send_message(
                chat_id,
                "🆘 Suporte VORTEX GAMES\n\nEnvie sua dúvida por aqui. "
                "Se já pagou, informe o ID ou comprovante da compra.",
            )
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
                "💰 Valor: R$ 15,00\n"
                "Depois que o Mercado Pago confirmar, enviarei os quatro itens aqui automaticamente.",
                reply_markup={
                    "inline_keyboard": [[
                        {"text": "💳 Pagar R$ 15,00", "url": checkout_url}
                    ], [
                        {"text": "↩️ Voltar ao menu", "callback_data": "menu:home"}
                    ]]
                },
            )
        except Exception as exc:
            log.exception("Erro ao iniciar compra.")
            send_message(
                chat_id,
                "Não consegui gerar o pagamento agora. Tente novamente em alguns minutos.\n\n"
                f"Detalhe: {str(exc)[:250]}",
            )
        return

    if data == "menu:home":
        answer_callback(callback_id)
        if chat_id:
            send_welcome(chat_id)
        return

    answer_callback(callback_id, "Opção não reconhecida.")


# ============================================================
# MERCADO PAGO E ENTREGA
# ============================================================

def verify_mp_signature(req):
    """Valida a assinatura x-signature do webhook quando o segredo está configurado."""
    if not MP_WEBHOOK_SECRET:
        log.warning("MP_WEBHOOK_SECRET vazio: validação da assinatura desativada.")
        return True

    x_signature = req.headers.get("x-signature", "")
    request_id = req.headers.get("x-request-id", "")
    if not x_signature or not request_id:
        return False

    parts = {}
    for item in x_signature.split(","):
        if "=" in item:
            key, value = item.strip().split("=", 1)
            parts[key] = value

    ts = parts.get("ts")
    v1 = parts.get("v1")
    data_id = req.args.get("data.id") or req.args.get("id")
    if not ts or not v1 or not data_id:
        return False

    manifest = f"id:{str(data_id).lower()};request-id:{request_id};ts:{ts};"
    digest = hmac.new(
        MP_WEBHOOK_SECRET.encode("utf-8"),
        manifest.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(digest, v1)


def get_mp_payment(payment_id):
    if not MP_ACCESS_TOKEN:
        raise RuntimeError("MP_ACCESS_TOKEN não configurado.")
    response = requests.get(
        f"https://api.mercadopago.com/v1/payments/{payment_id}",
        headers={"Authorization": f"Bearer {MP_ACCESS_TOKEN}"},
        timeout=HTTP_TIMEOUT,
    )
    response.raise_for_status()
    return response.json()


def notify_admin(text):
    if not ADMIN_CHAT_ID:
        return
    try:
        send_message(ADMIN_CHAT_ID, text)
    except Exception:
        log.exception("Não foi possível avisar o administrador.")


def deliver_order(external_reference):
    """
    Copia cada uma das quatro mensagens do canal privado ao comprador.
    A coluna de cada item só é marcada como entregue após sucesso no Telegram.
    """
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM orders WHERE external_reference = %s FOR UPDATE",
                (external_reference,),
            )
            order = cur.fetchone()
            if not order:
                log.error("Pedido não encontrado: %s", external_reference)
                return
            if order["status"] != "approved":
                return
            telegram_id = order["telegram_id"]
            already_done = all(order.get(flag) for _, _, flag in DELIVERIES)
        conn.commit()

    if already_done:
        return

    send_message(
        telegram_id,
        "🎉 *Pagamento aprovado!*\n\n"
        "Obrigado pela compra na VORTEX GAMES. Estou enviando seus quatro itens agora. "
        "Aguarde as mensagens abaixo.",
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

        if not STORAGE_CHAT_ID or not message_id:
            raise RuntimeError(f"Falta configurar o arquivo: {label}")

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
        log.info("Entregue %s para o pedido %s", label, external_reference)

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE orders
                SET delivered_at = NOW()
                WHERE external_reference = %s
                  AND delivered_full = TRUE
                  AND delivered_lite = TRUE
                  AND delivered_extra = TRUE
                  AND delivered_video = TRUE
                """,
                (external_reference,),
            )
        conn.commit()

    send_message(telegram_id, "✅ *Entrega concluída!* Os quatro itens foram enviados.")
    notify_admin(
        "✅ Pedido entregue!\n"
        f"Pedido: {external_reference}\n"
        f"Cliente Telegram: {telegram_id}\n"
        "Produto: Pacote GTA 5 Mobile — R$ 15,00"
    )


def process_mp_notification(payment_id):
    payment = get_mp_payment(payment_id)
    if payment.get("status") != "approved":
        log.info("Pagamento %s com status %s", payment_id, payment.get("status"))
        return

    external_reference = payment.get("external_reference")
    if not external_reference:
        log.error("Pagamento aprovado sem external_reference: %s", payment_id)
        return

    # Confere valor e moeda antes de liberar a entrega.
    try:
        paid_amount = Decimal(str(payment.get("transaction_amount", "0"))).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError):
        log.error("Valor inválido no pagamento %s", payment_id)
        return

    if paid_amount != PRODUCT_PRICE or payment.get("currency_id") != "BRL":
        log.error("Valor/moeda divergente no pagamento %s", payment_id)
        return

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE orders
                SET status = 'approved',
                    mp_payment_id = %s,
                    paid_at = COALESCE(paid_at, NOW())
                WHERE external_reference = %s
                  AND status IN ('pending', 'approved')
                RETURNING telegram_id
                """,
                (str(payment_id), external_reference),
            )
            order = cur.fetchone()
        conn.commit()

    if not order:
        log.warning("Pedido não encontrado ou não elegível: %s", external_reference)
        return

    deliver_order(external_reference)


# ============================================================
# ROTAS FLASK
# ============================================================

@app.get("/")
def home():
    return "VORTEX GAMES online", 200


@app.get("/
