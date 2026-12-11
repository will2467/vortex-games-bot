
import os
import time
import uuid
import hmac
import logging
import threading
from decimal import Decimal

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

# ==========================================
# CONFIGURACOES
# ==========================================

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
TELEGRAM_API = (
    f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"
    if TELEGRAM_TOKEN else ""
)

TELEGRAM_WEBHOOK_SECRET = os.getenv(
    "TELEGRAM_WEBHOOK_SECRET", ""
).strip()

ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID", "").strip()

BASE_URL = (
    os.getenv("RENDER_EXTERNAL_URL")
    or os.getenv("BASE_URL")
    or ""
).strip().rstrip("/")

PAYMENT_URL = (
    "https://nubank.com.br/cobrar/dwgc/"
    "6b1b9a6e-842a-4077-8cb9-9957758ae15a"
)

CHANNEL_URL = os.getenv(
    "CHANNEL_URL",
    "https://t.me/GTA5MobileDownloads"
).strip()

CHANNEL_CHAT_ID = os.getenv(
    "CHANNEL_CHAT_ID",
    "@GTA5MobileDownloads"
).strip()

STORAGE_CHAT_ID = os.getenv(
    "STORAGE_CHAT_ID",
    "-1005703342961"
).strip()

PRODUCT_NAME = "Pacote GTA 5 Mobile"
PRODUCT_PRICE = Decimal("15.00")

# Tempo para perguntar sobre o pagamento.
PAYMENT_DELAY = 6 * 60

TIMEOUT = 25

# IDs das mensagens armazenadas no canal privado.
DELIVERIES = [
    ("GTA 5 Mobile Completo",
     os.getenv("GTA_FULL_MESSAGE_ID", "7"),
     "delivered_full"),

    ("GTA 5 Mobile Lite",
     os.getenv("GTA_LITE_MESSAGE_ID", "8"),
     "delivered_lite"),

    ("Arquivo extra",
     os.getenv("EXTRA_FILE_MESSAGE_ID", "9"),
     "delivered_extra"),

    ("Vídeo de instalação",
     os.getenv("INSTALL_VIDEO_MESSAGE_ID", "10"),
     "delivered_video"),
]


# ==========================================
# BANCO DE DADOS
# ==========================================

def db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL não configurada.")

    return psycopg2.connect(
        DATABASE_URL,
        cursor_factory=RealDictCursor,
        connect_timeout=15,
        sslmode="require"
    )


