import os
import time
import uuid
import hmac
import logging
import threading
from decimal import Decimal
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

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

# =========================================================
# CONFIGURACAO
# =========================================================

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
TELEGRAM_WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID", "").strip()
STORAGE_CHAT_ID = os.getenv("STORAGE_CHAT_ID", "").strip()

# No Render, RENDER_EXTERNAL_URL costuma ser preenchida automaticamente.
PUBLIC_URL = (
    os.getenv("PUBLIC_URL", "").strip()
    or os.getenv("RENDER_EXTERNAL_URL", "").strip()
).rstrip("/")

TELEGRAM_API = (
    f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"
    if TELEGRAM_TOKEN else ""
)

PAYMENT_URL = (
    "https://nubank.com.br/cobrar/dwgc/"
    "6b1b9a6e-842a-4077-8cb9-9957758ae15a"
)
CHANNEL_URL = os.getenv(
    "CHANNEL_URL", "https://t.me/GTA5MobileDownloads"
).strip()

PRODUCT_NAME = "Pacote GTA 5 Mobile"
PRODUCT_PRICE = Decimal("15.00")
PAYMENT_DELAY = 360

# Configure estes IDs nas variaveis do Render com os IDs reais
# das mensagens armazenadas no canal/grupo privado de arquivos.
DELIVERIES = [
    ("GTA 5 Mobile Completo", "GTA_FULL_MESSAGE_ID", "delivered_full", "7"),
    ("GTA 5 Mobile Lite", "GTA_LITE_MESSAGE_ID", "delivered_lite", "8"),
    ("Arquivo extra", "EXTRA_FILE_MESSAGE_ID", "delivered_extra", "9"),
    ("Vídeo de instalação", "INSTALL_VIDEO_MESSAGE_ID", "delivered_video", "10"),
]

HTTP = requests.Session()
DB_LOCK = threading.Lock()
WORKER_STARTED = False


# =========================================================
# BANCO DE DADOS
# =========================================================

def normalize_database_url(value):
    """Remove channel_binding da query string; SSL continua exigido abaixo."""
    if not value:
        return value

    try:
        parts = urlsplit(value)
        query = [
            (key, val)
            for key, val in parse_qsl(parts.query, keep_blank_values=True)
            if key.lower() != "channel_binding"
        ]
        return urlunsplit((
            parts.scheme,
            parts.netloc,
            parts.path,
            urlencode(query),
            parts.fragment,
        ))
    except Exception:
        # Se nao for uma URL parseavel, deixa o driver reportar o erro original.
        return value


def db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL não configurada.")

    return psycopg2.connect(
        normalize_database_url(DATABASE_URL),
        connect_timeout=15,
        sslmode="require",
        cursor_factory=RealDictCursor,
    )


def init_db():
    with db() as conn:
        with conn.cursor() as cur:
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
                    delivered_full BOOLEAN DEFAULT FALSE,
                    delivered_lite BOOLEAN DEFAULT FALSE,
                    delivered_extra BOOLEAN DEFAULT FALSE,
                    delivered_video BOOLEAN DEFAULT FALSE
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
                "delivered_full": "BOOLEAN DEFAULT FALSE",
                "delivered_lite": "BOOLEAN DEFAULT FALSE",
                "delivered_extra": "BOOLEAN DEFAULT FALSE",
                "delivered_video": "BOOLEAN DEFAULT FALSE",
            }

            for name, definition in columns.items():
                cur.execute(
                    f"ALTER TABLE orders ADD COLUMN IF NOT EXISTS {name} {definition}"
                )

            cur.execute("""
                CREATE TABLE IF NOT EXISTS processed_updates (
                    update_id BIGINT PRIMARY KEY,
                    processed_at TIMESTAMPTZ DEFAULT NOW()
                )
            """)

    log.info("Banco de dados pronto.")


# =========================================================
# TELEGRAM
# =========================================================

