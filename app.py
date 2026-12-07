
import os
import uuid
import hmac
import hashlib
import logging
from decimal import Decimal

import requests
import psycopg2
from psycopg2.extras import RealDictCursor
from flask import Flask, request, jsonify

# ==================================================
# VORTEX GAMES - SISTEMA DE VENDAS
# ==================================================

app = Flask(__name__)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

log = logging.getLogger("vortex-games")

# ==================================================
# CONFIGURAÇÕES
# ==================================================

DATABASE_URL = os.getenv("DATABASE_URL")
MP_ACCESS_TOKEN = os.getenv("MP_ACCESS_TOKEN")
MP_WEBHOOK_SECRET = os.getenv("MP_WEBHOOK_SECRET")

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
TELEGRAM_WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET")

ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID")
BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")

PRICE = Decimal("15.00")

PRODUCTS = {
    "64": {
        "name": "GTA Mobile Completo",
        "size": "64 GB",
        "download_env": "DOWNLOAD_URL_64GB"
    },
    "lite": {
        "name": "GTA Mobile Lite",
        "size": "31 GB",
        "download_env": "DOWNLOAD_URL_LITE"
    }
}

# ==================================================
# BANCO DE DADOS
# ==================================================

def get_db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL não configurada")

    return psycopg2.connect(
        DATABASE_URL,
        cursor_factory=RealDictCursor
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
                    paid_at TIMESTAMP
                )
            """)
        conn.commit()

# ==================================================
# TELEGRAM
# ==================================================

def telegram(method, data):
    if not TELEGRAM_TOKEN:
        raise RuntimeError("TELEGRAM_TOKEN não configurado")

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}"

    response = requests.post(
        url,
        json=data,
        timeout=20
    )

    response.raise_for_status()
    result = response.json()

    if not result.get("ok"):
        raise RuntimeError("Erro na API do Telegram")

    return result


def send_message(chat_id, message, keyboard=None):
    data = {
        "chat_id": chat_id,
        "text": message,
        "disable_web_page_preview": True
    }

    if keyboard:
        data["reply_markup"] = keyboard

    return telegram("sendMessage", data)


def show_menu(chat_id):
    keyboard = {
        "inline_keyboard": [
            [{
                "text": "🎮 GTA MOBILE COMPLETO — 64 GB",
                "callback_data": "buy:64"
            }],
            [{
                "text": "🎮 GTA MOBILE LITE — 31 GB",
                "callback_data": "buy:lite"
            }]
        ]
    }

    send_message(
        chat_id,
        "💜 VORTEX GAMES\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Bem-vindo à nossa loja digital!\n\n"
        "Escolha seu produto:\n\n"
        "🎮 GTA Mobile Completo — 64 GB\n"
        "💰 R$ 15,00\n\n"
        "🎮 GTA Mobile Lite — 31 GB\n"
        "💰 R$ 15,00\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "🔒 Pagamento pelo Mercado Pago\n"
        "⚡ Entrega automática após confirmação",
        keyboard
    )

# ==================================================
# CRIAÇÃO DO PAGAMENTO
# ==================================================

def create_payment(telegram_id, product_key):

    if product_key not in PRODUCTS:
        raise ValueError("Produto inválido")

    if not MP_ACCESS_TOKEN:
        raise RuntimeError("MP_ACCESS_TOKEN não configurado")

    if not BASE_URL:
        raise RuntimeError("URL do servidor não configurada")

    product = PRODUCTS[product_key]
    external_reference = "vortex_" + uuid.uuid4().hex

    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO orders (
                    external_reference,
                    telegram_id,
                    product,
                    amount,
                    status
                )
                VALUES (%s, %s, %s, %s, 'pending')
            """, (
                external_reference,
                telegram_id,
                product_key,
                PRICE
            ))
        conn.commit()

    payload = {
        "items": [{
            "title": f"{product['name']} - {product['size']}",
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
        "auto_return": "approved"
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
        raise RuntimeError("Falha ao gerar pagamento")

    result = response.json()

    checkout_url = result.get("init_point")
    preference_id = result.get("id")

    if not checkout_url or not preference_id:
        raise RuntimeError("Resposta inválida do Mercado Pago")

    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE orders
                SET mp_preference_id = %s
                WHERE external_reference = %s
            """, (preference_id, external_reference))
        conn.commit()

    return checkout_url

# ==================================================
# VALIDAÇÃO DO WEBHOOK MERCADO PAGO
# ==================================================

def validate_mp_signature():

    if not MP_WEBHOOK_SECRET:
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

    if not timestamp or not received_hash or not data_id:
        return False

    manifest = (
        f"id:{data_id};"
        f"request-id:{request_id};"
        f"ts:{timestamp};"
    )

    calculated_hash = hmac.new(
        MP_WEBHOOK_SECRET.encode(),
        manifest.encode(),
        hashlib.sha256
    ).hexdigest()

    return hmac.compare_digest(
        calculated_hash,
        received_hash
    )

# ==================================================
# CONFIRMAÇÃO E ENTREGA
# ==================================================

def process_payment(payment_id):

    response = requests.get(
        f"https://api.mercadopago.com/v1/payments/{payment_id}",
        headers={
            "Authorization": f"Bearer {MP_ACCESS_TOKEN}"
        },
        timeout=30
    )

    if not response.ok:
        log.error("Falha na consulta do pagamento")
        return

    payment = response.json()

    if payment.get("status") != "approved":
        log.info("Pagamento ainda não aprovado")
        return

    if payment.get("currency_id") != "BRL":
        log.warning("Moeda inválida")
        return

    if Decimal(str(payment.get("transaction_amount", "0"))) != PRICE:
        log.warning("Valor incorreto")
        return

    external_reference = payment.get("external_reference")

    if not external_reference:
        return

    product_key = None
    telegram_id = None

    with get_db() as conn:
        with conn.cursor() as cur:

            cur.execute("""
                SELECT telegram_id, product, status, amount
                FROM orders
                WHERE external_reference = %s
                FOR UPDATE
            """, (external_reference,))

            order = cur.fetchone()

            if not order:
                log.warning("Pedido não encontrado")
                return

            if order["status"] == "paid":
                return

            if Decimal(str(order["amount"])) != PRICE:
                log.warning("Valor do pedido inválido")
                return

            product_key = order["product"]
            telegram_id = order["telegram_id"]

            cur.execute("""
                UPDATE orders
                SET status = 'paid',
                    mp_payment_id = %s,
                    paid_at = CURRENT_TIMESTAMP
                WHERE external_reference = %s
                  AND status = 'pending'
            """, (str(payment_id), external_reference))

        conn.commit()

    product = PRODUCTS.get(product_key)

    if not product:
        return

    download_url = os.getenv(product["download_env"])

    if not download_url:
        log.error("Link de download não configurado")
        return

    send_message(
        telegram_id,
        "✅ PAGAMENTO CONFIRMADO!\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"🎮 {product['name']}\n"
        f"📦 Versão: {product['size']}\n"
        "💰 Valor: R$ 15,00\n\n"
        "📥 SEU DOWNLOAD:\n"
        f"{download_url}\n\n"
        "Obrigado por comprar na VORTEX GAMES! 💜"
    )

    if ADMIN_CHAT_ID:
        send_message(
            ADMIN_CHAT_ID,
            "💰 NOVA VENDA CONFIRMADA\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            f"Produto: {product['name']}\n"
            f"Versão: {product['size']}\n"
            "Valor: R$ 15,00\n"
            f"Cliente Telegram: {telegram_id}\n"
            f"Pagamento: {payment_id}"
        )

# ==================================================
# ROTAS DO SISTEMA
# ==================================================

@app.route("/", methods=["GET"])
def home():
    return "VORTEX GAMES - Sistema online", 200


@app.route("/health", methods=["GET"])
def health():
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")

        return jsonify({
            "status": "online",
            "database": "connected"
        }), 200

    except Exception:
        log.exception("Erro no health check")
        return jsonify({"status": "error"}), 500


@app.route("/telegram-webhook", methods=["POST"])
def telegram_webhook():

    if not TELEGRAM_WEBHOOK_SECRET:
        return "Webhook não configurado", 500

    received_secret = request.headers.get(
        "X-Telegram-Bot-Api-Secret-Token", ""
    )

    if not hmac.compare_digest(
        received_secret,
        TELEGRAM_WEBHOOK_SECRET
    ):
        return "Não autorizado", 401

    update = request.get_json(silent=True) or {}

    try:
        message = update.get("message")

        if message:
            chat_id = message["chat"]["id"]
            text = message.get("text", "")

            if text in ("/start", "/menu"):
                show_menu(chat_id)

        callback = update.get("callback_query")

        if callback:
            telegram("answerCallbackQuery", {
                "callback_query_id": callback["id"]
            })

            chat_id = callback["message"]["chat"]["id"]
            telegram_id = callback["from"]["id"]
            data = callback.get("data", "")

            if data.startswith("buy:"):
                product_key = data.split(":", 1)[1]

                if product_key not in PRODUCTS:
                    send_message(chat_id, "Produto inválido.")
                else:
                    checkout_url = create_payment(
                        telegram_id,
                        product_key
                    )

                    keyboard = {
                        "inline_keyboard": [[{
                            "text": "💳 PAGAR AGORA",
                            "url": checkout_url
                        }]]
                    }

                    product = PRODUCTS[product_key]

                    send_message(
                        chat_id,
                        "🛒 PEDIDO GERADO!\n\n"
                        f"Produto: {product['name']}\n"
                        f"Versão: {product['size']}\n"
                        "Valor: R$ 15,00\n\n"
                        "Clique abaixo para realizar o pagamento.",
                        keyboard
                    )

    except Exception:
        log.exception("Erro no webhook Telegram")

    return jsonify({"ok": True}), 200


@app.route("/webhook/mercadopago", methods=["POST"])
def mercadopago_webhook():

    if not validate_mp_signature():
        log.warning("Assinatura inválida")
        return "Assinatura inválida", 401

    data = request.get_json(silent=True) or {}

    if data.get("type") == "payment":
        payment_id = request.args.get("data.id")

        if payment_id:
            try:
                process_payment(payment_id)
            except Exception:
                log.exception("Erro ao processar pagamento")
                return "Erro interno", 500

    return jsonify({"ok": True}), 200


@app.route("/pagamento/sucesso")
def payment_success():
    return "Pagamento recebido. Aguarde a confirmação pelo Telegram.", 200


@app.route("/pagamento/erro")
def payment_error():
    return "O pagamento não foi concluído.", 200


@app.route("/pagamento/pendente")
def payment_pending():
    return "Pagamento pendente. Aguarde a confirmação.", 200

# ==================================================
# INICIALIZAÇÃO
# ==================================================

try:
    init_db()
    log.info("Banco de dados inicializado")
except Exception:
    log.exception("Falha ao inicializar o banco de dados")


def register_telegram_webhook():

    if not BASE_URL or not TELEGRAM_TOKEN or not TELEGRAM_WEBHOOK_SECRET:
        log.warning("Configurações do webhook incompletas")
        return

    try:
        telegram("setWebhook", {
            "url": BASE_URL + "/telegram-webhook",
            "secret_token": TELEGRAM_WEBHOOK_SECRET,
            "allowed_updates": ["message", "callback_query"]
        })

        log.info("Webhook Telegram registrado")

    except Exception:
        log.exception("Erro ao registrar webhook")


register_telegram_webhook()
  
