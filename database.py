"""
Database operations for the VPN bot
"""
import sqlite3
from contextlib import closing
import logging
from datetime import datetime, timedelta
from config import DB_FILE

logger = logging.getLogger(__name__)

DEFAULT_VPN_PLANS = [
    {'plan_key': 'gb_1', 'name': '1 GB', 'gb': 1, 'price': 1, 'sort_order': 1},
    {'plan_key': 'gb_2', 'name': '2 GB', 'gb': 2, 'price': 2, 'sort_order': 2},
    {'plan_key': 'gb_5', 'name': '5 GB', 'gb': 5, 'price': 5, 'sort_order': 3},
    {'plan_key': 'gb_10', 'name': '10 GB', 'gb': 10, 'price': 10, 'sort_order': 4},
]

DEFAULT_GIFT_PLANS = (
    ('gift_legacy_1gb', 'هدیه ۱ گیگابایت', 1, '1d'),
    ('gift_legacy_5gb', 'هدیه ۵ گیگابایت', 5, '7d'),
)


def _generate_plan_key(name):
    import re

    slug = re.sub(r'[^a-zA-Z0-9]+', '_', str(name).strip().lower()).strip('_')
    return slug or 'plan'


def _seed_default_plans(cursor):
    cursor.execute("SELECT COUNT(*) FROM vpn_plans WHERE kind = 'paid'")
    if cursor.fetchone()[0]:
        return

    for plan in DEFAULT_VPN_PLANS:
        cursor.execute(
            '''
            INSERT INTO vpn_plans (plan_key, name, gb, price, sort_order, is_active)
            VALUES (?, ?, ?, ?, ?, 1)
            ''',
            (plan['plan_key'], plan['name'], plan['gb'], plan['price'], plan['sort_order'])
        )

def init_db():
    """Initialize database tables if they don't exist"""
    conn = sqlite3.connect(DB_FILE)
    conn.execute('BEGIN IMMEDIATE')
    cursor = conn.cursor()

    cursor.execute('''
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        first_name TEXT,
        last_name TEXT,
        wallet_balance REAL DEFAULT 0,
        referrer_user_id INTEGER,
        referral_bonus_paid INTEGER DEFAULT 0,
        join_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    ''')

    cursor.execute("PRAGMA table_info(users)")
    user_columns = [column_info[1] for column_info in cursor.fetchall()]
    if 'wallet_balance' not in user_columns:
        logger.info("Adding wallet_balance column to users table")
        cursor.execute('ALTER TABLE users ADD COLUMN wallet_balance REAL DEFAULT 0')
    if 'referrer_user_id' not in user_columns:
        logger.info("Adding referrer_user_id column to users table")
        cursor.execute('ALTER TABLE users ADD COLUMN referrer_user_id INTEGER')
    if 'referral_bonus_paid' not in user_columns:
        logger.info("Adding referral_bonus_paid column to users table")
        cursor.execute('ALTER TABLE users ADD COLUMN referral_bonus_paid INTEGER DEFAULT 0')

    cursor.execute('''
    CREATE TABLE IF NOT EXISTS web_accounts (
        username TEXT PRIMARY KEY,
        password_hash TEXT NOT NULL,
        contact_info TEXT,
        linked_user_id INTEGER,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        last_login_at TIMESTAMP,
        FOREIGN KEY (linked_user_id) REFERENCES users (user_id)
    )
    ''')

    cursor.execute('''
    CREATE TABLE IF NOT EXISTS invite_codes (
        code TEXT PRIMARY KEY,
        created_by_admin_id INTEGER,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        used_by_username TEXT,
        used_by_user_id INTEGER,
        used_at TIMESTAMP,
        is_active BOOLEAN DEFAULT TRUE,
        FOREIGN KEY (used_by_username) REFERENCES web_accounts (username),
        FOREIGN KEY (used_by_user_id) REFERENCES users (user_id)
    )
    ''')

    # ============================================================
    # MULTI-SERVER SUPPORT
    # ============================================================
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS servers (
            server_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            url TEXT NOT NULL,
            username TEXT NOT NULL,
            password TEXT NOT NULL,
            inbound_id INTEGER NOT NULL DEFAULT 1,
            host TEXT,
            port INTEGER DEFAULT 443,
            sni TEXT,
            vless_text TEXT,
            sub_port INTEGER DEFAULT 0,
            sub_path TEXT DEFAULT 'sub',
            is_active BOOLEAN DEFAULT TRUE,
            sort_order INTEGER DEFAULT 0,
            type TEXT DEFAULT 'xui',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        ''')

    # Migration for existing servers
    cursor.execute("PRAGMA table_info(servers)")
    server_columns = [column_info[1] for column_info in cursor.fetchall()]
    if 'use_proxy' not in server_columns:
        # NULL inherits XUI_USE_PROXY and XUI_PROXY_SERVER_IDS.
        cursor.execute("ALTER TABLE servers ADD COLUMN use_proxy INTEGER")
    if 'local_dns' not in server_columns:
        cursor.execute("ALTER TABLE servers ADD COLUMN local_dns INTEGER")
    if 'type' not in server_columns:
        logger.info("Adding type column to servers table")
        cursor.execute("ALTER TABLE servers ADD COLUMN type TEXT DEFAULT 'xui'")

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS payment_cards (
            card_id INTEGER PRIMARY KEY AUTOINCREMENT,
            card_number TEXT NOT NULL,
            owner_name TEXT NOT NULL,
            is_active BOOLEAN DEFAULT TRUE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        ''')

    cursor.execute('''
    CREATE TABLE IF NOT EXISTS configs (
        config_id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        email TEXT UNIQUE,
        client_id TEXT,
        total_gb REAL,
        server_id TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        is_active BOOLEAN DEFAULT TRUE,
        FOREIGN KEY (user_id) REFERENCES users (user_id)
    )
    ''')

    # Migration: add server_id column if missing
    cursor.execute("PRAGMA table_info(configs)")
    config_columns = [column_info[1] for column_info in cursor.fetchall()]
    if 'server_id' not in config_columns:
        logger.info("Adding server_id column to configs table")
        cursor.execute('ALTER TABLE configs ADD COLUMN server_id TEXT')
    if 'manual_expiry_ms' not in config_columns:
        cursor.execute('ALTER TABLE configs ADD COLUMN manual_expiry_ms INTEGER')

    cursor.execute('''
    CREATE TABLE IF NOT EXISTS app_settings (
        setting_key TEXT PRIMARY KEY,
        setting_value TEXT NOT NULL
    )
    ''')

    cursor.execute('''
    CREATE TABLE IF NOT EXISTS vpn_plans (
        plan_id INTEGER PRIMARY KEY AUTOINCREMENT,
        plan_key TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL,
        gb REAL NOT NULL,
        price REAL NOT NULL,
        sort_order INTEGER DEFAULT 0,
        is_active BOOLEAN DEFAULT TRUE,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    ''')

    cursor.execute("PRAGMA table_info(vpn_plans)")
    plan_columns = [column_info[1] for column_info in cursor.fetchall()]
    for column_name, column_definition in (
        ('price', 'REAL DEFAULT 0'),
        ('sort_order', 'INTEGER DEFAULT 0'),
        ('is_active', 'BOOLEAN DEFAULT TRUE'),
        ('updated_at', 'TIMESTAMP'),
        ('kind', "TEXT NOT NULL DEFAULT 'paid'"),
        ('expiry_rule', 'TEXT'),
        ('available_by_default', 'INTEGER NOT NULL DEFAULT 1'),
    ):
        if column_name not in plan_columns:
            logger.info("Adding %s column to vpn_plans table", column_name)
            cursor.execute(f'ALTER TABLE vpn_plans ADD COLUMN {column_name} {column_definition}')

    default_expiry_date = (datetime.now() + timedelta(days=30)).strftime('%Y-%m-%d')
    cursor.execute(
        'INSERT OR IGNORE INTO app_settings (setting_key, setting_value) VALUES (?, ?)',
        ('max_config_gb', '0')
    )
    cursor.execute(
        'INSERT OR IGNORE INTO app_settings (setting_key, setting_value) VALUES (?, ?)',
        ('global_expiry_date', default_expiry_date)
    )

    if cursor.execute(
        "INSERT OR IGNORE INTO app_settings VALUES ('paid_catalog_initialized', '1')"
    ).rowcount:
        _seed_default_plans(cursor)

    cursor.execute('''
    CREATE TABLE IF NOT EXISTS server_plan_availability (
        server_id TEXT NOT NULL,
        plan_id INTEGER NOT NULL,
        is_active INTEGER NOT NULL,
        PRIMARY KEY (server_id, plan_id)
    )
    ''')
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS gift_claims (
        user_id INTEGER NOT NULL,
        plan_id INTEGER NOT NULL,
        server_scope TEXT NOT NULL,
        PRIMARY KEY (user_id, plan_id, server_scope)
    )
    ''')
    if cursor.execute(
        "INSERT OR IGNORE INTO app_settings VALUES ('gift_catalog_initialized', '1')"
    ).rowcount:
        for key, name, gb, expiry_rule in DEFAULT_GIFT_PLANS:
            cursor.execute(
                '''
                INSERT OR IGNORE INTO vpn_plans (plan_key, name, gb, price, kind, expiry_rule)
                VALUES (?, ?, ?, 0, 'gift', ?)
                ''',
                (key, name, gb, expiry_rule),
            )

    # Check if last_notified column exists in configs table
    cursor.execute("PRAGMA table_info(configs)")
    columns = [column_info[1] for column_info in cursor.fetchall()]

    # Add last_notified column if it doesn't exist
    if 'last_notified' not in columns:
        logger.info("Adding last_notified column to configs table")
        cursor.execute('''
        ALTER TABLE configs
        ADD COLUMN last_notified TIMESTAMP
        ''')

    cursor.execute('''
    CREATE TABLE IF NOT EXISTS status_logs (
        log_id INTEGER PRIMARY KEY AUTOINCREMENT,
        config_id INTEGER,
        remaining_gb REAL,
        remaining_days REAL,
        checked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (config_id) REFERENCES configs (config_id)
    )
    ''')

    cursor.execute('''
    CREATE TABLE IF NOT EXISTS payments (
        payment_id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        plan TEXT,
        receipt_file_id TEXT,
        payment_type TEXT DEFAULT 'service',
        amount REAL DEFAULT 0,
        target_email TEXT,
        target_client_id TEXT,
        plan_key TEXT,
        plan_gb REAL DEFAULT 0,
        status TEXT DEFAULT 'pending',
        submitted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        approved_at TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (user_id)
    )
    ''')

    cursor.execute("PRAGMA table_info(payments)")
    payment_columns = [column_info[1] for column_info in cursor.fetchall()]
    for column_name, column_definition in (
            ('payment_type', "TEXT DEFAULT 'service'"),
            ('amount', 'REAL DEFAULT 0'),
            ('target_email', 'TEXT'),
            ('target_client_id', 'TEXT'),
            ('plan_key', 'TEXT'),
            ('plan_gb', 'REAL DEFAULT 0'),
            ('server_id', 'TEXT'),  # <-- ADD THIS
            ('expiry_rule', 'TEXT'),
    ):
        if column_name not in payment_columns:
            logger.info("Adding %s column to payments table", column_name)
            cursor.execute(f'ALTER TABLE payments ADD COLUMN {column_name} {column_definition}')

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS atlas_orders (
            payment_id INTEGER PRIMARY KEY REFERENCES payments(payment_id),
            order_id INTEGER UNIQUE NOT NULL,
            merchant_ref TEXT UNIQUE NOT NULL,
            total_toman INTEGER NOT NULL,
            deadline INTEGER NOT NULL,
            next_check INTEGER NOT NULL DEFAULT 0,
            received_toman INTEGER
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS atlas_due ON atlas_orders(next_check)")

    cursor.execute('''
    CREATE TABLE IF NOT EXISTS tickets (
        ticket_id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        subject TEXT,
        status TEXT DEFAULT 'open',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (user_id)
    )''')

    cursor.execute('''
    CREATE TABLE IF NOT EXISTS ticket_messages (
        message_id INTEGER PRIMARY KEY AUTOINCREMENT,
        ticket_id INTEGER,
        sender_id INTEGER,
        message TEXT,
        is_admin BOOLEAN,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (ticket_id) REFERENCES tickets (ticket_id),
        FOREIGN KEY (sender_id) REFERENCES users (user_id)
    )''')

    # Seed servers from environment if DB is empty
    from config import ENV_SERVERS
    cursor.execute('SELECT COUNT(*) FROM servers')
    if cursor.fetchone()[0] == 0 and ENV_SERVERS:
        logger.info("Seeding %d servers from environment", len(ENV_SERVERS))
        for idx, srv in enumerate(ENV_SERVERS):
            cursor.execute(
                '''
                INSERT OR IGNORE INTO servers 
                (server_id, name, url, username, password, inbound_id, host, port, sni, vless_text, sub_port, sub_path, is_active, sort_order)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    srv['id'], srv['name'], srv['url'], srv['username'], srv['password'],
                    srv['inbound_id'], srv.get('host', ''), srv.get('port', 443),
                    srv.get('sni', ''), srv.get('vless_text', ''),
                    srv.get('sub_port', 0), srv.get('sub_path', 'sub'),
                    1 if srv.get('is_active', True) else 0, idx
                )
            )

    conn.commit()
    conn.close()