def tg(method, payload=None):
    if not TELEGRAM_API:
        raise RuntimeError("TELEGRAM_TOKEN não configurado.")

    response = HTTP.post(
        f"{TELEGRAM_API}/{method}",
        json=payload or {},
        timeout=25,
    )

    try:
        data = response.json()
    except ValueError:
        raise RuntimeError(f"Telegram retornou resposta inválida: HTTP {response.status_code}")

    if not response.ok or not data.get("ok"):
        raise RuntimeError(data.get("description", response.text))

    return data.get("result")


def send(chat_id, message, keyboard=None):
    payload = {
        "chat_id": chat_id,
        "text": message,
        "disable_web_page_preview": True,
    }
    if keyboard:
        payload["reply_markup"] = keyboard
    return tg("sendMessage", payload)


def answer_callback(callback_id, message=None):
    payload = {"callback_query_id": callback_id}
    if message:
        payload["text"] = message
    try:
        tg("answerCallbackQuery", payload)
    except Exception:
        log.exception("Erro ao responder botão.")


def menu():
    return {
        "inline_keyboard": [
            [{"text": "🛒 Comprar pacote — R$ 15,00", "callback_data": "buy"}],
            [{"text": "💳 Consultar pagamento", "callback_data": "payment"}],
            [{"text": "📥 Meus downloads", "callback_data": "download"}],
            [{"text": "🆘 Atendimento", "callback_data": "support"}],
            [{"text": "📢 Nosso canal", "url": CHANNEL_URL}],
        ]
    }


def welcome(chat_id, name=""):
    greeting = f"Olá, {name}! 👋\n\n" if name else "Olá! 👋\n\n"
    send(
        chat_id,
        greeting
        + "Bem-vindo à VORTEX GAMES!\n\n"
        + "🎮 Pacote GTA 5 Mobile — R$ 15,00\n\n"
        + "Você recebe:\n"
        + "• GTA 5 Mobile Completo\n"
        + "• GTA 5 Mobile Lite\n"
        + "• Arquivo extra\n"
        + "• Vídeo de instalação\n\n"
        + "A entrega acontece somente após a confirmação manual do pagamento.",
        menu(),
    )


# =========================================================
# PEDIDOS
# =========================================================

def create_order(telegram_id):
    reference = "vortex_" + uuid.uuid4().hex[:16]

    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO orders (
                    external_reference, telegram_id, product, amount,
                    status, payment_url, payment_prompt_at
                )
                VALUES (%s, %s, %s, %s, 'pending', %s,
                        NOW() + (%s * INTERVAL '1 second'))
            """, (
                reference, telegram_id, PRODUCT_NAME, PRODUCT_PRICE,
                PAYMENT_URL, PAYMENT_DELAY,
            ))

    return reference


def get_last_order(telegram_id):
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT *
                FROM orders
                WHERE telegram_id = %s
                ORDER BY created_at DESC, id DESC
                LIMIT 1
            """, (telegram_id,))
            return cur.fetchone()


def get_order(reference):
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM orders WHERE external_reference = %s",
                (reference,),
            )
            return cur.fetchone()


def payment_status(chat_id, telegram_id):
    order = get_last_order(telegram_id)

    if not order:
        send(chat_id, "Você ainda não possui pedidos.", menu())
        return

    status = order["status"]

    if status == "approved":
        send(chat_id, "✅ Pagamento aprovado! Use Meus downloads.", menu())
    elif status == "awaiting_proof":
        send(chat_id, "📸 Estou aguardando a foto do comprovante.", menu())
    elif status == "review":
        send(chat_id, "🔎 Seu comprovante está em análise.", menu())
    elif status == "rejected":
        send(chat_id, "❌ Seu comprovante não foi aprovado. Entre em contato com o suporte.", menu())
    else:
        send(
            chat_id,
            "⏳ Seu pedido está aguardando pagamento.\n\n"
            f"Link para pagar:\n{order['payment_url'] or PAYMENT_URL}",
            menu(),
        )


# =========================================================
# ENTREGA
# =========================================================

