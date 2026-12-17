import os
import secrets
import re
import json
import base64
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta, datetime
from zoneinfo import ZoneInfo
import unicodedata
from functools import wraps
from io import BytesIO, StringIO
import csv
from decimal import Decimal, InvalidOperation
import urllib.request
import urllib.parse
import urllib.error
import time
import logging

from flask import (
    Flask, render_template, request, redirect, url_for, session,
    flash, send_file, abort, g
)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.exceptions import HTTPException
from pywebpush import webpush, WebPushException
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.exceptions import InvalidSignature
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired

import psycopg
from psycopg.rows import dict_row

app = Flask(__name__)
_secret_key = os.environ.get("SECRET_KEY")
if not _secret_key:
    # Fallback estável para evitar derrubar a função na Vercel quando SECRET_KEY
    # ainda não foi configurada. DATABASE_URL é privada e estável por ambiente.
    _seed = os.environ.get("DATABASE_URL")
    if _seed:
        _secret_key = hashlib.sha256(("iron-session-v56|" + _seed).encode("utf-8")).hexdigest()
    else:
        _secret_key = secrets.token_urlsafe(48)
app.secret_key = _secret_key
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
app.config.update(
    # Novo nome elimina colisões com cookies antigos/corrompidos de versões anteriores.
    SESSION_COOKIE_NAME="iron_session_v41",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.environ.get("VERCEL")),
    SESSION_COOKIE_PATH="/",
    PERMANENT_SESSION_LIFETIME=timedelta(days=90),
    SESSION_REFRESH_EACH_REQUEST=True,
)

DATABASE_URL = os.environ.get("DATABASE_URL")
ALLOWED_MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif"}

TRADE_PRODUCTS = {'AK-103': {'CPF': 100000, 'CNPJ': 61000}, 'TAR-21': {'CPF': 130000, 'CNPJ': 85000}, 'QBZ-95': {'CPF': 160000, 'CNPJ': 110000}, 'M4A4': {'CPF': 200000, 'CNPJ': 140000}, 'M32': {'CPF': 360000, 'CNPJ': 290000}, 'TEC-9': {'CPF': 55000, 'CNPJ': 38000}, 'C4': {'CPF': 50000, 'CNPJ': 35000}}

LEGACY_PERSONAL_GOAL_CATALOG = [
    {"key": "plastico", "title": "Plástico", "icon": "🧴", "image": "materials/plastico.webp", "unit": "un"},
    {"key": "borracha", "title": "Borracha", "icon": "🛞", "image": "materials/borracha.webp", "unit": "un"},
    {"key": "vidro", "title": "Vidro", "icon": "🪟", "image": "materials/vidro.webp", "unit": "un"},
    {"key": "cobre", "title": "Cobre", "icon": "🔶", "image": "materials/cobre.webp", "unit": "un"},
    {"key": "aluminio", "title": "Alumínio", "icon": "🥫", "image": "materials/aluminio.webp", "unit": "un"},
    {"key": "chapa_metal", "title": "Chapa de Metal", "icon": "🔩", "image": "materials/chapa_metal.webp", "unit": "un"},
    {"key": "placa_transito", "title": "Placa de Trânsito", "icon": "🚸", "image": "materials/placa_transito.webp", "unit": "un"},
    {"key": "lona", "title": "Lona", "icon": "🧵", "image": "materials/lona.webp", "unit": "un"},
    {"key": "dinheiro", "title": "Dinheiro Sujo ou Limpo", "icon": "💵", "image": "materials/dinheiro.webp", "unit": "un"},
]

PERSONAL_GOAL_CATALOG = [{'key': 'explosivo', 'title': 'Explosivo', 'icon': '📦', 'image': 'materials/explosivo.webp', 'unit': 'un'}, {'key': 'sucata_metal', 'title': 'Sucata de Metal', 'icon': '📦', 'image': 'materials/sucata_metal.webp', 'unit': 'un'}, {'key': 'pecas_arma', 'title': 'Peças de Arma', 'icon': '📦', 'image': 'materials/pecas_arma.webp', 'unit': 'un'}, {'key': 'corpo_fuzil', 'title': 'Corpo de Fuzil', 'icon': '📦', 'image': 'materials/corpo_fuzil.webp', 'unit': 'un'}, {'key': 'corpo_pistola', 'title': 'Corpo de Pistola', 'icon': '📦', 'image': 'materials/corpo_pistola.webp', 'unit': 'un'}, {'key': 'corpo_sub', 'title': 'Corpo de Sub', 'icon': '📦', 'image': 'materials/corpo_sub.webp', 'unit': 'un'}, {'key': 'dinheiro_limpo', 'title': 'Dinheiro Limpo', 'icon': '💵', 'image': 'materials/dinheiro.webp', 'unit': 'un'}, {'key': 'dinheiro_sujo', 'title': 'Dinheiro Sujo', 'icon': '💵', 'image': 'materials/dinheiro.webp', 'unit': 'un'}]

def get_conn():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL não encontrada. Conecte o Neon ao projeto na Vercel.")
    conn = psycopg.connect(
        DATABASE_URL,
        row_factory=dict_row,
        connect_timeout=10,
        application_name="iron-web",
    )
    # Neon pooled connections reject statement_timeout/lock_timeout in the
    # PostgreSQL startup packet. Configure them only after connecting.
    # Uma ida ao Neon, mantendo os limites originais e a compatibilidade pooler.
    with conn.cursor() as cur:
        cur.execute("""
            SELECT set_config('statement_timeout', '20s', false),
                   set_config('lock_timeout', '5s', false),
                   set_config('idle_in_transaction_session_timeout', '30s', false)
        """)
    return conn

def goal_credit_key(title):
    """Chave estável para transportar crédito entre metas com o mesmo nome."""
    return re.sub(r"\s+", " ", (title or "").strip().lower())

