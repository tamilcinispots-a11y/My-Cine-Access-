import aiosqlite
from datetime import datetime, timezone
from config import DATABASE_PATH

def now_iso():
    return datetime.now(timezone.utc).isoformat()

async def init_db():
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.executescript('''
        CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY,
            first_seen TEXT NOT NULL,
            referred_by INTEGER,
            referral_count INTEGER NOT NULL DEFAULT 0,
            used_as_referral INTEGER NOT NULL DEFAULT 0,
            stage TEXT NOT NULL DEFAULT 'need_referral',
            request_at TEXT,
            expires_at TEXT,
            warned INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS settings(
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS referrals(
            referred_user_id INTEGER PRIMARY KEY,
            referrer_user_id INTEGER NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS file_link_messages(
            user_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            PRIMARY KEY(user_id, message_id)
        );
        ''')
        await db.commit()

async def get_user(user_id):
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM users WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

async def add_user(user_id, referrer_id=None):
    async with aiosqlite.connect(DATABASE_PATH) as db:
        cur = await db.execute("SELECT user_id FROM users WHERE user_id=?", (user_id,))
        exists = await cur.fetchone()
        if exists:
            return False, "existing"
        valid_referrer = None
        if referrer_id and referrer_id != user_id:
            cur = await db.execute("SELECT user_id FROM users WHERE user_id=?", (referrer_id,))
            ref = await cur.fetchone()
            if ref:
                cur = await db.execute("SELECT referred_user_id FROM referrals WHERE referred_user_id=?", (user_id,))
                already = await cur.fetchone()
                if not already:
                    valid_referrer = referrer_id
                    await db.execute(
                        "INSERT INTO referrals(referred_user_id,referrer_user_id,created_at) VALUES(?,?,?)",
                        (user_id, referrer_id, now_iso())
                    )
                    await db.execute(
                        "UPDATE users SET referral_count=referral_count+1 WHERE user_id=?",
                        (referrer_id,)
                    )
        await db.execute(
            "INSERT INTO users(user_id,first_seen,referred_by,used_as_referral) VALUES(?,?,?,?)",
            (user_id, now_iso(), valid_referrer, 1 if valid_referrer else 0)
        )
        await db.commit()
        return True, "new"

async def set_stage(user_id, stage):
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("UPDATE users SET stage=? WHERE user_id=?", (stage,user_id))
        await db.commit()

async def consume_referral(referrer_id):
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("UPDATE users SET referral_count=referral_count-1 WHERE user_id=? AND referral_count>0", (referrer_id,))
        await db.commit()

async def get_setting(key):
    async with aiosqlite.connect(DATABASE_PATH) as db:
        cur = await db.execute("SELECT value FROM settings WHERE key=?", (key,))
        row = await cur.fetchone()
        return row[0] if row else None

async def set_setting(key, value):
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key,value)
        )
        await db.commit()

async def start_access_timer(user_id, request_at):
    from datetime import timedelta
    dt = datetime.fromisoformat(request_at)
    expiry = (dt + timedelta(days=10)).isoformat()
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute(
            "UPDATE users SET request_at=?,expires_at=?,stage='file_pending',warned=0 WHERE user_id=?",
            (request_at,expiry,user_id)
        )
        await db.commit()

async def mark_warned(user_id):
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("UPDATE users SET warned=1 WHERE user_id=?", (user_id,))
        await db.commit()

async def due_users():
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM users WHERE expires_at IS NOT NULL")
        return [dict(r) for r in await cur.fetchall()]


async def save_file_link_message(user_id, message_id):
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO file_link_messages(user_id,message_id) VALUES(?,?)",
            (user_id, message_id)
        )
        await db.commit()

async def get_file_link_messages(user_id):
    async with aiosqlite.connect(DATABASE_PATH) as db:
        cur = await db.execute("SELECT message_id FROM file_link_messages WHERE user_id=?", (user_id,))
        return [row[0] for row in await cur.fetchall()]

async def delete_file_link_message(user_id):
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("DELETE FROM file_link_messages WHERE user_id=?", (user_id,))
        await db.commit()

async def pending_file_link_messages():
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT user_id,message_id FROM file_link_messages")
        return [dict(row) for row in await cur.fetchall()]