def get_or_create_user(user_id, username, first_name, last_name, referrer_user_id=None):
    """Get or create a user record"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    INSERT INTO users (user_id, username, first_name, last_name, referrer_user_id)
    VALUES (?, ?, ?, ?, ?)
    ON CONFLICT(user_id) DO UPDATE SET
        username = COALESCE(excluded.username, users.username),
        first_name = COALESCE(excluded.first_name, users.first_name),
        last_name = COALESCE(excluded.last_name, users.last_name),
        referrer_user_id = COALESCE(users.referrer_user_id, excluded.referrer_user_id)
    ''', (user_id, username, first_name, last_name, referrer_user_id))

    conn.commit()
    conn.close()
    return user_id


def get_user_referral_state(user_id):
    """Return the referrer and whether the referral bonus has already been paid."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute(
        'SELECT user_id, referrer_user_id, COALESCE(referral_bonus_paid, 0) AS referral_bonus_paid FROM users WHERE user_id = ?',
        (user_id,)
    )
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def credit_referral_bonus_if_first_service_purchase(user_id, purchase_amount, commission_percent=None):
    """Credit the referring user once, on the first approved service purchase."""
    if purchase_amount is None:
        return False, None, 0.0

    amount = float(purchase_amount)
    if amount <= 0:
        return False, None, 0.0

    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    try:
        conn.execute('BEGIN')
        cursor.execute(
            'SELECT referrer_user_id, COALESCE(referral_bonus_paid, 0) AS referral_bonus_paid FROM users WHERE user_id = ?',
            (user_id,)
        )
        row = cursor.fetchone()
        if not row or not row['referrer_user_id'] or row['referral_bonus_paid']:
            conn.rollback()
            return False, None, 0.0

        if commission_percent is None:
            commission_percent = float(get_service_policy().get('referral_commission_percent', 20))
        commission_amount = round(amount * float(commission_percent) / 100.0, 2)

        if commission_amount <= 0:
            conn.rollback()
            return False, row['referrer_user_id'], 0.0

        cursor.execute(
            'UPDATE users SET wallet_balance = COALESCE(wallet_balance, 0) + ? WHERE user_id = ?',
            (commission_amount, row['referrer_user_id'])
        )
        cursor.execute(
            'UPDATE users SET referral_bonus_paid = 1 WHERE user_id = ?',
            (user_id,)
        )
        conn.commit()
        return True, row['referrer_user_id'], commission_amount
    except Exception:
        conn.rollback()
        logger.exception('Failed to credit referral bonus for user %s', user_id)
        return False, None, 0.0
    finally:
        conn.close()


