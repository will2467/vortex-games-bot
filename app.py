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
# CONFIGURAÇÕES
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

# Canal PRIVADO onde os três arquivos serão armazenados.
# O bot precisa ser administrador desse canal.
STORAGE_CHAT_ID = os.getenv("STORAGE_CHAT_ID")

# IDs das mensagens que contêm os arquivos no canal privado.
GTA_APK_MESSAGE_ID = os.getenv("GTA_APK_MESSAGE_ID")
ADRENO_MESSAGE_ID = os.getenv("ADRENO_MESSAGE_ID")
MALI_MESSAGE_ID = os.getenv("MALI_MESSAGE_ID")

DELIVERY_LOCK_MINUTES = 10


# ============================================================
# BANCO DE DADOS
# ============================================================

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

            # Migrações para instalações que já possuem a tabela orders.
            cur.execute("""
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS delivered_at TIMESTAMP
            """)
            cur.execute("""
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS delivery_started_at TIMESTAMP
            """)
            cur.execute("""
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS delivered_apk BOOLEAN NOT NULL DEFAULT FALSE
            """)
            cur.execute("""
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS delivered_adreno BOOLEAN NOT NULL DEFAULT FALSE
            """)
            cur.execute("""
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS delivered_mali BOOLEAN NOT NULL DEFAULT FALSE
            """)

        conn.commit()


# ============================================================
# TELEGRAM
# ============================================================

def telegram(method, data):
    if not TELEGRAM_TOKEN:
        raise RuntimeError("TELEGRAM_TOKEN não configurado")

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}"

    response = requests.post(url, json=data, timeout=30)
    response.raise_for_status()

    result = response.json()

    if not result.get("ok"):
        description = result.get("description", "Erro desconhecido")
        raise RuntimeError(f"Erro na API do Telegram: {description}")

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


def copy_product_file(chat_id, message_id):
    """
    Copia para a conversa do comprador um arquivo já publicado
    no canal privado de armazenamento.

    O bot precisa ser administrador do canal privado e ter acesso
    à mensagem indicada pelo respectivo ID.
    """
    if not STORAGE_CHAT_ID:
        raise RuntimeError("STORAGE_CHAT_ID não configurado")

    if not message_id:
        raise RuntimeError("ID de mensagem de arquivo não configurado")

    return telegram("copyMessage", {
        "chat_id": chat_id,
        "from_chat_id": STORAGE_CHAT_ID,
        "message_id": int(message_id)
    })


def configured_files():
    missing = []

    if not STORAGE_CHAT_ID:
        missing.append("STORAGE_CHAT_ID")
    if not GTA_APK_MESSAGE_ID:
        missing.append("GTA_APK_MESSAGE_ID")
    if not ADRENO_MESSAGE_ID:
        missing.append("ADRENO_MESSAGE_ID")
    if not MALI_MESSAGE_ID:
        missing.append("MALI_MESSAGE_ID")

    if missing:
        raise RuntimeError(
            "Configurações de armazenamento ausentes: " + ", ".join(missing)
        )

    # Validar os IDs antes de iniciar a entrega.
    try:
        int(GTA_APK_MESSAGE_ID)
        int(ADRENO_MESSAGE_ID)
        int(MALI_MESSAGE_ID)
    except (TypeError, ValueError):
        raise RuntimeError("Os IDs das mensagens dos arquivos precisam ser numéricos")

    return [
        ("GTA APK com Mod Menu", GTA_APK_MESSAGE_ID, "delivered_apk"),
        ("Driver GPU Adreno", ADRENO_MESSAGE_ID, "delivered_adreno"),
        ("Driver GPU Mali", MALI_MESSAGE_ID, "delivered_mali"),
    ]


# ============================================================
# PUBLICAÇÃO NO CANAL
# ============================================================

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
        "🔥 PACOTE DIGITAL DISPONÍVEL!\n\n"
        "📦 GTA 5 APK com Mod Menu\n"
        "🎮 Driver gráfico para GPU Adreno\n"
        "🎮 Driver gráfico para GPU Mali\n\n"
        "💰 VALOR ÚNICO: R$ 15,00\n\n"
        "📥 Os três arquivos são enviados pelo bot "
        "após a confirmação do pagamento.\n\n"
        "💳 PIX ou cartão de crédito\n"
        "⚡ Entrega automática após confirmação "
        "do Mercado Pago.\n\n"
        "👇 Clique no botão abaixo para comprar!\n\n"
        "© VORTEX GAMES — Todos os direitos reservados."
    )

    return send_message(CHANNEL_CHAT_ID, message, keyboard)