def init_db():
    with db() as conn, conn.cursor() as cur:

        cur.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id SERIAL PRIMARY KEY,
                external_reference VARCHAR(100) UNIQUE NOT NULL,
                telegram_id BIGINT NOT NULL,
                product VARCHAR(200) NOT NULL,
                amount NUMERIC(10,2) NOT NULL,
                status VARCHAR(30) NOT NULL DEFAULT 'pending',
                payment_url TEXT,
                payment_prompt_at TIMESTAMPTZ,
                prompt_sent_at TIMESTAMPTZ,
                payment_response VARCHAR(20),
                proof_file_id TEXT,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                paid_at TIMESTAMPTZ,
                delivered_at TIMESTAMPTZ,
                delivered_full BOOLEAN NOT NULL DEFAULT FALSE,
                delivered_lite BOOLEAN NOT NULL DEFAULT FALSE,
                delivered_extra BOOLEAN NOT NULL DEFAULT FALSE,
                delivered_video BOOLEAN NOT NULL DEFAULT FALSE
            )
        """)

        columns = {
            "payment_url": "TEXT",
            "payment_prompt_at": "TIMESTAMPTZ",
            "prompt_sent_at": "TIMESTAMPTZ",
            "payment_response": "VARCHAR(20)",
            "proof_file_id": "TEXT",
            "paid_at": "TIMESTAMPTZ",
            "delivered_at": "TIMESTAMPTZ",
            "delivered_full": "BOOLEAN NOT NULL DEFAULT FALSE",
            "delivered_lite": "BOOLEAN NOT NULL DEFAULT FALSE",
            "delivered_extra": "BOOLEAN NOT NULL DEFAULT FALSE",
            "delivered_video": "BOOLEAN NOT NULL DEFAULT FALSE",
        }

        for name, definition in columns.items():
            cur.execute(
                f"ALTER TABLE orders ADD COLUMN IF NOT EXISTS "
                f"{name} {definition}"
            )

    log.info("Banco de dados pronto.")


# ==========================================
# TELEGRAM
# ==========================================

def tg(method, payload=None):
    if not TELEGRAM_API:
        raise RuntimeError("TELEGRAM_TOKEN não configurado.")

    response = requests.post(
        f"{TELEGRAM_API}/{method}",
        json=payload or {},
        timeout=TIMEOUT
    )

    data = response.json()

    if not response.ok or not data.get("ok"):
        raise RuntimeError(
            data.get("description", response.text)
        )

    return data.get("result")


def send(chat_id, message, keyboard=None):
    body = {
        "chat_id": chat_id,
        "text": message,
        "disable_web_page_preview": True
    }

    if keyboard:
        body["reply_markup"] = keyboard

    return tg("sendMessage", body)


def menu():
    return {
        "inline_keyboard": [
            [{
                "text": "🛒 Comprar pacote — R$ 15,00",
                "callback_data": "buy"
            }],
            [{
                "text": "💳 Consultar pagamento",
                "callback_data": "payment"
            }],
            [{
                "text": "📥 Meus downloads",
                "callback_data": "download"
            }],
            [{
                "text": "🆘 Atendimento",
                "callback_data": "support"
            }],
            [{
                "text": "📢 Nosso canal",
                "url": CHANNEL_URL
            }]
        ]
    }


def welcome(chat_id, name=""):
    prefix = f"Olá, {name}! 👋\n\n" if name else "Olá! 👋\n\n"

    send(
        chat_id,
        prefix +
        "Bem-vindo à VORTEX GAMES!\n\n"
        "🎮 Pacote GTA 5 Mobile — R$ 15,00\n\n"
        "Você recebe:\n"
        "• GTA 5 Mobile Completo\n"
        "• GTA 5 Mobile Lite\n"
        "• Arquivo extra\n"
        "• Vídeo de instalação\n\n"
        "A entrega acontece somente após "
        "a confirmação manual do pagamento.",
        menu()
    )


# ==========================================
# CRIAR PEDIDO
# ==========================================

def create_payment(telegram_id):
    reference = "vortex_" + uuid.uuid4().hex[:16]

    with db() as conn, conn.cursor() as cur:
        cur.execute("""
            INSERT INTO orders (
                external_reference,
                telegram_id,
                product,
                amount,
                status,
                payment_url,
                payment_prompt_at
            )
            VALUES (
                %s, %s, %s, %s, 'pending',
                %s, NOW() + INTERVAL '6 minutes'
            )
        """, (
            reference,
            telegram_id,
            PRODUCT_NAME,
            PRODUCT_PRICE,
            PAYMENT_URL
        ))

    return reference


# ==========================================
# CONSULTAR PEDIDO
# ==========================================

def get_last_order(telegram_id):
    with db() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT *
            FROM orders
            WHERE telegram_id = %s
            ORDER BY created_at DESC
            LIMIT 1
        """, (telegram_id,))

        return cur.fetchone()


def payment_status(chat_id, telegram_id):
    order = get_last_order(telegram_id)

    if not order:
        send(
            chat_id,
            "Você ainda não possui pedidos.",
            menu()
        )
        return

    status = order["status"]

    if status == "approved":
        send(chat_id, "✅ Seu pagamento foi aprovado.")
    elif status == "awaiting_proof":
        send(
            chat_id,
            "📸 Estamos aguardando seu comprovante."
        )
    elif status == "review":
        send(
            chat_id,
            "🔎 Seu comprovante está em análise."
        )
    elif status == "rejected":
        send(
            chat_id,
            "❌ O comprovante não foi aprovado. "
            "Entre em contato com o suporte."
        )
    else:
        send(
            chat_id,
            "⏳ Seu pedido está aguardando pagamento.\n\n"
            f"Link para pagar:\n{PAYMENT_URL}"
        )


# ==========================================
# ENTREGA DOS ARQUIVOS
# ==========================================

def deliver(reference):
    if not STORAGE_CHAT_ID:
        raise RuntimeError("STORAGE_CHAT_ID não configurado.")

    with db() as conn, conn.cursor() as cur:

        cur.execute("""
            SELECT *
            FROM orders
            WHERE external_reference = %s
            FOR UPDATE
        """, (reference,))

        order = cur.fetchone()

        if not order or order["status"] != "approved":
            return

        for label, message_id, flag in DELIVERIES:

            if order[flag]:
                continue

            tg("copyMessage", {
                "chat_id": order["telegram_id"],
                "from_chat_id": STORAGE_CHAT_ID,
                "message_id": int(message_id)
            })

            cur.execute(
                f"""
                UPDATE orders
                SET {flag} = TRUE
                WHERE external_reference = %s
                """,
                (reference,)
            )

        cur.execute("""
            UPDATE orders
            SET delivered_at = COALESCE(delivered_at, NOW())
            WHERE external_reference = %s
              AND delivered_full
              AND delivered_lite
              AND delivered_extra
              AND delivered_video
        """, (reference,))

    send(
        order["telegram_id"],
        "✅ Pagamento aprovado!\n\n"
        "Seu pacote VORTEX GAMES foi enviado acima.\n"
        "Obrigado pela compra! 🎮"
    )