def get_wallet_balance(user_id):
    """Return the current wallet balance for a user."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute(
        'SELECT COALESCE(wallet_balance, 0) FROM users WHERE user_id = ?',
        (user_id,)
    )
    result = cursor.fetchone()
    conn.close()

    if not result:
        return 0.0

    return float(result[0] or 0)


def adjust_wallet_balance(user_id, amount):
    """Add or subtract funds from a user's wallet.

    Returns:
        tuple[bool, float]: (success, resulting_balance)
    """
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    conn.execute("BEGIN IMMEDIATE")
    cursor.execute(
        'SELECT COALESCE(wallet_balance, 0) FROM users WHERE user_id = ?',
        (user_id,)
    )
    result = cursor.fetchone()
    if not result:
        conn.close()
        return False, 0.0

    current_balance = float(result[0] or 0)
    new_balance = current_balance + float(amount)

    if new_balance < -0.000001:
        conn.close()
        return False, current_balance

    cursor.execute(
        'UPDATE users SET wallet_balance = ? WHERE user_id = ?',
        (new_balance, user_id)
    )
    conn.commit()
    conn.close()
    return True, new_balance


def get_web_account(username):
    """Get a web login account by username"""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute(
        'SELECT username, password_hash, contact_info, linked_user_id, created_at, last_login_at FROM web_accounts WHERE username = ?',
        (username,)
    )
    account = cursor.fetchone()
    conn.close()
    return account


def sales_enabled():
    import config
    with closing(sqlite3.connect(DB_FILE)) as conn:
        row = conn.execute("SELECT setting_value FROM app_settings WHERE setting_key='allow_buy'").fetchone()
    return row[0] == "1" if row else config.ALLOW_BUY


def set_sales_enabled(enabled):
    with closing(sqlite3.connect(DB_FILE)) as conn, conn:
        conn.execute("INSERT OR REPLACE INTO app_settings VALUES ('allow_buy', ?)", (str(int(enabled)),))


def atlas_settings():
    with closing(sqlite3.connect(DB_FILE)) as conn:
        return {key: value == '1' for key, value in conn.execute(
            "SELECT setting_key, setting_value FROM app_settings WHERE setting_key IN ('atlas_enabled', 'atlas_proxy')"
        )}


def set_atlas_setting(key, enabled):
    if key not in ('atlas_enabled', 'atlas_proxy'):
        raise ValueError("Unknown Atlas Pay setting")
    with closing(sqlite3.connect(DB_FILE)) as conn, conn:
        if enabled is None:
            conn.execute("DELETE FROM app_settings WHERE setting_key=?", (key,))
        else:
            conn.execute("INSERT OR REPLACE INTO app_settings(setting_key, setting_value) VALUES (?, ?)",
                         (key, str(int(enabled))))


def set_server_proxy(server_id, enabled):
    with closing(sqlite3.connect(DB_FILE)) as conn, conn:
        conn.execute("UPDATE servers SET use_proxy=? WHERE server_id=? AND type != 'manual'",
                     (enabled, server_id))


def set_server_local_dns(server_id, enabled):
    """None restores the environment default for this server."""
    with closing(sqlite3.connect(DB_FILE)) as conn, conn:
        conn.execute("UPDATE servers SET local_dns=? WHERE server_id=? AND type != 'manual'",
                     (enabled, server_id))


def get_app_settings():
    """Get application-wide service policy settings."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute('SELECT setting_key, setting_value FROM app_settings')
    settings = {row['setting_key']: row['setting_value'] for row in cursor.fetchall()}
    conn.close()

    default_expiry_date = (datetime.now() + timedelta(days=30)).strftime('%Y-%m-%d')
    return {
        'max_config_gb': settings.get('max_config_gb', '0') or '0',
        'global_expiry_date': settings.get('global_expiry_date', default_expiry_date) or default_expiry_date,
        'referral_commission_percent': settings.get('referral_commission_percent', '20') or '20',
    }


def update_app_settings(max_config_gb=None, global_expiry_date=None, referral_commission_percent=None):
    """Update application-wide service policy settings."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    if max_config_gb is not None:
        cursor.execute(
            '''
            INSERT INTO app_settings (setting_key, setting_value)
            VALUES ('max_config_gb', ?)
            ON CONFLICT(setting_key) DO UPDATE SET setting_value = excluded.setting_value
            ''',
            (str(max_config_gb),)
        )

    if global_expiry_date is not None:
        cursor.execute(
            '''
            INSERT INTO app_settings (setting_key, setting_value)
            VALUES ('global_expiry_date', ?)
            ON CONFLICT(setting_key) DO UPDATE SET setting_value = excluded.setting_value
            ''',
            (global_expiry_date,)
        )

    if referral_commission_percent is not None:
        cursor.execute(
            '''
            INSERT INTO app_settings (setting_key, setting_value)
            VALUES ('referral_commission_percent', ?)
            ON CONFLICT(setting_key) DO UPDATE SET setting_value = excluded.setting_value
            ''',
            (str(referral_commission_percent),)
        )

    conn.commit()
    conn.close()


def get_service_policy():
    """Return parsed service policy values used by web and bot flows."""
    settings = get_app_settings()
    max_config_gb = float(settings['max_config_gb'] or 0)
    try:
        expiry_date = datetime.strptime(settings['global_expiry_date'], '%Y-%m-%d')
    except ValueError:
        expiry_date = datetime.now() + timedelta(days=30)

    expiry_time_ms = int(datetime(expiry_date.year, expiry_date.month, expiry_date.day, 23, 59, 59).timestamp() * 1000)
    return {
        'max_config_gb': max_config_gb,
        'global_expiry_date': expiry_date.strftime('%Y-%m-%d'),
        'global_expiry_time_ms': expiry_time_ms,
        'referral_commission_percent': float(settings.get('referral_commission_percent', '20') or 20),
    }


def has_web_accounts():
    """Return True when at least one web account exists."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('SELECT 1 FROM web_accounts LIMIT 1')
    exists = cursor.fetchone() is not None

    conn.close()
    return exists


