import os
import uuid
import hmac
import logging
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

# CONFIGURACAO
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
TELEGRAM_API = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}" if TELEGRAM_TOKEN else ""
TELEGRAM_WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
ASAAS_API_KEY = os.getenv("ASAAS_API_KEY", "").strip()
ASAAS_WEBHOOK_TOKEN = os.getenv("ASAAS_WEBHOOK_TOKEN", "").strip()
ASAAS_API_URL = os.getenv("ASAAS_API_URL", "https://api.asaas.com/v3").strip().rstrip("/")
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID", "").strip()
BASE_URL = (os.getenv("RENDER_EXTERNAL_URL") or os.getenv("BASE_URL") or "").strip().rstrip("/")
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/GTA5MobileDownloads").strip()
CHANNEL_CHAT_ID = os.getenv("CHANNEL_CHAT_ID", "@GTA5MobileDownloads").strip()
STORAGE_CHAT_ID = os.getenv("STORAGE_CHAT_ID", "-1005703342961").strip()

# IDs das mensagens no canal privado:
# 7 = GTA completo; 8 = GTA Lite; 9 = arquivo extra; 10 = vídeo.
DELIVERIES = [
    ("GTA 5 Mobile Completo", os.getenv("GTA_FULL_MESSAGE_ID", "7").strip(), "delivered_full"),
    ("GTA 5 Mobile Lite", os.getenv("GTA_LITE_MESSAGE_ID", "8").strip(), "delivered_lite"),
    ("Arquivo extra", os.getenv("EXTRA_FILE_MESSAGE_ID", "9").strip(), "delivered_extra"),
    ("Vídeo de instalação", os.getenv("INSTALL_VIDEO_MESSAGE_ID", "10").strip(), "delivered_video"),
]
PRODUCT_NAME = "Pacote GTA 5 Mobile"
PRODUCT_PRICE = Decimal("15.00")
TIMEOUT = 25