def init_db():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id BIGSERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    email TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user','manager','investigator','admin')),
                    active BOOLEAN NOT NULL DEFAULT TRUE,
                    approved BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            cur.execute("""
                ALTER TABLE users
                ADD COLUMN IF NOT EXISTS approved BOOLEAN NOT NULL DEFAULT FALSE
            """)
            cur.execute("""CREATE TABLE IF NOT EXISTS global_goal (
                id INTEGER PRIMARY KEY CHECK(id=1), balance NUMERIC(24,2) NOT NULL CHECK(balance>=0),
                accrued_date DATE NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
            cur.execute("ALTER TABLE global_goal ADD COLUMN IF NOT EXISTS collected NUMERIC(24,2)")
            cur.execute("""CREATE TABLE IF NOT EXISTS global_goal_history (
                id BIGSERIAL PRIMARY KEY, actor TEXT NOT NULL, old_balance NUMERIC(24,2) NOT NULL,
                new_balance NUMERIC(24,2) NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS discord_user_id TEXT")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS discord_channel_id TEXT")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS discord_linked_at TIMESTAMPTZ")
            cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_discord_id ON users(discord_user_id) WHERE discord_user_id IS NOT NULL")

            cur.execute("""
                CREATE TABLE IF NOT EXISTS member_notifications (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    title TEXT NOT NULL,
                    message TEXT NOT NULL,
                    link TEXT,
                    notification_key TEXT,
                    read_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS ux_member_notifications_user_key
                ON member_notifications(user_id, notification_key)
                WHERE notification_key IS NOT NULL
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS ix_member_notifications_user_unread
                ON member_notifications(user_id, read_at, created_at DESC)
            """)
            # V6: coluna opcional de categoria. A central também funciona em bancos
            # antigos porque a classificação pode ser inferida pelo título.
            cur.execute("ALTER TABLE member_notifications ADD COLUMN IF NOT EXISTS category TEXT DEFAULT 'hierarchy'")
            cur.execute("UPDATE member_notifications SET category='hierarchy' WHERE category IS NULL")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS admin_audit_log (
                    id BIGSERIAL PRIMARY KEY,
                    actor_id BIGINT REFERENCES users(id) ON DELETE SET NULL,
                    actor_name TEXT,
                    action TEXT NOT NULL,
                    method TEXT NOT NULL,
                    path TEXT NOT NULL,
                    details TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS ix_admin_audit_created ON admin_audit_log(created_at DESC)")
            cur.execute("""CREATE TABLE IF NOT EXISTS finance_entries (
                id BIGSERIAL PRIMARY KEY,
                category TEXT NOT NULL CHECK (category IN ('caixa','reserva','leilao')),
                direction TEXT NOT NULL CHECK (direction IN ('entrada','saida')),
                clean_amount NUMERIC(16,2) NOT NULL DEFAULT 0 CHECK(clean_amount >= 0),
                dirty_amount NUMERIC(16,2) NOT NULL DEFAULT 0 CHECK(dirty_amount >= 0),
                notes TEXT NOT NULL DEFAULT '',
                author_id BIGINT REFERENCES users(id) ON DELETE SET NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                voided_at TIMESTAMPTZ,
                voided_by BIGINT REFERENCES users(id) ON DELETE SET NULL
            )""")
            cur.execute("""CREATE TABLE IF NOT EXISTS finance_receipts (
                id BIGSERIAL PRIMARY KEY,
                entry_id BIGINT NOT NULL REFERENCES finance_entries(id) ON DELETE CASCADE,
                money_type TEXT NOT NULL CHECK(money_type IN ('limpo','sujo')),
                image_data BYTEA NOT NULL,
                mime TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )""")
            cur.execute("""CREATE TABLE IF NOT EXISTS investigative_folders (id BIGSERIAL PRIMARY KEY, title TEXT NOT NULL, created_by BIGINT REFERENCES users(id) ON DELETE SET NULL, created_at TIMESTAMPTZ DEFAULT NOW())""")
            cur.execute("""CREATE TABLE IF NOT EXISTS investigative_entries (id BIGSERIAL PRIMARY KEY, folder_id BIGINT NOT NULL REFERENCES investigative_folders(id) ON DELETE CASCADE, author_id BIGINT REFERENCES users(id) ON DELETE SET NULL, body TEXT, image_data BYTEA, image_mime TEXT, created_at TIMESTAMPTZ DEFAULT NOW())""")
            cur.execute("ALTER TABLE investigative_folders ADD COLUMN IF NOT EXISTS cover_data BYTEA")
            cur.execute("ALTER TABLE investigative_folders ADD COLUMN IF NOT EXISTS cover_mime TEXT")
            cur.execute("ALTER TABLE investigative_entries ADD COLUMN IF NOT EXISTS title TEXT")
            cur.execute("ALTER TABLE investigative_entries ADD COLUMN IF NOT EXISTS section TEXT NOT NULL DEFAULT 'GERAL'")
            cur.execute("ALTER TABLE investigative_entries ADD COLUMN IF NOT EXISTS danger_level TEXT")
            cur.execute("ALTER TABLE investigative_entries ADD COLUMN IF NOT EXISTS vehicle_plate TEXT")
            cur.execute("CREATE INDEX IF NOT EXISTS ix_invest_entries_folder_section_date ON investigative_entries(folder_id,section,created_at DESC)")

            cur.execute("""CREATE TABLE IF NOT EXISTS investigative_attachments (
                id BIGSERIAL PRIMARY KEY,
                entry_id BIGINT NOT NULL REFERENCES investigative_entries(id) ON DELETE CASCADE,
                image_data BYTEA NOT NULL,
                image_mime TEXT NOT NULL
            )""")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS push_subscriptions (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    endpoint TEXT NOT NULL UNIQUE,
                    p256dh TEXT NOT NULL,
                    auth TEXT NOT NULL,
                    user_agent TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS ix_push_subscriptions_user
                ON push_subscriptions(user_id)
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS remembered_devices (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    token_hash TEXT NOT NULL UNIQUE,
                    user_agent TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    last_used_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    expires_at TIMESTAMPTZ NOT NULL
                )
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS ix_remembered_devices_user
                ON remembered_devices(user_id)
            """)
            cur.execute("""
                DELETE FROM remembered_devices
                WHERE expires_at < NOW()
            """)
            # Bancos antigos possuem CHECK apenas para user/admin.
            cur.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check")
            cur.execute("""
                ALTER TABLE users
                ADD CONSTRAINT users_role_check
                CHECK(role IN ('user','manager','investigator','admin'))
            """)
            cur.execute("UPDATE users SET approved=TRUE WHERE role IN ('admin','manager')")

            cur.execute("""
                CREATE TABLE IF NOT EXISTS cycles (
                    id BIGSERIAL PRIMARY KEY,
                    title TEXT NOT NULL,
                    start_date DATE NOT NULL,
                    end_date DATE NOT NULL,
                    active BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            # Uma mensagem persistente por membro e ciclo; permite editar o embed no Discord.
            cur.execute("""
                CREATE TABLE IF NOT EXISTS discord_goal_panels (
                    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    cycle_id BIGINT NOT NULL REFERENCES cycles(id) ON DELETE CASCADE,
                    channel_id TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (user_id, cycle_id)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS goals (
                    id BIGSERIAL PRIMARY KEY,
                    cycle_id BIGINT NOT NULL REFERENCES cycles(id) ON DELETE CASCADE,
                    title TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'GERAL',
                    target NUMERIC(14,2) NOT NULL,
                    unit TEXT NOT NULL DEFAULT 'un',
                    icon TEXT DEFAULT '📦',
                    sort_order INTEGER NOT NULL DEFAULT 0
                )
            """)
            cur.execute("ALTER TABLE goals ADD COLUMN IF NOT EXISTS user_id BIGINT REFERENCES users(id) ON DELETE CASCADE")
            cur.execute("ALTER TABLE goals ADD COLUMN IF NOT EXISTS credit_applied NUMERIC(14,2) NOT NULL DEFAULT 0")
            cur.execute("ALTER TABLE goals ADD COLUMN IF NOT EXISTS closed BOOLEAN NOT NULL DEFAULT FALSE")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS member_goal_credits (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    goal_key TEXT NOT NULL,
                    goal_title TEXT NOT NULL,
                    unit TEXT NOT NULL DEFAULT 'un',
                    balance NUMERIC(14,2) NOT NULL DEFAULT 0,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE(user_id, goal_key, unit)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS goal_closures (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    cycle_id BIGINT NOT NULL REFERENCES cycles(id) ON DELETE CASCADE,
                    goal_id BIGINT NOT NULL UNIQUE REFERENCES goals(id) ON DELETE CASCADE,
                    goal_title TEXT NOT NULL,
                    unit TEXT NOT NULL DEFAULT 'un',
                    target NUMERIC(14,2) NOT NULL DEFAULT 0,
                    credit_applied NUMERIC(14,2) NOT NULL DEFAULT 0,
                    required_target NUMERIC(14,2) NOT NULL DEFAULT 0,
                    approved NUMERIC(14,2) NOT NULL DEFAULT 0,
                    surplus NUMERIC(14,2) NOT NULL DEFAULT 0,
                    shortfall NUMERIC(14,2) NOT NULL DEFAULT 0,
                    carried_balance NUMERIC(14,2) NOT NULL DEFAULT 0,
                    applied_to_goal_id BIGINT REFERENCES goals(id) ON DELETE SET NULL,
                    consumed_at TIMESTAMPTZ,
                    closed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    closed_by BIGINT REFERENCES users(id)
                )
            """)
            # Migrações idempotentes: garantem as colunas mesmo se a tabela
            # tiver sido criada parcialmente por uma implantação anterior.
            cur.execute("ALTER TABLE member_goal_credits ADD COLUMN IF NOT EXISTS goal_key TEXT")
            cur.execute("ALTER TABLE member_goal_credits ADD COLUMN IF NOT EXISTS goal_title TEXT")
            cur.execute("ALTER TABLE member_goal_credits ADD COLUMN IF NOT EXISTS unit TEXT NOT NULL DEFAULT 'un'")
            cur.execute("ALTER TABLE member_goal_credits ADD COLUMN IF NOT EXISTS balance NUMERIC(14,2) NOT NULL DEFAULT 0")
            cur.execute("ALTER TABLE member_goal_credits ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()")
            cur.execute("ALTER TABLE goal_closures ADD COLUMN IF NOT EXISTS credit_applied NUMERIC(14,2) NOT NULL DEFAULT 0")
            cur.execute("ALTER TABLE goal_closures ADD COLUMN IF NOT EXISTS required_target NUMERIC(14,2) NOT NULL DEFAULT 0")
            cur.execute("ALTER TABLE goal_closures ADD COLUMN IF NOT EXISTS approved NUMERIC(14,2) NOT NULL DEFAULT 0")
            cur.execute("ALTER TABLE goal_closures ADD COLUMN IF NOT EXISTS surplus NUMERIC(14,2) NOT NULL DEFAULT 0")
            cur.execute("ALTER TABLE goal_closures ADD COLUMN IF NOT EXISTS shortfall NUMERIC(14,2) NOT NULL DEFAULT 0")
            cur.execute("ALTER TABLE goal_closures ADD COLUMN IF NOT EXISTS carried_balance NUMERIC(14,2) NOT NULL DEFAULT 0")
            cur.execute("ALTER TABLE goal_closures ADD COLUMN IF NOT EXISTS applied_to_goal_id BIGINT REFERENCES goals(id) ON DELETE SET NULL")
            cur.execute("ALTER TABLE goal_closures ADD COLUMN IF NOT EXISTS consumed_at TIMESTAMPTZ")
            cur.execute("ALTER TABLE goal_closures ADD COLUMN IF NOT EXISTS closed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()")
            cur.execute("ALTER TABLE goal_closures ADD COLUMN IF NOT EXISTS closed_by BIGINT REFERENCES users(id)")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS profile_image BYTEA")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS profile_image_mime TEXT")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS submissions (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    goal_id BIGINT NOT NULL REFERENCES goals(id) ON DELETE CASCADE,
                    amount NUMERIC(14,2) NOT NULL,
                    note TEXT,
                    image_data BYTEA,
                    image_mime TEXT,
                    image_name TEXT,
                    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
                    admin_note TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    reviewed_at TIMESTAMPTZ,
                    reviewed_by BIGINT REFERENCES users(id)
                )
            """)
            cur.execute("ALTER TABLE submissions ADD COLUMN IF NOT EXISTS image2_data BYTEA")
            cur.execute("ALTER TABLE submissions ADD COLUMN IF NOT EXISTS image2_mime TEXT")
            cur.execute("ALTER TABLE submissions ADD COLUMN IF NOT EXISTS image2_name TEXT")
            cur.execute("ALTER TABLE submissions ADD COLUMN IF NOT EXISTS image3_data BYTEA")
            cur.execute("ALTER TABLE submissions ADD COLUMN IF NOT EXISTS image3_mime TEXT")
            cur.execute("ALTER TABLE submissions ADD COLUMN IF NOT EXISTS image3_name TEXT")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS delivery_batches (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    cycle_id BIGINT NOT NULL REFERENCES cycles(id) ON DELETE CASCADE,
                    note TEXT,
                    image_data BYTEA,
                    image_mime TEXT,
                    image_name TEXT,
                    image2_data BYTEA,
                    image2_mime TEXT,
                    image2_name TEXT,
                    image3_data BYTEA,
                    image3_mime TEXT,
                    image3_name TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            cur.execute("ALTER TABLE submissions ADD COLUMN IF NOT EXISTS batch_id BIGINT REFERENCES delivery_batches(id) ON DELETE SET NULL")
            # Analise de IA por lote: uma analise atende a todos os materiais do envio.
            cur.execute("ALTER TABLE delivery_batches ADD COLUMN IF NOT EXISTS ai_status TEXT DEFAULT 'not_analyzed'")
            cur.execute("ALTER TABLE delivery_batches ADD COLUMN IF NOT EXISTS ai_result JSONB")
            cur.execute("ALTER TABLE delivery_batches ADD COLUMN IF NOT EXISTS ai_analyzed_at TIMESTAMPTZ")

            # Compras & Vendas — módulo administrativo nativo.
            cur.execute("""
                CREATE TABLE IF NOT EXISTS trade_records (
                    id BIGSERIAL PRIMARY KEY,
                    record_type TEXT NOT NULL CHECK(record_type IN ('sale','purchase')),
                    seller TEXT,
                    supplier TEXT,
                    responsible TEXT NOT NULL,
                    buyer TEXT NOT NULL,
                    contact TEXT,
                    document_type TEXT,
                    document TEXT,
                    product TEXT NOT NULL,
                    price_type TEXT,
                    unit_price NUMERIC(14,2),
                    markup_percent NUMERIC(5,2) NOT NULL DEFAULT 0,
                    quantity NUMERIC(14,2) NOT NULL CHECK(quantity > 0),
                    total NUMERIC(14,2) NOT NULL CHECK(total >= 0),
                    record_date DATE NOT NULL,
                    delivery_status TEXT CHECK(delivery_status IN ('delivered','scheduled')),
                    delivery_date DATE,
                    notes TEXT,
                    created_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            cur.execute("ALTER TABLE trade_records ADD COLUMN IF NOT EXISTS family TEXT")
            cur.execute("ALTER TABLE trade_records ADD COLUMN IF NOT EXISTS price_type TEXT")
            cur.execute("ALTER TABLE trade_records ADD COLUMN IF NOT EXISTS unit_price NUMERIC(14,2)")
            cur.execute("ALTER TABLE trade_records ADD COLUMN IF NOT EXISTS markup_percent NUMERIC(5,2) NOT NULL DEFAULT 0")
            cur.execute("ALTER TABLE trade_records ADD COLUMN IF NOT EXISTS discord_message_id TEXT")
            cur.execute("ALTER TABLE trade_records ADD COLUMN IF NOT EXISTS discord_channel_id TEXT")
            cur.execute("ALTER TABLE trade_records ADD COLUMN IF NOT EXISTS discord_previous_channel_id TEXT")
            cur.execute("ALTER TABLE trade_records ADD COLUMN IF NOT EXISTS discord_previous_message_id TEXT")
            cur.execute("ALTER TABLE trade_records ADD COLUMN IF NOT EXISTS delivered_at DATE")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_trade_records_date ON trade_records(record_date DESC)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_trade_records_type ON trade_records(record_type)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_trade_records_delivery ON trade_records(delivery_status, delivery_date)")

            # Índices V55: aceleram dashboards, metas, histórico e fila de aprovação.
            cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_email_lower ON users(LOWER(email))")
            cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_cycles_single_active ON cycles(active) WHERE active=TRUE")
            cur.execute("CREATE INDEX IF NOT EXISTS ix_goals_cycle_user_order ON goals(cycle_id, user_id, sort_order, id)")
            cur.execute("CREATE INDEX IF NOT EXISTS ix_submissions_user_goal_status ON submissions(user_id, goal_id, status)")
            cur.execute("CREATE INDEX IF NOT EXISTS ix_submissions_status_created ON submissions(status, created_at DESC)")
            cur.execute("CREATE INDEX IF NOT EXISTS ix_submissions_batch ON submissions(batch_id) WHERE batch_id IS NOT NULL")
            cur.execute("CREATE INDEX IF NOT EXISTS ix_delivery_batches_user_cycle ON delivery_batches(user_id, cycle_id, created_at DESC)")
            cur.execute("CREATE INDEX IF NOT EXISTS ix_goal_closures_user_cycle ON goal_closures(user_id, cycle_id, closed_at DESC)")
            cur.execute("CREATE INDEX IF NOT EXISTS ix_goal_credits_user_balance ON member_goal_credits(user_id) WHERE balance <> 0")
            admin_email = os.environ.get("ADMIN_EMAIL")
            admin_password = os.environ.get("ADMIN_PASSWORD")

            # Se ADMIN_EMAIL e ADMIN_PASSWORD estiverem configurados na Vercel,
            # garante que essas credenciais sejam sempre o administrador válido.
            if admin_email and admin_password:
                cur.execute("""
                    INSERT INTO users (name,email,password_hash,role,active,approved)
                    VALUES (%s,%s,%s,'admin',TRUE,TRUE)
                    ON CONFLICT (email) DO UPDATE SET
                        password_hash=EXCLUDED.password_hash,
                        role='admin',
                        active=TRUE,
                        approved=TRUE
                """, (
                    "Administrador",
                    admin_email.strip().lower(),
                    generate_password_hash(admin_password)
                ))
            else:
                # Fallback apenas para ambiente de teste/local.
                cur.execute("SELECT 1 FROM users WHERE role='admin' LIMIT 1")
                if cur.fetchone() is None:
                    cur.execute("""
                        INSERT INTO users (name,email,password_hash,role,active,approved)
                        VALUES (%s,%s,%s,'admin',TRUE,TRUE)
                        ON CONFLICT (email) DO NOTHING
                    """, (
                        "Administrador",
                        "admin@iron.local",
                        generate_password_hash("admin123")
                    ))
        conn.commit()

init_db()

@app.errorhandler(413)
def request_too_large(_error):
    flash(
        "As fotos chegaram grandes demais ao servidor. Volte em Nova entrega, escolha as fotos novamente e aguarde a otimização terminar antes de enviar.",
        "danger"
    )
    return redirect(request.referrer or url_for("submit"))

def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _derive_vapid_public_key(private_key):
    """Chave pública P-256 uncompressed (65 bytes), Base64URL sem padding."""
    public_numbers = private_key.public_key().public_numbers()
    public_bytes = (
        b"\x04"
        + public_numbers.x.to_bytes(32, "big")
        + public_numbers.y.to_bytes(32, "big")
    )
    return _b64url(public_bytes)


def _derive_vapid_private_raw(private_key):
    """Scalar privado P-256 de 32 bytes no formato aceito pelo py-vapid."""
    private_value = private_key.private_numbers().private_value
    return _b64url(private_value.to_bytes(32, "big"))


def get_or_create_vapid_keys():
    """Mantém um único par VAPID no Neon e retorna chave privada RAW + pública.

    O pywebpush aceita um caminho PEM ou uma string DER/RAW Base64URL.
    Versões anteriores entregavam o CONTEÚDO PEM diretamente como string;
    o py-vapid tentava interpretá-lo como DER Base64URL e o envio falhava.
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT key, value
                FROM app_settings
                WHERE key IN ('vapid_private_pem','vapid_public_key')
            """)
            existing = {row["key"]: row["value"] for row in cur.fetchall()}

            private_pem = existing.get("vapid_private_pem")
            private_key = None
            if private_pem:
                try:
                    private_key = serialization.load_pem_private_key(
                        private_pem.encode("utf-8"), password=None
                    )
                except Exception:
                    app.logger.warning("Chave VAPID antiga inválida; regenerando.")

            if private_key is None:
                private_key = ec.generate_private_key(ec.SECP256R1())
                private_pem = private_key.private_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PrivateFormat.PKCS8,
                    encryption_algorithm=serialization.NoEncryption(),
                ).decode("utf-8")

            public_key = _derive_vapid_public_key(private_key)
            private_raw = _derive_vapid_private_raw(private_key)

            cur.execute("""
                INSERT INTO app_settings(key,value,updated_at)
                VALUES ('vapid_private_pem',%s,NOW())
                ON CONFLICT(key)
                DO UPDATE SET value=EXCLUDED.value, updated_at=NOW()
            """, (private_pem,))
            cur.execute("""
                INSERT INTO app_settings(key,value,updated_at)
                VALUES ('vapid_public_key',%s,NOW())
                ON CONFLICT(key)
                DO UPDATE SET value=EXCLUDED.value, updated_at=NOW()
            """, (public_key,))
        conn.commit()

    return private_raw, public_key

def _push_payload(title, message, link=None):
    return json.dumps({
        "title": title,
        "body": message,
        "url": link or "/dashboard",
        "icon": "/static/icons/icon-192.png",
        "badge": "/static/icons/favicon-32.png",
        "tag": "iron-meta",
    }, ensure_ascii=False)


def _send_one_push(subscription, payload, private_key):
    try:
        webpush(
            subscription_info={
                "endpoint": subscription["endpoint"],
                "keys": {
                    "p256dh": subscription["p256dh"],
                    "auth": subscription["auth"],
                },
            },
            data=payload,
            vapid_private_key=private_key,
            vapid_claims={"sub": "mailto:admin@example.org"},
            ttl=3600,
            timeout=8,
        )
        return subscription["endpoint"], True
    except WebPushException as exc:
        status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
        body = getattr(getattr(exc, "response", None), "text", None)
        app.logger.warning("Web Push recusado: status=%s body=%s", status, body)
        # 404/410 = inscrição expirada/removida pelo navegador.
        return subscription["endpoint"], False if status in {404, 410} else None
    except Exception:
        app.logger.exception("Falha inesperada ao enviar Web Push")
        return subscription["endpoint"], None


def send_push_to_subscriptions(subscriptions, title, message, link=None):
    if not subscriptions:
        return 0
    private_key, _ = get_or_create_vapid_keys()
    payload = _push_payload(title, message, link)
    expired = []
    sent = 0

    with ThreadPoolExecutor(max_workers=min(8, max(1, len(subscriptions)))) as pool:
        futures = [pool.submit(_send_one_push, sub, payload, private_key) for sub in subscriptions]
        for future in as_completed(futures):
            endpoint, result = future.result()
            if result is True:
                sent += 1
            elif result is False:
                expired.append(endpoint)

    if expired:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM push_subscriptions WHERE endpoint = ANY(%s)", (expired,))
            conn.commit()
    return sent


def send_push_to_user(user_id, title, message, link=None):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT endpoint, p256dh, auth
                FROM push_subscriptions
                WHERE user_id=%s
            """, (user_id,))
            subscriptions = cur.fetchall()
    return send_push_to_subscriptions(subscriptions, title, message, link)


def send_push_to_all_members(title, message, link=None):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT ps.endpoint, ps.p256dh, ps.auth
                FROM push_subscriptions ps
                JOIN users u ON u.id=ps.user_id
                WHERE u.active=TRUE
                  AND u.approved=TRUE
                  AND u.role IN ('user','manager','investigator')
            """)
            subscriptions = cur.fetchall()
    return send_push_to_subscriptions(subscriptions, title, message, link)


def create_member_notification(cur, user_id, title, message, link=None, notification_key=None):
    """Cria notificação interna sem duplicar e tolera bancos de versões antigas."""
    cur.execute("""
        CREATE TABLE IF NOT EXISTS member_notifications (
            id BIGSERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            link TEXT,
            notification_key TEXT,
            read_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    cur.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ux_member_notifications_user_key
        ON member_notifications(user_id, notification_key)
        WHERE notification_key IS NOT NULL
    """)
    cur.execute("""
        INSERT INTO member_notifications (user_id, title, message, link, notification_key)
        VALUES (%s,%s,%s,%s,%s)
        ON CONFLICT (user_id, notification_key)
        WHERE notification_key IS NOT NULL
        DO NOTHING
    """, (user_id, title, message, link, notification_key))


def create_notification_for_all_members(cur, title, message, link=None, notification_key_prefix=None):
    """Cria avisos internos sem tornar a função de meta dependente do módulo de notificações."""
    cur.execute("""
        CREATE TABLE IF NOT EXISTS member_notifications (
            id BIGSERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            link TEXT,
            notification_key TEXT,
            read_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    cur.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ux_member_notifications_user_key
        ON member_notifications(user_id, notification_key)
        WHERE notification_key IS NOT NULL
    """)
    cur.execute("""
        INSERT INTO member_notifications (user_id, title, message, link, notification_key)
        SELECT
            u.id,
            %s,
            %s,
            %s,
            CASE WHEN %s IS NULL THEN NULL ELSE %s || ':' || u.id::text END
        FROM users u
        WHERE u.approved=TRUE
          AND u.active=TRUE
          AND u.role IN ('user','manager','investigator')
        ON CONFLICT (user_id, notification_key)
        WHERE notification_key IS NOT NULL
        DO NOTHING
    """, (title, message, link, notification_key_prefix, notification_key_prefix))


def get_member_notifications(user_id, limit=20):
    """Central de avisos compatível inclusive com bancos anteriores à V5."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            # Não depende da coluna `category`: instalações antigas continuam
            # abrindo a página mesmo antes/sem a migração opcional.
            cur.execute("""
                SELECT *, CASE
                    WHEN LOWER(title) LIKE '%meta conclu%' THEN 'goal_completed'
                    WHEN LOWER(title) LIKE '%nova meta%' OR LOWER(title) LIKE '%meta lanç%' THEN 'new_goal'
                    WHEN LOWER(title) LIKE '%aprov%' THEN 'approved'
                    WHEN LOWER(title) LIKE '%recus%' OR LOWER(title) LIKE '%reprov%' THEN 'rejected'
                    ELSE 'hierarchy' END AS display_category
                FROM member_notifications
                WHERE user_id=%s
                ORDER BY (read_at IS NULL) DESC, created_at DESC, id DESC
                LIMIT %s
            """, (user_id, limit))
            return cur.fetchall()


def get_unread_notification_count(user_id):
    """Contador auxiliar: falha de notificações nunca pode impedir login/painel."""
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT COUNT(*) AS total
                    FROM member_notifications
                    WHERE user_id=%s AND read_at IS NULL
                """, (user_id,))
                row = cur.fetchone()
                return int(row["total"] or 0)
    except Exception:
        app.logger.exception("Falha não crítica ao contar notificações do usuário %s", user_id)
        return 0


REMEMBER_COOKIE_NAME = "iron_remember_v51"
REMEMBER_DAYS = 90


def _remember_token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_remember_device(user_id):
    """Cria um token persistente independente do cookie de sessão do Flask."""
    token = secrets.token_urlsafe(48)
    token_hash = _remember_token_hash(token)
    user_agent = (request.headers.get("User-Agent") or "")[:500]

    with get_conn() as conn:
        with conn.cursor() as cur:
            # Limita tokens antigos por usuário e remove expirados.
            cur.execute("DELETE FROM remembered_devices WHERE expires_at < NOW()")
            cur.execute("""
                INSERT INTO remembered_devices(
                    user_id, token_hash, user_agent, expires_at
                )
                VALUES(%s,%s,%s,NOW() + INTERVAL '90 days')
            """, (user_id, token_hash, user_agent))
        conn.commit()
    return token


def revoke_remember_device(token):
    if not token:
        return
    try:
        token_hash = _remember_token_hash(token)
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM remembered_devices WHERE token_hash=%s", (token_hash,))
            conn.commit()
    except Exception:
        app.logger.exception("Falha não crítica ao revogar dispositivo lembrado")


def restore_from_remember_cookie():
    """Restaura a sessão caso o navegador/PWA tenha descartado o cookie Flask."""
    if session.get("uid"):
        return None

    token = request.cookies.get(REMEMBER_COOKIE_NAME)
    if not token:
        return None

    try:
        token_hash = _remember_token_hash(token)
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT rd.id AS device_id, u.id, u.name, u.email, u.role,
                           u.active, u.approved
                    FROM remembered_devices rd
                    JOIN users u ON u.id=rd.user_id
                    WHERE rd.token_hash=%s
                      AND rd.expires_at > NOW()
                    LIMIT 1
                """, (token_hash,))
                user = cur.fetchone()

                if not user or not user["active"] or not user["approved"]:
                    if user:
                        cur.execute("DELETE FROM remembered_devices WHERE id=%s", (user["device_id"],))
                    conn.commit()
                    return None

                cur.execute("""
                    UPDATE remembered_devices
                    SET last_used_at=NOW(),
                        expires_at=NOW() + INTERVAL '90 days'
                    WHERE id=%s
                """, (user["device_id"],))
            conn.commit()

        session.clear()
        session.permanent = True
        session["uid"] = user["id"]
        session["_csrf"] = secrets.token_urlsafe(24)
        session["remember_device"] = True
        return user
    except Exception:
        app.logger.exception("Falha não crítica ao restaurar acesso persistente")
        return None


def set_remember_cookie(response, token):
    response.set_cookie(
        REMEMBER_COOKIE_NAME,
        token,
        max_age=REMEMBER_DAYS * 24 * 60 * 60,
        secure=bool(os.environ.get("VERCEL")),
        httponly=True,
        samesite="Lax",
        path="/",
    )
    return response


@app.before_request
def restore_persistent_login():
    # Não é necessário tocar no banco para arquivos estáticos.
    if request.endpoint in {"static", "discord_action_interactions", "global_goal_cron"}:
        return None
    restore_from_remember_cookie()
    return None


def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(24)
    return session["_csrf"]

def validate_csrf():
    if request.form.get("_csrf") != session.get("_csrf"):
        abort(400, "Token CSRF inválido.")

def get_current_user():
    """Reutiliza o usuário apenas durante a requisição atual."""
    uid = session.get("uid")
    if not uid:
        return None
    if getattr(g, "_veterani_user_id", None) == uid and hasattr(g, "_veterani_user"):
        return g._veterani_user
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, name, email, role, active, approved, created_at,
                       (profile_image IS NOT NULL) AS has_profile_image,
                       discord_user_id, discord_channel_id
                FROM users WHERE id=%s
            """, (uid,))
            user = cur.fetchone()
    g._veterani_user_id = uid
    g._veterani_user = user
    return user

def _authorized_user(user):
    return bool(user and user["active"] and user["approved"])

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not _authorized_user(user):
            if user:
                session.clear()
            return redirect(url_for("login", next=request.path))
        return fn(*args, **kwargs)
    return wrapper

def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not _authorized_user(user):
            if user:
                session.clear()
            return redirect(url_for("admin_login"))
        if user["role"] != "admin":
            abort(403)
        return fn(*args, **kwargs)
    return wrapper

def staff_required(fn):
    """Acesso operacional: Gerente ou Hierarquia."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not _authorized_user(user):
            if user:
                session.clear()
            return redirect(url_for("admin_login"))
        if user["role"] not in {"admin", "manager"}:
            abort(403)
        return fn(*args, **kwargs)
    return wrapper

def investigator_access(fn):
    @wraps(fn)
    @login_required
    def wrapper(*args, **kwargs):
        if get_current_user()["role"] not in {"admin", "manager", "investigator"}:
            abort(403)
        return fn(*args, **kwargs)
    return wrapper

@app.before_request
def restrict_manager_access():
    """Gerente enxerga somente o núcleo operacional autorizado.

    Rotas públicas de autenticação jamais podem ser bloqueadas por uma sessão
    antiga. Isso evita o 403 em /login que ocorria quando um Gerente ainda
    possuía cookie válido no navegador.
    """
    public_endpoints = {
        None,
        "static",
        "login",
        "admin_login",
        "register",
        "forgot_password",
        "reset_password",
        "logout",
        "web_manifest",
        "service_worker",
        "discord_webhook_events",
        "discord_action_interactions",
        "global_goal_cron",
        "privacy_policy",
        "terms_of_service",
    }
    if request.endpoint in public_endpoints:
        return None

    user = get_current_user()
    if not user or user["role"] != "manager":
        return None

    allowed = {
        # Navegação geral
        "index",
        "logout",
        # Vinculação Discord permitida a qualquer membro autenticado, inclusive Gerente
        "discord_connect", "discord_callback",

        "investigative_home", "investigative_folder", "investigative_image", "investigative_cover", "investigative_update_cover", "investigative_attachment", "investigative_delete_folder", "investigative_delete_entry",
        # Painel normal de membro
        "member_home",
        "dashboard",
        "submit",
        "history",
        "notifications",
        "notification_mark_read",
        "notifications_mark_all_read",
        "push_config",
        "push_subscribe",
        "push_unsubscribe",
        "push_test",
        "profile_photo",
        "profile_photo_upload",
        "profile_photo_remove",
        "submission_image",
        "calculator",
        "calculator_app",

        # Painel operacional do Gerente
        "admin_dashboard",
        "admin_registrations",
        "admin_user_approve",
        "admin_user_reject",
        "admin_calculator",
        "admin_calculator_app",
        "finance_dashboard", "finance_receipt", "finance_void",
        "admin_trades",
        "admin_trade_save",
        "admin_trade_delete",
        "admin_trade_mark_delivered",
    }

    if request.endpoint not in allowed:
        abort(403)

    return None


def material_image(title):
    """Retorna a imagem do material padrão pelo título da meta."""
    wanted = (title or "").strip().casefold()
    for material in PERSONAL_GOAL_CATALOG + LEGACY_PERSONAL_GOAL_CATALOG:
        if material["title"].strip().casefold() == wanted:
            return material["image"]
    return None


def money(value):
    try:
        v = float(value or 0)
    except Exception:
        v = 0
    formatted = f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {formatted}"


@app.template_filter("dt")
def format_datetime(value):
    if not value:
        return "—"
    try:
        return value.strftime("%d/%m/%Y %H:%M")
    except AttributeError:
        text = str(value)
        return text.replace("T", " ")[:16]

@app.context_processor
def inject_globals():
    user = get_current_user()
    unread_notifications = 0
    if user and _authorized_user(user):
        unread_notifications = get_unread_notification_count(user["id"])
    return {
        "current_user": user,
        "csrf_token": csrf_token,
        "money": money,
        "material_image": material_image,
        "today": date.today(),
        "unread_notifications": unread_notifications,
        "global_goal": global_goal_view if _authorized_user(user) else None,
    }

def active_cycle_with_goals(user_id=None, open_only=False):
    """Retorna a meta ativa e o progresso do membro, incluindo créditos aplicados."""
    member_id = user_id or -1
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM cycles WHERE active=TRUE ORDER BY id DESC LIMIT 1")
            cycle = cur.fetchone()
            goals = []
            if cycle:
                sql = """
                    SELECT g.*,
                           COALESCE(SUM(s.amount) FILTER (WHERE s.status='approved'), 0) AS approved,
                           COALESCE(SUM(s.amount) FILTER (WHERE s.status='pending'), 0) AS pending
                    FROM goals g
                    LEFT JOIN submissions s
                      ON s.goal_id=g.id
                     AND s.user_id=%s
                     AND s.status IN ('approved','pending')
                    WHERE g.cycle_id=%s
                      AND g.user_id=%s
                """
                params = [member_id, cycle["id"], member_id]
                if open_only:
                    sql += " AND g.closed=FALSE"
                sql += " GROUP BY g.id ORDER BY g.sort_order, g.id"
                cur.execute(sql, params)
                rows = cur.fetchall()
                for row in rows:
                    item = dict(row)

                    # psycopg devolve campos NUMERIC como Decimal. Para o painel
                    # e os templates, normalizamos todos os valores usados em
                    # contas para float, evitando operações Decimal x float.
                    target = float(item.get("target") or 0)
                    approved = float(item.get("approved") or 0)
                    pending = float(item.get("pending") or 0)
                    credit = float(item.get("credit_applied") or 0)

                    item["target"] = target
                    item["approved"] = approved
                    item["pending"] = pending
                    item["original_target"] = target
                    item["credit_applied"] = credit
                    item["effective_target"] = max(target - credit, 0)
                    goals.append(item)
    return cycle, goals

@app.route("/privacidade", methods=["GET"])
def privacy_policy():
    return render_template("privacy_policy.html")


@app.route("/termos", methods=["GET"])
def terms_of_service():
    return render_template("terms_of_service.html")


@app.route("/")
def index():
    user = get_current_user()
    if user:
        return redirect(url_for("admin_dashboard" if user["role"] in {"admin","manager"} else "dashboard"))
    return redirect(url_for("login"))

@app.route("/login", methods=["GET", "POST"])
def login():
    # Se existir cookie antigo apontando para usuário inexistente, limpe a
    # sessão em vez de deixar o navegador preso em um estado inválido.
    if request.method == "GET" and session.get("uid") and not get_current_user():
        session.clear()

    if request.method == "POST":
        validate_csrf()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE LOWER(email)=%s", (email,))
                user = cur.fetchone()

        if not user or not check_password_hash(user["password_hash"], password):
            flash("E-mail ou senha inválidos.", "danger")
            return render_template("login.html")

        if not user["active"]:
            flash("Seu acesso está bloqueado. Procure um administrador.", "danger")
            return render_template("login.html")

        if not user["approved"]:
            flash("Cadastro aguardando aprovação de um administrador.", "danger")
            return render_template("login.html")

        remember_device = request.form.get("remember_device") == "1"
        session.clear()
        session.permanent = remember_device
        session["uid"] = user["id"]
        session["_csrf"] = secrets.token_urlsafe(24)
        session["remember_device"] = remember_device

        response = redirect(url_for("admin_dashboard" if user["role"] in {"admin","manager"} else "dashboard"))
        if remember_device:
            try:
                remember_token = issue_remember_device(user["id"])
                set_remember_cookie(response, remember_token)
            except Exception:
                app.logger.exception("Falha ao criar acesso persistente para user_id=%s", user["id"])
        else:
            # Desmarcado: remove eventual token persistente anterior deste aparelho.
            old_token = request.cookies.get(REMEMBER_COOKIE_NAME)
            revoke_remember_device(old_token)
            response.delete_cookie(REMEMBER_COOKIE_NAME, path="/")
        return response

    return render_template("login.html")


def password_reset_serializer():
    return URLSafeTimedSerializer(app.secret_key, salt="iron-password-reset-v43")


@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    email = ""
    if request.method == "POST":
        validate_csrf()
        email = (request.form.get("email") or "").strip().lower()
        # V55: não geramos mais link público na própria tela. Isso impedia
        # comprovar que quem pediu a troca realmente controla o e-mail.
        flash("Solicitação registrada. Peça à Hierarquia para gerar seu link temporário de redefinição.", "success")
    return render_template("forgot_password.html", email=email)


@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    try:
        payload = password_reset_serializer().loads(token, max_age=1800)
    except SignatureExpired:
        flash("Este link de redefinição expirou. Gere um novo link.", "danger")
        return redirect(url_for("forgot_password"))
    except BadSignature:
        flash("Link de redefinição inválido. Gere um novo link.", "danger")
        return redirect(url_for("forgot_password"))

    user_id = payload.get("uid")
    token_email = (payload.get("email") or "").lower()

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, email, active, approved
                FROM users
                WHERE id=%s AND LOWER(email)=%s AND role IN ('user','manager','investigator')
            """, (user_id, token_email))
            user = cur.fetchone()

    if not user or not user["active"] or not user["approved"]:
        flash("Não foi possível redefinir a senha desta conta.", "danger")
        return redirect(url_for("login"))

    if request.method == "POST":
        validate_csrf()
        password = request.form.get("password") or ""
        confirm = request.form.get("confirm_password") or ""

        if len(password) < 6:
            flash("A nova senha precisa ter pelo menos 6 caracteres.", "danger")
            return render_template("reset_password.html", token=token)

        if password != confirm:
            flash("As senhas não coincidem.", "danger")
            return render_template("reset_password.html", token=token)

        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE users SET password_hash=%s WHERE id=%s",
                    (generate_password_hash(password), user_id)
                )
                cur.execute("DELETE FROM remembered_devices WHERE user_id=%s", (user_id,))
            conn.commit()

        # Encerra a sessão e todos os acessos persistentes antigos.
        session.clear()
        flash("Senha redefinida com sucesso. Entre usando sua nova senha.", "success")
        return redirect(url_for("login"))

    return render_template("reset_password.html", token=token)


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "GET" and session.get("uid") and not get_current_user():
        session.clear()

    if request.method == "POST":
        validate_csrf()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE LOWER(email)=%s", (email,))
                user = cur.fetchone()

        if not user or not check_password_hash(user["password_hash"], password):
            flash("E-mail ou senha inválidos.", "danger")
            return render_template("admin_login.html")

        if user["role"] not in {"admin", "manager"}:
            flash("Esta conta não possui permissão para o painel.", "danger")
            return render_template("admin_login.html")

        if not user["active"]:
            flash("Esta conta de acesso ao painel está bloqueada.", "danger")
            return render_template("admin_login.html")

        remember_device = request.form.get("remember_device") == "1"
        session.clear()
        session.permanent = remember_device
        session["uid"] = user["id"]
        session["_csrf"] = secrets.token_urlsafe(24)
        session["remember_device"] = remember_device

        response = redirect(url_for("admin_dashboard"))
        if remember_device:
            try:
                remember_token = issue_remember_device(user["id"])
                set_remember_cookie(response, remember_token)
            except Exception:
                app.logger.exception("Falha ao criar acesso persistente para staff user_id=%s", user["id"])
        else:
            old_token = request.cookies.get(REMEMBER_COOKIE_NAME)
            revoke_remember_device(old_token)
            response.delete_cookie(REMEMBER_COOKIE_NAME, path="/")
        return response

    return render_template("admin_login.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    form_data = {"name": "", "email": ""}

    if request.method == "POST":
        validate_csrf()

        name = (request.form.get("name") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""

        form_data = {"name": name, "email": email}

        # Mensagens separadas para ficar claro qual campo está errado.
        if len(name) < 2:
            flash("Informe seu nome com pelo menos 2 caracteres.", "danger")
            return render_template("register.html", form_data=form_data)

        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            flash("Informe um e-mail válido, por exemplo nome@email.com.", "danger")
            return render_template("register.html", form_data=form_data)

        if len(password) < 6:
            flash("A senha precisa ter pelo menos 6 caracteres.", "danger")
            return render_template("register.html", form_data=form_data)

        try:
            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO users (name,email,password_hash,role,approved,active)
                        VALUES (%s,%s,%s,'user',FALSE,TRUE)
                        """,
                        (name, email, generate_password_hash(password))
                    )
                conn.commit()

            flash("Cadastro enviado. Aguarde a aprovação de um administrador antes de entrar.", "success")
            return redirect(url_for("login"))

        except psycopg.errors.UniqueViolation:
            flash("Este e-mail já está cadastrado. Use outro e-mail ou entre na sua conta.", "danger")
            return render_template("register.html", form_data=form_data)

    return render_template("register.html", form_data=form_data)

@app.route("/logout")
def logout():
    remember_token = request.cookies.get(REMEMBER_COOKIE_NAME)
    revoke_remember_device(remember_token)
    session.clear()
    response = redirect(url_for("login"))
    response.delete_cookie(REMEMBER_COOKIE_NAME, path="/")
    return response

@app.get("/push/config")
@login_required
def push_config():
    try:
        _, public_key = get_or_create_vapid_keys()
        # P-256 uncompressed public key = 65 bytes => 87 chars in base64url sem padding.
        if not public_key or len(public_key) != 87:
            app.logger.error("Chave VAPID pública inválida: tamanho=%s", len(public_key or ""))
            return {"supported": False, "error": "vapid_key_invalid"}, 503
        return {
            "publicKey": public_key,
            "supported": True,
        }
    except Exception:
        app.logger.exception("Falha ao carregar configuração Web Push")
        return {"supported": False, "error": "push_config_failed"}, 503


@app.post("/push/subscribe")
@login_required
def push_subscribe():
    if not session.get("_csrf") or request.headers.get("X-CSRF-Token") != session.get("_csrf"):
        return {"ok": False, "error": "csrf"}, 400

    data = request.get_json(silent=True) or {}
    endpoint = (data.get("endpoint") or "").strip()
    keys = data.get("keys") or {}
    p256dh = (keys.get("p256dh") or "").strip()
    auth = (keys.get("auth") or "").strip()
    if not endpoint or not p256dh or not auth:
        abort(400, "Inscrição push inválida.")

    user = get_current_user()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO push_subscriptions(
                    user_id, endpoint, p256dh, auth, user_agent, updated_at
                )
                VALUES(%s,%s,%s,%s,%s,NOW())
                ON CONFLICT(endpoint)
                DO UPDATE SET
                    user_id=EXCLUDED.user_id,
                    p256dh=EXCLUDED.p256dh,
                    auth=EXCLUDED.auth,
                    user_agent=EXCLUDED.user_agent,
                    updated_at=NOW()
            """, (
                user["id"], endpoint, p256dh, auth,
                (request.headers.get("User-Agent") or "")[:500],
            ))
        conn.commit()

    return {"ok": True}


@app.post("/push/test")
@login_required
def push_test():
    if not session.get("_csrf") or request.headers.get("X-CSRF-Token") != session.get("_csrf"):
        return {"ok": False, "error": "csrf"}, 400

    user = get_current_user()
    try:
        sent = send_push_to_user(
            user["id"],
            "Veterani — notificações ativadas",
            "Tudo certo! Este celular já pode receber avisos de novas metas.",
            url_for("dashboard", _external=True),
        )
        if sent > 0:
            return {"ok": True, "sent": sent}
        return {"ok": False, "error": "no_active_subscription"}, 503
    except Exception:
        app.logger.exception("Falha no teste Web Push para user_id=%s", user["id"])
        return {"ok": False, "error": "send_failed"}, 503


@app.post("/push/unsubscribe")
@login_required
def push_unsubscribe():
    if request.headers.get("X-CSRF-Token") != session.get("_csrf"):
        abort(400, "Token CSRF inválido.")

    data = request.get_json(silent=True) or {}
    endpoint = (data.get("endpoint") or "").strip()
    user = get_current_user()
    if endpoint:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    DELETE FROM push_subscriptions
                    WHERE endpoint=%s AND user_id=%s
                """, (endpoint, user["id"]))
            conn.commit()
    return {"ok": True}


@app.route("/notifications")
@login_required
def notifications():
    user = get_current_user()
    try:
        items = get_member_notifications(user["id"], limit=100)
    except Exception:
        app.logger.exception("Falha ao carregar central de notificações do usuário %s", user["id"])
        items = []
        flash("A central de avisos foi carregada em modo de compatibilidade.", "warning")
    return render_template("notifications.html", notifications=items)


@app.post("/notifications/<int:notification_id>/read")
@login_required
def notification_mark_read(notification_id):
    validate_csrf()
    user = get_current_user()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE member_notifications
                SET read_at=COALESCE(read_at, NOW())
                WHERE id=%s AND user_id=%s
                RETURNING link
            """, (notification_id, user["id"]))
            row = cur.fetchone()
        conn.commit()
    if row and row["link"]:
        return redirect(row["link"])
    return redirect(url_for("notifications"))


@app.post("/notifications/read-all")
@login_required
def notifications_mark_all_read():
    validate_csrf()
    user = get_current_user()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE member_notifications
                SET read_at=NOW()
                WHERE user_id=%s AND read_at IS NULL
            """, (user["id"],))
        conn.commit()
    return redirect(url_for("notifications"))


@app.route("/member")
@login_required
def member_home():
    return redirect(url_for("dashboard"))

@app.route("/admin-home")
@staff_required
def admin_home():
    return redirect(url_for("admin_dashboard"))


@app.post("/profile/photo")
@login_required
def profile_photo_upload():
    validate_csrf()
    user = get_current_user()
    image = request.files.get("profile_image")

    if not image or not image.filename:
        flash("Escolha uma foto para o perfil.", "danger")
        return redirect(request.referrer or url_for("dashboard"))

    data = image.read()
    mime = (image.mimetype or "").lower()
    allowed = {"image/jpeg", "image/png", "image/webp"}

    if mime not in allowed:
        flash("Use uma imagem JPG, PNG ou WEBP.", "danger")
        return redirect(request.referrer or url_for("dashboard"))

    if len(data) > 3 * 1024 * 1024:
        flash("A foto deve ter no máximo 3 MB.", "danger")
        return redirect(request.referrer or url_for("dashboard"))

    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE users
                    SET profile_image=%s, profile_image_mime=%s
                    WHERE id=%s
                """, (data, mime, user["id"]))
            conn.commit()
    except Exception:
        app.logger.exception("Erro ao salvar foto de perfil")
        flash("Não foi possível salvar a foto de perfil. Tente novamente.", "danger")
        return redirect(request.referrer or url_for("dashboard"))

    flash("Foto de perfil atualizada.", "success")
    return redirect(request.referrer or url_for("dashboard"))


@app.post("/profile/photo/remove")
@login_required
def profile_photo_remove():
    validate_csrf()
    user = get_current_user()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE users
                SET profile_image=NULL, profile_image_mime=NULL
                WHERE id=%s
            """, (user["id"],))
        conn.commit()

    flash("Foto de perfil removida.", "success")
    return redirect(request.referrer or url_for("dashboard"))


@app.get("/profile/photo/<int:user_id>")
@login_required
def profile_photo(user_id):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT profile_image, profile_image_mime
                FROM users
                WHERE id=%s
            """, (user_id,))
            row = cur.fetchone()

    if not row or not row["profile_image"]:
        abort(404)

    viewer = get_current_user()
    if viewer["role"] != "admin" and int(viewer["id"]) != int(user_id):
        abort(403)

    return send_file(
        BytesIO(bytes(row["profile_image"])),
        mimetype=row["profile_image_mime"] or "image/jpeg",
        as_attachment=False,
        download_name=f"perfil-{user_id}"
    )


@app.route("/dashboard")
@login_required
def dashboard():
    user = get_current_user()
    cycle, goals = active_cycle_with_goals(user["id"])

    # Mesma regra usada no Admin:
    # cada material tem o mesmo peso no percentual geral, independentemente
    # de a meta ser 10, 100 ou 10.000 unidades.
    total_target = 0.0
    total_approved = 0.0
    total_pending = 0.0
    goal_progress_sum = 0.0
    goal_pending_sum = 0.0
    goal_count = len(goals)

    for g in goals:
        required = float(g.get("effective_target", g["target"]) or 0)
        approved = float(g["approved"] or 0)
        pending = float(g["pending"] or 0)

        total_target += required
        total_approved += approved
        total_pending += pending

        if required <= 0:
            approved_ratio = 1.0
            pending_ratio = 0.0
        else:
            approved_ratio = min(approved / required, 1.0)
            pending_ratio = min(pending / required, max(1.0 - approved_ratio, 0.0))

        goal_progress_sum += approved_ratio
        goal_pending_sum += pending_ratio

    overall = round((goal_progress_sum / goal_count) * 100) if goal_count else 0
    overall_pending = round((goal_pending_sum / goal_count) * 100) if goal_count else 0
    overall_activity = min(100, overall + overall_pending)

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT s.*, g.title AS goal_title, g.unit, c.title AS cycle_title
                FROM submissions s
                JOIN goals g ON g.id=s.goal_id
                JOIN cycles c ON c.id=g.cycle_id
                LEFT JOIN delivery_batches b ON b.id=s.batch_id
                WHERE s.user_id=%s
                ORDER BY s.id DESC LIMIT 8
            """, (user["id"],))
            history = cur.fetchall()
            cur.execute("""
                SELECT
                  COUNT(*) FILTER (WHERE status='pending') AS pending,
                  COUNT(*) FILTER (WHERE status='approved') AS approved,
                  COUNT(*) FILTER (WHERE status='rejected') AS rejected
                FROM submissions WHERE user_id=%s
            """, (user["id"],))
            counts = cur.fetchone()

    return render_template(
        "dashboard.html",
        cycle=cycle,
        goals=goals,
        overall=overall,
        overall_pending=overall_pending,
        overall_activity=overall_activity,
        history=history,
        counts=counts
    )

def analyze_delivery_images(batch_id, images, declared, available_goals=None):
    """Gemini identifica materiais e contagens visiveis para aprovacao automatica segura."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY nao configurada na Vercel")

    allowed = {"image/jpeg", "image/png", "image/webp"}
    goals = available_goals or []
    prompt = (
        "Voce e um conferente visual de entregas. Analise SOMENTE o que aparece nas fotos. "
        "Materiais validos da meta atual (escolha exclusivamente destes): "
        + json.dumps(goals, ensure_ascii=False) + ". "
        "Retorne JSON com 'itens' (lista de objetos com 'material', 'quantidade', "
        "'justificativa'), 'identificados' (lista de nomes), 'conferencias' (lista "
        "de objetos com 'material', 'resultado', 'justificativa') e 'resumo'. "
        "Em 'itens' inclua SOMENTE materiais reconhecidos com seguranca e unidades "
        "INDIVIDUALMENTE CONTAVEIS na imagem; quantidade deve ser numero inteiro positivo. "
        "Nao conte objetos encobertos, nao estime peso, volume, dinheiro, ou itens "
        "que nao podem ser distinguidos. Se nao for possivel contar com confianca, "
        "nao inclua em 'itens'; explique em 'resumo'. Nao invente valores. "
        "Nao trate fotos repetidas como unidades adicionais. "
        "Para 'resultado' use compativel ou inconclusivo. "
        "Materiais declarados: " + json.dumps(declared, ensure_ascii=False)
    )
    parts = [{"text": prompt}]
    for data, mime, _ in images:
        if data and mime in allowed:
            parts.append({"inline_data": {"mime_type": mime,
                                          "data": base64.b64encode(data).decode("ascii")}})
    if len(parts) == 1:
        raise ValueError("Nenhuma imagem suportada para analise")

    model = os.environ.get("GEMINI_VISION_MODEL", "gemini-2.5-flash-lite").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]+", model):
        model = "gemini-2.5-flash-lite"
    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 1800},
    }
    try:
        # Um 404 normalmente indica modelo indisponivel para esta chave/API.
        # Consulte o catalogo da propria chave antes de escolher um substituto.
        def call_model(model_name):
            req = urllib.request.Request(
                "https://generativelanguage.googleapis.com/v1beta/models/"
                + model_name + ":generateContent",
                data=json.dumps(payload).encode("utf-8"),
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                method="POST")
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)

        try:
            response = call_model(model)
        except urllib.error.HTTPError as first_error:
            if first_error.code != 404:
                detail = first_error.read(1200).decode("utf-8", "replace")
                app.logger.error("Gemini HTTP %s: %s", first_error.code, detail)
                raise
            app.logger.warning("Modelo Gemini %s retornou 404; consultando modelos disponiveis", model)
            catalog_req = urllib.request.Request(
                "https://generativelanguage.googleapis.com/v1beta/models?pageSize=100",
                headers={"x-goog-api-key": api_key})
            try:
                with urllib.request.urlopen(catalog_req, timeout=15) as catalog_resp:
                    catalog = json.load(catalog_resp)
            except urllib.error.HTTPError as catalog_error:
                detail = catalog_error.read(1200).decode("utf-8", "replace")
                app.logger.error("Falha ao listar modelos Gemini HTTP %s: %s", catalog_error.code, detail)
                raise
            supported = [item.get("name", "").removeprefix("models/")
                         for item in catalog.get("models", [])
                         if "generateContent" in item.get("supportedGenerationMethods", [])
                         and item.get("name", "").startswith("models/gemini-")]
            # Priorize modelos Flash para manter o custo/latencia baixos.
            supported.sort(key=lambda name: (
                0 if name == "gemini-2.5-flash" else
                1 if "flash-lite" in name else
                2 if "flash" in name else 3,
                name))
            if not supported:
                raise RuntimeError("Nenhum modelo Gemini com generateContent disponivel para esta chave") from first_error
            response = None
            for fallback_model in supported[:8]:
                if fallback_model == model:
                    continue
                try:
                    response = call_model(fallback_model)
                    app.logger.info("Gemini: modelo alternativo ativo: %s", fallback_model)
                    break
                except urllib.error.HTTPError as fallback_error:
                    if fallback_error.code == 404:
                        continue
                    detail = fallback_error.read(1200).decode("utf-8", "replace")
                    app.logger.error("Gemini %s HTTP %s: %s", fallback_model, fallback_error.code, detail)
                    raise
            if response is None:
                raise RuntimeError("Nenhum modelo Gemini alternativo aceitou a analise") from first_error
        candidates = response.get("candidates") or []
        if not candidates:
            raise ValueError("Gemini nao retornou candidatos")
        response_text = "".join(part.get("text", "") for part in candidates[0].get("content", {}).get("parts", []))
        result = json.loads(response_text)
        if not isinstance(result, dict) or not isinstance(result.get("itens"), list):
            raise ValueError("Formato de resposta Gemini invalido")
        result = {
            "itens": result["itens"][:20],
            "identificados": (result.get("identificados") or [])[:12],
            "conferencias": (result.get("conferencias") or [])[:20],
            "resumo": str(result.get("resumo", ""))[:1200],
        }
        return result
    except Exception:
        app.logger.exception("Falha na analise Gemini do lote %s", batch_id)
        raise


@app.route("/submit", methods=["GET", "POST"])
@login_required
def submit():
    user = get_current_user()
    cycle, goals = active_cycle_with_goals(user["id"], open_only=True)
    if not cycle:
        flash("Não há meta ativa.", "danger")
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        validate_csrf()
        note = (request.form.get("note") or "").strip()

        # A entrega agora e feita apenas com fotos; materiais e quantidades
        # sao propostos pela analise visual, sem campos preenchidos pelo membro.
        valid_ids = {int(g["id"]): g for g in goals}

        uploaded = [img for img in request.files.getlist("images") if img and img.filename]

        if not uploaded:
            flash("Adicione pelo menos uma foto/comprovante da entrega.", "danger")
            return render_template("submit.html", cycle=cycle, goals=goals)

        if len(uploaded) > 3:
            flash("Envie no máximo 3 imagens por atualização.", "danger")
            return render_template("submit.html", cycle=cycle, goals=goals)

        images = []
        total_bytes = 0

        for image in uploaded:
            if image.mimetype not in ALLOWED_MIMES:
                flash("Uma das imagens está em formato não permitido.", "danger")
                return render_template("submit.html", cycle=cycle, goals=goals)

            data = image.read()
            total_bytes += len(data)

            if len(data) > 950_000:
                flash("Uma das imagens não conseguiu ser otimizada o suficiente. Escolha a foto novamente e tente enviar.", "danger")
                return render_template("submit.html", cycle=cycle, goals=goals)

            images.append((data, image.mimetype, image.filename[:180]))

        if total_bytes > 2_800_000:
            flash("As fotos juntas ficaram grandes demais. Tente novamente; o Veterani vai compactá-las antes do próximo envio.", "danger")
            return render_template("submit.html", cycle=cycle, goals=goals)

        while len(images) < 3:
            images.append((None, None, None))

        (img1, mime1, name1), (img2, mime2, name2), (img3, mime3, name3) = images

        # Analisa ANTES de gravar: nunca gera entrega com quantidade inventada.
        try:
            result = analyze_delivery_images(None, images, [],
                [{"material": g["title"], "unidade": g["unit"]} for g in goals])
        except Exception:
            flash("Não foi possível analisar a foto agora. Verifique a configuração do Gemini ou tente novamente mais tarde.", "danger")
            return render_template("submit.html", cycle=cycle, goals=goals), 503

        def normalize_material(value):
            return unicodedata.normalize("NFKD", str(value).casefold()).encode("ascii", "ignore").decode("ascii").strip()

        by_title = {normalize_material(g["title"]): g for g in goals}
        selected_map = {}
        for item in result.get("itens", []):
            if not isinstance(item, dict):
                continue
            goal = by_title.get(normalize_material(item.get("material", "")))
            if not goal or goal["unit"] == "R$":
                continue
            raw = item.get("quantidade")
            try:
                quantity = float(raw)
            except (TypeError, ValueError):
                continue
            if not quantity.is_integer() or not 1 <= quantity <= 10000:
                continue
            # Nao soma contagens de fotos diferentes do mesmo objeto.
            selected_map[int(goal["id"])] = max(selected_map.get(int(goal["id"]), 0), int(quantity))

        if not selected_map:
            flash("Não foi possível identificar e contar os materiais com segurança. Envie uma foto mais nítida, mostrando os itens separadamente.", "danger")
            return render_template("submit.html", cycle=cycle, goals=goals)

        selected = list(selected_map.items())
        # A aprovacao automatica so considera itens individualmente contaveis,
        # reconhecidos pela IA e vinculados a uma meta ativa. O status da
        # entrega registra a decisao; reviewed_by fica NULL para indicar IA.
        automatic_review_note = "Aprovado automaticamente após conferência visual Gemini."
        # Fotos armazenadas uma unica vez; cada material referencia o lote.
        try:
            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        INSERT INTO delivery_batches (
                            user_id, cycle_id, note,
                            image_data, image_mime, image_name,
                            image2_data, image2_mime, image2_name,
                            image3_data, image3_mime, image3_name,
                            ai_status, ai_result, ai_analyzed_at
                        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'complete',%s::jsonb,NOW())
                        RETURNING id
                    """, (user["id"], cycle["id"], note,
                          img1, mime1, name1, img2, mime2, name2,
                          img3, mime3, name3, json.dumps(result, ensure_ascii=False)))
                    batch_id = cur.fetchone()["id"]
                    for goal_id, amount in selected:
                        cur.execute("""
                            INSERT INTO submissions
                                (user_id, goal_id, amount, note, batch_id, status,
                                 admin_note, reviewed_at, reviewed_by)
                            VALUES (%s,%s,%s,%s,%s,'approved',%s,NOW(),NULL)
                        """, (user["id"], goal_id, amount, note, batch_id,
                              automatic_review_note))
                conn.commit()
        except Exception:
            app.logger.exception("Falha ao salvar entrega automatica user_id=%s", user["id"])
            flash("Não foi possível salvar a entrega. Tente novamente.", "danger")
            return render_template("submit.html", cycle=cycle, goals=goals), 503

        # Atualiza a mensagem original da meta, sem publicar outra notificação.
        discord_send_goal_panel(user["id"], cycle["id"])
        flash(f"Entrega aprovada automaticamente após análise das fotos. {len(selected)} material(is) identificado(s).", "success")
        return redirect(url_for("dashboard"))

    return render_template("submit.html", cycle=cycle, goals=goals)


