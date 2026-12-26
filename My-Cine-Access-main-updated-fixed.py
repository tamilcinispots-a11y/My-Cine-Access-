import asyncio
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone

from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    ChatJoinRequest, FSInputFile,
)
from aiogram.utils.deep_linking import create_start_link, decode_payload

from config import BOT_TOKEN, ADMIN_ID, OFFICIAL_CHANNEL_ID, FILE_CHANNEL_ID, DATABASE_PATH
import db
from messages import *

bot = Bot(BOT_TOKEN)
dp = Dispatcher()

# Optional Telegram channel used as durable database storage.
BACKUP_CHANNEL_ID_RAW = os.getenv("BACKUP_CHANNEL_ID", "").strip()
BACKUP_CHANNEL_ID = int(BACKUP_CHANNEL_ID_RAW) if BACKUP_CHANNEL_ID_RAW else None
BACKUP_CHECK_SECONDS = max(3, int(os.getenv("BACKUP_CHECK_SECONDS", "5")))
BACKUP_CAPTION_PREFIX = "MY_CINE_ACCESS_DB_BACKUP_V1"
_backup_lock = asyncio.Lock()
_last_backup_signature = None


def is_admin(user_id):
    return user_id == ADMIN_ID


async def official_join_keyboard():
    """Build the Official Channel + Try Again buttons."""
    official_link = await db.get_setting("official_link")
    rows = []
    if official_link:
        rows.append([InlineKeyboardButton(text="📢 Join Official Channel", url=official_link)])
    rows.append([InlineKeyboardButton(text="🔄 Try Again", callback_data="try_again")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def referral_link_keyboard():
    """Button that returns the user's existing, deterministic referral link."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔗 Get My Referral Link", callback_data="get_my_referral_link")]
    ])


async def get_user_referral_link(user_id):
    """Create the same personal deep link for this Telegram user every time."""
    return await create_start_link(bot, f"ref_{user_id}", encode=True)


def status_text(user):
    if not user:
        return bilingual("முதலில் /start அழுத்துங்கள்.", "Please send /start first.")
    if user["expires_at"]:
        expiry = datetime.fromisoformat(user["expires_at"])
        remaining = max(0, (expiry - datetime.now(timezone.utc)).days)
        if user["stage"] in ("active", "file_pending"):
            return bilingual(
                f"உங்கள் Access நிலை: {user['stage']}\nமீதமுள்ள நாட்கள்: {remaining}",
                f"Your access status: {user['stage']}\nDays remaining: {remaining}"
            )
    return bilingual("உங்கள் நிலை: Referral / Join process இன்னும் முடிவடையவில்லை.", "Your status: Referral / join process is not completed yet.")


async def _download_pinned_backup():
    """Restore the latest pinned database document before opening SQLite."""
    if not BACKUP_CHANNEL_ID:
        print("BACKUP_CHANNEL_ID is not set; Telegram backup is disabled.")
        return
    try:
        chat = await bot.get_chat(BACKUP_CHANNEL_ID)
        pinned = chat.pinned_message
        if not pinned or not pinned.document:
            print("No pinned database backup document found; keeping current database (if any).")
            return
        caption = pinned.caption or ""
        if not caption.startswith(BACKUP_CAPTION_PREFIX):
            print("Pinned message is not a recognized bot database backup; keeping current database.")
            return

        db_path = Path(DATABASE_PATH)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix="restore_", suffix=".sqlite3", dir=str(db_path.parent), delete=False) as tmp:
            restore_path = tmp.name
        try:
            telegram_file = await bot.get_file(pinned.document.file_id)
            await bot.download_file(telegram_file.file_path, destination=restore_path)
            # Validate that the downloaded file is a readable SQLite database.
            conn = sqlite3.connect(restore_path)
            try:
                result = conn.execute("PRAGMA quick_check").fetchone()
                if not result or result[0] != "ok":
                    raise RuntimeError(f"Backup database validation failed: {result}")
            finally:
                conn.close()
            os.replace(restore_path, str(db_path))
            print(f"Database restored from pinned Telegram backup message {pinned.message_id}.")
        finally:
            if os.path.exists(restore_path):
                os.remove(restore_path)
    except Exception as exc:
        # Do not destroy a working local database if Telegram restore fails.
        print(f"Telegram backup restore failed; continuing with local database: {exc}")


async def _make_sqlite_snapshot(destination):
    """Create a consistent SQLite snapshot, including committed WAL content."""
    def copy_db():
        source = sqlite3.connect(DATABASE_PATH, timeout=30)
        target = sqlite3.connect(destination, timeout=30)
        try:
            source.backup(target)
            check = target.execute("PRAGMA quick_check").fetchone()
            if not check or check[0] != "ok":
                raise RuntimeError(f"SQLite snapshot validation failed: {check}")
        finally:
            target.close()
            source.close()
    await asyncio.to_thread(copy_db)


async def _backup_database_once():
    global _last_backup_signature
    if not BACKUP_CHANNEL_ID:
        return
    async with _backup_lock:
        db_path = Path(DATABASE_PATH)
        if not db_path.exists():
            return
        def file_signature(path):
            try:
                stat = os.stat(path)
                return (stat.st_mtime_ns, stat.st_size)
            except FileNotFoundError:
                return None
        signature = (
            file_signature(str(db_path)),
            file_signature(str(db_path) + "-wal"),
        )
        if signature == _last_backup_signature:
            return

        snapshot_path = None
        try:
            with tempfile.NamedTemporaryFile(prefix="cine_access_backup_", suffix=".sqlite3", dir=str(db_path.parent), delete=False) as tmp:
                snapshot_path = tmp.name
            await _make_sqlite_snapshot(snapshot_path)
            previous_backup = None
            try:
                previous_backup = (await bot.get_chat(BACKUP_CHANNEL_ID)).pinned_message
            except Exception as read_pin_error:
                print(f"Could not read previous pinned backup: {read_pin_error}")

            timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            sent = await bot.send_document(
                chat_id=BACKUP_CHANNEL_ID,
                document=FSInputFile(snapshot_path, filename="my_cine_access_backup.sqlite3"),
                caption=f"{BACKUP_CAPTION_PREFIX}\nAutomatic database backup\n{timestamp}",
            )
            # Pin the new good backup first. Only then remove the previous bot backup.
            await bot.pin_chat_message(
                chat_id=BACKUP_CHANNEL_ID,
                message_id=sent.message_id,
                disable_notification=True,
            )
            old = previous_backup
            if old and old.message_id != sent.message_id and (old.caption or "").startswith(BACKUP_CAPTION_PREFIX):
                # Unpin and delete are independent: a failure to unpin must not
                # prevent the bot from attempting to delete the previous backup.
                try:
                    await bot.unpin_chat_message(
                        chat_id=BACKUP_CHANNEL_ID,
                        message_id=old.message_id,
                    )
                except Exception as unpin_error:
                    print(f"Old backup unpin warning (will still try deleting it): {unpin_error}")

                try:
                    await bot.delete_message(
                        chat_id=BACKUP_CHANNEL_ID,
                        message_id=old.message_id,
                    )
                    print(f"Old database backup deleted: message {old.message_id}.")
                except Exception as delete_error:
                    print(f"Old backup delete warning: {delete_error}")

            # Re-read the signature after the snapshot; another write during backup
            # will be detected by the next polling pass.
            _last_backup_signature = signature
            print(f"Database backup uploaded and pinned: message {sent.message_id}.")
        except Exception as exc:
            print(f"Database backup failed (old pinned backup is retained): {exc}")
        finally:
            if snapshot_path and os.path.exists(snapshot_path):
                os.remove(snapshot_path)


async def backup_worker():
    """Check SQLite changes frequently and upload a fresh pinned snapshot."""
    if not BACKUP_CHANNEL_ID:
        print("Automatic backup is OFF: set BACKUP_CHANNEL_ID in Render Environment.")
        return
    while True:
        try:
            await _backup_database_once()
        except Exception as exc:
            print(f"Backup worker error: {exc}")
        await asyncio.sleep(BACKUP_CHECK_SECONDS)


@dp.message(CommandStart())
async def start(message: Message):
    uid = message.from_user.id
    args = message.text.split(maxsplit=1)
    referrer = None
    if len(args) > 1:
        try:
            payload = decode_payload(args[1])
            if payload.startswith("ref_"):
                referrer = int(payload[4:])
        except Exception:
            pass

    created, _ = await db.add_user(uid, referrer)
    user = await db.get_user(uid)

    # Existing users cannot be counted again through somebody else's referral link.
    # add_user() returns before changing any referral records/counts for existing users.
    if not created:
        reply_markup = await referral_link_keyboard()
        if referrer is not None:
            await message.answer(
                DUPLICATE_REFERRAL + "\n\n" + status_text(user),
                reply_markup=reply_markup,
            )
        else:
            await message.answer(status_text(user), reply_markup=reply_markup)
        return

    link = await get_user_referral_link(uid)
    await message.answer(
        WELCOME + f"\n\nஉங்கள் Referral Link / Your Referral Link:\n{link}",
        reply_markup=await referral_link_keyboard(),
    )

    # If this is a valid newly referred user, tell the referrer that a new referral arrived.
    if user and user.get("referred_by"):
        ref = await db.get_user(user["referred_by"])
        if ref:
            keyboard = await official_join_keyboard()
            await bot.send_message(user["referred_by"], REFERRAL_DONE, reply_markup=keyboard)


@dp.callback_query(F.data == "get_my_referral_link")
async def get_my_referral_link(call: CallbackQuery):
    uid = call.from_user.id
    user = await db.get_user(uid)
    if not user:
        await call.message.answer(bilingual("முதலில் /start அழுத்துங்கள்.", "Please send /start first."))
        await call.answer()
        return

    link = await get_user_referral_link(uid)
    await call.message.answer(
        bilingual("உங்கள் Referral Link இதோ:", "Here is your existing Referral Link:") + f"\n\n{link}",
        reply_markup=await referral_link_keyboard(),
    )
    await call.answer()


@dp.callback_query(F.data == "try_again")
async def try_again(call: CallbackQuery):
    uid = call.from_user.id
    member = await bot.get_chat_member(OFFICIAL_CHANNEL_ID, uid)
    if member.status not in ("member", "administrator", "creator"):
        keyboard = await official_join_keyboard()
        await call.message.answer(OFFICIAL_PENDING, reply_markup=keyboard)
        await call.answer("Membership not verified yet.")
        return

    file_link = await db.get_setting("file_link")
    if not file_link:
        await call.message.answer(bilingual("File Channel Link இன்னும் Admin அமைக்கவில்லை.", "The admin has not configured the File Channel link yet."))
    else:
        await call.message.answer(OFFICIAL_OK + f"\n\n{file_link}")
        await db.set_stage(uid, "file_link_sent")
    await call.answer()


@dp.message(Command("status"))
async def status(message: Message):
    if is_admin(message.from_user.id):
        await message.answer("Admin: use /status for a quick overview. User status is available through /start.")
        return
    user = await db.get_user(message.from_user.id)
    text = status_text(user)
    is_incomplete = bool(user) and not (
        user.get("expires_at") and user.get("stage") in ("active", "file_pending")
    )
    reply_markup = await referral_link_keyboard() if is_incomplete else None
    await message.answer(text, reply_markup=reply_markup)


@dp.message(Command("set_official_link"))
async def set_official(message: Message):
    if not is_admin(message.from_user.id):
        return
    value = message.text.partition(" ")[2].strip()
    if not value.startswith("https://t.me/"):
        await message.answer("Usage: /set_official_link https://t.me/+invite")
        return
    await db.set_setting("official_link", value)
    await message.answer("Official Channel link saved.")


@dp.message(Command("set_file_link"))
async def set_file(message: Message):
    if not is_admin(message.from_user.id):
        return
    value = message.text.partition(" ")[2].strip()
    if not value.startswith("https://t.me/"):
        await message.answer("Usage: /set_file_link https://t.me/+invite")
        return
    await db.set_setting("file_link", value)
    await message.answer("Direct File Channel link saved.")


@dp.chat_join_request()
async def file_join_request(request: ChatJoinRequest):
    if request.chat.id != FILE_CHANNEL_ID:
        return
    # Timer intentionally starts when the join request is submitted, not when approved.
    await db.start_access_timer(request.from_user.id, request.date.replace(tzinfo=timezone.utc).isoformat())
    await bot.send_message(request.from_user.id, FILE_PENDING)


async def expiry_worker():
    while True:
        now = datetime.now(timezone.utc)
        users = await db.due_users()
        for user in users:
            expiry = datetime.fromisoformat(user["expires_at"])
            uid = user["user_id"]
            if not user["warned"] and now >= expiry:
                try:
                    await bot.send_message(uid, bilingual(
                        "உங்கள் 30 நாள் Access முடிந்தது. மேலும் 3 நாட்கள் Grace Period உள்ளது.",
                        "Your 30-day access has ended. You have an additional 3-day grace period."
                    ))
                except Exception:
                    pass
                await db.mark_warned(uid)
            if now >= expiry + timedelta(days=3):
                try:
                    member = await bot.get_chat_member(FILE_CHANNEL_ID, uid)
                    if member.status not in ("left", "kicked"):
                        await bot.ban_chat_member(FILE_CHANNEL_ID, uid)
                        await bot.unban_chat_member(FILE_CHANNEL_ID, uid)
                except Exception:
                    pass
                await db.set_stage(uid, "expired")
        await asyncio.sleep(60)


async def health(request):
    return web.Response(text="My Cine Access Bot is running", status=200)


async def start_health_server():
    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", "10000"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    return runner


async def main():
    global _last_backup_signature
    # Restore before init_db so the pinned backup becomes the source of truth.
    await _download_pinned_backup()
    await db.init_db()
    runner = await start_health_server()
    expiry_task = asyncio.create_task(expiry_worker())
    backup_task = asyncio.create_task(backup_worker())
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        expiry_task.cancel()
        backup_task.cancel()
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