def db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL não configurada no Render.")
    return psycopg2.connect(
        DATABASE_URL, cursor_factory=RealDictCursor,
        connect_timeout=15, sslmode="require"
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
                mp_preference_id VARCHAR(120),
                mp_payment_id VARCHAR(120) UNIQUE,
                checkout_url TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                paid_at TIMESTAMPTZ,
                delivered_at TIMESTAMPTZ,
                delivered_full BOOLEAN NOT NULL DEFAULT FALSE,
                delivered_lite BOOLEAN NOT NULL DEFAULT FALSE,
                delivered_extra BOOLEAN NOT NULL DEFAULT FALSE,
                delivered_video BOOLEAN NOT NULL DEFAULT FALSE
            )
        """)
        for col in ("delivered_full", "delivered_lite", "delivered_extra", "delivered_video"):
            cur.execute(f"ALTER TABLE orders ADD COLUMN IF NOT EXISTS {col} BOOLEAN NOT NULL DEFAULT FALSE")
        cur.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS delivered_at TIMESTAMPTZ")
        cur.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS paid_at TIMESTAMPTZ")
        cur.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS mp_payment_id VARCHAR(120)")
        cur.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS mp_preference_id VARCHAR(120)")
        cur.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS checkout_url TEXT")
        cur.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS asaas_checkout_id VARCHAR(120) UNIQUE")
    log.info("Banco de dados pronto.")


def tg(method, payload=None):
    if not TELEGRAM_API:
        raise RuntimeError("TELEGRAM_TOKEN não configurado.")
    r = requests.post(f"{TELEGRAM_API}/{method}", json=payload or {}, timeout=TIMEOUT)
    data = r.json()
    if not r.ok or not data.get("ok"):
        raise RuntimeError(f"Telegram: {data.get('description', r.text)}")
    return data.get("result")


def send(chat_id, text, keyboard=None):
    body = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if keyboard:
        body["reply_markup"] = keyboard
    return tg("sendMessage", body)


def menu():
    return {"inline_keyboard": [
        [{"text": "🛒 Comprar pacote — R$ 15,00", "callback_data": "buy"}],
        [{"text": "💳 Consultar pagamento", "callback_data": "payment"}],
        [{"text": "📥 Meus downloads", "callback_data": "download"}],
        [{"text": "🆘 Atendimento", "callback_data": "support"}],
        [{"text": "📢 Nosso canal", "url": CHANNEL_URL}],
    ]}


def welcome(chat_id, name=""):
    prefix = f"Olá, {name}! 👋\n\n" if name else "Olá! 👋\n\n"
    send(chat_id, prefix +
         "Bem-vindo à VORTEX GAMES!\n\n"
         "🎮 Pacote GTA 5 Mobile — R$ 15,00\n\n"
         "Você recebe:\n"
         "• GTA 5 Mobile Completo\n"
         "• GTA 5 Mobile Lite\n"
         "• Arquivo extra\n"
         "• Vídeo de instalação\n\n"
         "Os arquivos são enviados aqui somente depois da confirmação do pagamento.",
         menu())


def asaas_headers():
    if not ASAAS_API_KEY:
        raise RuntimeError("ASAAS_API_KEY não configurada no Render.")
    return {
        "access_token": ASAAS_API_KEY,
        "Content-Type": "application/json",
        "User-Agent": "VortexGamesBot/1.0",
    }


def asaas_request(method, path, **kwargs):
    response = requests.request(
        method, f"{ASAAS_API_URL}{path}",
        headers=asaas_headers(), timeout=TIMEOUT, **kwargs
    )
    try:
        data = response.json()
    except ValueError:
        data = {}
    if not response.ok:
        # Não registrar cabeçalhos nem credenciais nos logs.
        errors = data.get("errors") or []
        detail = "; ".join(str(e.get("description", "")) for e in errors if isinstance(e, dict))
        raise RuntimeError(detail or f"Asaas retornou HTTP {response.status_code}.")
    return data


def create_payment(telegram_id, first_name="Cliente"):
    if not ASAAS_API_KEY or not BASE_URL:
        raise RuntimeError("Configure ASAAS_API_KEY e RENDER_EXTERNAL_URL no Render.")

    reference = "vortex_" + uuid.uuid4().hex
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO orders (external_reference, telegram_id, product, amount)
               VALUES (%s, %s, %s, %s)""",
            (reference, telegram_id, PRODUCT_NAME, PRODUCT_PRICE),
        )

    checkout = asaas_request("POST", "/checkouts", json={
        "billingTypes": ["PIX", "CREDIT_CARD"],
        "chargeTypes": ["DETACHED"],
        "minutesToExpire": 1440,
        "externalReference": reference,
        "callback": {
            "successUrl": f"{BASE_URL}/pagamento/sucesso",
            "cancelUrl": f"{BASE_URL}/pagamento/erro",
            "expiredUrl": f"{BASE_URL}/pagamento/pendente",
        },
        "items": [{
            "name": PRODUCT_NAME,
            "description": "GTA 5 Mobile completo, Lite, arquivo extra e vídeo de instalação.",
            "quantity": 1,
            "value": float(PRODUCT_PRICE),
        }],
    })
    checkout_id = checkout.get("id")
    checkout_url = checkout.get("link")
    if not checkout_id or not checkout_url:
        raise RuntimeError("O Asaas não retornou o identificador e o link do Checkout.")
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE orders SET asaas_checkout_id=%s, checkout_url=%s WHERE external_reference=%s",
            (str(checkout_id), checkout_url, reference),
        )
    return checkout_url, reference