def save_web_account(username, password_hash, contact_info=None, linked_user_id=None):
    """Create or update a web login account"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    INSERT INTO web_accounts (username, password_hash, contact_info, linked_user_id, last_login_at)
    VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
    ON CONFLICT(username) DO UPDATE SET
        password_hash = excluded.password_hash,
        contact_info = COALESCE(excluded.contact_info, web_accounts.contact_info),
        linked_user_id = COALESCE(excluded.linked_user_id, web_accounts.linked_user_id),
        last_login_at = CURRENT_TIMESTAMP
    ''', (username, password_hash, contact_info, linked_user_id))

    conn.commit()
    conn.close()


def update_web_account_login(username, contact_info=None, linked_user_id=None):
    """Update last login metadata for a web account"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    UPDATE web_accounts
    SET contact_info = COALESCE(?, contact_info),
        linked_user_id = COALESCE(?, linked_user_id),
        last_login_at = CURRENT_TIMESTAMP
    WHERE username = ?
    ''', (contact_info, linked_user_id, username))

    conn.commit()
    conn.close()


def link_web_account_to_telegram_id(username, telegram_user_id, first_name=None, last_name=None):
    """Link a web account to a Telegram user id and migrate any existing user-owned rows."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute(
        'SELECT linked_user_id FROM web_accounts WHERE username = ?',
        (username,)
    )
    account = cursor.fetchone()
    if not account:
        conn.close()
        return False, 'Web account not found'

    current_user_id = account['linked_user_id']
    if current_user_id is not None and current_user_id > 0 and current_user_id != telegram_user_id:
        conn.close()
        return False, 'This web account is already linked to another Telegram user id.'

    def update_foreign_keys(source_user_id, target_user_id):
        cursor.execute('UPDATE configs SET user_id = ? WHERE user_id = ?', (target_user_id, source_user_id))
        cursor.execute('UPDATE payments SET user_id = ? WHERE user_id = ?', (target_user_id, source_user_id))
        cursor.execute('UPDATE tickets SET user_id = ? WHERE user_id = ?', (target_user_id, source_user_id))
        cursor.execute('UPDATE ticket_messages SET sender_id = ? WHERE sender_id = ?', (target_user_id, source_user_id))
        cursor.execute('UPDATE invite_codes SET used_by_user_id = ? WHERE used_by_user_id = ?', (target_user_id, source_user_id))
        cursor.execute(
            '''
            INSERT OR IGNORE INTO gift_claims (user_id, plan_id, server_scope)
            SELECT ?, plan_id, server_scope FROM gift_claims WHERE user_id = ?
            ''',
            (target_user_id, source_user_id),
        )
        cursor.execute('DELETE FROM gift_claims WHERE user_id = ?', (source_user_id,))

    try:
        conn.execute('BEGIN')

        cursor.execute('SELECT user_id, username, first_name, last_name, COALESCE(wallet_balance, 0) AS wallet_balance FROM users WHERE user_id = ?', (telegram_user_id,))
        target_user = cursor.fetchone()
        cursor.execute('SELECT user_id, username, first_name, last_name, COALESCE(wallet_balance, 0) AS wallet_balance FROM users WHERE user_id = ?', (current_user_id,))
        source_user = cursor.fetchone() if current_user_id is not None else None

        fallback_username = username
        fallback_first_name = first_name or username

        if current_user_id == telegram_user_id:
            if target_user is None:
                cursor.execute(
                    'INSERT INTO users (user_id, username, first_name, last_name) VALUES (?, ?, ?, ?)',
                    (telegram_user_id, fallback_username, fallback_first_name, last_name)
                )
        elif current_user_id is None:
            if target_user is None:
                cursor.execute(
                    'INSERT INTO users (user_id, username, first_name, last_name) VALUES (?, ?, ?, ?)',
                    (telegram_user_id, fallback_username, fallback_first_name, last_name)
                )
            else:
                cursor.execute(
                    '''
                    UPDATE users
                    SET username = COALESCE(?, username),
                        first_name = COALESCE(?, first_name),
                        last_name = COALESCE(?, last_name)
                    WHERE user_id = ?
                    ''',
                    (fallback_username, fallback_first_name, last_name, telegram_user_id),
                )
        else:
            if target_user is None:
                if source_user is not None:
                    update_foreign_keys(current_user_id, telegram_user_id)
                    cursor.execute(
                        'UPDATE users SET user_id = ?, username = COALESCE(?, username), first_name = COALESCE(?, first_name), last_name = COALESCE(?, last_name) WHERE user_id = ?',
                        (telegram_user_id, fallback_username, fallback_first_name, last_name, current_user_id)
                    )
                else:
                    cursor.execute(
                        'INSERT INTO users (user_id, username, first_name, last_name) VALUES (?, ?, ?, ?)',
                        (telegram_user_id, fallback_username, fallback_first_name, last_name)
                    )
            else:
                if source_user is not None:
                    update_foreign_keys(current_user_id, telegram_user_id)
                    cursor.execute(
                        'UPDATE users SET wallet_balance = COALESCE(wallet_balance, 0) + ? WHERE user_id = ?',
                        (float(source_user['wallet_balance'] or 0), telegram_user_id)
                    )
                    cursor.execute('DELETE FROM users WHERE user_id = ?', (current_user_id,))
                cursor.execute(
                    '''
                    UPDATE users
                    SET username = COALESCE(?, username),
                        first_name = COALESCE(?, first_name),
                        last_name = COALESCE(?, last_name)
                    WHERE user_id = ?
                    ''',
                    (fallback_username, fallback_first_name, last_name, telegram_user_id),
                )

        cursor.execute(
            'UPDATE web_accounts SET linked_user_id = ?, contact_info = COALESCE(contact_info, ?) WHERE username = ?',
            (telegram_user_id, str(telegram_user_id), username)
        )

        conn.commit()
        return True, telegram_user_id
    except Exception:
        conn.rollback()
        logger.exception('Failed to link web account %s to Telegram id %s', username, telegram_user_id)
        return False, 'Unable to link Telegram user id'
    finally:
        conn.close()


def create_invite_code(code, created_by_admin_id):
    """Create a one-time invite code"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute(
        '''
        INSERT INTO invite_codes (code, created_by_admin_id)
        VALUES (?, ?)
        ''',
        (code, created_by_admin_id),
    )

    conn.commit()
    conn.close()


def get_invite_code(code):
    """Fetch a single invite code record"""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute(
        '''
        SELECT code, created_by_admin_id, created_at, used_by_username, used_by_user_id, used_at, is_active
        FROM invite_codes
        WHERE code = ?
        ''',
        (code,),
    )
    invite_code = cursor.fetchone()
    conn.close()
    return invite_code


def list_invite_codes(limit=50):
    """List recent invite codes for the admin panel"""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute(
        '''
        SELECT code, created_by_admin_id, created_at, used_by_username, used_by_user_id, used_at, is_active
        FROM invite_codes
        ORDER BY created_at DESC
        LIMIT ?
        ''',
        (limit,),
    )
    invite_codes = cursor.fetchall()
    conn.close()
    return invite_codes


def consume_invite_code(code, username, linked_user_id):
    """Mark an invite code as used exactly once"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute(
        '''
        UPDATE invite_codes
        SET used_by_username = ?,
            used_by_user_id = ?,
            used_at = CURRENT_TIMESTAMP,
            is_active = FALSE
        WHERE code = ? AND used_at IS NULL AND is_active = TRUE
        ''',
        (username, linked_user_id, code),
    )

    updated = cursor.rowcount
    conn.commit()
    conn.close()
    return updated > 0

def save_new_config(user_id, email, client_id, total_gb, server_id=None):
    """Save a new VPN configuration with optional server_id."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    INSERT INTO configs (user_id, email, client_id, total_gb, server_id)
    VALUES (?, ?, ?, ?, ?)
    ''', (user_id, email, client_id, total_gb, server_id))

    config_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return config_id

def get_user_configs(user_id):
    """Get all VPN configurations for a user"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    SELECT config_id, email, client_id, total_gb, is_active
    FROM configs
    WHERE user_id = ?
    ORDER BY created_at DESC
    ''', (user_id,))

    configs = cursor.fetchall()
    conn.close()
    return configs

def log_status_check(config_id, remaining_gb, remaining_days):
    """Log a status check for a VPN configuration"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    INSERT INTO status_logs (config_id, remaining_gb, remaining_days)
    VALUES (?, ?, ?)
    ''', (config_id, remaining_gb, remaining_days))

    conn.commit()
    conn.close()

def _insert_payment_request(conn, user_id, plan_name, file_id, payment_type, amount,
                            target_email, target_client_id, plan_key, plan_gb, server_id, expiry_rule):
    return conn.execute('''
    INSERT INTO payments 
    (user_id, plan, receipt_file_id, payment_type, amount, target_email, target_client_id, plan_key, plan_gb, server_id, expiry_rule)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', (user_id, plan_name, file_id, payment_type, amount,
          target_email, target_client_id, plan_key, plan_gb, server_id, expiry_rule)).lastrowid


def save_payment_request(user_id, plan_name, file_id, payment_type='service',
                         amount=0, target_email=None, target_client_id=None,
                         plan_key=None, plan_gb=None, server_id=None, expiry_rule=None):
    """Save a payment request with optional server and expiration metadata."""
    conn = sqlite3.connect(DB_FILE)
    try:
        with conn:
            return _insert_payment_request(
                conn, user_id, plan_name, file_id, payment_type, amount,
                target_email, target_client_id, plan_key, plan_gb, server_id, expiry_rule,
            )
    finally:
        conn.close()


def get_payment_record(payment_id):
    """Return the full payment row for approval flows (includes server_id)."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute(
        '''
        SELECT p.payment_id, p.user_id, p.plan, p.receipt_file_id, p.payment_type,
               COALESCE(p.amount, 0) AS amount, p.target_email, p.target_client_id,
               p.plan_key, COALESCE(p.plan_gb, 0) AS plan_gb, p.server_id,
               p.status, p.submitted_at, p.approved_at, p.expiry_rule,
               u.username, u.first_name
        FROM payments p
        JOIN users u ON p.user_id = u.user_id
        WHERE p.payment_id = ?
        ''',
        (payment_id,)
    )
    record = cursor.fetchone()
    conn.close()
    return record

def update_payment_status(payment_id, status, approved_at=None):
    """Update the status of a payment"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    if status == 'approved' and approved_at is None:
        approved_at = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    cursor.execute('''
    UPDATE payments SET status = ?, approved_at = ?
    WHERE payment_id = ?
    ''', (status, approved_at, payment_id))

    conn.commit()
    conn.close()

def reject_gift_request(payment_id):
    """Reject a queued gift and release its reservation in one transaction."""
    conn = sqlite3.connect(DB_FILE)
    try:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            updated = conn.execute(
                "UPDATE payments SET status = 'rejected' WHERE payment_id = ? AND payment_type = 'gift' AND status = 'pending'",
                (payment_id,),
            )
            if not updated.rowcount:
                return False
            conn.execute(
                '''
                DELETE FROM gift_claims
                WHERE (user_id, plan_id, server_scope) IN (
                    SELECT p.user_id, v.plan_id, p.server_id
                    FROM payments p JOIN vpn_plans v ON v.plan_key = p.plan_key
                    WHERE p.payment_id = ?
                )
                ''',
                (payment_id,),
            )
            return True
    finally:
        conn.close()


