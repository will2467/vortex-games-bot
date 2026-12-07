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

# CONFIGURAÇÕES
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
DOWNLOAD_64_ENV = "DOWNLOAD_URL_64GB"
DOWNLOAD_LITE_ENV = "DOWNLOAD_URL_LITE"


# BANCO DE DADOS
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
                    paid_at TIMESTAMP,
                    delivered_at TIMESTAMP,
                    delivery_started_at TIMESTAMP
                )
            """)

            cur.execute("""
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS delivered_at TIMESTAMP
            """)

            cur.execute("""
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS delivery_started_at TIMESTAMP
            """)

        conn.commit()


# TELEGRAM
def telegram(method, data):
    if not TELEGRAM_TOKEN:
        raise RuntimeError("TELEGRAM_TOKEN não configurado")

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}"

    response = requests.post(url, json=data, timeout=20)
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


# NOVA FUNÇÃO: PUBLICAÇÃO NO CANAL
def publish_channel_post():

    keyboard = {
        "inline_keyboard": [[
            {
                "text": "🛒 COMPRAR AGORA",
                "url": BOT_URL
            }
        ]]
    }

    message = (
        "🎮 GTA 5 MOBILE — VORTEX GAMES\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "🔥 PACOTE COMPLETO DISPONÍVEL!\n\n"
        "📦 GTA Mobile Completo — 64 GB\n"
        "📦 GTA Mobile Lite — 31 GB\n\n"
        "💰 VALOR ÚNICO: R$ 15,00\n\n"
        "Você recebe os DOIS links de download "
        "com uma única compra!\n\n"
        "💳 PIX ou cartão de crédito\n"
        "⚡ Entrega automática após confirmação "
        "do pagamento.\n\n"
        "👇 Clique no botão abaixo para comprar!\n\n"
        "© Vortex Game — Todos os direitos reservados."
    )

    return send_message(
        CHANNEL_CHAT_ID,
        message,
        keyboard
    )


def show_menu(chat_id):
    keyboard = {
        "inline_keyboard": [[{
            "text": "💜 COMPRAR PACOTE COMPLETO — R$ 15,00",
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
        "Bem-vindo à nossa loja digital!\n\n"
        "🎮 PACOTE COMPLETO\n\n"
        "📦 GTA Mobile Completo — 64 GB\n"
        "📦 GTA Mobile Lite — 31 GB\n\n"
        "💰 PAGAMENTO ÚNICO: R$ 15,00\n\n"
        "Você recebe os DOIS links de download "
        "com uma única compra!\n\n"
        "💳 PIX e cartão de crédito\n"
        "⚡ Entrega automática após confirmação "
        "do Mercado Pago.\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Escolha abaixo para comprar:",
        keyboard
    )


# CRIAÇÃO DO PAGAMENTO
def create_payment(telegram_id):

    if not MP_ACCESS_TOKEN:
        raise RuntimeError("MP_ACCESS_TOKEN não configurado")

    if not BASE_URL:
        raise RuntimeError("URL do servidor não configurada")

    download_64 = os.getenv(DOWNLOAD_64_ENV)
    download_lite = os.getenv(DOWNLOAD_LITE_ENV)

    if not download_64 or not download_lite:
        raise RuntimeError("Os dois links de download precisam estar configurados")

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
                "bundle",
                PRICE
            ))
        conn.commit()

    payload = {
        "items": [{
            "title": "Pacote VORTEX GAMES - GTA Mobile 64 GB + Lite 31 GB",
            "description": "Acesso aos dois links de download",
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


# VALIDAÇÃO DO WEBHOOK MERCADO PAGO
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

    return hmac.compare_digest(calculated_hash, received_hash)


# CONFIRMAÇÃO E ENTREGA DOS DOIS DOWNLOADS
def process_payment(payment_id):

    response = requests.get(
        f"https://api.mercadopago.com/v1/payments/{payment_id}",
        headers={
            "Authorization": f"Bearer {MP_ACCESS_TOKEN}"
        },
        timeout=30
    )

    if not response.ok:
        log.error("Falha ao consultar pagamento: %s", response.text)
        raise RuntimeError("Não foi possível consultar o pagamento")

    payment = response.json()

    if payment.get("status") != "approved":
        log.info("Pagamento ainda não aprovado")
        return

    if payment.get("currency_id") != "BRL":
        log.warning("Moeda inválida")
        return

    try:
        paid_amount = Decimal(str(payment.get("transaction_amount", "0")))
    except InvalidOperation:
        log.warning("Valor de pagamento inválido")
        return

    if paid_amount != PRICE:
        log.warning("Valor incorreto")
        return

    external_reference = payment.get("external_reference")

    if not external_reference:
        return

    telegram_id = None
    should_deliver = False

    with get_db() as conn:
        with conn.cursor() as cur:

            cur.execute("""
                SELECT telegram_id, product, status, amount,
                       delivered_at, delivery_started_at
                FROM orders
                WHERE external_reference = %s
                FOR UPDATE
            """, (external_reference,))

            order = cur.fetchone()

            if not order:
                log.warning("Pedido não encontrado")
                return

            if order["product"] != "bundle":
                log.warning("Pedido não corresponde ao pacote")
                return

            if Decimal(str(order["amount"])) != PRICE:
                log.warning("Valor do pedido inválido")
                return

            if order["status"] not in ("pending", "paid"):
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
                log.info("Pedido já entregue")
                return

            cur.execute("""
                UPDATE orders
                SET delivery_started_at = CURRENT_TIMESTAMP
                WHERE external_reference = %s
                  AND (
                    delivery_started_at IS NULL
                    OR delivery_started_at < CURRENT_TIMESTAMP - INTERVAL '2 minutes'
                  )
                RETURNING telegram_id
            """, (external_reference,))

            reservation = cur.fetchone()

            if reservation:
                telegram_id = reservation["telegram_id"]
                should_deliver = True

        conn.commit()

    if not should_deliver:
        log.info("Entrega já está em andamento ou foi concluída")
        return

    download_64 = os.getenv(DOWNLOAD_64_ENV)
    download_lite = os.getenv(DOWNLOAD_LITE_ENV)

    if not download_64 or not download_lite:
        log.error("Links de download não configurados")
        raise RuntimeError("Links de download ausentes")

    message = (
        "✅ PAGAMENTO CONFIRMADO!\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "💜 VORTEX GAMES\n"
        "🎮 SEU PACOTE COMPLETO ESTÁ LIBERADO!\n\n"
        "💰 Valor pago: R$ 15,00\n\n"
        "📦 DOWNLOAD 1 — GTA MOBILE COMPLETO\n"
        "📱 Versão: 64 GB\n"
        f"{download_64}\n\n"
        "📦 DOWNLOAD 2 — GTA MOBILE LITE\n"
        "📱 Versão: 31 GB\n"
        f"{download_lite}\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Você recebeu os DOIS downloads "
        "com uma única compra!\n\n"
        "Obrigado por comprar na VORTEX GAMES! 💜"
    )

    try:
        send_message(telegram_id, message)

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

        log.exception("Falha na entrega pelo Telegram")
        raise

    if ADMIN_CHAT_ID:
        try:
            send_message(
                ADMIN_CHAT_ID,
                "💰 NOVA VENDA CONFIRMADA\n"
                "━━━━━━━━━━━━━━━━━━\n\n"
                "Produto: Pacote VORTEX GAMES\n"
                "Conteúdo: 64 GB + 31 GB\n"
                "Valor: R$ 15,00\n"
                f"Cliente Telegram: {telegram_id}\n"
                f"Pagamento: {payment_id}\n"
                "Entrega: enviada"
            )
        except Exception:
            log.exception("Não foi possível notificar o administrador")


# ROTAS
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

            # COMANDO ADMINISTRATIVO PARA PUBLICAR NO CANAL
            elif text == "/publicar":

                if not ADMIN_CHAT_ID or str(chat_id) != str(ADMIN_CHAT_ID):
                    send_message(chat_id, "⛔ Você não tem permissão para isso.")
                else:
                    try:
                        publish_channel_post()
                        send_message(
                            chat_id,
                            "✅ Publicação enviada ao canal GTA 5 Mobile!"
                        )
                    except Exception:
                        log.exception("Erro ao publicar no canal")
                        send_message(
                            chat_id,
                            "❌ Não foi possível publicar. Verifique as permissões do bot no canal."
                        )

        callback = update.get("callback_query")

        if callback:
            telegram("answerCallbackQuery", {
                "callback_query_id": callback["id"]
            })

            chat_id = callback["message"]["chat"]["id"]
            telegram_id = callback["from"]["id"]
            data = callback.get("data", "")

            if data == "buy:bundle":
                checkout_url = create_payment(telegram_id)

                keyboard = {
                    "inline_keyboard": [[{
                        "text": "💳 PAGAR R$ 15,00",
                        "url": checkout_url
                    }]]
                }

                send_message(
                    chat_id,
                    "🛒 PACOTE COMPLETO GERADO!\n"
                    "━━━━━━━━━━━━━━━━━━\n\n"
                    "📦 GTA Mobile Completo — 64 GB\n"
                    "📦 GTA Mobile Lite — 31 GB\n\n"
                    "💰 VALOR ÚNICO: R$ 15,00\n\n"
                    "Você receberá os dois links após "
                    "a confirmação do pagamento.\n\n"
                    "💳 PIX ou cartão de crédito.\n"
                    "Clique abaixo para pagar:",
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

    payment_id = request.args.get("data.id")

    if not payment_id:
        payment_id = (data.get("data") or {}).get("id")

    event_type = data.get("type") or request.args.get("type")

    if event_type == "payment" and payment_id:
        try:
            process_payment(payment_id)
        except Exception:
            log.exception("Erro ao processar pagamento")
            return "Erro interno", 500

    return jsonify({"ok": True}), 200


@app.route("/pagamento/sucesso")
def payment_success():
    return (
        "Pagamento recebido. Aguarde a confirmação "
        "e os dois links pelo Telegram.",
        200
    )


@app.route("/pagamento/erro")
def payment_error():
    return "O pagamento não foi concluído.", 200


@app.route("/pagamento/pendente")
def payment_pending():
    return "Pagamento pendente. Aguarde a confirmação.", 200


# INICIALIZAÇÃO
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