def payment_status(chat_id, telegram_id):
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT external_reference, amount, status, checkout_url
               FROM orders WHERE telegram_id=%s ORDER BY created_at DESC LIMIT 1""",
            (telegram_id,)
        )
        order = cur.fetchone()
    if not order:
        send(chat_id, "Você ainda não tem pedidos. Toque em Comprar pacote.", menu())
        return
    status = "✅ APROVADO" if order["status"] == "approved" else "⏳ Aguardando pagamento"
    msg = f"💳 Pedido: {order['external_reference']}\nValor: R$ {Decimal(str(order['amount'])):.2f}\nStatus: {status}"
    keyboard = {"inline_keyboard": [[{"text": "💳 Abrir cobrança Pix", "url": order["checkout_url"]}]]} if order["status"] == "pending" and order["checkout_url"] else None
    send(chat_id, msg, keyboard)


def deliver(reference):
    if not STORAGE_CHAT_ID:
        raise RuntimeError("STORAGE_CHAT_ID não configurado.")
    missing = [label for label, mid, _ in DELIVERIES if not mid]
    if missing:
        raise RuntimeError("IDs de mensagens faltando: " + ", ".join(missing))
    with db() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM orders WHERE external_reference=%s FOR UPDATE", (reference,))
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
            cur.execute(f"UPDATE orders SET {flag}=TRUE WHERE external_reference=%s", (reference,))
        cur.execute(
            """UPDATE orders SET delivered_at=NOW()
               WHERE external_reference=%s
               AND delivered_full AND delivered_lite AND delivered_extra AND delivered_video""",
            (reference,)
        )
    send(order["telegram_id"], "✅ Pagamento aprovado! Seu pacote VORTEX GAMES foi entregue acima. Bom jogo! 🎮")


def process_asaas_checkout(checkout_data):
    checkout_id = checkout_data.get("id")
    if not checkout_id or checkout_data.get("status") != "PAID":
        return
    billing_types = checkout_data.get("billingTypes") or []
    charge_types = checkout_data.get("chargeTypes") or []
    items = checkout_data.get("items") or []
    total = sum(
        (Decimal(str(item.get("value", "0"))) * int(item.get("quantity", 0)) for item in items),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    if not any(method in billing_types for method in ("PIX", "CREDIT_CARD")) or "DETACHED" not in charge_types or total != PRODUCT_PRICE:
        log.error("Checkout Asaas com forma, modalidade ou valor divergente: %s", checkout_id)
        return

    with db() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT external_reference, telegram_id, amount, status FROM orders
               WHERE asaas_checkout_id=%s FOR UPDATE""",
            (str(checkout_id),),
        )
        order = cur.fetchone()
        if not order or Decimal(str(order["amount"])).quantize(Decimal("0.01")) != total:
            log.error("Pedido não encontrado ou valor divergente para Checkout %s", checkout_id)
            return
        cur.execute(
            """UPDATE orders SET status='approved', paid_at=COALESCE(paid_at,NOW())
               WHERE external_reference=%s AND status <> 'approved'""",
            (order["external_reference"],),
        )
    deliver(order["external_reference"])


def handle_update(update):
    if "message" in update:
        msg = update["message"]
        chat_id = (msg.get("chat") or {}).get("id")
        sender = msg.get("from") or {}
        telegram_id = sender.get("id")
        text = (msg.get("text") or "").strip()
        if not chat_id or not text:
            return
        cmd = text.split()[0].split("@")[0].lower()
        if cmd in ("/start", "/menu"):
            welcome(chat_id, sender.get("first_name", ""))
        elif cmd == "/pagamento":
            payment_status(chat_id, telegram_id)
        elif cmd in ("/minha_compra", "/download"):
            with db() as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT external_reference,status FROM orders WHERE telegram_id=%s ORDER BY created_at DESC LIMIT 1",
                    (telegram_id,)
                )
                order = cur.fetchone()
            if not order:
                send(chat_id, "Você ainda não tem uma compra registrada.")
            elif order["status"] != "approved":
                send(chat_id, "⏳ Pagamento ainda não aprovado. Os arquivos só serão liberados após a confirmação.")
            else:
                deliver(order["external_reference"])
        elif cmd == "/publicar":
            if ADMIN_CHAT_ID and str(telegram_id) == ADMIN_CHAT_ID:
                link = "https://t.me/GTAMobileDownloadsBR_bot?start=comprar"
                send(CHANNEL_CHAT_ID,
                     "🎮 VORTEX GAMES — GTA 5 MOBILE\n\nPacote completo por R$ 15,00!",
                     {"inline_keyboard": [[{"text": "🛒 Comprar agora", "url": link}]]})
                send(chat_id, "✅ Publicação enviada.")
            else:
                send(chat_id, "⛔ Comando exclusivo do administrador.")
        elif cmd == "/suporte":
            send(chat_id, "🆘 Envie sua dúvida nesta conversa para falar com o atendimento.")
        elif ADMIN_CHAT_ID and str(chat_id) != ADMIN_CHAT_ID:
            user = sender.get("username", "")
            send(ADMIN_CHAT_ID, f"🆘 Atendimento\nCliente: {sender.get('first_name','')}"
                 f" @{user}\nTelegram ID: {telegram_id}\nMensagem: {text[:3000]}")
            send(chat_id, "✅ Mensagem encaminhada ao atendimento.")
    elif "callback_query" in update:
        cb = update["callback_query"]
        tg("answerCallbackQuery", {"callback_query_id": cb["id"]})
        chat_id = (cb.get("message", {}).get("chat") or {}).get("id")
        telegram_id = (cb.get("from") or {}).get("id")
        action = cb.get("data")
        if not chat_id or not telegram_id:
            return
        if action == "buy":
            try:
                url, ref = create_payment(telegram_id, (cb.get("from") or {}).get("first_name", "Cliente"))
                message = (f"🛒 Pedido {ref} criado.\nValor: R$ 15,00\n\n"
                           "Abra o Checkout seguro do Asaas e escolha Pix ou cartão de crédito. "
                           "A entrega acontece somente depois da confirmação oficial do pagamento.")
                keyboard = {"inline_keyboard": [[{"text": "💳 Pagar R$ 15,00 — Pix ou Cartão", "url": url}]]}
                send(chat_id, message, keyboard)
            except Exception:
                log.exception("Falha ao criar pagamento")
                send(chat_id, "Não consegui gerar o pagamento. Tente novamente em alguns minutos.")
        elif action == "payment":
            payment_status(chat_id, telegram_id)
        elif action == "download":
            with db() as conn, conn.cursor() as cur:
                cur.execute("SELECT external_reference,status FROM orders WHERE telegram_id=%s ORDER BY created_at DESC LIMIT 1", (telegram_id,))
                order = cur.fetchone()
            if order and order["status"] == "approved":
                deliver(order["external_reference"])
            else:
                send(chat_id, "⏳ Não há pagamento aprovado para liberar os arquivos.")
        elif action == "support":
            send(chat_id, "🆘 Escreva sua dúvida nesta conversa.")