def get_manual_config_expiry(email, user_id, server_id):
    conn = sqlite3.connect(DB_FILE)
    try:
        row = conn.execute(
            'SELECT manual_expiry_ms FROM configs WHERE email = ? AND user_id = ? AND server_id = ?',
            (email, user_id, server_id),
        ).fetchone()
        return (row[0] or 0) if row else None
    finally:
        conn.close()


def fulfill_manual_payment(payment_id, server_id, email, client_id, expiry_ms, gb, current_expiry_ms):
    """Apply a manual order and mark it approved atomically."""
    conn = sqlite3.connect(DB_FILE)
    try:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            payment = conn.execute(
                '''
                SELECT user_id, payment_type, target_email, target_client_id
                FROM payments WHERE payment_id = ? AND status = 'pending'
                ''',
                (payment_id,),
            ).fetchone()
            if not payment:
                return False
            user_id, payment_type, target_email, target_client_id = payment
            if payment_type == 'extension':
                updated = conn.execute(
                    '''
                    UPDATE configs SET total_gb = total_gb + ?, manual_expiry_ms = ?, last_notified = NULL
                    WHERE user_id = ? AND email = ? AND client_id = ? AND server_id = ?
                        AND COALESCE(manual_expiry_ms, 0) = ?
                    ''',
                    (gb, expiry_ms, user_id, target_email, target_client_id, server_id, current_expiry_ms),
                )
                if not updated.rowcount:
                    return False
            else:
                conn.execute(
                    '''
                    INSERT INTO configs (user_id, email, client_id, total_gb, server_id, manual_expiry_ms)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ''',
                    (user_id, email, client_id, gb, server_id, expiry_ms),
                )
            conn.execute(
                "UPDATE payments SET status = 'approved', approved_at = CURRENT_TIMESTAMP WHERE payment_id = ?",
                (payment_id,),
            )
            return True
    finally:
        conn.close()


def get_payment_info(payment_id):
    """Get payment information"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    SELECT p.user_id, p.plan, u.username 
    FROM payments p
    JOIN users u ON p.user_id = u.user_id
    WHERE p.payment_id = ? AND p.status = 'pending'
    ''', (payment_id,))

    payment = cursor.fetchone()
    conn.close()
    return payment

def update_config_active_status(email, user_id, is_active):
    """Update the active status of a configuration"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    UPDATE configs 
    SET is_active = ?
    WHERE email = ? AND user_id = ?
    ''', (is_active, email, user_id))

    conn.commit()
    conn.close()

def get_client_id_by_email(email, user_id):
    """Get client ID for an email and user"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    SELECT client_id FROM configs WHERE email = ? AND user_id = ?
    ''', (email, user_id))

    result = cursor.fetchone()
    conn.close()

    return result[0] if result else None

def check_trial_usage(user_id, gb_amount):
    """Check if user has already used a trial of the specified GB amount"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    SELECT COUNT(*) FROM configs 
    WHERE user_id = ? AND total_gb = ? AND 
          created_at >= datetime('now', '-1 year')
    ''', (user_id, gb_amount))

    already_used = cursor.fetchone()[0]
    conn.close()

    return already_used > 0

def get_all_users():
    """Get all users"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('SELECT user_id FROM users')
    users = [user[0] for user in cursor.fetchall()]
    conn.close()

    return users

def create_ticket(user_id, subject):
    """Create a new support ticket"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute(
        "INSERT INTO tickets (user_id, subject) VALUES (?, ?)",
        (user_id, subject)
    )
    ticket_id = cursor.lastrowid

    conn.commit()
    conn.close()
    return ticket_id

def add_ticket_message(ticket_id, sender_id, message, is_admin):
    """Add a message to a ticket"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute(
        "INSERT INTO ticket_messages (ticket_id, sender_id, message, is_admin) VALUES (?, ?, ?, ?)",
        (ticket_id, sender_id, message, is_admin)
    )

    conn.commit()
    conn.close()

def get_user_tickets(user_id):
    """Get all tickets for a user"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    SELECT ticket_id, subject, status, created_at 
    FROM tickets 
    WHERE user_id = ?
    ORDER BY created_at DESC
    ''', (user_id,))

    tickets = cursor.fetchall()
    conn.close()
    return tickets

def get_ticket_info(ticket_id):
    """Get information about a ticket"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    SELECT t.subject, t.status, t.user_id, u.first_name, u.username 
    FROM tickets t
    JOIN users u ON t.user_id = u.user_id
    WHERE t.ticket_id = ?
    ''', (ticket_id,))

    ticket_info = cursor.fetchone()
    conn.close()
    return ticket_info

def get_ticket_messages(ticket_id):
    """Get all messages for a ticket"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    SELECT message, is_admin, created_at 
    FROM ticket_messages 
    WHERE ticket_id = ?
    ORDER BY created_at
    ''', (ticket_id,))

    messages = cursor.fetchall()
    conn.close()
    return messages

def close_ticket(ticket_id):
    """Close a ticket"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute(
        "UPDATE tickets SET status = 'closed' WHERE ticket_id = ?",
        (ticket_id,)
    )

    conn.commit()
    conn.close()

def update_ticket_status(ticket_id, status):
    """Update the status of a ticket"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute(
        "UPDATE tickets SET status = ? WHERE ticket_id = ?",
        (status, ticket_id)
    )

    conn.commit()
    conn.close()

def get_all_tickets():
    """Get all tickets"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    SELECT t.ticket_id, t.subject, t.status, u.first_name, u.username 
    FROM tickets t
    JOIN users u ON t.user_id = u.user_id
    ORDER BY t.created_at DESC
    LIMIT 50
    ''')

    tickets = cursor.fetchall()
    conn.close()
    return tickets

def verify_ticket_access(ticket_id, user_id, admin_ids):
    """Check if user has access to this ticket (as owner or admin)"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('SELECT user_id FROM tickets WHERE ticket_id = ?', (ticket_id,))
    result = cursor.fetchone()
    conn.close()

    if not result:
        return False, None

    ticket_owner_id = result[0]
    has_access = (ticket_owner_id == user_id) or (user_id in admin_ids)

    return has_access, ticket_owner_id

def get_ticket_details(ticket_id):
    """Get complete details about a ticket including subject and status"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    SELECT t.subject, t.status, t.user_id, u.first_name, u.username 
    FROM tickets t
    JOIN users u ON t.user_id = u.user_id
    WHERE t.ticket_id = ?
    ''', (ticket_id,))

    ticket_info = cursor.fetchone()

    if not ticket_info:
        conn.close()
        return None

    # Get messages
    cursor.execute('''
    SELECT message, is_admin, created_at, sender_id 
    FROM ticket_messages 
    WHERE ticket_id = ?
    ORDER BY created_at
    ''', (ticket_id,))

    messages = cursor.fetchall()
    conn.close()

    return {
        'info': ticket_info,
        'messages': messages
    }

def get_formatted_ticket_messages(ticket_id, for_admin=False):
    """Get formatted ticket messages ready for display"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    # Get ticket info
    if for_admin:
        cursor.execute('''
        SELECT t.subject, t.status, t.user_id, u.first_name, u.username
        FROM tickets t
        JOIN users u ON t.user_id = u.user_id
        WHERE t.ticket_id = ?
        ''', (ticket_id,))
    else:
        cursor.execute('''
        SELECT subject, status
        FROM tickets
        WHERE ticket_id = ?
        ''', (ticket_id,))

    ticket_info = cursor.fetchone()

    if not ticket_info:
        conn.close()
        return None

    # Get messages
    cursor.execute('''
    SELECT message, is_admin, created_at
    FROM ticket_messages 
    WHERE ticket_id = ?
    ORDER BY created_at
    ''', (ticket_id,))

    messages = cursor.fetchall()
    conn.close()

    if for_admin:
        subject, status, owner_id, first_name, username = ticket_info
        message_text = f"📋 تیکت #{ticket_id}\n\n"
        message_text += f"📝 موضوع: {subject}\n"
        message_text += f"👤 کاربر: {first_name}" + (f" (@{username})" if username else "") + f"\n"
        message_text += f"📊 وضعیت: {status}\n\n"
    else:
        subject, status = ticket_info
        message_text = f"📋 تیکت #{ticket_id}\n\n"
        message_text += f"موضوع: {subject}\n"
        message_text += f"وضعیت: {status}\n\n"

    message_text += "📬 پیام ها:\n\n"

    for msg in messages:
        text, is_admin, timestamp = msg
        sender = "👤 پشتیبانی" if is_admin else "👤 شما"
        message_text += f"{sender} ({timestamp}):\n{text}\n\n"

    result = {
        'text': message_text,
        'status': status,
        'info': ticket_info
    }

    if for_admin:
        result['owner_id'] = owner_id

    return result

