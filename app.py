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
MP_ACCESS_TOKEN = os.getenv("MP_ACCESS_TOKEN", "").strip()
MP_WEBHOOK_SECRET = os.getenv("MP_WEBHOOK_SECRET", "").strip()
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


def create_payment(telegram_id):
    if not MP_ACCESS_TOKEN or not BASE_URL:
        raise RuntimeError("Configure MP_ACCESS_TOKEN e RENDER_EXTERNAL_URL no Render.")
    reference = "vortex_" + uuid.uuid4().hex
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO orders (external_reference, telegram_id, product, amount)
               VALUES (%s, %s, %s, %s)""",
            (reference, telegram_id, PRODUCT_NAME, PRODUCT_PRICE),
        )
    preference = {
        "items": [{
            "title": PRODUCT_NAME,
            "description": "GTA completo, GTA Lite, arquivo extra e vídeo de instalação.",
            "quantity": 1, "currency_id": "BRL", "unit_price": float(PRODUCT_PRICE)
        }],
        "external_reference": reference,
        "notification_url": f"{BASE_URL}/webhook/mercadopago",
        "back_urls": {
            "success": f"{BASE_URL}/pagamento/sucesso",
            "failure": f"{BASE_URL}/pagamento/erro",
            "pending": f"{BASE_URL}/pagamento/pendente"
        },
        "auto_return": "approved",
        "metadata": {"telegram_id": str(telegram_id)}
    }
    r = requests.post(
        "https://api.mercadopago.com/checkout/preferences",
        headers={"Authorization": f"Bearer {MP_ACCESS_TOKEN}"},
        json=preference, timeout=TIMEOUT
    )
    data = r.json()
    if not r.ok or not data.get("init_point"):
        raise RuntimeError(data.get("message", "Mercado Pago não criou o pagamento."))
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE orders SET mp_preference_id=%s, checkout_url=%s WHERE external_reference=%s",
            (str(data.get("id", "")), data["init_point"], reference)
        )
    return data["init_point"], reference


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
    keyboard = {"inline_keyboard": [[{"text": "💳 Continuar pagamento", "url": order["checkout_url"]}]]} if order["status"] == "pending" and order["checkout_url"] else None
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


def process_payment(payment_id):
    if not payment_id:
        return
    r = requests.get(
        f"https://api.mercadopago.com/v1/payments/{payment_id}",
        headers={"Authorization": f"Bearer {MP_ACCESS_TOKEN}"},
        timeout=TIMEOUT
    )
    r.raise_for_status()
    payment = r.json()
    reference = payment.get("external_reference")
    if not reference:
        log.warning("Pagamento sem external_reference: %s", payment_id)
        return
    amount = Decimal(str(payment.get("transaction_amount", "0"))).quantize(Decimal("0.01"))
    if payment.get("status") != "approved":
        log.info("Pagamento %s ainda não aprovado: %s", payment_id, payment.get("status"))
        return
    if payment.get("currency_id") != "BRL" or amount != PRODUCT_PRICE:
        log.error("Valor/moeda incorretos no pagamento %s.", payment_id)
        return
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT telegram_id, amount FROM orders WHERE external_reference=%s FOR UPDATE",
            (reference,)
        )
        order = cur.fetchone()
        if not order or Decimal(str(order["amount"])).quantize(Decimal("0.01")) != amount:
            log.error("Pedido não encontrado ou valor divergente: %s", reference)
            return
        cur.execute(
            """UPDATE orders SET status='approved', paid_at=COALESCE(paid_at,NOW()),
               mp_payment_id=%s WHERE external_reference=%s""",
            (str(payment_id), reference)
        )
    deliver(reference)


def verify_mp_signature(data_id):
    if not MP_WEBHOOK_SECRET:
        log.error("MP_WEBHOOK_SECRET não configurada; webhook recusado.")
        return False
    signature = request.headers.get("x-signature", "")
    request_id = request.headers.get("x-request-id", "")
    parts = {}
    for item in signature.split(","):
        if "=" in item:
            k, v = item.strip().split("=", 1)
            parts[k.strip()] = v.strip()
    ts, received = parts.get("ts"), parts.get("v1")
    if not ts or not received or not request_id or not data_id:
        return False
    manifest = f"id:{str(data_id).lower()};request-id:{request_id};ts:{ts};"
    expected = hmac.new(MP_WEBHOOK_SECRET.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, received)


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
                url, ref = create_payment(telegram_id)
                send(chat_id, f"🛒 Pedido {ref} criado.\nValor: R$ 15,00\n\nPague pelo botão abaixo. A entrega ocorre somente após aprovação.",
                     {"inline_keyboard": [[{"text": "💳 Pagar R$ 15,00", "url": url}]]})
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


@app.post("/webhook/mercadopago")
def mercadopago_webhook():
    body = request.get_json(silent=True) or {}
    data_id = request.args.get("data.id") or request.args.get("id") or (body.get("data") or {}).get("id")
    topic = request.args.get("type") or body.get("type") or body.get("action", "")
    if not data_id:
        return jsonify({"ok": True, "ignored": True}), 200
    if not verify_mp_signature(data_id):
        return jsonify({"ok": False, "error": "invalid signature"}), 401
    if topic and "payment" not in str(topic).lower():
        return jsonify({"ok": True, "ignored": True}), 200
    try:
        process_payment(str(data_id))
    except Exception:
        log.exception("Erro ao processar notificação Mercado Pago")
        return jsonify({"ok": False}), 500
    return jsonify({"ok": True}), 200


@app.get("/pagamento/sucesso")
def payment_success():
    return "Pagamento recebido. A confirmação oficial será feita pelo Mercado Pago; volte ao Telegram para receber os arquivos.", 200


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
            