def deliver(reference):
    if not STORAGE_CHAT_ID:
        raise RuntimeError("STORAGE_CHAT_ID não configurado.")

    sent_any = False

    # A transacao mantem os flags consistentes. Telegram nao oferece
    # transacao atomica; se uma copia falhar, a funcao pode ser tentada novamente.
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT *
                FROM orders
                WHERE external_reference = %s
                FOR UPDATE
            """, (reference,))
            order = cur.fetchone()

            if not order or order["status"] != "approved":
                return False

            for _label, env_name, flag, default_id in DELIVERIES:
                if order[flag]:
                    continue

                raw_id = os.getenv(env_name, default_id).strip()
                if not raw_id:
                    raise RuntimeError(f"Configure {env_name} no Render.")

                tg("copyMessage", {
                    "chat_id": order["telegram_id"],
                    "from_chat_id": STORAGE_CHAT_ID,
                    "message_id": int(raw_id),
                })

                cur.execute(
                    f"UPDATE orders SET {flag} = TRUE WHERE external_reference = %s",
                    (reference,),
                )
                sent_any = True

            cur.execute("""
                UPDATE orders
                SET delivered_at = COALESCE(delivered_at, NOW())
                WHERE external_reference = %s
                  AND delivered_full = TRUE
                  AND delivered_lite = TRUE
                  AND delivered_extra = TRUE
                  AND delivered_video = TRUE
            """, (reference,))

    if sent_any:
        send(
            order["telegram_id"],
            "✅ Pagamento aprovado!\n\n"
            "Seu pacote VORTEX GAMES foi enviado acima.\n"
            "Obrigado pela compra! 🎮",
        )
    return True


# =========================================================
# ADMINISTRADOR
# =========================================================

def is_admin(user_id):
    return bool(ADMIN_CHAT_ID) and str(user_id) == ADMIN_CHAT_ID


def approve_order(reference, admin_id):
    if not is_admin(admin_id):
        return False

    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE orders
                SET status = 'approved',
                    paid_at = COALESCE(paid_at, NOW())
                WHERE external_reference = %s
                  AND status = 'review'
            """, (reference,))
            changed = cur.rowcount

    order = get_order(reference)
    if changed or (order and order["status"] == "approved"):
        return deliver(reference)
    return False


def reject_order(reference, admin_id):
    if not is_admin(admin_id):
        return False

    with db() as conn:
        with conn.cursor() as cur:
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
            "❌ Seu comprovante não foi aprovado.\nEntre em contato com o suporte.",
        )
        return True
    return False


# =========================================================
# COMPROVANTE
# =========================================================