def get_user_tickets_list(user_id):
    """Get a formatted list of user tickets"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    SELECT ticket_id, subject, status, created_at 
    FROM tickets 
    WHERE user_id = ?
    ORDER BY created_at DESC
    ''', (user_id,))

    tickets = cursor.fetchall()
    conn.close()

    return tickets

def get_formatted_user_tickets(user_id):
    """Get user tickets with formatted status icons for display"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    SELECT ticket_id, subject, status, created_at 
    FROM tickets 
    WHERE user_id = ?
    ORDER BY created_at DESC
    ''', (user_id,))

    tickets = cursor.fetchall()
    conn.close()

    if not tickets:
        return None

    formatted_tickets = []
    for ticket in tickets:
        ticket_id, subject, status, created_at = ticket
        status_icon = "🟢" if status == 'open' else "🟡" if status == 'answered' else "🔴"

        # Truncate subject if needed
        display_subject = subject
        if len(subject) > 20:
            display_subject = subject[:20] + "..."

        formatted_tickets.append({
            'id': ticket_id,
            'subject': subject,
            'display_subject': display_subject,
            'status': status,
            'status_icon': status_icon,
            'created_at': created_at
        })

    return formatted_tickets

def get_ticket_conversation(ticket_id, user_id, admin_ids=None):
    """Get ticket conversation details with permission check

    Returns:
        dict: {'access': bool, 'ticket_info': tuple, 'messages': list, 'formatted_text': str} or None if no access
    """
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    # Verify ticket belongs to user or user is admin
    cursor.execute('SELECT user_id FROM tickets WHERE ticket_id = ?', (ticket_id,))
    result = cursor.fetchone()

    if not result:
        conn.close()
        return {'access': False, 'error': 'Ticket not found'}

    ticket_owner_id = result[0]
    has_access = (ticket_owner_id == user_id)

    # If admin_ids provided, check if user is admin
    if not has_access and admin_ids and user_id in admin_ids:
        has_access = True

    if not has_access:
        conn.close()
        return {'access': False, 'error': 'Access denied'}

    # Get ticket info
    cursor.execute('SELECT subject, status FROM tickets WHERE ticket_id = ?', (ticket_id,))
    ticket_info = cursor.fetchone()

    # Get messages
    cursor.execute('''
    SELECT message, is_admin, created_at 
    FROM ticket_messages 
    WHERE ticket_id = ?
    ORDER BY created_at
    ''', (ticket_id,))

    messages = cursor.fetchall()
    conn.close()

    if not ticket_info:
        return {'access': True, 'error': 'Ticket data not found'}

    subject, status = ticket_info

    # Format message text
    message_text = f"📋 تیکت #{ticket_id}\n\n"
    message_text += f"موضوع: {subject}\n"
    message_text += f"وضعیت: {status}\n\n"
    message_text += "📬 پیام ها:\n\n"

    for msg in messages:
        text, is_admin, timestamp = msg
        sender = "👤 پشتیبانی" if is_admin else "👤 شما"
        message_text += f"{sender} ({timestamp}):\n{text}\n\n"

    return {
        'access': True,
        'ticket_info': ticket_info,
        'messages': messages,
        'formatted_text': message_text,
        'owner_id': ticket_owner_id,
        'status': status
    }

def get_pending_payments():
    """Get all pending payment requests (includes server_id)."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    SELECT p.payment_id, p.user_id, p.plan, u.first_name, u.username, 
           p.receipt_file_id, p.payment_type, COALESCE(p.amount, 0), 
           p.plan_key, COALESCE(p.plan_gb, 0), p.server_id
    FROM payments p
    JOIN users u ON p.user_id = u.user_id
    WHERE p.status = 'pending'
    ORDER BY p.submitted_at
    ''')

    pending_payments = cursor.fetchall()
    conn.close()
    return pending_payments