@app.route("/history")
@login_required
def history():
    user = get_current_user()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT s.id, s.user_id, s.goal_id, s.amount, s.note, s.status,
                       s.admin_note, s.created_at, s.reviewed_at,
                       ((b.image_data IS NOT NULL) OR (s.image_data IS NOT NULL)) AS has_image,
                       ((b.image2_data IS NOT NULL) OR (s.image2_data IS NOT NULL)) AS has_image2,
                       ((b.image3_data IS NOT NULL) OR (s.image3_data IS NOT NULL)) AS has_image3,
                       g.title AS goal_title, g.unit,
                       c.title AS cycle_title, c.start_date, c.end_date
                FROM submissions s
                JOIN goals g ON g.id=s.goal_id
                JOIN cycles c ON c.id=g.cycle_id
                LEFT JOIN delivery_batches b ON b.id=s.batch_id
                WHERE s.user_id=%s
                ORDER BY s.id DESC
            """, (user["id"],))
            rows = cur.fetchall()
    return render_template("history.html", rows=rows)

@app.route("/submission-image/<int:submission_id>")
@login_required
def submission_image(submission_id):
    user = get_current_user()
    index = request.args.get("index", "1")

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT
                    s.user_id,
                    s.image_data, s.image_mime, s.image_name,
                    s.image2_data, s.image2_mime, s.image2_name,
                    s.image3_data, s.image3_mime, s.image3_name,
                    b.image_data AS batch_image_data,
                    b.image_mime AS batch_image_mime,
                    b.image_name AS batch_image_name,
                    b.image2_data AS batch_image2_data,
                    b.image2_mime AS batch_image2_mime,
                    b.image2_name AS batch_image2_name,
                    b.image3_data AS batch_image3_data,
                    b.image3_mime AS batch_image3_mime,
                    b.image3_name AS batch_image3_name
                FROM submissions s
                LEFT JOIN delivery_batches b ON b.id=s.batch_id
                WHERE s.id=%s
            """, (submission_id,))
            item = cur.fetchone()

    if not item:
        abort(404)

    if user["role"] != "admin" and int(item["user_id"]) != int(user["id"]):
        abort(403)

    if index == "2":
        data = item["batch_image2_data"] or item["image2_data"]
        mime = item["batch_image2_mime"] or item["image2_mime"]
        name = item["batch_image2_name"] or item["image2_name"]
    elif index == "3":
        data = item["batch_image3_data"] or item["image3_data"]
        mime = item["batch_image3_mime"] or item["image3_mime"]
        name = item["batch_image3_name"] or item["image3_name"]
    else:
        data = item["batch_image_data"] or item["image_data"]
        mime = item["batch_image_mime"] or item["image_mime"]
        name = item["batch_image_name"] or item["image_name"]

    if not data:
        abort(404)

    return send_file(
        BytesIO(bytes(data)),
        mimetype=mime or "application/octet-stream",
        download_name=name or f"comprovante-{submission_id}-{index}",
        as_attachment=False
    )


FINANCE_CATEGORIES = {"caixa": "Caixa", "reserva": "Reserva de emergência", "leilao": "Leilão"}


def _finance_amount(raw):
    raw = (raw or "0").strip().replace(" ", "")
    if "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    try:
        amount = Decimal(raw)
    except (InvalidOperation, ValueError):
        raise ValueError("Informe valores numéricos válidos.")
    if not amount.is_finite() or amount < 0 or amount > Decimal("999999999999.99") or amount.as_tuple().exponent < -2:
        raise ValueError("Os valores devem ser positivos e ter até duas casas decimais.")
    return amount


@app.route("/financeiro", methods=["GET", "POST"])
@staff_required
def finance_dashboard():
    if request.method == "POST":
        validate_csrf()
        try:
            category = request.form.get("category", "")
            direction = request.form.get("direction", "")
            if category not in FINANCE_CATEGORIES or direction not in ("entrada", "saida"):
                raise ValueError("Categoria ou tipo de movimentação inválido.")
            clean = _finance_amount(request.form.get("clean_amount"))
            dirty = _finance_amount(request.form.get("dirty_amount"))
            if not clean and not dirty:
                raise ValueError("Informe pelo menos um valor maior que zero.")
            photos = []
            for kind in ("limpo", "sujo"):
                file = request.files.get("photo_" + kind)
                if file and file.filename:
                    data = file.read(2 * 1024 * 1024 + 1)
                    if len(data) > 2 * 1024 * 1024:
                        raise ValueError("Cada foto deve ter no máximo 2 MB.")
                    mime = file.mimetype
                    signatures = ((mime == 'image/jpeg' and data.startswith(b'\xff\xd8\xff')) or
                                  (mime == 'image/png' and data.startswith(b'\x89PNG\r\n\x1a\n')) or
                                  (mime == 'image/webp' and data[:4] == b'RIFF' and data[8:12] == b'WEBP'))
                    if not signatures:
                        raise ValueError("Envie fotos JPG, PNG ou WebP válidas.")
                    photos.append((kind, data, mime))
            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("""INSERT INTO finance_entries(category,direction,clean_amount,dirty_amount,notes,author_id)
                                   VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
                                (category, direction, clean, dirty, request.form.get('notes','').strip()[:1000], get_current_user()['id']))
                    entry_id = cur.fetchone()['id']
                    for kind, data, mime in photos:
                        cur.execute("INSERT INTO finance_receipts(entry_id,money_type,image_data,mime) VALUES (%s,%s,%s,%s)",
                                    (entry_id, kind, data, mime))
            flash("Lançamento registrado com sucesso.", "success")
            return redirect(url_for('finance_dashboard'))
        except ValueError as exc:
            flash(str(exc), "error")
        except Exception:
            app.logger.exception("Erro ao registrar movimentação financeira")
            flash("Não foi possível salvar o lançamento.", "error")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT category,
                          COALESCE(SUM(CASE WHEN direction='entrada' THEN clean_amount ELSE -clean_amount END),0) AS clean_balance,
                          COALESCE(SUM(CASE WHEN direction='entrada' THEN dirty_amount ELSE -dirty_amount END),0) AS dirty_balance
                          FROM finance_entries WHERE voided_at IS NULL GROUP BY category""")
            balances = {r['category']:r for r in cur.fetchall()}
            cur.execute("""SELECT e.*, u.name AS author_name, v.name AS voided_name,
                         (SELECT id FROM finance_receipts WHERE entry_id=e.id AND money_type='limpo' LIMIT 1) AS clean_photo_id,
                         (SELECT id FROM finance_receipts WHERE entry_id=e.id AND money_type='sujo' LIMIT 1) AS dirty_photo_id
                         FROM finance_entries e LEFT JOIN users u ON u.id=e.author_id
                         LEFT JOIN users v ON v.id=e.voided_by ORDER BY e.created_at DESC, e.id DESC LIMIT 150""")
            entries = cur.fetchall()
    return render_template('financeiro.html', categories=FINANCE_CATEGORIES, balances=balances, entries=entries)