def receive_proof(message):
    sender = message.get("from") or {}
    telegram_id = sender.get("id")
    chat_id = (message.get("chat") or {}).get("id")
    photos = message.get("photo") or []

    if not telegram_id or not chat_id or not photos:
        return

    order = get_last_order(telegram_id)
    if not order:
        send(chat_id, "⚠️ Não encontrei um pedido aguardando comprovante.")
        return

    if order["status"] == "review":
        send(chat_id, "📩 Seu comprovante já foi recebido e está em análise.")
        return

    if order["status"] != "awaiting_proof":
        send(chat_id, "⚠️ Aguarde a pergunta do bot e toque em Sim, já paguei.")
        return

    if not ADMIN_CHAT_ID:
        send(chat_id, "Erro no atendimento. Tente novamente mais tarde.")
        return

    photo_id = photos[-1]["file_id"]
    reference = order["external_reference"]

    # Atualiza primeiro para evitar que o mesmo comprovante seja processado
    # duas vezes. Se o aviso ao administrador falhar, o log permite identificar.
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE orders
                SET proof_file_id = %s, status = 'review'
                WHERE external_reference = %s
                  AND telegram_id = %s
                  AND status = 'awaiting_proof'
            """, (photo_id, reference, telegram_id))
            changed = cur.rowcount

    if not changed:
        send(chat_id, "Seu comprovante já está sendo processado.")
        return

    caption = (
        "🔔 NOVO COMPROVANTE DE PAGAMENTO\n\n"
        f"Cliente: {sender.get('first_name', 'Cliente')}\n"
        f"Telegram ID: {telegram_id}\n"
        f"Pedido: {reference}\n"
        "Valor: R$ 15,00\n\n"
        "Confira o recebimento diretamente no Nubank. "
        "A foto não confirma o pagamento."
    )
    keyboard = {
        "inline_keyboard": [
            [{"text": "✅ APROVAR E ENTREGAR", "callback_data": "approve:" + reference}],
            [{"text": "❌ REJEITAR", "callback_data": "reject:" + reference}],
        ]
    }

    try:
        tg("sendPhoto", {
            "chat_id": ADMIN_CHAT_ID,
            "photo": photo_id,
            "caption": caption,
            "reply_markup": keyboard,
        })
        send(
            chat_id,
            "📩 Comprovante recebido!\n\n"
            "Seu pagamento está em análise. "
            "Os arquivos só serão enviados depois da confirmação.",
        )
    except Exception:
        log.exception("Falha ao encaminhar comprovante ao administrador.")
        send(
            chat_id,
            "Recebi seu comprovante, mas houve uma falha ao avisar o atendimento. "
            "Tente novamente mais tarde.",
        )


# =========================================================
# LEMBRETE AUTOMATICO
# =========================================================

def process_payment_prompts():
    with db() as conn:
        with conn.cursor() as cur:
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
        reference = order["external_reference"]
        keyboard = {
            "inline_keyboard": [
                [{"text": "✅ Sim, já paguei", "callback_data": "paid_yes:" + reference}],
                [{"text": "❌ Ainda não paguei", "callback_data": "paid_no:" + reference}],
            ]
        }

        try:
            send(
                order["telegram_id"],
                "💳 Você já realizou o pagamento?\n\n"
                "Se já pagou, toque em SIM e envie uma foto do comprovante.\n"
                "Se ainda não pagou, toque em NÃO.",
                keyboard,
            )
            with db() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        UPDATE orders
                        SET prompt_sent_at = NOW()
                        WHERE external_reference = %s
                          AND prompt_sent_at IS NULL
                          AND status = 'pending'
                    """, (reference,))
        except Exception:
            log.exception("Erro ao enviar pergunta de pagamento.")


def payment_worker():
    while True:
        try:
            process_payment_prompts()
        except Exception:
            log.exception("Erro no monitor de pagamentos.")
        time.sleep(10)


# =========================================================
# CALLBACKS DOS BOTOES
# =========================================================

def handle_callback(callback):
    callback_id = callback.get("id")
    sender = callback.get("from") or {}
    telegram_id = sender.get("id")
    chat_id = (callback.get("message", {}).get("chat") or {}).get("id")
    action = callback.get("data", "")

    try:
        if not telegram_id or not chat_id:
            answer_callback(callback_id, "Não foi possível identificar a conversa.")
            return

        if action == "buy":
            reference = create_order(telegram_id)
            keyboard = {
                "inline_keyboard": [[{
                    "text": "💳 PAGAR R$ 15,00 VIA PIX",
                    "url": PAYMENT_URL,
                }]]
            }
            send(
                chat_id,
                "🛒 Pedido criado!\n\n"
                f"Pedido: {reference}\n"
                "Produto: Pacote GTA 5 Mobile\n"
                "Valor: R$ 15,00\n\n"
                "Clique abaixo para realizar o pagamento.\n\n"
                "Após seis minutos, vou perguntar se você já pagou.\n\n"
                "⚠️ A entrega depende da aprovação manual.",
                keyboard,
            )
            answer_callback(callback_id, "Pedido criado.")
            return

        if action == "payment":
            payment_status(chat_id, telegram_id)
            answer_callback(callback_id)
            return

        if action == "download":
            order = get_last_order(telegram_id)
            if order and order["status"] == "approved":
                deliver(order["external_reference"])
            else:
                send(chat_id, "⏳ Ainda não há pagamento aprovado.", menu())
            answer_callback(callback_id)
            return

        if action == "support":
            send(chat_id, "🆘 Envie sua dúvida nesta conv