# ==========================================
# APROVAÇÃO MANUAL
# ==========================================

def approve_order(reference, admin_id):
    if str(admin_id) != ADMIN_CHAT_ID:
        return False

    with db() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT *
            FROM orders
            WHERE external_reference = %s
            FOR UPDATE
        """, (reference,))

        order = cur.fetchone()

        if not order:
            return False

        if order["status"] == "approved":
            return True

        if order["status"] not in ("review", "awaiting_proof"):
            return False

        cur.execute("""
            UPDATE orders
            SET status = 'approved',
                paid_at = COALESCE(paid_at, NOW())
            WHERE external_reference = %s
        """, (reference,))

    deliver(reference)

    send(
        order["telegram_id"],
        "✅ Seu pagamento foi confirmado!\n"
        "Seus arquivos estão sendo enviados."
    )

    return True


def reject_order(reference, admin_id):
    if str(admin_id) != ADMIN_CHAT_ID:
        return False

    with db() as conn, conn.cursor() as cur:
        cur.execute("""
            UPDATE orders
            SET status = 'rejected'
            WHERE external_reference = %s
              AND status = 'review'
            RETURNING telegram_id
        """, (reference,))

        result = cur.fetchone()

    if result:
        send(
            result["telegram_id"],
            "❌ Seu comprovante não foi aprovado.\n"
            "Entre em contato com o suporte."
        )
        return True

    return False


# ==========================================
# PERGUNTA AUTOMATICA APOS 6 MINUTOS
# ==========================================

def process_payment_prompts():
    with db() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT external_reference, telegram_id
            FROM orders
            WHERE status = 'pending'
              AND prompt_sent_at IS NULL
              AND payment_prompt_at <= NOW()
            ORDER BY payment_prompt_at
            LIMIT 30
        """)

        orders = cur.fetchall()

    for order in orders:
        try:
            keyboard = {
                "inline_keyboard": [
                    [{
                        "text": "✅ Sim, já paguei",
                        "callback_data": (
                            "paid_yes:" + order["external_reference"]
                        )
                    }],
                    [{
                        "text": "❌ Ainda não paguei",
                        "callback_data": (
                            "paid_no:" + order["external_reference"]
                        )
                    }]
                ]
            }

            send(
                order["telegram_id"],
                "💳 Você já realizou o pagamento?\n\n"
                "Se já pagou, clique em SIM e envie "
                "uma foto do comprovante.\n\n"
                "Se ainda não pagou, clique em NÃO.",
                keyboard
            )

            with db() as conn, conn.cursor() as cur:
                cur.execute("""
                    UPDATE orders
                    SET prompt_sent_at = NOW()
                    WHERE external_reference = %s
                      AND prompt_sent_at IS NULL
                """, (order["external_reference"],))

        except Exception:
            log.exception("Erro ao enviar pergunta de pagamento.")


def payment_worker():
    while True:
        try:
            process_payment_prompts()
        except Exception:
            log.exception("Erro no monitor de pagamentos.")

        time.sleep(10)


# ==========================================
# COMPROVANTE DE PAGAMENTO
# ==========================================

def receive_proof(message):
    sender = message.get("from") or {}
    telegram_id = sender.get("id")
    chat_id = (message.get("chat") or {}).get("id")

    if not telegram_id or not message.get("photo"):
        return

    order = get_last_order(telegram_id)

    if not order or order["status"] != "awaiting_proof":
        send(
            chat_id,
            "⚠️ Não encontrei um pedido aguardando comprovante."
        )
        return

    photo_id = message["photo"][-1]["file_id"]

    with db() as conn, conn.cursor() as cur:
        cur.execute("""
            UPDATE orders
            SET proof_file_id = %s,
                status = 'review'
            WHERE external_reference = %s
              AND status = 'awaiting_proof'
        """, (photo_id, order["external_reference"]))

    if not ADMIN_CHAT_ID:
        log.error("ADMIN_CHAT_ID não configurado.")
        send(chat_id, "Erro no atendimento. Tente novamente mais tarde.")
        return

    caption = (
        "🔔 NOVO COMPROVANTE DE PAGAMENTO\n\n"
        f"Cliente: {sender.get('first_name', 'Cliente')}\n"
        f"Telegram ID: {telegram_id}\n"
        f"Pedido: {order['external_reference']}\n"
        "Valor: R$ 15,00\n\n"
        "Confira o recebimento diretamente no Nubank."
    )

    keyboard = {
        "inline_keyboard": [
            [{
                "text": "✅ APROVAR E ENTREGAR",
                "callback_data": (
                    "approve:" + order["external_reference"]
                )
            }],
            [{
                "text": "❌ REJEITAR",
                "callback_data": (
                    "reject:" + order["external_reference"]
                )
            }]
        ]
    }

    tg("sendPhoto", {
        "chat_id": ADMIN_CHAT_ID,
        "photo": photo_id,
        "caption": caption,
        "reply_markup": keyboard
    })

    send(
        chat_id,
        "📩 Comprovante recebido!\n\n"
        "Seu pagamento está em análise. "
        "Assim que for confirmado, os arquivos serão enviados."
    )