@app.get('/financeiro/comprovante/<int:receipt_id>')
@staff_required
def finance_receipt(receipt_id):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute('SELECT image_data,mime FROM finance_receipts WHERE id=%s', (receipt_id,))
            item = cur.fetchone()
    if not item:
        abort(404)
    response = send_file(BytesIO(bytes(item['image_data'])), mimetype=item['mime'])
    response.headers['Cache-Control'] = 'private, no-store'
    return response


@app.post('/financeiro/<int:entry_id>/estornar')
@staff_required
def finance_void(entry_id):
    validate_csrf()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute('UPDATE finance_entries SET voided_at=NOW(),voided_by=%s WHERE id=%s AND voided_at IS NULL RETURNING id',
                        (get_current_user()['id'], entry_id))
            updated = cur.fetchone()
    flash('Lançamento estornado; histórico preservado.' if updated else 'Lançamento não encontrado ou já estornado.', 'success' if updated else 'error')
    return redirect(url_for('finance_dashboard'))


@app.route("/admin")
@staff_required
def admin_dashboard():
    current = get_current_user()

    if current["role"] == "manager":
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM users WHERE role='user' AND approved=FALSE")
                pending_users = int(cur.fetchone()["c"] or 0)
                cur.execute("""
                    SELECT COUNT(*) AS c
                    FROM trade_records
                    WHERE record_type='sale'
                      AND delivery_status='scheduled'
                """)
                scheduled_deliveries = int(cur.fetchone()["c"] or 0)
                cur.execute("SELECT COUNT(*) AS c FROM trade_records WHERE record_date=CURRENT_DATE")
                today_records = int(cur.fetchone()["c"] or 0)
        return render_template(
            "manager_dashboard.html",
            pending_users=pending_users,
            scheduled_deliveries=scheduled_deliveries,
            today_records=today_records
        )

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM users WHERE role IN ('user','investigator') AND approved=TRUE")
            users = cur.fetchone()["c"]
            cur.execute("SELECT COUNT(*) AS c FROM submissions WHERE status='pending'")
            pending = cur.fetchone()["c"]
            cur.execute("SELECT COUNT(*) AS c FROM submissions WHERE status='approved'")
            approved = cur.fetchone()["c"]
            cur.execute("SELECT COUNT(*) AS c FROM cycles")
            cycles = cur.fetchone()["c"]
            cur.execute("SELECT COUNT(*) AS c FROM users WHERE role='user' AND approved=FALSE")
            pending_users = cur.fetchone()["c"]
            cur.execute("""
                SELECT s.id, s.amount, s.status, s.created_at,
                       (s.image_data IS NOT NULL) AS has_image,
                       u.name AS user_name, g.title AS goal_title, g.unit
                FROM submissions s
                JOIN users u ON u.id=s.user_id
                JOIN goals g ON g.id=s.goal_id
                ORDER BY s.id DESC LIMIT 10
            """)
            recent = cur.fetchall()
            cur.execute("SELECT * FROM cycles WHERE active=TRUE ORDER BY id DESC LIMIT 1")
            cycle = cur.fetchone()
            cur.execute("""
                SELECT u.id, u.name, COUNT(s.id) AS approved_deliveries,
                       COALESCE(SUM(s.amount),0) AS approved_amount
                FROM users u
                LEFT JOIN submissions s ON s.user_id=u.id AND s.status='approved'
                WHERE u.approved=TRUE AND u.active=TRUE
                GROUP BY u.id, u.name
                ORDER BY approved_deliveries DESC, approved_amount DESC, LOWER(u.name)
                LIMIT 5
            """)
            active_members = cur.fetchall()
            cur.execute("""
                SELECT g.title, g.unit, COUNT(s.id) AS deliveries, COALESCE(SUM(s.amount),0) AS total
                FROM submissions s JOIN goals g ON g.id=s.goal_id
                WHERE s.status='approved'
                GROUP BY g.title, g.unit ORDER BY total DESC, deliveries DESC LIMIT 5
            """)
            top_materials = cur.fetchall()
    stats = {"users": users, "pending": pending, "approved": approved, "cycles": cycles, "pending_users": pending_users}
    return render_template("admin_dashboard.html", stats=stats, recent=recent, cycle=cycle, active_members=active_members, top_materials=top_materials)

@app.route("/admin/cycles", methods=["GET", "POST"])
@admin_required
def admin_cycles():
    if request.method == "POST":
        validate_csrf()
        title = request.form.get("title", "").strip()
        start_date = request.form.get("start_date", "").strip()
        end_date = request.form.get("end_date", "").strip()

        if not title or not start_date or not end_date:
            flash("Preencha todos os campos da meta.", "danger")
        else:
            try:
                start_dt = date.fromisoformat(start_date)
                end_dt = date.fromisoformat(end_date)
                if end_dt < start_dt:
                    flash("A data final não pode ser anterior à data inicial.", "danger")
                    return redirect(url_for("admin_cycles"))
            except ValueError:
                flash("Informe datas válidas para a meta.", "danger")
                return redirect(url_for("admin_cycles"))

            cycle_id = None
            try:
                with get_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute("UPDATE cycles SET active=FALSE")
                        cur.execute("""
                            INSERT INTO cycles(title,start_date,end_date,active)
                            VALUES(%s,%s,%s,TRUE)
                            RETURNING id
                        """, (title, start_date, end_date))
                        cycle_id = cur.fetchone()["id"]
                    conn.commit()
            except Exception:
                app.logger.exception(
                    "Erro ao criar meta/ciclo: title=%r start=%r end=%r",
                    title, start_date, end_date
                )
                flash("Não foi possível criar a meta. Tente novamente.", "danger")
                return redirect(url_for("admin_cycles"))

            try:
                with get_conn() as conn:
                    with conn.cursor() as cur:
                        create_notification_for_all_members(
                            cur,
                            "Nova meta lançada",
                            f"A meta “{title}” foi lançada. Abra o Veterani para conferir suas metas e acompanhar seu progresso.",
                            url_for("dashboard"),
                            f"cycle:{cycle_id}:launched",
                        )
                    conn.commit()
            except Exception:
                app.logger.exception("Meta %s criada, mas falhou a notificação interna", cycle_id)

            try:
                send_push_to_all_members(
                    "Nova meta lançada",
                    f"A meta “{title}” foi lançada no Veterani. Toque para conferir.",
                    url_for("dashboard", _external=True),
                )
            except Exception:
                app.logger.exception("Meta %s criada, mas falhou o Web Push", cycle_id)

            flash("Meta criada e ativada com sucesso.", "success")
            return redirect(url_for("admin_cycle_detail", cycle_id=cycle_id))

    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT c.*, COUNT(g.id) AS goals_count
                    FROM cycles c
                    LEFT JOIN goals g ON g.cycle_id=c.id
                    GROUP BY c.id
                    ORDER BY c.id DESC
                """)
                cycles = cur.fetchall()
    except Exception:
        app.logger.exception("Erro ao carregar lista de metas")
        cycles = []
        flash("Não foi possível carregar a lista de metas agora.", "danger")

    return render_template("admin_cycles.html", cycles=cycles)

@app.post("/admin/cycles/<int:cycle_id>/activate")
@admin_required
def admin_cycle_activate(cycle_id):
    validate_csrf()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE cycles SET active=FALSE")
            cur.execute("UPDATE cycles SET active=TRUE WHERE id=%s", (cycle_id,))
        conn.commit()
    flash("Meta ativada.", "success")
    return redirect(url_for("admin_cycles"))

@app.post("/admin/cycles/<int:cycle_id>/delete")
@admin_required
def admin_cycle_delete(cycle_id):
    validate_csrf()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, title FROM cycles WHERE id=%s", (cycle_id,))
            cycle = cur.fetchone()
            if not cycle:
                abort(404)

            # Apaga o ciclo. As metas, entregas e lotes/histórico vinculados
            # são removidos automaticamente pelas chaves ON DELETE CASCADE.
            cur.execute("DELETE FROM cycles WHERE id=%s", (cycle_id,))
        conn.commit()

    flash(f"Meta '{cycle['title']}' excluída com todo o histórico relacionado.", "success")
    return redirect(url_for("admin_cycles"))


@app.route("/admin/cycles/<int:cycle_id>", methods=["GET"])
@admin_required
def admin_cycle_detail(cycle_id):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM cycles WHERE id=%s", (cycle_id,))
            cycle = cur.fetchone()
            if not cycle:
                abort(404)

            cur.execute("""
                SELECT g.*, u.name AS member_name
                FROM goals g
                LEFT JOIN users u ON u.id=g.user_id
                WHERE g.cycle_id=%s
                ORDER BY g.sort_order,g.id
            """, (cycle_id,))
            goals = cur.fetchall()

    return render_template("admin_cycle_detail.html", cycle=cycle, goals=goals)

@app.post("/admin/goals/<int:goal_id>/delete")
@admin_required
def admin_goal_delete(goal_id):
    validate_csrf()

    with get_conn() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM goals WHERE id=%s FOR UPDATE", (goal_id,))
                goal = cur.fetchone()
                if not goal:
                    abort(404)

                cycle_id = goal["cycle_id"]
                member_id = goal.get("user_id")

                # Se uma meta ainda aberta consumiu crédito anterior e for excluída,
                # devolve esse crédito ao saldo do membro.
                restored_credit = 0
                if member_id and not goal.get("closed") and abs(float(goal.get("credit_applied") or 0)) > 1e-9:
                    restored_credit = float(goal.get("credit_applied") or 0)
                    cur.execute("""
                        INSERT INTO member_goal_credits(user_id, goal_key, goal_title, unit, balance)
                        VALUES (%s,%s,%s,%s,%s)
                        ON CONFLICT (user_id, goal_key, unit)
                        DO UPDATE SET balance=member_goal_credits.balance+EXCLUDED.balance,
                                      goal_title=EXCLUDED.goal_title,
                                      updated_at=NOW()
                    """, (member_id, goal_credit_key(goal["title"]), goal["title"], goal["unit"], restored_credit))

                # Guarda os lotes das entregas desta meta antes de removê-la.
                # As fotos ficam em delivery_batches e podem ser compartilhadas quando
                # o membro envia várias metas no mesmo envio.
                cur.execute("""
                    SELECT DISTINCT batch_id
                    FROM submissions
                    WHERE goal_id=%s AND batch_id IS NOT NULL
                """, (goal_id,))
                batch_ids = [row["batch_id"] for row in cur.fetchall()]

                # Exclui todo o histórico desta meta personalizada. Isso também remove
                # imagens antigas que eventualmente estejam salvas diretamente em submissions.
                cur.execute("DELETE FROM submissions WHERE goal_id=%s", (goal_id,))

                # Agora a própria meta pode ser excluída, mesmo que já tivesse entregas.
                cur.execute("DELETE FROM goals WHERE id=%s", (goal_id,))

                # Remove apenas lotes/fotos que ficaram órfãos. Se o mesmo envio também
                # pertence a outra meta, o lote é preservado para não apagar o comprovante dela.
                if batch_ids:
                    cur.execute("""
                        DELETE FROM delivery_batches b
                        WHERE b.id = ANY(%s)
                          AND NOT EXISTS (
                              SELECT 1 FROM submissions s WHERE s.batch_id=b.id
                          )
                    """, (batch_ids,))

            conn.commit()
        except Exception:
            conn.rollback()
            app.logger.exception("Erro ao excluir meta personalizada: goal_id=%s", goal_id)
            flash("Não foi possível excluir a meta. Tente novamente.", "danger")
            if 'member_id' in locals() and member_id:
                return redirect(url_for("admin_member_goals", user_id=member_id))
            if 'cycle_id' in locals():
                return redirect(url_for("admin_cycle_detail", cycle_id=cycle_id))
            return redirect(url_for("admin_cycles"))

    flash("Meta e histórico relacionado excluídos.", "success")
    if member_id:
        return redirect(url_for("admin_member_goals", user_id=member_id))
    return redirect(url_for("admin_cycle_detail", cycle_id=cycle_id))

@app.route("/admin/submissions")
@admin_required
def admin_submissions():
    status = request.args.get("status", "pending")
    if status not in {"pending", "approved", "rejected", "all"}:
        status = "pending"
    sql = """
        SELECT s.id, s.user_id, s.amount, s.note, s.status, s.admin_note,
               s.created_at, s.reviewed_at, s.reviewed_by,
               b.ai_status, b.ai_result,
               ((b.image_data IS NOT NULL) OR (s.image_data IS NOT NULL)) AS has_image,
               ((b.image2_data IS NOT NULL) OR (s.image2_data IS NOT NULL)) AS has_image2,
               ((b.image3_data IS NOT NULL) OR (s.image3_data IS NOT NULL)) AS has_image3,
               u.name AS user_name, u.email,
               g.title AS goal_title, g.unit,
               c.title AS cycle_title
        FROM submissions s
        JOIN users u ON u.id=s.user_id
        JOIN goals g ON g.id=s.goal_id
        JOIN cycles c ON c.id=g.cycle_id
        LEFT JOIN delivery_batches b ON b.id=s.batch_id
    """
    params = []
    if status != "all":
        sql += " WHERE s.status=%s"
        params.append(status)
    sql += " ORDER BY s.id DESC"
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
    return render_template("admin_submissions.html", rows=rows, status=status)

@app.post("/admin/submissions/<int:submission_id>/revoke-ai")
@admin_required
def admin_revoke_ai(submission_id):
    """Hierarquia revoga apenas aprovações automáticas; nunca altera decisões humanas."""
    validate_csrf()
    actor = get_current_user()
    reason = (request.form.get("reason") or "").strip()[:500]
    if len(reason) < 5:
        flash("Informe o motivo da desaprovação (mínimo de 5 caracteres).", "danger")
        return redirect(url_for("admin_submissions", status="approved"))

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT s.id, s.user_id, s.status, s.reviewed_by, s.admin_note,
                       s.batch_id, g.cycle_id, b.ai_status
                FROM submissions s
                JOIN goals g ON g.id=s.goal_id
                LEFT JOIN delivery_batches b ON b.id=s.batch_id
                WHERE s.id=%s FOR UPDATE OF s
            """, (submission_id,))
            item = cur.fetchone()
            if not item:
                abort(404)
            # A marca da aprovação automática é reviewed_by NULL + nota específica.
            # Não revoga entregas antigas ou aprovadas manualmente.
            if not (item["status"] == "approved"
                    and item["reviewed_by"] is None
                    and (item["admin_note"] or "").startswith("Aprovado automaticamente")
                    and item["ai_status"] == "complete"):
                conn.rollback()
                flash("Esta entrega não possui aprovação automática ativa da IA.", "danger")
                return redirect(url_for("admin_submissions", status="approved"))

            note = f"Aprovação da IA revogada pela Hierarquia: {reason}"
            cur.execute("""
                UPDATE submissions
                SET status='rejected', admin_note=%s, reviewed_at=NOW(), reviewed_by=%s
                WHERE id=%s AND status='approved' AND reviewed_by IS NULL
            """, (note, actor["id"], submission_id))
            cur.execute("""
                INSERT INTO admin_audit_log(actor_id, actor_name, action, method, path, details)
                VALUES (%s,%s,%s,%s,%s,%s)
            """, (actor["id"], actor["name"], "revoke_ai_approval", "POST",
                  request.path, f"Entrega #{submission_id}; membro #{item['user_id']}; motivo: {reason}"))
        conn.commit()

    try:
        discord_send_goal_panel(item["user_id"], item["cycle_id"])
    except Exception:
        app.logger.exception("Discord: falha ao atualizar meta após revogação IA")
    flash("Aprovação automática desfeita. A entrega não conta mais no progresso da meta.", "success")
    return redirect(url_for("admin_submissions", status="approved"))


@app.post("/admin/submissions/<int:submission_id>/review")
@admin_required
def admin_review(submission_id):
    validate_csrf()
    decision = request.form.get("decision")
    admin_note = request.form.get("admin_note", "").strip()
    if decision not in {"approved", "rejected"}:
        abort(400)

    admin = get_current_user()
    with get_conn() as conn:
        with conn.cursor() as cur:
            # Bloqueia a linha durante a revisão para impedir duas decisões
            # concorrentes sobre a mesma entrega.
            cur.execute("""
                SELECT id, status, batch_id, user_id
                FROM submissions
                WHERE id=%s
                FOR UPDATE
            """, (submission_id,))
            submission = cur.fetchone()

            if not submission:
                abort(404)

            if submission["status"] != "pending":
                conn.rollback()
                flash("Essa atualização já foi analisada e não foi alterada novamente.", "danger")
                return redirect(request.referrer or url_for("admin_submissions"))

            # Cada atualização pode conter vários produtos/metas. Quando existe
            # batch_id, a decisão deve ser aplicada ao lote inteiro, e não
            # somente ao produto cujo botão foi clicado.
            if submission["batch_id"] is not None:
                cur.execute("""
                    SELECT id
                    FROM submissions
                    WHERE batch_id=%s
                      AND user_id=%s
                      AND status='pending'
                    FOR UPDATE
                """, (submission["batch_id"], submission["user_id"]))
                batch_rows = cur.fetchall()
                batch_ids = [row["id"] for row in batch_rows]

                if batch_ids:
                    cur.execute("""
                        UPDATE submissions
                        SET status=%s,
                            admin_note=%s,
                            reviewed_at=NOW(),
                            reviewed_by=%s
                        WHERE id = ANY(%s)
                          AND status='pending'
                    """, (decision, admin_note, admin["id"], batch_ids))
                    reviewed_count = cur.rowcount
                else:
                    reviewed_count = 0
            else:
                # Compatibilidade com entregas antigas que não possuem lote.
                cur.execute("""
                    UPDATE submissions
                    SET status=%s,
                        admin_note=%s,
                        reviewed_at=NOW(),
                        reviewed_by=%s
                    WHERE id=%s
                      AND status='pending'
                """, (decision, admin_note, admin["id"], submission_id))
                reviewed_count = cur.rowcount
        conn.commit()

    # Após a revisão, atualiza o mesmo embed da meta afetada.
    try:
        with get_conn() as discord_conn:
            with discord_conn.cursor() as discord_cur:
                discord_cur.execute("""
                    SELECT DISTINCT g.cycle_id
                    FROM submissions s JOIN goals g ON g.id=s.goal_id
                    WHERE s.id=%s OR (s.batch_id IS NOT NULL AND s.batch_id=(SELECT batch_id FROM submissions WHERE id=%s))
                """, (submission_id, submission_id))
                affected_cycles = [row["cycle_id"] for row in discord_cur.fetchall()]
        for affected_cycle_id in affected_cycles:
            discord_send_goal_panel(submission["user_id"], affected_cycle_id)
    except Exception:
        app.logger.exception("Discord: falha ao atualizar painel após revisão")

    if decision == "rejected":
        flash(
            f"Atualização recusada. {reviewed_count} produto(s) saíram de Em análise e não contam mais na porcentagem do membro.",
            "success"
        )
    else:
        flash(
            f"Atualização aprovada. {reviewed_count} produto(s) passaram de Em análise para Aprovado.",
            "success"
        )
    return redirect(request.referrer or url_for("admin_submissions"))

@app.route("/admin/registrations")
@staff_required
def admin_registrations():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, name, email, role, active, approved, created_at,
                       (profile_image IS NOT NULL) AS has_profile_image
                FROM users
                WHERE role='user' AND approved=FALSE
                ORDER BY created_at ASC
            """)
            users = cur.fetchall()
    return render_template("admin_registrations.html", users=users)

@app.route("/admin/members")
@admin_required
def admin_members():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM cycles WHERE active=TRUE ORDER BY id DESC LIMIT 1")
            cycle = cur.fetchone()

            cur.execute("""
                SELECT id, name, email, role, active, approved, created_at,
                       (profile_image IS NOT NULL) AS has_profile_image
                FROM users
                WHERE approved=TRUE
                ORDER BY LOWER(name) ASC, name ASC
            """)
            members = cur.fetchall()

            rows = []
            for member in members:
                total_target = 0.0
                total_approved = 0.0
                total_pending = 0.0
                goal_progress_sum = 0.0
                goal_pending_sum = 0.0
                goal_count = 0

                if cycle:
                    # O progresso geral precisa dar o mesmo peso a cada material.
                    # Somar quantidades brutas distorcia o percentual quando uma meta
                    # tinha muito mais unidades do que outra.
                    cur.execute("""
                        SELECT g.id, g.target, g.credit_applied,
                               COALESCE(SUM(CASE WHEN s.status='approved' THEN s.amount ELSE 0 END),0) AS approved,
                               COALESCE(SUM(CASE WHEN s.status='pending' THEN s.amount ELSE 0 END),0) AS pending
                        FROM goals g
                        LEFT JOIN submissions s
                          ON s.goal_id=g.id
                         AND s.user_id=%s
                        WHERE g.cycle_id=%s
                          AND g.user_id=%s
                        GROUP BY g.id
                        ORDER BY g.sort_order, g.id
                    """, (member["id"], cycle["id"], member["id"]))
                    goal_rows = cur.fetchall()

                    for g in goal_rows:
                        original_target = float(g["target"] or 0)
                        credit_applied = float(g.get("credit_applied") or 0)
                        required = max(original_target - credit_applied, 0)
                        approved = float(g["approved"] or 0)
                        pending = float(g["pending"] or 0)

                        total_target += required
                        total_approved += approved
                        total_pending += pending
                        goal_count += 1

                        if required <= 0:
                            approved_ratio = 1.0
                            pending_ratio = 0.0
                        else:
                            approved_ratio = min(approved / required, 1.0)
                            pending_ratio = min(pending / required, max(1.0 - approved_ratio, 0.0))

                        goal_progress_sum += approved_ratio
                        goal_pending_sum += pending_ratio

                percent = round((goal_progress_sum / goal_count) * 100) if goal_count else 0
                pending_percent = round((goal_pending_sum / goal_count) * 100) if goal_count else 0
                rows.append({
                    "id": member["id"],
                    "name": member["name"],
                    "email": member["email"],
                    "role": member["role"],
                    "has_profile_image": member.get("has_profile_image", False),
                    "active": member["active"],
                    "approved": member["approved"],
                    "created_at": member["created_at"],
                    "target": total_target,
                    "approved_total": total_approved,
                    "pending_total": total_pending,
                    "percent": percent,
                    "pending_percent": pending_percent,
                    "remaining": max(total_target - total_approved, 0),
                })

    return render_template("admin_members.html", members=rows, cycle=cycle)


@app.route("/admin/members/<int:user_id>")
@admin_required
def admin_member_detail(user_id):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, name, email, role, active, approved, created_at,
                       (profile_image IS NOT NULL) AS has_profile_image
                FROM users
                WHERE id=%s
            """, (user_id,))
            member = cur.fetchone()
            if not member:
                abort(404)

            cur.execute("SELECT * FROM cycles WHERE active=TRUE ORDER BY id DESC LIMIT 1")
            cycle = cur.fetchone()

            total_target = total_approved = total_pending = 0.0
            goals_completed = goals_total = 0
            goal_progress_sum = 0.0
            goal_pending_sum = 0.0

            if cycle:
                cur.execute("""
                    SELECT g.id, g.target, g.credit_applied,
                           COALESCE(SUM(CASE WHEN s.status='approved' THEN s.amount ELSE 0 END),0) AS approved,
                           COALESCE(SUM(CASE WHEN s.status='pending' THEN s.amount ELSE 0 END),0) AS pending
                    FROM goals g
                    LEFT JOIN submissions s ON s.goal_id=g.id AND s.user_id=%s
                    WHERE g.cycle_id=%s
                      AND g.user_id=%s
                    GROUP BY g.id
                    ORDER BY g.sort_order, g.id
                """, (user_id, cycle["id"], user_id))
                goal_rows = cur.fetchall()
                goals_total = len(goal_rows)
                for g in goal_rows:
                    original_target = float(g["target"] or 0)
                    credit_applied = float(g.get("credit_applied") or 0)
                    target = max(original_target - credit_applied, 0)
                    approved = float(g["approved"] or 0)
                    pending = float(g["pending"] or 0)
                    total_target += target
                    total_approved += approved
                    total_pending += pending

                    if target <= 0:
                        approved_ratio = 1.0
                        pending_ratio = 0.0
                        goals_completed += 1
                    else:
                        approved_ratio = min(approved / target, 1.0)
                        pending_ratio = min(pending / target, max(1.0 - approved_ratio, 0.0))
                        if approved >= target:
                            goals_completed += 1

                    goal_progress_sum += approved_ratio
                    goal_pending_sum += pending_ratio

            # Percentual geral = média do progresso de cada material, e não
            # soma de unidades de materiais diferentes.
            overall = round((goal_progress_sum / goals_total) * 100) if goals_total else 0
            overall_pending = round((goal_pending_sum / goals_total) * 100) if goals_total else 0

            cur.execute("""
                SELECT COUNT(*) FILTER (WHERE status='pending') AS pending_count,
                       COUNT(*) FILTER (WHERE status='approved') AS approved_count,
                       COUNT(*) FILTER (WHERE status='rejected') AS rejected_count,
                       COUNT(*) AS total_count
                FROM submissions
                WHERE user_id=%s
            """, (user_id,))
            submission_counts = cur.fetchone()
            cur.execute("""
                SELECT s.status, s.amount, s.created_at, g.title AS goal_title, g.unit
                FROM submissions s JOIN goals g ON g.id=s.goal_id
                WHERE s.user_id=%s ORDER BY s.created_at DESC, s.id DESC LIMIT 6
            """, (user_id,))
            recent_member_history = cur.fetchall()

    return render_template(
        "admin_member_detail.html",
        member=member,
        cycle=cycle,
        overall=overall,
        overall_pending=overall_pending,
        total_target=total_target,
        total_approved=total_approved,
        total_pending=total_pending,
        remaining=max(total_target-total_approved, 0),
        goals_completed=goals_completed,
        goals_total=goals_total,
        submission_counts=submission_counts,
        recent_member_history=recent_member_history
    )