def show_menu(chat_id):
    keyboard = {
        "inline_keyboard": [[{
            "text": "💜 COMPRAR PACOTE — R$ 15,00",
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
        "🎮 PACOTE GTA 5 MOBILE\n\n"
        "📦 GTA 5 APK com Mod Menu\n"
        "🎮 Driver GPU Adreno\n"
        "🎮 Driver GPU Mali\n\n"
        "💰 PAGAMENTO ÚNICO: R$ 15,00\n\n"
        "Você recebe os três arquivos após a "
        "confirmação do Mercado Pago.\n\n"
        "💳 PIX e cartão de crédito\n"
        "⚡ Entrega automática pelo Telegram.\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Escolha abaixo para comprar:",
        keyboard
    )


# ============================================================
# CRIAÇÃO DO PAGAMENTO
# ============================================================

def create_payment(telegram_id):
    if not MP_ACCESS_TOKEN:
        raise RuntimeError("MP_ACCESS_TOKEN não configurado")

    if not BASE_URL:
        raise RuntimeError("URL do servidor não configurada")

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
            "title": "Pacote VORTEX GAMES - GTA 5 Mobile + Mod Menu + Drivers",
            "description": (
                "GTA 5 APK com Mod Menu, driver gráfico Adreno "
                "e driver gráfico Mali"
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


# ============================================================
# VALIDAÇÃO DO WEBHOOK MERCADO PAGO
# ============================================================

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


# ============================================================
# ENTREGA DOS TRÊS ARQUIVOS
# ============================================================

def mark_file_delivered(external_reference, column_name):
    # O nome da coluna vem exclusivamente da lista fixa em configured_files().
    allowed_columns = {
        "delivered_apk",
        "delivered_adreno",
        "delivered_mali"
    }

    if column_name not in allowed_columns:
        raise RuntimeError("Coluna de entrega inválida")

    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE orders
                SET {column_name} = TRUE
                WHERE external_reference = %s
                """,
                (external_reference,)
            )
        conn.commit()


def process_payment(payment_id):
    if not MP_ACCESS_TOKEN:
        raise RuntimeError("MP_ACCESS_TOKEN não configurado")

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
    except (InvalidOperation, TypeError):
        log.warning("Valor de pagamento inválido")
        return

    if paid_amount != PRICE:
        log.warning("Valor incorreto")
        return

    external_reference = payment.get("external_reference")
    if not external_reference:
        log.warning("Pagamento sem external_reference")
        return

    # Valida a configuração antes de reservar a entrega.
    files_to_deliver = configured_files()

    telegram_id = None
    should_deliver = False
    already_delivered = False

    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT telegram_id, product, status, amount,
                       delivered_at, delivery_started_at,
                       delivered_apk, delivered_adreno, delivered_mali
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
                log.warning("Status do pedido não permite entrega")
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
        log.info("Pedido já entregue")
        return

    if not should_deliver:
        log.info("Entrega já está em andamento")
        return

    try:
        # Envia os arquivos um por um. Após cada cópia bem-sucedida,
        # grava o progresso no banco para permitir retomada em caso de falha.
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT delivered_apk, delivered_adreno, delivered_mali
                    FROM orders
                    WHERE external_reference = %s
                """, (external_reference,))
                progress = cur.fetchone()

        for label, message_id, progress_column in files_to_deliver:
            if progress[progress_column]:
                log.info("Arquivo já entregue anteriormente: %s", label)
                continue

            copy_product_file(telegram_id, message_id)
            mark_file_delivered(external_reference, progress_column)
            progress[progress_column] = True
            log.info("Arquivo entregue: %s", label)

        send_message(
            telegram_id,
            "✅ PAGAMENTO CONFIRMADO!\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "💜 VORTEX GAMES\n"
            "🎮 SEU PACOTE ESTÁ LIBERADO!\n\n"
            "📦 GTA 5 APK com Mod Menu\n"
            "🎮 Driver GPU Adreno\n"
            "🎮 Driver GPU Mali\n\n"
            "Os três arquivos foram enviados acima.\n\n"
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

        log.exception("Falha na entrega pelo Telegram")
        raise

    if ADMIN_CHAT_ID:
        try:
            send_message(
                ADMIN_CHAT_ID,
                "💰 NOVA VENDA CONFIRMADA\n"
                "━━━━━━━━━━━━━━━━━━\n\n"
                "Produto: Pacote VORTEX GAMES\n"
                "Conteúdo: APK + Adreno + Mali\n"
                "Valor: R$ 15,00\n"
                f"Cliente Telegram: {telegram_id}\n"
                f"Pagamento: {payment_id}\n"
                "Entrega: concluída"
            )
        except Exception:
            log.exception("Não foi possível notificar o administrador")


# ============================================================
# ROTAS
# ============================================================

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
        log.exc