def get_all_configs_with_users():
    """Get all active configs with user information including server_id."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
    SELECT c.config_id, c.user_id, c.email, c.client_id, c.total_gb, 
           c.is_active, c.last_notified, c.server_id,
           u.username, u.first_name
    FROM configs c
    JOIN users u ON c.user_id = u.user_id
    WHERE c.is_active = 1
    ''')

    rows = cursor.fetchall()
    conn.close()

    configs = []
    for row in rows:
        configs.append({
            'config_id': row[0],
            'user_id': row[1],
            'email': row[2],
            'client_id': row[3],
            'total_gb': row[4],
            'is_active': row[5],
            'last_notified': row[6],
            'server_id': row[7],
            'username': row[8],
            'first_name': row[9]
        })

    return configs

def update_notification_sent(config_id):
    """Update the last_notified timestamp for a config"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    current_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    cursor.execute('''
    UPDATE configs 
    SET last_notified = ?
    WHERE config_id = ?
    ''', (current_time, config_id))

    conn.commit()
    conn.close()
    return True


def update_config_total_gb(email, user_id, additional_gb, extend_days=30):
    """Update the total_gb value of a configuration after extension and extend expiry date

    Args:
        email (str): Email identifier for the config
        user_id (int): User ID who owns the config
        additional_gb (int): Additional GB to add to the config
        extend_days (int, optional): Number of days to extend expiry. Defaults to 30.
    """
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    # First, get the current total_gb value
    cursor.execute('''
    SELECT total_gb FROM configs WHERE email = ? AND user_id = ?
    ''', (email, user_id))

    result = cursor.fetchone()
    if not result:
        conn.close()
        return False

    current_gb = result[0]
    new_total_gb = current_gb + additional_gb

    # Update the total_gb value and reset last_notified in the database
    # Resetting last_notified ensures users will get fresh notifications about their extended service
    cursor.execute('''
    UPDATE configs 
    SET total_gb = ?, last_notified = NULL
    WHERE email = ? AND user_id = ?
    ''', (new_total_gb, email, user_id))

    conn.commit()
    conn.close()
    return True


def get_vpn_plans(include_inactive=False, *, kind='paid', server_id=None):
    """Return configured VPN plans ordered for display."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    query = '''
        SELECT p.*, COALESCE(a.is_active, p.available_by_default) AS server_active
        FROM vpn_plans p
        LEFT JOIN server_plan_availability a ON a.plan_id = p.plan_id AND a.server_id = ?
        WHERE (? IS NULL OR p.kind = ?)
    '''
    if not include_inactive:
        query += ' AND p.is_active = 1'
        if server_id is not None:
            query += ' AND COALESCE(a.is_active, p.available_by_default) = 1'
    query += ' ORDER BY p.sort_order ASC, p.plan_id ASC'

    cursor.execute(query, (server_id, kind, kind))
    plans = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return plans


def get_vpn_plan(plan_key):
    """Return a VPN plan by key."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute(
        '''
        SELECT plan_id, plan_key, name, gb, price, sort_order, is_active, kind, expiry_rule
        FROM vpn_plans
        WHERE plan_key = ?
        ''',
        (plan_key,)
    )
    plan = cursor.fetchone()
    conn.close()
    return dict(plan) if plan else None


def save_vpn_plan(name, gb, price, plan_key=None, is_active=True, sort_order=None, *,
                  kind='paid', expiry_rule=None):
    """Insert or update a VPN plan."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    try:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            if plan_key is None:
                # Names are editable and need not be unique.
                base_key = _generate_plan_key(name)[:24]
                plan_key = base_key
                suffix = 2
                while cursor.execute('SELECT 1 FROM vpn_plans WHERE plan_key = ?', (plan_key,)).fetchone():
                    plan_key = f'{base_key}_{suffix}'
                    suffix += 1

            if sort_order is None:
                cursor.execute('SELECT COALESCE(MAX(sort_order), 0) + 1 FROM vpn_plans')
                sort_order = cursor.fetchone()[0]

            cursor.execute(
                '''
                INSERT INTO vpn_plans
                    (plan_key, name, gb, price, sort_order, is_active, kind, expiry_rule, available_by_default, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, CURRENT_TIMESTAMP)
                ON CONFLICT(plan_key) DO UPDATE SET
                    name = excluded.name,
                    gb = excluded.gb,
                    price = excluded.price,
                    sort_order = excluded.sort_order,
                    is_active = excluded.is_active,
                    expiry_rule = COALESCE(excluded.expiry_rule, vpn_plans.expiry_rule),
                    updated_at = CURRENT_TIMESTAMP
                WHERE vpn_plans.kind = excluded.kind
                ''',
                (plan_key, name, float(gb), float(price), int(sort_order), int(is_active), kind, expiry_rule),
            )
    finally:
        conn.close()
    return plan_key


def set_server_plan_active(server_id, plan_id, is_active):
    conn = sqlite3.connect(DB_FILE)
    try:
        with conn:
            changed = conn.execute(
                '''
                INSERT INTO server_plan_availability (server_id, plan_id, is_active)
                SELECT s.server_id, p.plan_id, ?
                FROM servers s CROSS JOIN vpn_plans p
                WHERE s.server_id = ? AND p.plan_id = ?
                ON CONFLICT(server_id, plan_id) DO UPDATE SET is_active = excluded.is_active
                ''',
                (int(is_active), server_id, plan_id),
            )
        return changed.rowcount == 1
    finally:
        conn.close()


def update_vpn_plan(plan_id, name, gb, price, expiry_rule):
    conn = sqlite3.connect(DB_FILE)
    try:
        with conn:
            updated = conn.execute(
                '''
                UPDATE vpn_plans
                SET name = ?, gb = ?, price = ?, expiry_rule = ?, updated_at = CURRENT_TIMESTAMP
                WHERE plan_id = ?
                ''',
                (name, gb, price, expiry_rule, plan_id),
            )
        return updated.rowcount == 1
    finally:
        conn.close()


def update_plan_active(plan_id, is_active):
    conn = sqlite3.connect(DB_FILE)
    try:
        with conn:
            conn.execute('UPDATE vpn_plans SET is_active = ? WHERE plan_id = ?', (int(is_active), plan_id))
    finally:
        conn.close()


def reserve_gift_claim(user_id, plan, server_id, *, manual_receipt=None):
    """Return whether the gift was reserved and the optional manual request ID."""
    conn = sqlite3.connect(DB_FILE)
    try:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            legacy_gb = {key: gb for key, _, gb, _ in DEFAULT_GIFT_PLANS}.get(plan['plan_key'])
            if legacy_gb and conn.execute(
                '''
                SELECT 1 FROM configs
                WHERE user_id = ? AND total_gb = ?
                    AND (server_id = ? OR (server_id IS NULL AND ? = (
                        SELECT server_id FROM servers ORDER BY sort_order, server_id LIMIT 1
                    )))
                    AND (email LIKE '%@free' OR email GLOB '*@free_[15]_gb')
                ''',
                (user_id, legacy_gb, server_id, server_id),
            ).fetchone():
                return False, None
            reserved = conn.execute(
                '''
                INSERT OR IGNORE INTO gift_claims (user_id, plan_id, server_scope)
                SELECT ?, p.plan_id, s.server_id
                FROM servers s CROSS JOIN vpn_plans p
                LEFT JOIN server_plan_availability a ON a.server_id = s.server_id AND a.plan_id = p.plan_id
                WHERE s.server_id = ? AND s.is_active = 1 AND p.plan_id = ?
                    AND p.kind = 'gift' AND p.is_active = 1
                    AND COALESCE(a.is_active, p.available_by_default) = 1
                ''',
                (user_id, server_id, plan['plan_id']),
            ).rowcount == 1
            if not reserved or manual_receipt is None:
                return reserved, None
            payment_id = _insert_payment_request(
                conn, user_id, plan['name'], manual_receipt, 'gift', 0,
                None, None, plan['plan_key'], plan['gb'], server_id, plan['expiry_rule'],
            )
            return True, payment_id
    finally:
        conn.close()


def release_gift_claim(user_id, plan_id, server_id):
    conn = sqlite3.connect(DB_FILE)
    try:
        with conn:
            conn.execute(
                'DELETE FROM gift_claims WHERE user_id = ? AND plan_id = ? AND server_scope = ?',
                (user_id, plan_id, server_id),
            )
    finally:
        conn.close()


def delete_vpn_plan(plan_key):
    """Delete a VPN plan by key."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
        DELETE FROM server_plan_availability
        WHERE plan_id IN (SELECT plan_id FROM vpn_plans WHERE plan_key = ? AND kind = 'paid')
    ''', (plan_key,))
    cursor.execute("DELETE FROM vpn_plans WHERE plan_key = ? AND kind = 'paid'", (plan_key,))
    deleted = cursor.rowcount > 0
    conn.commit()
    conn.close()
    return deleted


def delete_config_by_client_id(client_id):
    """Delete a configuration from the database by client_id

    Args:
        client_id (str): The client ID to delete

    Returns:
        bool: True if successful, False otherwise
    """
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    try:
        # Find the config_id first (needed for cascading deletions)
        cursor.execute('SELECT config_id FROM configs WHERE client_id = ?', (client_id,))
        result = cursor.fetchone()

        if not result:
            logger.warning(f"No config found with client_id: {client_id}")
            return False

        config_id = result[0]

        # Delete related records in status_logs first due to foreign key constraint
        cursor.execute('DELETE FROM status_logs WHERE config_id = ?', (config_id,))

        # Delete the config record
        cursor.execute('DELETE FROM configs WHERE client_id = ?', (client_id,))

        deleted_count = cursor.rowcount
        conn.commit()

        logger.info(f"Deleted config with client_id: {client_id} (affected rows: {deleted_count})")
        return deleted_count > 0
    except Exception as e:
        logger.error(f"Error deleting config with client_id {client_id}: {e}")
        conn.rollback()
        return False
    finally:
        conn.close()


# ============================================================
# SERVER MANAGEMENT FUNCTIONS
# ============================================================

def get_all_servers(include_inactive=False):
    """Return all configured servers."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    query = 'SELECT rowid AS server_ref, servers.* FROM servers'
    if not include_inactive:
        query += ' WHERE is_active = 1'
    query += ' ORDER BY sort_order ASC, name ASC'

    cursor.execute(query)
    servers = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return servers


def get_server(server_id):
    """Return a single server by ID."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute('SELECT rowid AS server_ref, servers.* FROM servers WHERE server_id = ?', (server_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def get_active_servers():
    """Return list of active server IDs and names."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('SELECT server_id, name FROM servers WHERE is_active = 1 ORDER BY sort_order ASC')
    servers = cursor.fetchall()
    conn.close()
    return servers

def save_server(server_id, name, url, username, password, inbound_id,
                host=None, port=443, sni=None, vless_text=None,
                sub_port=0, sub_path='sub', is_active=True, sort_order=None, server_type='xui'):
    """Insert or update a server configuration."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    if sort_order is None:
        cursor.execute('SELECT COALESCE(MAX(sort_order), 0) + 1 FROM servers')
        sort_order = cursor.fetchone()[0]

    cursor.execute(
        '''
        INSERT INTO servers 
        (server_id, name, url, username, password, inbound_id, host, port, sni, vless_text, sub_port, sub_path, is_active, sort_order, type, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(server_id) DO UPDATE SET
            name = excluded.name,
            url = excluded.url,
            username = excluded.username,
            password = excluded.password,
            inbound_id = excluded.inbound_id,
            host = excluded.host,
            port = excluded.port,
            sni = excluded.sni,
            vless_text = excluded.vless_text,
            sub_port = excluded.sub_port,
            sub_path = excluded.sub_path,
            is_active = excluded.is_active,
            type = excluded.type,
            updated_at = CURRENT_TIMESTAMP
        ''',
        (server_id, name, url.rstrip('/'), username, password, inbound_id,
         host, port, sni, vless_text, sub_port, sub_path,
         1 if is_active else 0, sort_order, server_type)
    )

    conn.commit()
    conn.close()
    return server_id