@app.route("/admin/members/<int:user_id>/password-reset", methods=["GET", "POST"])
@admin_required
def admin_member_password_reset(user_id):
    reset_link = None
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, name, email, role, active, approved FROM users WHERE id=%s", (user_id,))
            member = cur.fetchone()
    if not member:
        abort(404)
    if member["role"] == "admin":
        abort(403)

    if request.method == "POST":
        validate_csrf()
        token = password_reset_serializer().dumps({"uid": member["id"], "email": member["email"].lower()})
        reset_link = url_for("reset_password", token=token, _external=True)
    return render_template("admin_member_password_reset.html", member=member, reset_link=reset_link)


@app.route("/admin/members/<int:user_id>/goals", methods=["GET", "POST"])
@admin_required
def admin_member_goals(user_id):
    with get_conn() as conn:
        with conn.cursor() as cur:
            # Garante que bancos criados em versões antigas tenham a coluna necessária.
            cur.execute("""
                ALTER TABLE goals
                ADD COLUMN IF NOT EXISTS user_id BIGINT REFERENCES users(id) ON DELETE CASCADE
            """)

            cur.execute("""
                SELECT id, name, email, active, approved,
                       (profile_image IS NOT NULL) AS has_profile_image
                FROM users
                WHERE id=%s
            """, (user_id,))
            member = cur.fetchone()
            if not member:
                abort(404)

            cur.execute("""
                SELECT *
                FROM cycles
                WHERE active=TRUE
                ORDER BY id DESC
                LIMIT 1
            """)
            cycle = cur.fetchone()

            if request.method == "POST":
                validate_csrf()

                if not cycle:
                    flash("Não existe meta ativa. Crie e ative uma meta primeiro.", "danger")
                    return redirect(url_for("admin_member_goals", user_id=user_id))

                selected_materials = []
                for material in PERSONAL_GOAL_CATALOG:
                    raw = (request.form.get(f"qty_{material['key']}") or "").strip().replace(",", ".")
                    if not raw:
                        continue
                    try:
                        qty = float(raw)
                    except (TypeError, ValueError):
                        qty = 0
                    if qty > 0:
                        selected_materials.append((material, qty))

                if not selected_materials:
                    flash("Informe a quantidade de pelo menos um material.", "danger")
                    return redirect(url_for("admin_member_goals", user_id=user_id))

                created = []
                try:
                    for material, target in selected_materials:
                        cur.execute("""
                            SELECT COALESCE(MAX(sort_order),0)+1 AS next_order
                            FROM goals
                            WHERE cycle_id=%s AND user_id=%s
                        """, (cycle["id"], user_id))
                        sort_order = int(cur.fetchone()["next_order"] or 1)

                        goal_key = goal_credit_key(material["title"])
                        cur.execute("""
                            SELECT id, balance
                            FROM member_goal_credits
                            WHERE user_id=%s AND goal_key=%s AND unit=%s
                            FOR UPDATE
                        """, (user_id, goal_key, material["unit"]))
                        credit_row = cur.fetchone()
                        credit_applied = float(credit_row["balance"] or 0) if credit_row else 0

                        if credit_row and abs(credit_applied) > 1e-9:
                            cur.execute("""
                                UPDATE member_goal_credits
                                SET balance=0, updated_at=NOW()
                                WHERE id=%s
                            """, (credit_row["id"],))

                        cur.execute("""
                            INSERT INTO goals (
                                cycle_id, title, category, target, unit, icon,
                                sort_order, user_id, credit_applied, closed
                            )
                            VALUES (%s,%s,'MATERIAL',%s,%s,%s,%s,%s,%s,FALSE)
                            RETURNING id
                        """, (
                            cycle["id"], material["title"], target, material["unit"],
                            material["icon"], sort_order, user_id, credit_applied
                        ))
                        new_goal_id = cur.fetchone()["id"]

                        if abs(credit_applied) > 1e-9:
                            cur.execute("""
                                UPDATE goal_closures
                                SET applied_to_goal_id=%s, consumed_at=NOW()
                                WHERE user_id=%s
                                  AND unit=%s
                                  AND LOWER(REGEXP_REPLACE(TRIM(goal_title), '\\s+', ' ', 'g'))=%s
                                  AND consumed_at IS NULL
                                  AND carried_balance <> 0
                            """, (new_goal_id, user_id, material["unit"], goal_key))

                        created.append(material["title"])

                    conn.commit()
                except Exception:
                    conn.rollback()
                    app.logger.exception("Erro ao criar metas padronizadas: user_id=%s cycle_id=%s", user_id, cycle["id"])
                    flash("Não foi possível criar as metas. Tente novamente.", "danger")
                    return redirect(url_for("admin_member_goals", user_id=user_id))

                if created:
                    try:
                        with get_conn() as notify_conn:
                            with notify_conn.cursor() as notify_cur:
                                create_member_notification(
                                    notify_cur,
                                    user_id,
                                    "Suas metas foram atualizadas",
                                    f"{len(created)} nova(s) meta(s) foram adicionadas em “{cycle['title']}”: " + ", ".join(created) + ".",
                                    url_for("dashboard"),
                                    f"goals:{cycle['id']}:{user_id}:" + "-".join(sorted(created)),
                                )
                            notify_conn.commit()
                    except Exception:
                        app.logger.exception("Metas criadas, mas falhou notificação interna para user_id=%s", user_id)

                    try:
                        send_push_to_user(
                            user_id,
                            "Suas metas foram atualizadas",
                            f"{len(created)} nova(s) meta(s) foram adicionadas em “{cycle['title']}”. Toque para conferir.",
                            url_for("dashboard", _external=True),
                        )
                    except Exception:
                        app.logger.exception("Metas criadas, mas falhou push para user_id=%s", user_id)

                if created:
                    discord_send_goal_panel(user_id, cycle["id"])
                flash(f"{len(created)} meta(s) criada(s): " + ", ".join(created) + ".", "success")
                return redirect(url_for("admin_member_goals", user_id=user_id))

            goals = []
            if cycle:
                cur.execute("""
                    SELECT g.*,
                           COALESCE(SUM(CASE WHEN s.status='approved' THEN s.amount ELSE 0 END),0) AS approved,
                           COALESCE(SUM(CASE WHEN s.status='pending' THEN s.amount ELSE 0 END),0) AS pending,
                           COALESCE(SUM(CASE WHEN s.status='rejected' THEN s.amount ELSE 0 END),0) AS rejected
                    FROM goals g
                    LEFT JOIN submissions s
                      ON s.goal_id=g.id
                     AND s.user_id=%s
                    WHERE g.cycle_id=%s
                      AND g.user_id=%s
                    GROUP BY g.id
                    ORDER BY g.sort_order, g.id
                """, (user_id, cycle["id"], user_id))
                rows = cur.fetchall()

                for g in rows:
                    target = float(g["target"] or 0)
                    credit_applied = float(g.get("credit_applied") or 0)
                    required = max(target - credit_applied, 0)
                    approved = float(g["approved"] or 0)
                    pending = float(g["pending"] or 0)
                    remaining = max(required - approved, 0)
                    surplus = max(approved - required, 0)
                    percent = min(100, round((approved / required) * 100)) if required else 100

                    goals.append({
                        **dict(g),
                        "target_f": target,
                        "credit_applied_f": credit_applied,
                        "required_f": required,
                        "approved_f": approved,
                        "pending_f": pending,
                        "remaining": remaining,
                        "surplus": surplus,
                        "difference": surplus if surplus > 0 else (-remaining if remaining > 0 else 0),
                        "percent": percent,
                        "complete": required <= 0 or approved >= required,
                    })

            cur.execute("""
                SELECT id, goal_title, unit, balance
                FROM member_goal_credits
                WHERE user_id=%s AND ABS(balance)>0
                ORDER BY goal_title ASC
            """, (user_id,))
            credits = cur.fetchall()

    return render_template(
        "admin_member_goals.html",
        member=member,
        cycle=cycle,
        goals=goals,
        credits=credits,
        personal_goal_catalog=PERSONAL_GOAL_CATALOG
    )




@app.post("/admin/members/<int:user_id>/goals/close")
@admin_required
def admin_member_goals_close(user_id):
    validate_csrf()
    admin = get_current_user()

    with get_conn() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id, name, role, approved, active FROM users WHERE id=%s", (user_id,))
                member = cur.fetchone()
                if not member:
                    conn.rollback()
                    flash("Membro não encontrado. Atualize a lista de membros e tente novamente.", "danger")
                    return redirect(url_for("admin_members"))

                cur.execute("SELECT * FROM cycles WHERE active=TRUE ORDER BY id DESC LIMIT 1")
                cycle = cur.fetchone()
                if not cycle:
                    flash("Não existe meta ativa para fechar.", "danger")
                    return redirect(url_for("admin_member_goals", user_id=user_id))

                cur.execute("""
                    SELECT COUNT(*) AS c
                    FROM submissions s
                    JOIN goals g ON g.id=s.goal_id
                    WHERE s.user_id=%s
                      AND g.cycle_id=%s
                      AND g.user_id=%s
                      AND g.closed=FALSE
                      AND s.status='pending'
                """, (user_id, cycle["id"], user_id))
                if int(cur.fetchone()["c"] or 0) > 0:
                    flash("Ainda existem entregas Em análise. Aprove ou recuse tudo antes de fechar a meta.", "danger")
                    return redirect(url_for("admin_member_goals", user_id=user_id))

                # Primeiro trava somente as linhas de metas. O PostgreSQL pode
                # rejeitar FOR UPDATE em consultas que misturam agregação/subquery.
                cur.execute("""
                    SELECT g.*
                    FROM goals g
                    WHERE g.cycle_id=%s
                      AND g.user_id=%s
                      AND g.closed=FALSE
                    ORDER BY g.sort_order,g.id
                    FOR UPDATE
                """, (cycle["id"], user_id))
                rows = cur.fetchall()

                # Soma os aprovados separadamente para manter o fechamento simples
                # e compatível com o PostgreSQL/Neon.
                for row in rows:
                    cur.execute("""
                        SELECT COALESCE(SUM(amount),0) AS approved
                        FROM submissions
                        WHERE goal_id=%s
                          AND user_id=%s
                          AND status='approved'
                    """, (row["id"], user_id))
                    row["approved"] = cur.fetchone()["approved"]

                if not rows:
                    flash("Não há metas abertas deste membro para fechar.", "danger")
                    return redirect(url_for("admin_member_goals", user_id=user_id))

                positive_generated = 0
                negative_generated = 0
                closed_count = 0

                for g in rows:
                    target = float(g["target"] or 0)
                    credit_applied = float(g.get("credit_applied") or 0)
                    required_target = max(target - credit_applied, 0)
                    approved = float(g["approved"] or 0)
                    surplus = max(approved - required_target, 0)
                    shortfall = max(required_target - approved, 0)

                    # V25: decisão simples por produto.
                    # "carry" leva a diferença real para a próxima meta;
                    # "zero" encerra o produto sem gerar saldo.
                    close_action = (request.form.get(f"carry_{g['id']}") or "carry").strip().lower()
                    signed_balance = 0
                    if close_action == "carry":
                        if surplus > 0:
                            signed_balance = surplus
                        elif shortfall > 0:
                            signed_balance = -shortfall

                    cur.execute("""
                        INSERT INTO goal_closures(
                            user_id, cycle_id, goal_id, goal_title, unit,
                            target, credit_applied, required_target, approved,
                            surplus, shortfall, carried_balance, closed_by
                        )
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (goal_id) DO NOTHING
                    """, (
                        user_id, cycle["id"], g["id"], g["title"], g["unit"],
                        target, credit_applied, required_target, approved,
                        surplus, shortfall, signed_balance, admin["id"]
                    ))

                    if cur.rowcount:
                        closed_count += 1

                        if signed_balance > 0:
                            positive_generated += signed_balance
                        elif signed_balance < 0:
                            negative_generated += abs(signed_balance)

                        if abs(signed_balance) > 1e-9:
                            cur.execute("""
                                INSERT INTO member_goal_credits(
                                    user_id, goal_key, goal_title, unit, balance
                                )
                                VALUES (%s,%s,%s,%s,%s)
                                ON CONFLICT (user_id, goal_key, unit)
                                DO UPDATE SET
                                    balance=member_goal_credits.balance+EXCLUDED.balance,
                                    goal_title=EXCLUDED.goal_title,
                                    updated_at=NOW()
                            """, (
                                user_id, goal_credit_key(g["title"]), g["title"],
                                g["unit"], signed_balance
                            ))

                    cur.execute("UPDATE goals SET closed=TRUE WHERE id=%s", (g["id"],))

            conn.commit()
        except HTTPException:
            conn.rollback()
            raise
        except Exception as exc:
            conn.rollback()
            app.logger.exception("Erro ao fechar metas do membro: user_id=%s", user_id)
            flash(f"Não foi possível fechar a meta ({type(exc).__name__}). Tente novamente.", "danger")
            return redirect(url_for("admin_member_goals", user_id=user_id))

    flash(
        f"Fechamento concluído: {closed_count} meta(s). "
        f"Saldo positivo: +{positive_generated:g}. "
        f"Saldo negativo: -{negative_generated:g}.",
        "success"
    )
    return redirect(url_for("admin_member_history", user_id=user_id))


@app.post("/admin/members/<int:user_id>/credits/<int:credit_id>/adjust")
@admin_required
def admin_member_credit_adjust(user_id, credit_id):
    validate_csrf()

    raw = (request.form.get("balance") or "").strip().replace(",", ".")
    try:
        new_balance = float(raw)
    except (TypeError, ValueError):
        flash("Informe um saldo válido.", "danger")
        return redirect(request.referrer or url_for("admin_member_goals", user_id=user_id))

    with get_conn() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT id, goal_title, unit
                    FROM member_goal_credits
                    WHERE id=%s AND user_id=%s
                    FOR UPDATE
                """, (credit_id, user_id))
                credit = cur.fetchone()
                if not credit:
                    flash("Saldo não encontrado.", "danger")
                    return redirect(request.referrer or url_for("admin_member_goals", user_id=user_id))

                if abs(new_balance) <= 1e-9:
                    cur.execute("DELETE FROM member_goal_credits WHERE id=%s", (credit_id,))
                else:
                    cur.execute("""
                        UPDATE member_goal_credits
                        SET balance=%s, updated_at=NOW()
                        WHERE id=%s
                    """, (new_balance, credit_id))
            conn.commit()
        except Exception as exc:
            conn.rollback()
            app.logger.exception("Erro ao ajustar saldo: user_id=%s credit_id=%s", user_id, credit_id)
            flash(f"Não foi possível ajustar o saldo ({type(exc).__name__}).", "danger")
            return redirect(request.referrer or url_for("admin_member_goals", user_id=user_id))

    flash(
        f"Saldo de {credit['goal_title']} atualizado para {new_balance:+g} {credit['unit']}."
        if abs(new_balance) > 1e-9 else
        f"Saldo de {credit['goal_title']} zerado.",
        "success"
    )
    return redirect(request.referrer or url_for("admin_member_goals", user_id=user_id))


@app.post("/admin/members/<int:user_id>/credits/<int:credit_id>/delete")
@admin_required
def admin_member_credit_delete(user_id, credit_id):
    validate_csrf()

    with get_conn() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT id, user_id, goal_title, unit, balance
                    FROM member_goal_credits
                    WHERE id=%s AND user_id=%s
                    FOR UPDATE
                """, (credit_id, user_id))
                credit = cur.fetchone()

                if not credit:
                    flash("Saldo não encontrado ou já removido.", "danger")
                    return redirect(request.referrer or url_for("admin_member_goals", user_id=user_id))

                cur.execute(
                    "DELETE FROM member_goal_credits WHERE id=%s AND user_id=%s",
                    (credit_id, user_id)
                )

            conn.commit()
        except HTTPException:
            conn.rollback()
            raise
        except Exception as exc:
            conn.rollback()
            app.logger.exception(
                "Erro ao excluir saldo manual: user_id=%s credit_id=%s",
                user_id, credit_id
            )
            flash(f"Não foi possível excluir o saldo ({type(exc).__name__}).", "danger")
            return redirect(request.referrer or url_for("admin_member_goals", user_id=user_id))

    flash(
        f"Saldo de {credit['goal_title']} removido. Ele não será aplicado na próxima meta.",
        "success"
    )
    return redirect(request.referrer or url_for("admin_member_goals", user_id=user_id))


@app.post("/admin/members/<int:user_id>/closures/<int:closure_id>/delete")
@admin_required
def admin_member_closure_delete(user_id, closure_id):
    validate_csrf()

    with get_conn() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT gc.*, g.id AS source_goal_id, g.title AS source_goal_title,
                           g.unit AS source_goal_unit
                    FROM goal_closures gc
                    JOIN goals g ON g.id=gc.goal_id
                    WHERE gc.id=%s
                      AND gc.user_id=%s
                      AND gc.consumed_at IS NULL
                    FOR UPDATE OF gc, g
                """, (closure_id, user_id))
                closure = cur.fetchone()

                if not closure:
                    flash("Fechamento não encontrado.", "danger")
                    return redirect(url_for("admin_member_history", user_id=user_id))

                carried = float(closure.get("carried_balance") or 0)

                # Compatibilidade com fechamentos antigos (V16–V20), que ainda
                # não gravavam exatamente o saldo transportado.
                if abs(carried) <= 1e-9:
                    surplus = float(closure.get("surplus") or 0)
                    shortfall = float(closure.get("shortfall") or 0)
                    if surplus > 0:
                        carried = surplus
                    elif shortfall > 0:
                        carried = -shortfall

                remaining = carried
                goal_key = goal_credit_key(closure["goal_title"])
                unit = closure["unit"]

                # Primeiro desfaz a parte que ainda está parada no saldo.
                cur.execute("""
                    SELECT id, balance
                    FROM member_goal_credits
                    WHERE user_id=%s AND goal_key=%s AND unit=%s
                    FOR UPDATE
                """, (user_id, goal_key, unit))
                credit_row = cur.fetchone()

                if credit_row and abs(remaining) > 1e-9:
                    balance = float(credit_row["balance"] or 0)

                    if remaining > 0 and balance > 0:
                        take = min(balance, remaining)
                        balance -= take
                        remaining -= take
                    elif remaining < 0 and balance < 0:
                        take = min(abs(balance), abs(remaining))
                        balance += take
                        remaining += take

                    cur.execute("""
                        UPDATE member_goal_credits
                        SET balance=%s, updated_at=NOW()
                        WHERE id=%s
                    """, (balance, credit_row["id"]))

                # Se o saldo já foi consumido por uma meta posterior, desfaz a
                # aplicação naquela meta. Assim a quantidade necessária se ajusta.
                if abs(remaining) > 1e-9:
                    cur.execute("""
                        SELECT id, credit_applied
                        FROM goals
                        WHERE user_id=%s
                          AND LOWER(REGEXP_REPLACE(TRIM(title), '\\s+', ' ', 'g'))=%s
                          AND unit=%s
                          AND id>%s
                          AND (
                              (%s > 0 AND credit_applied > 0)
                              OR
                              (%s < 0 AND credit_applied < 0)
                          )
                        ORDER BY id ASC
                        FOR UPDATE
                    """, (
                        user_id, goal_key, unit, closure["goal_id"],
                        remaining, remaining
                    ))
                    later_goals = cur.fetchall()

                    for later in later_goals:
                        if abs(remaining) <= 1e-9:
                            break

                        applied = float(later["credit_applied"] or 0)

                        if remaining > 0 and applied > 0:
                            take = min(applied, remaining)
                            applied -= take
                            remaining -= take
                        elif remaining < 0 and applied < 0:
                            take = min(abs(applied), abs(remaining))
                            applied += take
                            remaining += take
                        else:
                            continue

                        cur.execute(
                            "UPDATE goals SET credit_applied=%s WHERE id=%s",
                            (applied, later["id"])
                        )

                # Se ainda restar valor sem conseguir desfazer, não apagamos.
                # Isso evita corromper o extrato em cenários antigos/atípicos.
                if abs(remaining) > 1e-6:
                    conn.rollback()
                    flash(
                        "Não foi possível excluir este fechamento porque parte do saldo já foi usada "
                        "de uma forma que não pôde ser revertida automaticamente.",
                        "danger"
                    )
                    return redirect(url_for("admin_member_history", user_id=user_id))

                # Reabre a meta original para permitir correção e novo fechamento.
                cur.execute("UPDATE goals SET closed=FALSE WHERE id=%s", (closure["goal_id"],))
                cur.execute("DELETE FROM goal_closures WHERE id=%s", (closure_id,))

            conn.commit()
        except HTTPException:
            conn.rollback()
            raise
        except Exception as exc:
            conn.rollback()
            app.logger.exception(
                "Erro ao excluir fechamento: user_id=%s closure_id=%s",
                user_id, closure_id
            )
            flash(f"Não foi possível excluir o fechamento ({type(exc).__name__}).", "danger")
            return redirect(url_for("admin_member_history", user_id=user_id))

    flash("Fechamento excluído manualmente e saldo relacionado desfeito.", "success")
    return redirect(url_for("admin_member_history", user_id=user_id))


@app.route("/admin/members/<int:user_id>/history")
@admin_required
def admin_member_history(user_id):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, name, email, active, approved,
                       (profile_image IS NOT NULL) AS has_profile_image
                FROM users
                WHERE id=%s
            """, (user_id,))
            member = cur.fetchone()
            if not member:
                abort(404)

            cur.execute("""
                SELECT s.id, s.amount, s.note, s.status, s.admin_note,
                       s.created_at, s.reviewed_at,
                       ((b.image_data IS NOT NULL) OR (s.image_data IS NOT NULL)) AS has_image,
                       ((b.image2_data IS NOT NULL) OR (s.image2_data IS NOT NULL)) AS has_image2,
                       ((b.image3_data IS NOT NULL) OR (s.image3_data IS NOT NULL)) AS has_image3,
                       g.title AS goal_title, g.unit,
                       c.title AS cycle_title
                FROM submissions s
                JOIN goals g ON g.id=s.goal_id
                JOIN cycles c ON c.id=g.cycle_id
                LEFT JOIN delivery_batches b ON b.id=s.batch_id
                WHERE s.user_id=%s
                ORDER BY s.created_at DESC, s.id DESC
            """, (user_id,))
            history = cur.fetchall()

            cur.execute("""
                SELECT gc.*, c.title AS cycle_title, c.start_date, c.end_date
                FROM goal_closures gc
                JOIN cycles c ON c.id=gc.cycle_id
                WHERE gc.user_id=%s
                ORDER BY gc.closed_at DESC, gc.id DESC
            """, (user_id,))
            closures = cur.fetchall()

            cur.execute("""
                SELECT id, goal_title, unit, balance, updated_at
                FROM member_goal_credits
                WHERE user_id=%s AND ABS(balance)>0
                ORDER BY goal_title ASC
            """, (user_id,))
            credits = cur.fetchall()

    return render_template(
        "admin_member_history.html",
        member=member,
        history=history,
        closures=closures,
        credits=credits
    )