@app.get("/")
def home():
    return "VORTEX GAMES online", 200


@app.get("/health")
def health():
    return jsonify({"ok": True}), 200


# O Telegram atualmente chama /telegram-webhook.
# Mantemos também /webhook/telegram para compatibilidade.
@app.post("/telegram-webhook")
@app.post("/webhook/telegram")
def telegram_webhook():
    if TELEGRAM_WEBHOOK_SECRET:
        supplied = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(supplied, TELEGRAM_WEBHOOK_SECRET):
            return jsonify({"ok": False}), 403
    update = request.get_json(silent=True) or {}
    try:
        handle_update(update)
    except Exception:
        log.exception("Erro ao processar atualização do Telegram")
        return jsonify({"ok": False}), 500
    return jsonify({"ok": True})


@app.post("/webhook/asaasWebhook")
@app.post("/webhook/asaas")
def asaas_webhook():
    if not ASAAS_WEBHOOK_TOKEN:
        log.error("ASAAS_WEBHOOK_TOKEN não configurado; webhook recusado.")
        return jsonify({"ok": False}), 503
    supplied = request.headers.get("asaas-access-token", "")
    if not hmac.compare_digest(supplied, ASAAS_WEBHOOK_TOKEN):
        return jsonify({"ok": False, "error": "unauthorized"}), 401

    body = request.get_json(silent=True) or {}
    if body.get("event") != "CHECKOUT_PAID":
        return jsonify({"ok": True, "ignored": True}), 200
    checkout = body.get("checkout") or {}
    try:
        process_asaas_checkout(checkout)
    except Exception:
        log.exception("Erro ao processar notificação do Checkout Asaas")
        return jsonify({"ok": False}), 500
    return jsonify({"ok": True}), 200


@app.get("/pagamento/sucesso")
def payment_success():
    return "Pagamento recebido. A confirmação oficial será feita pelo Asaas; volte ao Telegram para receber os arquivos.", 200


@app.get("/pagamento/erro")
def payment_error():
    return "Pagamento não concluído. Volte ao Telegram e tente novamente.", 200


@app.get("/pagamento/pendente")
def payment_pending():
    return "Pagamento pendente. Os arquivos serão enviados após a aprovação.", 200


# Inicializa banco ao iniciar o serviço.
try:
    init_db()
except Exception:
    log.exception("Não foi possível inicializar o banco de dados na inicialização.")


if __name__ == "__main__":
    port = int(os.getenv("PORT", "10000"))
    app.run(host="0.0.0.0", port=port)