# ==========================================
# PROCESSAMENTO DAS MENSAGENS
# ==========================================

def handle_update(update):

    if "message" in update:
        msg = update["message"]

        sender = msg.get("from") or {}
        telegram_id = sender.get("id")
        chat_id = (msg.get("chat") or {}).get("id")

        if not chat_id:
            return

        if msg.get("photo"):
            receive_proof(msg)
            return

        text = (msg.get("text") or "").strip()

        if not text:
            return

        cmd = text.split()[0].split("@")[0].lower()

        if cmd in ("/start", "/menu"):
            welcome(chat_id, sender.get("first_name", ""))

        elif cmd == "/pagamento":
            payment_status(chat_id, telegram_id)

        elif cmd in ("/minha_compra", "/download"):
            order = get_last_order(telegram_id)

            if not order:
                send(chat_id, "Você ainda não tem compras.")
            elif order["status"] == "approved":
                deliver(order["external_reference"])
            else:
                send(
                    chat_id,
                    "⏳ Sua compra ainda não foi aprovada. "
                    "Aguarde a confirmação."
                )

        elif cmd == "/aprovar":
            if not ADMIN_CHAT_ID or str(telegram_id) != ADMIN_CHAT_ID:
                send(chat_id, "⛔ Comando exclusivo do administrador.")
                return

            parts = text.split(maxsplit=1)

            if len(parts) != 2:
                send(chat_id, "Use: /aprovar ID_DO_PEDIDO")
                return

            if approve_order(parts[1].strip(), telegram_id):
                send(chat_id, "✅ Pedido aprovado e entrega processada.")
            else:
                send(chat_id, "❌ Pedido não encontrado ou não está aguardando análise.")

        elif cmd == "/suporte":
            send(chat_id, "🆘 Envie sua dúvida nesta conversa.")

        elif ADMIN_CHAT_ID and str(chat_id) != ADMIN_CHAT_ID:
            send(
                ADMIN_CHAT_ID,
                f"🆘 ATENDIMENTO\n"
                f"Cliente: {sender.get('first_name', '')}\n"
                f"Telegram ID: {telegram_id}\n"
                f"Mensagem: {text[:3000]}"
            )
            send(chat_id, "✅ Mensagem encaminhada ao atendimento.")

    elif "callback_query" in update:
        cb = update["callback_query"]

        tg("answerCallbackQuery", {
            "callback_query_id": cb["id"]
        })

        sender = cb.get("from") or {}
        telegram_id = sender.get("id")
        chat_id = (
            cb.get("message", {}).get("chat") or {}
        ).get("id")

        action = cb.get("data", "")

        if not chat_id or not telegram_id:
            return

        if action == "buy":
            try:
                reference = create_payment(telegram_id)

                keyboard = {
                    "inline_keyboard": [[{
                        "text": "💳 PAGAR R$ 15,00 VIA PIX",
                        "url": PAYMENT_URL
                    }]]
                }

                send(
                    chat_id,
                    f"🛒 Pedido criado!\n\n"
                    f"Pedido: {reference}\n"
                    "Produto: Pacote GTA 5 Mobile\n"
                    "Valor: R$ 15,00\n\n"
                    "Clique abaixo para realizar o pagamento.\n\n"
                    "Após pagar, aguarde a pergunta automática "
                    "do bot para enviar o comprovante.\n\n"
                    "⚠️ O envio do comprovante não libera "
                    "automaticamente os arquivos.",
                    keyboard
                )

            except Exception:
                log.exception("Erro ao criar pedido.")
                send(chat_id, "Não foi possível criar seu pedido.")

        elif action == "payment":
            payment_status(chat_id, telegram_id)

        elif action == "download":
            order = get_last_order(telegram_id)

            if order and order["status"] == "approved":
                deliver(order["external_reference"])
            else:
                send(chat_id, "⏳ Não há pagamento aprovado.")

        elif action == "support":
            send(chat