@app.route("/admin/permissions")
@admin_required
def admin_permissions():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, name, email, role, active, approved, created_at,
                       (profile_image IS NOT NULL) AS has_profile_image
                FROM users
                WHERE approved=TRUE
                ORDER BY CASE WHEN role='admin' THEN 0 WHEN role='manager' THEN 1 ELSE 2 END, name ASC
            """)
            users = cur.fetchall()
    return render_template("admin_permissions.html", users=users)


@app.route("/admin/users")
@admin_required
def admin_users():
    return redirect(url_for("admin_members"))


@app.post("/admin/members/<int:user_id>/delete")
@admin_required
def admin_member_delete(user_id):
    validate_csrf()
    current = get_current_user()

    if int(user_id) == int(current["id"]):
        flash("Você não pode excluir sua própria conta por esta tela.", "danger")
        return redirect(url_for("admin_members"))

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, name, email, role
                FROM users
                WHERE id=%s
            """, (user_id,))
            member = cur.fetchone()

            if not member:
                abort(404)

            if member["role"] == "admin":
                flash("Para excluir um administrador, remova primeiro a permissão Admin.", "danger")
                return redirect(url_for("admin_permissions"))

            # A exclusão do usuário remove entregas e lotes vinculados por CASCADE.
            cur.execute("DELETE FROM users WHERE id=%s", (user_id,))
        conn.commit()

    flash(f"Membro '{member['name']}' excluído totalmente do sistema.", "success")
    return redirect(url_for("admin_members"))


@app.post("/admin/users/<int:user_id>/toggle")
@admin_required
def admin_user_toggle(user_id):
    validate_csrf()
    if int(user_id) == int(get_current_user()["id"]):
        flash("Você não pode desativar sua própria conta.", "danger")
        return redirect(url_for("admin_users"))
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE users SET active=NOT active WHERE id=%s", (user_id,))
        conn.commit()
    flash("Status do usuário alterado.", "success")
    return redirect(url_for("admin_users"))

@app.post("/admin/users/<int:user_id>/approve")
@staff_required
def admin_user_approve(user_id):
    validate_csrf()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE users
                SET approved=TRUE, active=TRUE
                WHERE id=%s
            """, (user_id,))
        conn.commit()
    if os.getenv("DISCORD_BOT_TOKEN"):
        try:
            discord_ensure_channel(user_id)
        except Exception:
            app.logger.exception("Discord: falha ao criar canal do novo membro %s", user_id)
    flash("Membro aprovado e liberado para acessar o painel.", "success")
    return redirect(request.referrer or url_for("admin_registrations"))

@app.post("/admin/users/<int:user_id>/reject")
@staff_required
def admin_user_reject(user_id):
    validate_csrf()
    # Uma solicitação recusada não deve continuar aparecendo como pendente.
    # Como o usuário ainda não foi aprovado, removemos o cadastro pendente;
    # isso também permite que ele faça uma nova solicitação no futuro.
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                DELETE FROM users
                WHERE id=%s AND role='user' AND approved=FALSE
                RETURNING name
            """, (user_id,))
            rejected = cur.fetchone()
        conn.commit()

    if rejected:
        flash("Cadastro recusado e removido das solicitações pendentes.", "success")
    else:
        flash("Esse cadastro não está mais pendente ou não pode ser recusado.", "danger")
    return redirect(url_for("admin_registrations"))

@app.post("/admin/users/<int:user_id>/make-admin")
@admin_required
def admin_user_make_admin(user_id):
    validate_csrf()
    if int(user_id) == int(get_current_user()["id"]):
        return redirect(url_for("admin_users"))
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE users
                SET role='admin', approved=TRUE, active=TRUE
                WHERE id=%s
            """, (user_id,))
        conn.commit()
    flash("Permissão de administrador concedida.", "success")
    return redirect(url_for("admin_permissions"))

@app.post("/admin/users/<int:user_id>/make-manager")
@admin_required
def admin_user_make_manager(user_id):
    validate_csrf()
    if int(user_id) == int(get_current_user()["id"]):
        flash("Você não pode alterar seu próprio cargo por esta tela.", "danger")
        return redirect(url_for("admin_permissions"))

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE users
                SET role='manager', approved=TRUE, active=TRUE
                WHERE id=%s AND role<>'admin'
            """, (user_id,))
        conn.commit()

    flash("Cargo Gerente concedido. A conta terá acesso apenas a Cadastros, Calculadora e Compras & Vendas.", "success")
    return redirect(url_for("admin_permissions"))


@app.post("/admin/users/<int:user_id>/remove-manager")
@admin_required
def admin_user_remove_manager(user_id):
    validate_csrf()
    if int(user_id) == int(get_current_user()["id"]):
        flash("Você não pode alterar seu próprio cargo por esta tela.", "danger")
        return redirect(url_for("admin_permissions"))

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE users
                SET role='user', approved=TRUE, active=TRUE
                WHERE id=%s AND role='manager'
            """, (user_id,))
        conn.commit()

    flash("Cargo Gerente removido. A conta voltou a ser Membro.", "success")
    return redirect(url_for("admin_permissions"))


@app.post("/admin/users/<int:user_id>/make-investigator")
@admin_required
def admin_user_make_investigator(user_id):
    validate_csrf()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE users SET role='investigator' WHERE id=%s AND role<>'admin' AND approved=TRUE", (user_id,))
        conn.commit()
    return redirect(url_for("admin_permissions"))

@app.post("/admin/users/<int:user_id>/remove-investigator")
@admin_required
def admin_user_remove_investigator(user_id):
    validate_csrf()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE users SET role='user' WHERE id=%s AND role='investigator'", (user_id,))
        conn.commit()
    return redirect(url_for("admin_permissions"))

@app.post("/admin/users/<int:user_id>/remove-admin")
@admin_required
def admin_user_remove_admin(user_id):
    validate_csrf()
    if int(user_id) == int(get_current_user()["id"]):
        flash("Você não pode remover sua própria permissão administrativa.", "danger")
        return redirect(url_for("admin_users"))
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE users
                SET role='user', approved=TRUE, active=TRUE
                WHERE id=%s
            """, (user_id,))
        conn.commit()
    flash("Permissão administrativa removida. A conta voltou a ser membro.", "success")
    return redirect(url_for("admin_permissions"))





@app.after_request
def veterani_admin_audit(response):
    try:
        if request.method in ('POST','PUT','PATCH','DELETE') and request.path.startswith('/admin') and response.status_code < 400:
            user = get_current_user()
            if user and user.get('role') in ('admin','manager'):
                with get_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute("""INSERT INTO admin_audit_log(actor_id,actor_name,action,method,path,details)
                                     VALUES(%s,%s,%s,%s,%s,%s)""",
                                    (user['id'], user['name'], request.endpoint or 'admin_action', request.method, request.path,
                                     json.dumps({'form_keys':[k for k in request.form.keys() if k not in ('password','_csrf')]}, ensure_ascii=False)))
                    conn.commit()
    except Exception:
        app.logger.exception('Falha não crítica no log de auditoria')
    return response

@app.route('/admin/auditoria')
@admin_required
def admin_audit():
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("""CREATE TABLE IF NOT EXISTS admin_audit_log (
                    id BIGSERIAL PRIMARY KEY, actor_id BIGINT REFERENCES users(id) ON DELETE SET NULL,
                    actor_name TEXT, action TEXT NOT NULL, method TEXT NOT NULL, path TEXT NOT NULL,
                    details TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
                cur.execute("SELECT * FROM admin_audit_log ORDER BY created_at DESC, id DESC LIMIT 300")
                rows=cur.fetchall()
            conn.commit()
    except Exception:
        app.logger.exception("Falha ao carregar auditoria")
        rows=[]
        flash("Auditoria temporariamente indisponível; as demais áreas continuam funcionando.", "warning")
    return render_template('admin_audit.html', rows=rows)

@app.route('/admin/exportar/<kind>')
@admin_required
def admin_export(kind):
    queries={
      'membros': ("SELECT id,name,email,role,active,approved,created_at FROM users ORDER BY name", ['id','name','email','role','active','approved','created_at']),
      'entregas': ("SELECT s.id,u.name AS membro,g.title AS material,s.amount,g.unit,s.status,s.note,s.admin_note,s.created_at,s.reviewed_at FROM submissions s JOIN users u ON u.id=s.user_id JOIN goals g ON g.id=s.goal_id ORDER BY s.created_at DESC", ['id','membro','material','amount','unit','status','note','admin_note','created_at','reviewed_at']),
      'metas': ("SELECT g.id,u.name AS membro,c.title AS ciclo,g.title AS material,g.target,g.unit,g.closed FROM goals g LEFT JOIN users u ON u.id=g.user_id JOIN cycles c ON c.id=g.cycle_id ORDER BY g.id DESC", ['id','membro','ciclo','material','target','unit','closed']),
      'vendas': ("SELECT * FROM trade_records ORDER BY record_date DESC,id DESC", None),
    }
    if kind not in queries: abort(404)
    q, fields=queries[kind]
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(q); rows=cur.fetchall()
    if fields is None: fields=list(rows[0].keys()) if rows else ['id']
    out=StringIO(); w=csv.DictWriter(out,fieldnames=fields,extrasaction='ignore'); w.writeheader()
    for row in rows: w.writerow({k: row.get(k) for k in fields})
    data=('\ufeff'+out.getvalue()).encode('utf-8')
    return send_file(BytesIO(data), mimetype='text/csv; charset=utf-8', as_attachment=True, download_name=f'veterani-{kind}-{date.today().isoformat()}.csv')

CALC_PRODUCTS = [
    {'id': 'ak103', 'name': 'AK-103', 'materials': [['Fios de Cobre', 2], ['Real Sujo', 2000], ['Peças de Arma Média', 1], ['Mola de Metal', 2], ['Tubo de Plástico', 2], ['Parafusos Pequenos', 2], ['Mecanismo de Gatilho', 1]]},
    {'id': 'tar21', 'name': 'TAR-21', 'materials': [['Receptor Inferior Usinado', 1], ['Fios de Cobre', 3], ['Real Sujo', 3000], ['Peças de Arma Pesada', 1], ['Receptor Inferior', 1], ['Mola de Metal', 3], ['Tubo de Plástico', 3], ['Parafusos Pequenos', 3]]},
    {'id': 'qbz95', 'name': 'QBZ-95', 'materials': [['Fios de Cobre', 5], ['Real Sujo', 5000], ['Peças de Arma Pesada', 1], ['Receptor Inferior', 1], ['Mola de Metal', 5], ['Tubo de Plástico', 5], ['Parafusos Pequenos', 5], ['Mecanismo de Gatilho', 1]]},
    {'id': 'm4a4', 'name': 'M4A4', 'materials': [['Receptor Inferior Usinado', 1], ['Fios de Cobre', 8], ['Real Sujo', 10000], ['Peças de Arma Pesada', 1], ['Receptor Inferior', 1], ['Peças de Arma Média', 1], ['Tubo de Plástico', 8], ['Parafusos Pequenos', 8], ['Mecanismo de Gatilho', 1]]},
    {'id': 'm32', 'name': 'M32', 'materials': [['Receptor Inferior Usinado', 1], ['Fios de Cobre', 12], ['Real Sujo', 15000], ['Peças de Arma Pesada', 3], ['Receptor Inferior', 1], ['Tubo de Plástico', 12], ['Parafusos Pequenos', 12], ['Mecanismo de Gatilho', 1]]},
    {'id': 'tec9', 'name': 'TEC-9', 'materials': [['Fios de Cobre', 1], ['Real Sujo', 3500], ['Peças de Arma Leve', 1], ['Mola de Metal', 1], ['Tubo de Plástico', 1], ['Parafusos Pequenos', 1], ['Mecanismo de Gatilho', 1], ['Talas de Madeira', 1]]},
    {'id': 'c4', 'name': 'C4', 'materials': [['Real Sujo', 500], ['Explosivos', 4]]},
    {'id': 'pecas_media', 'name': 'Peças de Arma Média', 'materials': [['Alumínio', 30], ['Cobre', 30], ['Real Sujo', 1000], ['Vidro', 30], ['Borracha', 30], ['Corpo de Sub', 1], ['Peças de Armas', 1]]},
    {'id': 'pecas_leve', 'name': 'Peças de Arma Leve', 'materials': [['Alumínio', 25], ['Cobre', 25], ['Real Sujo', 1000], ['Vidro', 25], ['Corpo de Pistola', 1], ['Borracha', 25], ['Peças de Armas', 2]]},
    {'id': 'pecas_armas', 'name': 'Peças de Armas', 'materials': [['Real Sujo', 1000], ['Engrenagem', 1], ['Sucata de Metal', 175]]},
    {'id': 'corpo_sub', 'name': 'Corpo de Sub', 'materials': [['Real Sujo', 500], ['Peças de Armas', 6]]},
    {'id': 'parafusos', 'name': 'Parafusos Pequenos', 'materials': [['Real Sujo', 300], ['Barra de Ferro', 3]]},
    {'id': 'sucata', 'name': 'Sucata de Metal (lote de 10)', 'materials': [['Minério de Bauxita', 2], ['Calcopirita', 2], ['Barra de Ferro', 1]]},
    {'id': 'mola', 'name': 'Mola de Metal', 'materials': [['Alumínio', 15], ['Barra de Ferro', 6]]},
    {'id': 'explosivos', 'name': 'Explosivos', 'materials': [['Vidro', 35], ['Frasco de Pólvora', 10], ['Plástico', 35], ['Fita Adesiva', 3], ['Lixo Eletrônico', 1]]},
    {'id': 'gazua', 'name': 'Gazua', 'materials': [['Alumínio', 30], ['Cobre', 30], ['Chapa de Metal', 2]]},
    {'id': 'corpo_rifle', 'name': 'Corpo de Rifle', 'materials': [['Real Sujo', 1000], ['Peças de Armas', 6]]},
    {'id': 'pecas_pesada', 'name': 'Peças de Arma Pesada', 'materials': [['Alumínio', 75], ['Cobre', 75], ['Real Sujo', 1000], ['Plástico', 125], ['Corpo de Rifle', 1], ['Borracha', 125], ['Peças de Armas', 2]]},
    {'id': 'corpo_pistola', 'name': 'Corpo de Pistola', 'materials': [['Real Sujo', 500], ['Peças de Armas', 3]]},
    {'id': 'mecanismo_gatilho', 'name': 'Mecanismo de Gatilho', 'materials': [['Alumínio', 140], ['Cobre', 150], ['Real Sujo', 625], ['Sucata de Metal', 20]]},
    {'id': 'receptor_inferior', 'name': 'Receptor Inferior', 'materials': [['Alumínio', 140], ['Cobre', 150], ['Real Sujo', 625], ['Sucata de Metal', 20]]},
    {'id': 'receptor_inferior_usinado', 'name': 'Receptor Inferior Usinado', 'materials': [['Alumínio', 140], ['Cobre', 150], ['Real Sujo', 625], ['Sucata de Metal', 20]]},
    {'id': 'fios_cobre', 'name': 'Fios de Cobre', 'materials': [['Cobre', 10], ['Real Sujo', 300]]},
    {'id': 'tubo_plastico', 'name': 'Tubo de Plástico', 'materials': [['Real Sujo', 300], ['Plástico', 10]]},
    {'id': 'talas_madeira', 'name': 'Talas de Madeira', 'materials': [['Alumínio', 140], ['Cobre', 150], ['Real Sujo', 625], ['Sucata de Metal', 20]]},
]
CALC_TYPES = ["CPF", "CNPJ", "Parceria", "Aliança"]

def render_calculator_app():
    prices = {p["id"]: TRADE_PRODUCTS.get(p["name"], {}) for p in CALC_PRODUCTS}
    return render_template("admin_calculator_app.html", products=CALC_PRODUCTS, categories=CALC_TYPES, prices=prices, can_edit=get_current_user()["role"] == "admin")

@app.post("/admin/calculadora/precos")
@admin_required
def calculator_prices_save():
    validate_csrf()
    values = []
    for product in CALC_PRODUCTS:
        for category in CALC_TYPES:
            raw = request.form.get(product["id"] + "_" + category, "").strip()
            try:
                value = Decimal(raw) if raw else None
                if value is not None and (not value.is_finite() or value < 0 or value >= Decimal("100000000000000") or value != value.quantize(Decimal("0.01"))):
                    raise ValueError()
            except (InvalidOperation, ValueError):
                abort(400, "Preço inválido")
            values.append((product["id"], category, value))
    with get_conn() as conn:
        with conn.cursor() as cur:
            for product, category, value in values:
                if value is None:
                    cur.execute("DELETE FROM calculator_prices WHERE product=%s AND category=%s", (product, category))
                else:
                    cur.execute("INSERT INTO calculator_prices(product,category,price) VALUES (%s,%s,%s) ON CONFLICT(product,category) DO UPDATE SET price=EXCLUDED.price", (product,category,value))
    return redirect(url_for("admin_calculator_app"))

@app.route("/calculadora")
@login_required
def calculator():
    return render_template("admin_calculator.html", calculator_member=True)


@app.route("/calculadora/app")
@login_required
def calculator_app():
    return render_calculator_app()



def parse_trade_number(raw):
    value = (raw or "").strip()
    if not value:
        return 0.0
    # Aceita "1.234,56", "1234,56", "1234.56" e valores com R$.
    value = re.sub(r"[^\d,.\-]", "", value)
    if "," in value:
        value = value.replace(".", "").replace(",", ".")
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


@app.route("/admin/compras-vendas")
@investigator_access
def admin_trades():
    view = (request.args.get("view") or "overview").lower()
    if view not in {"overview", "sale", "purchase", "history"}:
        view = "overview"

    q = (request.args.get("q") or "").strip()
    kind = (request.args.get("type") or "all").lower()
    if kind not in {"all", "sale", "purchase"}:
        kind = "all"
    date_from = (request.args.get("from") or "").strip()
    date_to = (request.args.get("to") or "").strip()
    edit_id = request.args.get("edit", type=int)
    sales_only = get_current_user()["role"] == "investigator"
    if sales_only:
        if view == "purchase":
            abort(403)
        if view == "overview":
            view = "sale"
        kind = "sale"

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT
                    COALESCE(SUM(total) FILTER (
                        WHERE record_type='sale'
                          AND DATE_TRUNC('month', record_date)=DATE_TRUNC('month', CURRENT_DATE)
                    ),0) AS month_sales,
                    COALESCE(SUM(total) FILTER (
                        WHERE record_type='purchase'
                          AND DATE_TRUNC('month', record_date)=DATE_TRUNC('month', CURRENT_DATE)
                    ),0) AS month_purchases,
                    COUNT(*) FILTER (
                        WHERE record_type='sale'
                          AND delivery_status='scheduled'
                    ) AS scheduled_deliveries,
                    COUNT(*) FILTER (
                        WHERE record_date=CURRENT_DATE
                    ) AS today_records
                FROM trade_records
            """)
            stats = dict(cur.fetchone())
            stats["month_sales"] = float(stats["month_sales"] or 0)
            stats["month_purchases"] = float(stats["month_purchases"] or 0)
            stats["month_balance"] = stats["month_sales"] - stats["month_purchases"]

            cur.execute("""
                SELECT *
                FROM trade_records
                WHERE record_type='sale'
                  AND delivery_status='scheduled'
                ORDER BY delivery_date NULLS LAST, id DESC
                LIMIT 6
            """)
            scheduled = cur.fetchall()

            params = []
            where = []
            if kind != "all":
                where.append("record_type=%s")
                params.append(kind)
            if q:
                where.append("""
                    (
                        COALESCE(seller,'') ILIKE %s OR
                        COALESCE(supplier,'') ILIKE %s OR
                        COALESCE(responsible,'') ILIKE %s OR
                        COALESCE(buyer,'') ILIKE %s OR
                        COALESCE(family,'') ILIKE %s OR
                        COALESCE(contact,'') ILIKE %s OR
                        COALESCE(document,'') ILIKE %s OR
                        COALESCE(product,'') ILIKE %s
                    )
                """)
                like = f"%{q}%"
                params.extend([like] * 8)
            if date_from:
                where.append("record_date >= %s")
                params.append(date_from)
            if date_to:
                where.append("record_date <= %s")
                params.append(date_to)

            sql = "SELECT * FROM trade_records"
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY record_date DESC, updated_at DESC, id DESC LIMIT 250"
            cur.execute(sql, params)
            records = cur.fetchall()

            edit_record = None
            if edit_id:
                cur.execute("SELECT * FROM trade_records WHERE id=%s" + (" AND record_type='sale'" if sales_only else ""), (edit_id,))
                edit_record = cur.fetchone()
                if sales_only and not edit_record:
                    abort(404)

    return render_template(
        "admin_trades.html",
        view=view,
        stats=stats,
        scheduled=scheduled,
        records=records,
        edit_record=edit_record,
        q=q,
        kind=kind,
        date_from=date_from,
        date_to=date_to,
        trade_products=TRADE_PRODUCTS,
        sales_only=sales_only,
    )


@app.post("/admin/compras-vendas/save")
@investigator_access
def admin_trade_save():
    validate_csrf()
    admin = get_current_user()

    record_id = request.form.get("record_id", type=int)
    record_type = (request.form.get("record_type") or "").strip().lower()
    if admin["role"] == "investigator" and record_type != "sale":
        abort(403)
    if record_type not in {"sale", "purchase"}:
        abort(400)

    responsible = (request.form.get("responsible") or "").strip()
    buyer = (request.form.get("buyer") or "").strip()
    family = (request.form.get("family") or "").strip()[:200] or None
    product = (request.form.get("product") or "").strip()
    record_date = (request.form.get("record_date") or "").strip()
    quantity = parse_trade_number(request.form.get("quantity"))
    notes = (request.form.get("notes") or "").strip() or None

    if record_type == "sale":
        # Venda continua padronizada e protegida pela tabela oficial.
        document_type = (request.form.get("document_type") or "").strip()
        price_type = document_type
        product_prices = TRADE_PRODUCTS.get(product)
        if not product_prices or price_type not in product_prices:
            flash("Selecione um produto e um documento válidos.", "danger")
            return redirect(url_for("admin_trades", view=record_type, edit=record_id) if record_id else url_for("admin_trades", view=record_type))

        unit_price = float(product_prices[price_type])
        markup_percent = parse_trade_number(request.form.get("markup_percent"))
        if markup_percent not in {0, 20, 25, 30}:
            flash("Selecione um acréscimo válido: 0%, 20%, 25% ou 30%.", "danger")
            return redirect(url_for("admin_trades", view=record_type, edit=record_id) if record_id else url_for("admin_trades", view=record_type))
        total = unit_price * quantity * (1 + markup_percent / 100.0)
    else:
        # Compra é totalmente livre: produto, documento/tipo, valor unitário,
        # acréscimo e total podem ser informados manualmente.
        document_type = (request.form.get("document_type") or "").strip() or None
        price_type = document_type
        unit_price = parse_trade_number(request.form.get("unit_price"))
        markup_percent = parse_trade_number(request.form.get("markup_percent"))
        total = parse_trade_number(request.form.get("total"))
        if total <= 0 and unit_price > 0 and quantity > 0:
            total = unit_price * quantity * (1 + markup_percent / 100.0)

    seller = (request.form.get("seller") or "").strip() or None
    supplier = (request.form.get("supplier") or "").strip() or None
    contact = (request.form.get("contact") or "").strip() or None
    document_type = document_type or None
    document = (request.form.get("document") or "").strip() or None

    delivery_status = None
    delivery_date = None
    if record_type == "sale":
        delivery_status = (request.form.get("delivery_status") or "delivered").strip().lower()
        if delivery_status not in {"delivered", "scheduled"}:
            delivery_status = "delivered"
        delivery_date = (request.form.get("delivery_date") or "").strip() or None
        if delivery_status == "scheduled" and not delivery_date:
            flash("Informe a data prevista de entrega.", "danger")
            return redirect(url_for("admin_trades", view="sale", edit=record_id) if record_id else url_for("admin_trades", view="sale"))

    if not responsible or not buyer or not product or not record_date or quantity <= 0 or total < 0:
        flash("Preencha os campos obrigatórios corretamente.", "danger")
        return redirect(url_for("admin_trades", view=record_type, edit=record_id) if record_id else url_for("admin_trades", view=record_type))

    if record_type == "sale" and not seller:
        flash("Informe o vendedor.", "danger")
        return redirect(url_for("admin_trades", view="sale", edit=record_id) if record_id else url_for("admin_trades", view="sale"))
    if record_type == "purchase" and not supplier:
        flash("Informe o fornecedor.", "danger")
        return redirect(url_for("admin_trades", view="purchase", edit=record_id) if record_id else url_for("admin_trades", view="purchase"))

    new_record = not record_id
    with get_conn() as conn:
        try:
            with conn.cursor() as cur:
                if record_id:
                    cur.execute("""
                        UPDATE trade_records
                        SET record_type=%s, seller=%s, supplier=%s, responsible=%s,
                            buyer=%s, family=%s, contact=%s, document_type=%s, document=%s,
                            product=%s, price_type=%s, unit_price=%s, markup_percent=%s,
                            quantity=%s, total=%s, record_date=%s,
                            delivery_status=%s, delivery_date=%s, notes=%s,
                            delivered_at=CASE WHEN %s='delivered' THEN COALESCE(delivered_at, (NOW() AT TIME ZONE 'America/Sao_Paulo')::date) ELSE NULL END,
                            updated_at=NOW()
                        WHERE id=%s
                    """ + (" AND record_type='sale'" if admin["role"] == "investigator" else ""), (
                        record_type, seller, supplier, responsible, buyer, family,
                        contact, document_type, document, product, price_type, unit_price, markup_percent,
                        quantity, total, record_date, delivery_status, delivery_date,
                        notes, delivery_status, record_id
                    ))
                    if cur.rowcount == 0:
                        conn.rollback()
                        flash("Registro não encontrado.", "danger")
                        return redirect(url_for("admin_trades", view="history"))
                else:
                    cur.execute("""
                        INSERT INTO trade_records(
                            record_type, seller, supplier, responsible, buyer, family,
                            contact, document_type, document, product, price_type,
                            unit_price, markup_percent, quantity, total, record_date, delivery_status,
                            delivery_date, notes, created_by
                        )
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        RETURNING id
                    """, (
                        record_type, seller, supplier, responsible, buyer, family,
                        contact, document_type, document, product, price_type,
                        unit_price, markup_percent, quantity, total, record_date, delivery_status,
                        delivery_date, notes, admin["id"]
                    ))
                    record_id = cur.fetchone()["id"]
                    if delivery_status == "delivered":
                        cur.execute("UPDATE trade_records SET delivered_at=(NOW() AT TIME ZONE 'America/Sao_Paulo')::date WHERE id=%s", (record_id,))
            conn.commit()
        except Exception as exc:
            conn.rollback()
            app.logger.exception("Erro ao salvar compra/venda")
            flash(f"Não foi possível salvar o registro ({type(exc).__name__}).", "danger")
            return redirect(url_for("admin_trades", view=record_type))

    if not discord_sync_sale(record_id, create=new_record):
        flash("Registro salvo, mas a mensagem do Discord não pôde ser sincronizada.", "warning")
    flash("Venda salva com sucesso." if record_type == "sale" else "Compra salva com sucesso.", "success")
    return redirect(url_for("admin_trades", view="history"))