def delete_server(server_id):
    """Delete a server by ID (only if no configs reference it)."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    # Check if any configs reference this server
    cursor.execute('SELECT COUNT(*) FROM configs WHERE server_id = ?', (server_id,))
    count = cursor.fetchone()[0]
    if count > 0:
        conn.close()
        return False, f"{count} config(s) still reference this server"

    cursor.execute("SELECT COUNT(*) FROM payments WHERE server_id = ? AND status = 'pending'", (server_id,))
    pending_count = cursor.fetchone()[0]
    if pending_count:
        conn.close()
        return False, f"{pending_count} pending request(s) still reference this server"

    cursor.execute('DELETE FROM servers WHERE server_id = ?', (server_id,))
    deleted = cursor.rowcount > 0
    if deleted:
        cursor.execute('DELETE FROM server_plan_availability WHERE server_id = ?', (server_id,))
    conn.commit()
    conn.close()
    return deleted, None if deleted else "Server not found"


def toggle_server_active(server_id, is_active):
    """Enable or disable a server."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute(
        'UPDATE servers SET is_active = ?, updated_at = CURRENT_TIMESTAMP WHERE server_id = ?',
        (1 if is_active else 0, server_id)
    )
    updated = cursor.rowcount > 0
    conn.commit()
    conn.close()
    return updated


def get_server_for_config(email, user_id):
    """Return server_id for a given config."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute(
        'SELECT server_id FROM configs WHERE email = ? AND user_id = ?',
        (email, user_id)
    )
    result = cursor.fetchone()
    conn.close()
    return result[0] if result else None


def get_user_configs_with_server(user_id):
    """Get all configs for a user including server information."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute('''
    SELECT c.config_id, c.email, c.client_id, c.total_gb, c.is_active, 
           c.server_id, s.name AS server_name
    FROM configs c
    LEFT JOIN servers s ON c.server_id = s.server_id
    WHERE c.user_id = ?
    ORDER BY c.created_at DESC
    ''', (user_id,))

    configs = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return configs

def add_payment_card(card_number, owner_name):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute('INSERT INTO payment_cards (card_number, owner_name) VALUES (?, ?)', (card_number, owner_name))
    conn.commit()
    conn.close()

def get_all_payment_cards():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM payment_cards ORDER BY created_at DESC')
    cards = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return cards

def get_active_payment_cards():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM payment_cards WHERE is_active = 1 ORDER BY created_at DESC')
    cards = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return cards

def toggle_payment_card(card_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute('UPDATE payment_cards SET is_active = NOT is_active WHERE card_id = ?', (card_id,))
    conn.commit()
    conn.close()

def delete_payment_card(card_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute('DELETE FROM payment_cards WHERE card_id = ?', (card_id,))
    conn.commit()
    conn.close()

def get_config_by_client_id(client_id):
    """Return a config row by client_id, or None."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute(
        '''
        SELECT config_id, user_id, email, client_id, total_gb, is_active, server_id, created_at
        FROM configs
        WHERE client_id = ?
        ''',
        (client_id,)
    )
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def assign_config_to_user(user_id, email, client_id, total_gb, server_id=None):
    """Assign an existing (orphan) client to a user by inserting a DB row.

    Returns (success, message).
    """
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    try:
        # Refuse if client_id or email already exists
        cursor.execute('SELECT user_id FROM configs WHERE client_id = ?', (client_id,))
        row = cursor.fetchone()
        if row:
            conn.close()
            return False, f"این کانفیگ قبلا به کاربر {row[0]} اختصاص داده شده است."

        cursor.execute('SELECT user_id FROM configs WHERE email = ?', (email,))
        row = cursor.fetchone()
        if row:
            conn.close()
            return False, f"این ایمیل قبلا برای کاربر {row[0]} ثبت شده است."

        cursor.execute(
            '''
            INSERT INTO configs (user_id, email, client_id, total_gb, server_id, is_active)
            VALUES (?, ?, ?, ?, ?, 1)
            ''',
            (user_id, email, client_id, total_gb, server_id)
        )
        conn.commit()
        return True, "کانفیگ با موفقیت به کاربر اختصاص یافت."
    except Exception as e:
        logger.error(f"Error assigning config {client_id} to user {user_id}: {e}")
        conn.rollback()
        return False, str(e)
    finally:
        conn.close()


def get_user_by_id(user_id):
    """Return basic user info by Telegram user id."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute(
        'SELECT user_id, username, first_name, last_name FROM users WHERE user_id = ?',
        (user_id,)
    )
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def search_users(query, limit=20):
    """Search users by username, first_name, or user_id."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    q = f"%{query}%"
    cursor.execute(
        '''
        SELECT user_id, username, first_name, last_name
        FROM users
        WHERE CAST(user_id AS TEXT) LIKE ?
           OR username LIKE ?
           OR first_name LIKE ?
        ORDER BY user_id DESC
        LIMIT ?
        ''',
        (q, q, q, limit)
    )
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return rows


def save_atlas_order(user_id, order, ref, order_id, total, deadline):
    """Keep the plan snapshot out of the admin receipt queue until verified."""
    with closing(sqlite3.connect(DB_FILE)) as conn, conn:
        pid = _insert_payment_request(
            conn, user_id, order['label'], f"text:Atlas Pay #{order_id}", order['kind'],
            order['amount'], order.get('email'), order.get('client_id'), order.get('plan_key'),
            order.get('gb', 0), order.get('server_id'), order.get('expiry_rule'),
        )
        conn.execute("UPDATE payments SET status='atlas_waiting' WHERE payment_id=?", (pid,))
        conn.execute("""
            INSERT INTO atlas_orders(payment_id, order_id, merchant_ref, total_toman, deadline)
            VALUES (?, ?, ?, ?, ?)
        """, (pid, order_id, ref, total, deadline))
        return pid


def get_atlas_order(pid):
    with closing(sqlite3.connect(DB_FILE)) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute("""
            SELECT a.*, p.user_id, p.status, p.payment_type, p.server_id, p.amount
            FROM atlas_orders a JOIN payments p USING(payment_id) WHERE payment_id=?
        """, (pid,)).fetchone()


def due_atlas_orders(now):
    with closing(sqlite3.connect(DB_FILE)) as conn:
        return [r[0] for r in conn.execute("""
            SELECT payment_id FROM atlas_orders JOIN payments USING(payment_id)
            WHERE status='atlas_waiting' AND next_check<=?
            ORDER BY next_check, payment_id LIMIT 40
        """, (now,))]


def defer_atlas_order(pid, next_check):
    with closing(sqlite3.connect(DB_FILE)) as conn, conn:
        conn.execute("UPDATE atlas_orders SET next_check=? WHERE payment_id=?", (next_check, pid))


def claim_atlas_payment(pid, state, received=None):
    """Only one verifier can claim a payment. Credit a top-up in that same transaction."""
    with closing(sqlite3.connect(DB_FILE)) as conn, conn:
        changed = conn.execute("""
            UPDATE payments SET status=?, approved_at=CASE WHEN ?='approved' THEN CURRENT_TIMESTAMP END
            WHERE payment_id=? AND status='atlas_waiting'
        """, (state, state, pid)).rowcount
        if not changed:
            return False
        conn.execute("UPDATE atlas_orders SET received_toman=? WHERE payment_id=?", (received, pid))
        if state == 'approved':
            row = conn.execute("""
                SELECT user_id, amount FROM payments WHERE payment_id=? AND payment_type='wallet_topup'
            """, (pid,)).fetchone()
            if not row or not conn.execute("""
                UPDATE users SET wallet_balance=COALESCE(wallet_balance, 0)+? WHERE user_id=?
            """, (row[1], row[0])).rowcount:
                raise ValueError("Invalid Atlas Pay wallet target")
        return True


def interrupted_atlas_payments():
    """Recover interrupted external writes for reconciliation, never automatic retry."""
    with closing(sqlite3.connect(DB_FILE)) as conn, conn:
        return [r[0] for r in conn.execute("""
            UPDATE payments SET status='atlas_review'
            WHERE status='atlas_processing' AND payment_id IN (SELECT payment_id FROM atlas_orders)
            RETURNING payment_id
        """)]