@app.post("/admin/compras-vendas/<int:record_id>/delete")
@investigator_access
def admin_trade_delete(record_id):
    validate_csrf()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM trade_records WHERE id=%s" + (" AND record_type='sale'" if get_current_user()["role"] == "investigator" else "") + " RETURNING record_type", (record_id,))
            deleted = cur.fetchone()
        conn.commit()
    flash("Registro excluído." if deleted else "Registro já não existia.", "success")
    return redirect(request.referrer or url_for("admin_trades", view="history"))


@app.post("/admin/compras-vendas/<int:record_id>/delivered")
@investigator_access
def admin_trade_mark_delivered(record_id):
    validate_csrf()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE trade_records
                SET delivery_status='delivered', delivery_date=NULL,
                    delivered_at=COALESCE(delivered_at, (NOW() AT TIME ZONE 'America/Sao_Paulo')::date), updated_at=NOW()
                WHERE id=%s AND record_type='sale'
                RETURNING id
            """, (record_id,))
            changed = cur.fetchone()
        conn.commit()
    if not changed:
        flash("Venda não encontrada.", "warning")
    else:
        flash("Venda marcada como entregue.", "success")
        if not discord_sync_sale(record_id):
            flash("Entrega salva, mas a mensagem original do Discord não pôde ser atualizada.", "warning")
    return redirect(request.referrer or url_for("admin_trades", view="overview"))




def _invest_image(upload):
    if not upload or not upload.filename:
        return None, None
    mime = upload.mimetype
    data = upload.read(3 * 1024 * 1024 + 1)
    if len(data) > 3 * 1024 * 1024:
        raise ValueError("Cada imagem deve ter até 3 MB.")
    valid = {
        "image/jpeg": data.startswith(bytes.fromhex("ffd8ff")),
        "image/png": data.startswith(bytes.fromhex("89504e470d0a1a0a")),
        "image/webp": data[:4] == b"RIFF" and data[8:12] == b"WEBP",
        "image/gif": data[:6] in (b"GIF87a", b"GIF89a"),
    }
    if not valid.get(mime):
        raise ValueError("Envie imagens válidas em JPG, PNG, WEBP ou GIF.")
    return data, mime


@app.route("/investigativa", methods=["GET", "POST"])
@investigator_access
def investigative_home():
    if request.method == "POST":
        title = (request.form.get("title") or "").strip()[:140]
        try:
            cover, mime = _invest_image(request.files.get("cover"))
            if not title:
                raise ValueError("Informe o nome da pasta.")
            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("INSERT INTO investigative_folders(title,created_by,cover_data,cover_mime) VALUES (%s,%s,%s,%s)",
                                (title,get_current_user()["id"],cover,mime))
                conn.commit()
            flash("Pasta criada.", "success")
        except ValueError as exc:
            flash(str(exc), "error")
        return redirect(url_for("investigative_home"))
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT f.id,f.title,f.created_at,f.created_by,u.name AS creator_name,
                (f.cover_data IS NOT NULL) AS has_cover,
                (SELECT COUNT(*) FROM investigative_entries e WHERE e.folder_id=f.id) AS entry_count
                FROM investigative_folders f LEFT JOIN users u ON u.id=f.created_by
                ORDER BY f.created_at DESC""")
            folders=cur.fetchall()
    return render_template("investigative_home.html",folders=folders)


@app.route("/investigativa/<int:folder_id>/capa", methods=["POST"])
@investigator_access
def investigative_update_cover(folder_id):
    try:
        cover, mime = _invest_image(request.files.get("cover"))
        if not cover:
            raise ValueError("Selecione uma imagem de capa.")
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE investigative_folders SET cover_data=%s,cover_mime=%s WHERE id=%s RETURNING id", (cover,mime,folder_id))
                if not cur.fetchone(): abort(404)
            conn.commit()
        flash("Capa atualizada.", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("investigative_folder", folder_id=folder_id))


@app.route("/investigativa/capa/<int:folder_id>")
@investigator_access
def investigative_cover(folder_id):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT cover_data,cover_mime FROM investigative_folders WHERE id=%s",(folder_id,))
            item=cur.fetchone()
    if not item or not item["cover_data"]: abort(404)
    response=send_file(BytesIO(bytes(item["cover_data"])),mimetype=item["cover_mime"])
    response.headers["Cache-Control"]="private, no-store"
    return response


INVEST_SECTIONS = (
    ("HIERARQUIA", "Hierarquia"),
    ("MEMBROS", "Membros"),
    ("LOCAL BASE", "Local Base"),
    ("VEICULOS", "Veículos"),
    ("FACHADA", "Fachada"),
    ("O QUE VENDEM", "O que vendem"),
    ("NIVEL DE PERIGO", "Nível de Perigo"),
)
INVEST_DANGER_LEVELS = ("Baixo", "Médio", "Alto", "Crítico")

@app.route("/investigativa/<int:folder_id>",methods=["GET","POST"])
@investigator_access
def investigative_folder(folder_id):
    allowed = {code for code, _ in INVEST_SECTIONS}
    requested = request.form.get("section") if request.method == "POST" else request.args.get("section")
    section = requested if requested in allowed else "HIERARQUIA"
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id,title,created_at,(cover_data IS NOT NULL) AS has_cover FROM investigative_folders WHERE id=%s", (folder_id,))
            folder = cur.fetchone()
            if not folder: abort(404)
            if request.method == "POST":
                body = (request.form.get("body") or "").strip()[:20000]
                uploads = [x for x in request.files.getlist("images") if x and x.filename]
                danger_level = (request.form.get("danger_level") or "").strip() if section == "NIVEL DE PERIGO" else None
                plate = (request.form.get("vehicle_plate") or "").strip().upper()[:16] if section == "VEICULOS" else None
                try:
                    if danger_level and danger_level not in INVEST_DANGER_LEVELS:
                        raise ValueError("Classificação de perigo inválida.")
                    if section == "NIVEL DE PERIGO" and not danger_level:
                        raise ValueError("Selecione o nível de perigo.")
                    if section == "VEICULOS" and not plate:
                        raise ValueError("Informe a placa do veículo.")
                    if not body and not uploads and not danger_level and not plate:
                        raise ValueError("Escreva um texto ou anexe uma imagem.")
                    if len(uploads) > 8:
                        raise ValueError("Limite de 8 imagens por informação.")
                    attachments = [_invest_image(x) for x in uploads]
                    cur.execute("""INSERT INTO investigative_entries
                        (folder_id,author_id,body,section,danger_level,vehicle_plate)
                        VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
                        (folder_id,get_current_user()["id"],body or None,section,danger_level,plate))
                    entry_id = cur.fetchone()["id"]
                    for data,mime in attachments:
                        cur.execute("INSERT INTO investigative_attachments(entry_id,image_data,image_mime) VALUES (%s,%s,%s)",(entry_id,data,mime))
                    conn.commit()
                    flash("Informação adicionada.", "success")
                except ValueError as exc:
                    conn.rollback()
                    flash(str(exc), "error")
                return redirect(url_for("investigative_folder",folder_id=folder_id,section=section))
            # Consultas parametrizadas preservam os índices e não carregam bytes de imagens.
            # Registros legados GERAL aparecem em Hierarquia sem migração ou perda de dados.
            legacy_sections = ("HIERARQUIA", "GERAL") if section == "HIERARQUIA" else (section,)
            cur.execute("""SELECT e.id,e.title,e.body,e.created_at,e.danger_level,e.vehicle_plate,
                e.section, u.name AS author_name,(e.image_data IS NOT NULL) AS has_image
                FROM investigative_entries e LEFT JOIN users u ON u.id=e.author_id
                WHERE e.folder_id=%s AND e.section=ANY(%s) ORDER BY e.created_at DESC""", (folder_id, list(legacy_sections)))
            entries = cur.fetchall()
            entry_ids = [e["id"] for e in entries]
            attachment_map = {}
            if entry_ids:
                cur.execute("SELECT entry_id,id FROM investigative_attachments WHERE entry_id=ANY(%s) ORDER BY id",(entry_ids,))
                for att in cur.fetchall():
                    attachment_map.setdefault(att["entry_id"], []).append(att["id"])
            for entry in entries:
                entry["attachments"] = attachment_map.get(entry["id"], [])
    return render_template("investigative_folder.html",folder=folder,entries=entries,
                           sections=INVEST_SECTIONS,section=section,danger_levels=INVEST_DANGER_LEVELS)


@app.route("/investigativa/<int:folder_id>/informacao/<int:entry_id>/editar", methods=["POST"])
@investigator_access
def investigative_edit_entry(folder_id, entry_id):
    section = request.form.get("section", "HIERARQUIA")
    if section not in {code for code, _ in INVEST_SECTIONS}:
        abort(400)
    body = (request.form.get("body") or "").strip()[:20000]
    danger = (request.form.get("danger_level") or "").strip() if section == "NIVEL DE PERIGO" else None
    plate = (request.form.get("vehicle_plate") or "").strip().upper()[:16] if section == "VEICULOS" else None
    uploads = [x for x in request.files.getlist("images") if x and x.filename]
    try:
        remove_ids = {int(x) for x in request.form.getlist("remove_attachment")}
    except (TypeError, ValueError):
        abort(400)
    try:
        if danger and danger not in INVEST_DANGER_LEVELS:
            raise ValueError("Classificação inválida.")
        if section == "NIVEL DE PERIGO" and not danger:
            raise ValueError("Selecione o nível de perigo.")
        if section == "VEICULOS" and not plate:
            raise ValueError("Informe a placa.")
        if len(uploads) > 8:
            raise ValueError("Limite de 8 novas imagens.")
        images = [_invest_image(upload) for upload in uploads]
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id,(image_data IS NOT NULL) AS legacy_image FROM investigative_entries WHERE id=%s AND folder_id=%s AND section=%s FOR UPDATE",(entry_id,folder_id,section))
                entry = cur.fetchone()
                if not entry:
                    abort(404)
                cur.execute("SELECT id FROM investigative_attachments WHERE entry_id=%s",(entry_id,))
                existing = {row["id"] for row in cur.fetchall()}
                if not remove_ids.issubset(existing):
                    abort(400)
                remaining = len(existing-remove_ids)+len(images)
                if remaining > 8:
                    raise ValueError("Limite de 8 imagens. Remova imagens antes de adicionar outras.")
                remove_legacy = request.form.get("remove_legacy_image") == "1"
                if not body and not danger and not plate and remaining == 0 and (remove_legacy or not entry["legacy_image"]):
                    raise ValueError("A informação precisa conter texto ou imagem.")
                cur.execute("UPDATE investigative_entries SET body=%s,danger_level=%s,vehicle_plate=%s WHERE id=%s AND folder_id=%s",(body or None,danger,plate,entry_id,folder_id))
                if remove_legacy:
                    cur.execute("UPDATE investigative_entries SET image_data=NULL,image_mime=NULL WHERE id=%s",(entry_id,))
                if remove_ids:
                    cur.execute("DELETE FROM investigative_attachments WHERE entry_id=%s AND id=ANY(%s)",(entry_id,list(remove_ids)))
                for data,mime in images:
                    cur.execute("INSERT INTO investigative_attachments(entry_id,image_data,image_mime) VALUES (%s,%s,%s)",(entry_id,data,mime))
            conn.commit()
        flash("Informação atualizada.","success")
    except ValueError as exc:
        flash(str(exc),"error")
    return redirect(url_for("investigative_folder",folder_id=folder_id,section=section))


@app.route("/investigativa/<int:folder_id>/excluir", methods=["POST"])
@investigator_access
def investigative_delete_folder(folder_id):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM investigative_folders WHERE id=%s RETURNING id", (folder_id,))
            deleted=cur.fetchone()
        conn.commit()
    flash("Pasta e seus registros excluídos." if deleted else "Pasta não encontrada.", "success" if deleted else "error")
    return redirect(url_for("investigative_home"))


@app.route("/investigativa/<int:folder_id>/informacao/<int:entry_id>/excluir", methods=["POST"])
@investigator_access
def investigative_delete_entry(folder_id, entry_id):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM investigative_entries WHERE id=%s AND folder_id=%s RETURNING id", (entry_id, folder_id))
            deleted=cur.fetchone()
        conn.commit()
    flash("Informação excluída." if deleted else "Informação não encontrada.", "success" if deleted else "error")
    return redirect(url_for("investigative_folder", folder_id=folder_id, section=request.form.get("section", "HIERARQUIA")))


@app.route("/investigativa/anexo/<int:attachment_id>")
@investigator_access
def investigative_attachment(attachment_id):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT image_data,image_mime FROM investigative_attachments WHERE id=%s",(attachment_id,))
            item=cur.fetchone()
    if not item: abort(404)
    response=send_file(BytesIO(bytes(item["image_data"])),mimetype=item["image_mime"])
    response.headers["Cache-Control"]="private, no-store"
    return response


@app.route("/investigativa/imagem/<int:entry_id>")
@investigator_access
def investigative_image(entry_id):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT image_data,image_mime FROM investigative_entries WHERE id=%s",(entry_id,))
            item=cur.fetchone()
    if not item or not item["image_data"]: abort(404)
    response=send_file(BytesIO(bytes(item["image_data"])),mimetype=item["image_mime"])
    response.headers["Cache-Control"]="private, no-store"
    return response


@app.route("/admin/calculadora")
@staff_required
def admin_calculator():
    return render_template("admin_calculator.html")


@app.route("/admin/calculadora/app")
@staff_required
def admin_calculator_app():
    return render_calculator_app()

@app.after_request
def disable_dynamic_page_cache(response):
    """Evita que dashboards dinâmicos voltem do cache do navegador.

    Isso é especialmente importante depois que uma entrega é aprovada ou
    recusada, pois o percentual precisa refletir o banco imediatamente.
    Arquivos estáticos continuam livres para o cache otimizado do PWA.
    """
    if request.endpoint != "static" and request.path not in {"/service-worker.js", "/manifest.webmanifest"}:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0, private"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    # Cabeçalhos defensivos que não interferem no PWA nem nos scripts atuais.
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    # A calculadora é incorporada somente pelas páginas do próprio Veterani.
    # DENY bloqueia até mesmo esse iframe de mesma origem.
    if request.endpoint in {"calculator_app", "admin_calculator_app"}:
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
    else:
        response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if os.environ.get("VERCEL"):
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.get("/manifest.webmanifest")
def web_manifest():
    return send_file(
        os.path.join(app.static_folder, "manifest.webmanifest"),
        mimetype="application/manifest+json",
        max_age=0,
    )


@app.get("/service-worker.js")
def service_worker():
    response = send_file(
        os.path.join(app.static_folder, "service-worker.js"),
        mimetype="application/javascript",
        max_age=0,
    )
    response.headers["Service-Worker-Allowed"] = "/"
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response

# Discord REST integration: no gateway process or persistent hosting required.
DISCORD_CLIENT_ID = os.getenv("DISCORD_CLIENT_ID", "1564340327249223720")
DISCORD_GUILD_ID = os.getenv("DISCORD_GUILD_ID", "1319723201743552677")
DISCORD_MANAGEMENT_ROLE_ID = os.getenv("DISCORD_MANAGEMENT_ROLE_ID", "1564336547950493746")
DISCORD_META_CATEGORY_ID = os.getenv("DISCORD_META_CATEGORY_ID", "1486815221619232839")
DISCORD_ORDERS_CHANNEL_ID = os.getenv("DISCORD_ORDERS_CHANNEL_ID", "1556355320476082288")
DISCORD_SALES_CHANNEL_ID = os.getenv("DISCORD_SALES_CHANNEL_ID", "1556355351102628032")
DISCORD_REDIRECT_URI = os.getenv("DISCORD_REDIRECT_URI", "https://veterani.vercel.app/discord/callback")


def discord_request(method, path, payload=None, *, bot=True, token=None, form=False):
    credential = os.getenv("DISCORD_BOT_TOKEN", "") if bot else token
    if not credential and not (form and path == "/oauth2/token"):
        raise RuntimeError("Credencial Discord não configurada")
    body = None
    headers = {"User-Agent": "VeteraniIntegration/1.0"}
    if credential:
        headers["Authorization"] = ("Bot " if bot else "Bearer ") + credential
    if payload is not None:
        if form:
            body = urllib.parse.urlencode(payload).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
    req = urllib.request.Request("https://discord.com/api/v10" + path, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=5) as response:
        content = response.read()
        return json.loads(content) if content else {}


def discord_channel_name(full_name):
    # Apenas primeiro e segundo nomes, com separador solicitado.
    parts = str(full_name or "").split()[:2]
    normalized = []
    for part in parts:
        part = unicodedata.normalize("NFKD", part)
        part = "".join(ch for ch in part if not unicodedata.combining(ch))
        part = re.sub(r"[^a-z0-9-]", "", part.lower())
        if part:
            normalized.append(part[:35])
    return "・".join(normalized) or "membro"


def discord_br_date(value):
    if not value:
        return "—"
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value[:10])
        except ValueError:
            return value
    return value.strftime("%d/%m/%Y")


def discord_number(value):
    number = float(value or 0)
    return (f"{number:,.2f}" if number % 1 else f"{number:,.0f}").replace(",", "X").replace(".", ",").replace("X", ".")


def discord_send_goal_panel(user_id, cycle_id):
    """Cria o painel uma vez; nas próximas mudanças edita a mesma mensagem."""
    if not os.getenv("DISCORD_BOT_TOKEN"):
        return
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT name, discord_user_id FROM users WHERE id=%s", (user_id,))
                member = cur.fetchone()
                cur.execute("SELECT title, start_date, end_date FROM cycles WHERE id=%s", (cycle_id,))
                cycle = cur.fetchone()
                cur.execute("""
                    SELECT g.title, g.target, g.unit, g.credit_applied,
                        COALESCE(SUM(CASE WHEN s.status='approved' THEN s.amount ELSE 0 END), 0) AS approved,
                        COALESCE(SUM(CASE WHEN s.status='pending' THEN 1 ELSE 0 END), 0) AS pending_count,
                        COALESCE(SUM(CASE WHEN s.status='approved' THEN 1 ELSE 0 END), 0) AS approved_count,
                        COALESCE(SUM(CASE WHEN s.status='rejected' THEN 1 ELSE 0 END), 0) AS rejected_count
                    FROM goals g
                    LEFT JOIN submissions s ON s.goal_id=g.id AND s.user_id=%s
                    WHERE g.user_id=%s AND g.cycle_id=%s AND g.closed=FALSE
                    GROUP BY g.id ORDER BY g.sort_order, g.id
                """, (user_id, user_id, cycle_id))
                goals = cur.fetchall()
        if not member or not member['discord_user_id'] or not cycle or not goals:
            return
        total_target = sum(float(g['target'] or 0) for g in goals)
        total_done = sum(float(g['approved'] or 0) + float(g['credit_applied'] or 0) for g in goals)
        progress = min(100, round(100 * total_done / total_target)) if total_target else 0
        lines = []
        for g in goals:
            done = float(g['approved'] or 0) + float(g['credit_applied'] or 0)
            target = float(g['target'] or 0)
            pct = min(100, round(100 * done / target)) if target else 0
            lines.append(f"• **{g['title']}** — {discord_number(done)} / {discord_number(target)} {g['unit']} · {pct}%")
            if float(g['credit_applied'] or 0):
                lines.append(f"  ↳ Crédito anterior: +{discord_number(g['credit_applied'])} {g['unit']}")
        fields = [
            {"name": "📊 Progresso geral", "value": f"**{progress}%**", "inline": False},
            {"name": "📦 Materiais", "value": "\n".join(lines)[:1024] or "Sem materiais", "inline": False},
            {"name": "📑 Envios", "value": f"Em análise: {sum(int(g['pending_count']) for g in goals)} · Aprovados: {sum(int(g['approved_count']) for g in goals)} · Rejeitados: {sum(int(g['rejected_count']) for g in goals)}", "inline": False},
        ]
        channel_id = discord_ensure_channel(user_id)
        if not channel_id:
            return
        discord_id = str(member['discord_user_id'])
        embed = {
            "title": "👤 META INDIVIDUAL · PROGRESSO",
            "description": f"**{member['name']}**\n**{cycle['title']}**\nPeríodo: {discord_br_date(cycle['start_date'])} → {discord_br_date(cycle['end_date'])}",
            "color": 0x5E000E,
            "fields": fields,
            "footer": {"text": "Veterani · Painel individual · " + datetime.now(ZoneInfo('America/Sao_Paulo')).strftime('%d/%m/%Y às %H:%M')},
        }
        with get_conn() as conn:
            with conn.cursor() as cur:
                # Serializa envios simultâneos da mesma meta (Vercel pode ter múltiplas instâncias).
                cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (int(user_id), int(cycle_id)))
                cur.execute("SELECT channel_id, message_id FROM discord_goal_panels WHERE user_id=%s AND cycle_id=%s FOR UPDATE", (user_id, cycle_id))
                existing = cur.fetchone()
                if existing and str(existing['channel_id']) == str(channel_id):
                    try:
                        discord_request("PATCH", f"/channels/{channel_id}/messages/{existing['message_id']}", {
                            "embeds": [embed],
                            # A menção inicial não é repetida nas edições.
                            "allowed_mentions": {"parse": []},
                        })
                        conn.commit()
                        return
                    except urllib.error.HTTPError as exc:
                        if exc.code not in (404,):
                            raise
                        # A mensagem foi apagada no Discord: recria o painel.
                payload = {
                    "content": f"<@{discord_id}> Você recebeu uma nova meta!" if not existing else "Painel de meta atualizado",
                    "allowed_mentions": {"users": [discord_id], "parse": []} if not existing else {"parse": []},
                    "embeds": [embed],
                }
                message = discord_request("POST", f"/channels/{channel_id}/messages", payload)
                cur.execute("""
                    INSERT INTO discord_goal_panels (user_id, cycle_id, channel_id, message_id)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (user_id, cycle_id) DO UPDATE
                    SET channel_id=EXCLUDED.channel_id, message_id=EXCLUDED.message_id
                """, (user_id, cycle_id, str(channel_id), str(message['id'])))
            conn.commit()
    except Exception:
        app.logger.exception("Discord: falha ao publicar painel de meta do membro %s", user_id)


def discord_ensure_channel(user_id):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id,name,discord_user_id,discord_channel_id,active,approved FROM users WHERE id=%s", (user_id,))
            member = cur.fetchone()
    if not member or not member["discord_user_id"] or not member["active"] or not member["approved"]:
        return None
    if member["discord_channel_id"]:
        return member["discord_channel_id"]
    discord_id = str(member["discord_user_id"])
    # The member must already be in the configured server; never create a public channel.
    discord_request("GET", f"/guilds/{DISCORD_GUILD_ID}/members/{discord_id}")
    clean_name = discord_channel_name(member["name"])
    bot_id = str(discord_request("GET", "/users/@me")["id"])
    channel = discord_request("POST", f"/guilds/{DISCORD_GUILD_ID}/channels", {
        "name": clean_name, "type": 0,
        "parent_id": DISCORD_META_CATEGORY_ID,
        "permission_overwrites": [
            {"id": DISCORD_GUILD_ID, "type": 0, "deny": "1024", "allow": "0"},
            {"id": DISCORD_MANAGEMENT_ROLE_ID, "type": 0, "allow": "68608", "deny": "0"},
            {"id": discord_id, "type": 1, "allow": "68608", "deny": "0"},
            {"id": bot_id, "type": 1, "allow": "68608", "deny": "0"},
        ]
    })
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE users SET discord_channel_id=%s WHERE id=%s AND discord_user_id=%s AND discord_channel_id IS NULL", (channel["id"], user_id, discord_id))
        conn.commit()
    return channel["id"]


def discord_send_member(user_id, message):
    if not os.getenv("DISCORD_BOT_TOKEN"):
        return
    try:
        channel_id = discord_ensure_channel(user_id)
        if channel_id:
            discord_request("POST", f"/channels/{channel_id}/messages", {"content": message[:1900], "allowed_mentions": {"parse": []}})
    except Exception:
        app.logger.exception("Discord: falha de notificação ao membro %s", user_id)


def discord_send_sale(sale, message_id=None, channel_id=None):
    """Publica novas vendas com a situação de entrega informada no sistema."""
    if not os.getenv("DISCORD_BOT_TOKEN"):
        return
    try:
        purchase = sale.get("record_type") == "purchase"
        scheduled = sale.get("delivery_status") == "scheduled"
        payload = {
            "allowed_mentions": {"parse": []},
            "embeds": [{
                "title": "📦 NOVA COMPRA REGISTRADA" if purchase else "🛍️ NOVA VENDA REGISTRADA",
                "color": 0xEAB308 if scheduled else 0x248046,
                "fields": [
                    {"name": "📦 Produto", "value": str(sale.get("product") or "—")[:1024], "inline": True},
                    {"name": "🔢 Quantidade", "value": discord_number(sale.get("quantity")), "inline": True},
                    {"name": "💰 Valor total", "value": "R$ " + discord_number(sale.get("total")), "inline": False},
                    {"name": "📈 Acréscimo", "value": ("Sim — " + discord_number(sale.get("markup_percent")) + "% (R$ " + discord_number(sale.get("markup_amount")) + ")") if float(sale.get("markup_percent") or 0) > 0 else "Não (0%)", "inline": False},
                    {"name": "Fornecedor" if purchase else "👤 Vendedor", "value": str(sale.get("supplier" if purchase else "seller") or "—")[:1024], "inline": True},
                    {"name": "🤝 Comprador", "value": str(sale.get("buyer") or "—")[:1024], "inline": True},
                    {"name": "Família", "value": str(sale.get("family") or "—")[:200], "inline": True},
                    {"name": "📋 Responsável", "value": str(sale.get("responsible") or "—")[:1024], "inline": False},
                    {"name": "Data da compra" if purchase else "📅 Data da venda", "value": discord_br_date(sale.get("date")), "inline": False},
                    *([] if purchase else [{"name": "Situação da entrega", "value": "Agendada" if scheduled else "Entregue", "inline": False}]),
                    *([{"name": "Previsão de entrega", "value": discord_br_date(sale.get("delivery_date")), "inline": False}] if scheduled else ([{"name": "Data da entrega", "value": discord_br_date(sale.get("delivered_at")), "inline": False}] if sale.get("delivered_at") else [])),
                ],
                "footer": {"text": ("Veterani · Registro de compras · " if purchase else "Veterani · Registro de vendas · ") + datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%d/%m/%Y às %H:%M")},
            }],
        }
        channel_id = channel_id or DISCORD_SALES_CHANNEL_ID
        path = f"/channels/{channel_id}/messages"
        return discord_request("PATCH" if message_id else "POST", f"{path}/{message_id}" if message_id else path, payload)
    except Exception:
        app.logger.exception("Discord: falha ao sincronizar venda")
        return None


def discord_sync_sale(record_id, create=False):
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM trade_records WHERE id=%s FOR UPDATE", (record_id,))
                sale = cur.fetchone()
                if not sale:
                    return False
                message_id = sale.get("discord_message_id")
                purchase = sale.get("record_type") == "purchase"
                channel_id = sale.get("discord_channel_id") or (os.getenv("DISCORD_PURCHASES_CHANNEL_ID") or DISCORD_SALES_CHANNEL_ID if purchase else DISCORD_SALES_CHANNEL_ID)
                target = channel_id if purchase else (DISCORD_ORDERS_CHANNEL_ID if sale.get("delivery_status") == "scheduled" else DISCORD_SALES_CHANNEL_ID)
                if not message_id and not create:
                    return False  # Não duplicar mensagens antigas sem vínculo.
                previous_id = sale.get("discord_previous_message_id")
                previous_channel = sale.get("discord_previous_channel_id")
                # Limpar uma mensagem anterior pendente antes de nova transferência.
                if previous_id and previous_channel:
                    try:
                        discord_request("DELETE", f"/channels/{previous_channel}/messages/{previous_id}")
                    except urllib.error.HTTPError as exc:
                        if exc.code != 404:
                            raise
                    cur.execute("UPDATE trade_records SET discord_previous_message_id=NULL, discord_previous_channel_id=NULL WHERE id=%s", (record_id,))
                sale["date"] = sale["record_date"]
                sale["markup_amount"] = float(sale.get("unit_price") or 0) * float(sale["quantity"]) * float(sale.get("markup_percent") or 0) / 100
                moving = bool(message_id and str(channel_id) != str(target))
                result = discord_send_sale(sale, None if moving else message_id, target)
                if not result or not result.get("id"):
                    return False
                cur.execute("UPDATE trade_records SET discord_message_id=%s, discord_channel_id=%s, discord_previous_message_id=%s, discord_previous_channel_id=%s WHERE id=%s", (str(result["id"]), str(result.get("channel_id") or target), str(message_id) if moving else None, str(channel_id) if moving else None, record_id))
                # Persistir o novo vínculo antes de excluir a mensagem antiga.
                conn.commit()
                if moving:
                    try:
                        discord_request("DELETE", f"/channels/{channel_id}/messages/{message_id}")
                    except urllib.error.HTTPError as exc:
                        if exc.code != 404:
                            raise
                    cur.execute("UPDATE trade_records SET discord_previous_message_id=NULL, discord_previous_channel_id=NULL WHERE id=%s AND discord_previous_message_id=%s", (record_id, str(message_id)))
                    conn.commit()
        return True
    except Exception:
        app.logger.exception("Discord: falha ao vincular venda %s", record_id)
        return False


@app.route("/discord/connect")
@login_required
def discord_connect():
    if not os.getenv("DISCORD_CLIENT_SECRET") or not os.getenv("DISCORD_BOT_TOKEN"):
        flash("Integração Discord ainda não configurada pela administração.", "danger")
        return redirect(url_for("dashboard"))
    state = secrets.token_urlsafe(32)
    session["discord_oauth_state"] = state
    session["discord_oauth_uid"] = get_current_user()["id"]
    params = {"client_id": DISCORD_CLIENT_ID, "redirect_uri": DISCORD_REDIRECT_URI,
              "response_type": "code", "scope": "identify", "state": state, "prompt": "consent"}
    return redirect("https://discord.com/oauth2/authorize?" + urllib.parse.urlencode(params))


@app.route("/discord/callback")
@login_required
def discord_callback():
    state = session.pop("discord_oauth_state", None)
    uid = session.pop("discord_oauth_uid", None)
    user = get_current_user()
    if not state or not secrets.compare_digest(state, request.args.get("state", "")) or uid != user["id"]:
        abort(400)
    if request.args.get("error"):
        flash("Autorização do Discord cancelada.", "danger")
        return redirect(url_for("dashboard"))
    code = request.args.get("code")
    if not code:
        abort(400)
    try:
        token = discord_request("POST", "/oauth2/token", {
            "client_id": DISCORD_CLIENT_ID, "client_secret": os.environ["DISCORD_CLIENT_SECRET"],
            "grant_type": "authorization_code", "code": code,
            "redirect_uri": DISCORD_REDIRECT_URI}, bot=False, token="", form=True)
        discord_user = discord_request("GET", "/users/@me", bot=False, token=token["access_token"])
        discord_id = str(discord_user["id"])
        discord_request("GET", f"/guilds/{DISCORD_GUILD_ID}/members/{discord_id}")
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM users WHERE discord_user_id=%s AND id<>%s", (discord_id, uid))
                if cur.fetchone():
                    flash("Esta conta Discord já está vinculada a outro cadastro.", "danger")
                    return redirect(url_for("dashboard"))
                cur.execute("SELECT discord_channel_id FROM users WHERE id=%s", (uid,))
                previous = cur.fetchone()
                if previous and previous["discord_channel_id"]:
                    # Avoid leaving a channel accessible to the previous Discord account.
                    flash("Conta já vinculada. Contate a Hierarquia para trocar a conta Discord.", "danger")
                    return redirect(url_for("dashboard"))
                cur.execute("UPDATE users SET discord_user_id=%s, discord_linked_at=NOW() WHERE id=%s", (discord_id, uid))
            conn.commit()
        channel = discord_ensure_channel(uid)
        if channel:
            flash("Discord conectado e canal privado criado!", "success")
        else:
            flash("Discord vinculado. O canal será criado quando seu cadastro estiver aprovado.", "success")
    except Exception:
        app.logger.exception("Falha na vinculação OAuth2 Discord")
        flash("Não foi possível concluir a conexão. Verifique sua presença no servidor e tente novamente.", "danger")
    return redirect(url_for("dashboard"))




@app.route("/discord/webhook/events", methods=["POST"])
def discord_webhook_events():
    """Signed Discord webhook events, including user OAuth authorization revocation."""
    public_key_hex = os.getenv("DISCORD_PUBLIC_KEY", "").strip()
    signature_hex = request.headers.get("X-Signature-Ed25519", "")
    timestamp = request.headers.get("X-Signature-Timestamp", "")
    raw = request.get_data(cache=False)
    if not public_key_hex or not signature_hex or not timestamp:
        return "Unauthorized", 401
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
        key.verify(bytes.fromhex(signature_hex), timestamp.encode("utf-8") + raw)
    except (ValueError, InvalidSignature):
        return "Unauthorized", 401
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return "Invalid payload", 400
    if str(payload.get("application_id")) != str(DISCORD_CLIENT_ID):
        return "Unauthorized", 401
    if payload.get("type") == 0:
        return "", 204
    if payload.get("type") != 1:
        return "", 204
    event = payload.get("event") or {}
    if event.get("type") != "APPLICATION_DEAUTHORIZED":
        return "", 204
    discord_id = str(((event.get("data") or {}).get("user") or {}).get("id") or "")
    if not discord_id.isdecimal():
        return "", 204
    event_time = event.get("timestamp")
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                # Ignore late deauthorization events from a previous authorization.
                cur.execute("""
                    SELECT discord_channel_id FROM users
                    WHERE discord_user_id=%s
                      AND (discord_linked_at IS NULL OR
                           (NULLIF(%s, '')::timestamptz >= discord_linked_at))
                    FOR UPDATE
                """, (discord_id, event_time or ""))
                previous = cur.fetchone()
                channel_id = previous["discord_channel_id"] if previous else None
                if previous:
                    cur.execute("""
                        UPDATE users SET discord_user_id=NULL, discord_channel_id=NULL,
                                         discord_linked_at=NULL
                        WHERE discord_user_id=%s
                    """, (discord_id,))
            conn.commit()
        if channel_id and os.getenv("DISCORD_BOT_TOKEN"):
            try:
                discord_request("DELETE", f"/channels/{channel_id}")
            except Exception:
                app.logger.exception("Discord: canal privado antigo %s não foi excluído", channel_id)
    except Exception:
        app.logger.exception("Discord: falha ao processar revogação de autorização")
        return "Temporary failure", 503
    return "", 204


# Registro de ações: interações HTTP assinadas, sem processo gateway.
ACTION_INPUT_CHANNEL = "1578120862307979274"
ACTION_HISTORY_CHANNEL = "1556356617644155060"

@app.route("/discord/interactions", methods=["POST"])
def discord_action_interactions():
    raw = request.get_data(cache=False)
    timestamp = request.headers.get("X-Signature-Timestamp", "")
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(os.environ.get("DISCORD_PUBLIC_KEY", "")))
        key.verify(bytes.fromhex(request.headers.get("X-Signature-Ed25519", "")), timestamp.encode() + raw)
        if abs(time.time() - int(timestamp)) > 300:
            return "Unauthorized", 401
        p = json.loads(raw)
    except (ValueError, InvalidSignature, TypeError):
        return "Unauthorized", 401
    if str(p.get("application_id")) != str(DISCORD_CLIENT_ID):
        return "Unauthorized", 401
    if p.get("type") == 1:
        return {"type": 1}
    def private(message):
        return {"type": 4, "data": {"content": message, "flags": 64, "allowed_mentions": {"parse": []}}}
    if str(p.get("guild_id")) != str(DISCORD_GUILD_ID) or str(p.get("channel_id") or (p.get("channel") or {}).get("id")) != ACTION_INPUT_CHANNEL:
        return private("Use o canal de registro de ações.")
    data = p.get("data") or {}
    if p.get("type") == 2 and data.get("name") == "configurar-acoes":
        if not (int((p.get("member") or {}).get("permissions", "0")) & 8):
            return private("Somente administradores podem configurar o painel.")
        panel = {"embeds": [{'author': {'name': 'VETERANI • Central operacional', 'icon_url': 'https://veterani.vercel.app/static/veterani-logo.png'}, 'title': 'VETERANI | REGISTRO DE AÇÕES', 'description': 'Clique abaixo para registrar uma nova ação.', 'color': 2392134, 'thumbnail': {'url': 'https://veterani.vercel.app/static/veterani-logo.png'}, 'footer': {'text': 'VETERANI • Central de operações'}}], "components": [{"type": 1, "components": [{"type": 2, "style": 3, "label": "Registrar nova ação", "emoji": {"name": "📋"}, "custom_id": "veterani_action_open"}]}], "allowed_mentions": {"parse": []}}
        try:
            path = f"/channels/{ACTION_INPUT_CHANNEL}/messages"
            messages = discord_request("GET", path + "?limit=100")
            existing = next((m for m in messages if str(m.get("author", {}).get("id")) == str(DISCORD_CLIENT_ID) and any(c.get("custom_id") == "veterani_action_open" for row in m.get("components", []) for c in row.get("components", []))), None)
            if existing:
                discord_request("PATCH", path + "/" + existing["id"], panel)
                return private("Painel atualizado.")
            return {"type": 4, "data": panel}
        except Exception:
            app.logger.exception("Discord: falha ao configurar painel")
            return private("Não foi possível configurar o painel. Confira as permissões do bot.")
    if p.get("type") == 3 and data.get("custom_id") == "veterani_action_open":
        def field(cid, label, style=1, limit=300, value=None):
            component = {"type": 4, "custom_id": cid, "style": style, "required": True, "max_length": limit}
            if value is not None:
                component["value"] = value
            return {"type": 18, "label": label, "component": component}
        return {"type": 9, "data": {"custom_id": "veterani_action_submit", "title": "Registrar ação", "components": [
            field("action", "Ação"), field("date", "Data (DD/MM/AAAA)", limit=10, value=datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%d/%m/%Y")),
            {"type": 18, "label": "Membros participantes", "component": {"type": 5, "custom_id": "members", "min_values": 1, "max_values": 25, "required": True}},
            field("result", "Resultado", 2, 1000), field("gains", "Ganhos", 2, 1000)]}}
    if p.get("type") != 5 or data.get("custom_id") != "veterani_action_submit":
        return private("Interação não reconhecida.")
    fields = {}
    for row in data.get("components", []):
        for component in ([row["component"]] if "component" in row else row.get("components", [])):
            fields[component.get("custom_id")] = component.get("values", component.get("value", ""))
    try:
        day = datetime.strptime(fields["date"], "%d/%m/%Y").strftime("%d/%m/%Y")
        members = list(dict.fromkeys(fields["members"]))
        if not 1 <= len(members) <= 25 or not all(isinstance(x, str) and x.isdecimal() for x in members):
            raise ValueError()
        author = str(p["member"]["user"]["id"])
        action, result, gains = (fields[k].strip() for k in ("action", "result", "gains"))
        if not all((action, result, gains)) or not author.isdecimal():
            raise ValueError()
    except (KeyError, ValueError, TypeError, AttributeError):
        return private("Registro inválido. Abra o formulário novamente e confira os campos.")
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("CREATE TABLE IF NOT EXISTS discord_action_records (id BIGSERIAL PRIMARY KEY, interaction_id TEXT UNIQUE NOT NULL, message_id TEXT)")
                cur.execute("INSERT INTO discord_action_records (interaction_id) VALUES (%s) ON CONFLICT (interaction_id) DO NOTHING RETURNING id", (str(p["id"]),))
                record = cur.fetchone()
                if not record:
                    return private("Este registro já foi recebido.")
                number = record["id"]
                msg = discord_request("POST", f"/channels/{ACTION_HISTORY_CHANNEL}/messages", {"allowed_mentions": {"parse": []}, "nonce": str(p["id"]), "enforce_nonce": True, "embeds": [{"author": {"name": "VETERANI", "icon_url": "https://veterani.vercel.app/static/veterani-logo.png"}, "title": "REGISTRO", "color": 2392134, "thumbnail": {"url": "https://veterani.vercel.app/static/veterani-logo.png"}, "fields": [{"name": "🎯 AÇÃO", "value": action[:300]}, {"name": "📅 DATA", "value": day}, {"name": "━━━━━━━━━━━━━━━━━━━━", "value": "\u200b"}, {"name": f"👥 MEMBROS PARTICIPANTES — {len(members):02d}", "value": "\n".join(f"• <@{x}>" for x in members)}, {"name": "━━━━━━━━━━━━━━━━━━━━", "value": "\u200b"}, {"name": "🏁 RESULTADO", "value": result[:1000]}, {"name": "🏆 GANHOS", "value": gains[:1000]}, {"name": "━━━━━━━━━━━━━━━━━━━━", "value": "\u200b"}, {"name": "REGISTRADO POR", "value": f"<@{author}>"}], "footer": {"text": "VETERANI • Histórico de operações | " + datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%d/%m/%Y às %H:%M")}}]})
                cur.execute("UPDATE discord_action_records SET message_id=%s WHERE id=%s", (str(msg["id"]), number))
            conn.commit()
        return private(f"Registro #{number:04d} enviado ao histórico de ações.")
    except Exception:
        app.logger.exception("Discord: falha no registro de ação")
        return private("Não foi possível confirmar o envio. Confira o histórico antes de tentar novamente.")


@app.route("/admin/ativar-comando-acoes", methods=["GET", "POST"])
@admin_required
def admin_activate_action_command():
    if request.method == "POST":
        if not session.get("_csrf"):
            abort(400)
        validate_csrf()
        try:
            discord_request("POST", f"/applications/{DISCORD_CLIENT_ID}/guilds/{DISCORD_GUILD_ID}/commands", {"name": "configurar-acoes", "description": "Publicar ou atualizar o painel de registro de ações", "type": 1, "default_member_permissions": "8"})
            flash("Comando cadastrado. Use /configurar-acoes no canal de registro.", "success")
        except Exception:
            app.logger.exception("Discord: falha ao cadastrar comando")
            flash("Não foi possível cadastrar o comando. Confira o token e as permissões da aplicação.", "danger")
        return redirect(url_for("admin_activate_action_command"))
    return render_template("activate_action_command.html")


# Meta global independente dos registros financeiros.
GLOBAL_GOAL_INITIAL = Decimal("60000000.00")

def global_goal_debt(day):
    balance = Decimal("61000000.00")
    for _ in range(max(0, (day - datetime(2026, 12, 4).date()).days)):
        balance = (balance * Decimal("1.01")).quantize(Decimal("0.01"))
    return balance

def global_goal_sync(cur, day):
    cur.execute("INSERT INTO global_goal(id,balance,accrued_date,collected) VALUES (1,%s,%s,0) ON CONFLICT (id) DO NOTHING", (Decimal("61610000.00"), datetime(2026, 12, 5).date()))
    cur.execute("SELECT * FROM global_goal WHERE id=1 FOR UPDATE")
    row = cur.fetchone()
    balance = row["balance"]
    collected = row["collected"]
    if collected is None:
        # Legacy balance may contain manual abatements. Preserve it in history;
        # require hierarchy to confirm the actual collected amount.
        balance = global_goal_debt(day)
        collected = Decimal("0.00")
        cur.execute("UPDATE global_goal SET balance=%s,collected=%s,accrued_date=%s WHERE id=1", (balance,collected,day))
        cur.execute("INSERT INTO global_goal_history(actor,old_balance,new_balance) VALUES (%s,%s,%s)", ("Migração — saldo anterior preservado; conferir arrecadação",row["balance"],balance))
        return balance, collected
    elapsed = (day - row["accrued_date"]).days
    if elapsed > 0:
        for offset in range(elapsed):
            new = (balance * Decimal("1.01")).quantize(Decimal("0.01"))
            if new != balance:
                cur.execute("INSERT INTO global_goal_history(actor,old_balance,new_balance) VALUES (%s,%s,%s)", ("Sistema — 1% " + (row["accrued_date"] + timedelta(days=offset+1)).isoformat(), balance,new))
            balance = new
        cur.execute("UPDATE global_goal SET balance=%s,accrued_date=%s,updated_at=NOW() WHERE id=1", (balance,day))
    return balance, collected

def global_goal_view(history=False):
    day = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    with get_conn() as conn:
        with conn.cursor() as cur:
            balance, collected = global_goal_sync(cur, day)
            entries = []
            if history:
                cur.execute("SELECT * FROM global_goal_history ORDER BY id DESC LIMIT 50")
                entries = cur.fetchall()
    remaining = max(Decimal(0), balance-collected)
    progress = round(min(Decimal(100), collected / balance * 100), 2) if balance else 100
    return dict(balance=balance, collected=collected, remaining=remaining, progress=progress, history=entries)

@app.post("/admin/meta-global")
@admin_required
def global_goal_update():
    if not session.get("_csrf"):
        abort(400)
    validate_csrf()
    try:
        value = Decimal(request.form.get("collected", ""))
        if not value.is_finite() or value < 0 or value > Decimal("9999999999999999999999.99"):
            raise ValueError()
        value = value.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        flash("Informe um saldo válido.", "danger")
        return redirect(url_for("admin_cycles"))
    day = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    with get_conn() as conn:
        with conn.cursor() as cur:
            _, old = global_goal_sync(cur,day)
            cur.execute("UPDATE global_goal SET collected=%s,updated_at=NOW() WHERE id=1", (value,))
            cur.execute("INSERT INTO global_goal_history(actor,old_balance,new_balance) VALUES (%s,%s,%s)", (get_current_user()["name"] + " — arrecadação",old,value))
    flash("Meta global atualizada.", "success")
    return redirect(url_for("admin_cycles"))

@app.get("/api/cron/meta-global/<slot>")
def global_goal_cron(slot):
    secret = os.environ.get("CRON_SECRET", "")
    if not secret or not secrets.compare_digest(request.headers.get("Authorization", ""), "Bearer " + secret):
        abort(401)
    if slot not in {"juros", "manha", "noite"}:
        abort(404)
    day = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    with get_conn() as conn:
        with conn.cursor() as cur:
            balance, collected = global_goal_sync(cur,day)
            if slot != "juros" and balance > collected:
                message = f"Dívida total: {money(balance)}. Arrecadado: {money(collected)}. Falta arrecadar: {money(balance-collected)}. A dívida aumenta 1% ao dia sobre o total acumulado."
                create_notification_for_all_members(cur,"Meta Global — Veterani",message,"/dashboard",f"global-goal:{day}:{slot}")
    return {"ok": True}
