import asyncio
import os
import shutil
import sqlite3
import aiosqlite
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone

from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    ChatJoinRequest, ChatMemberUpdated, FSInputFile,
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

    # Existing users cannot be credited again. Notify only their original
    # referrer when someone tries to reuse this user's Telegram account.
    if not created:
        original_referrer = (user or {}).get("referred_by")
        if referrer and original_referrer:
            try:
                await bot.send_message(
                    int(original_referrer),
                    DUPLICATE_REFERRAL + "\n\n" + bilingual(
                        "வேறொரு புதிய நண்பருக்கு உங்கள் Referral Link அனுப்புங்கள்.",
                        "Please share your referral link with a different new friend."
                    ),
                )
            except Exception as exc:
                print(f"Could not send duplicate referral alert to original referrer {original_referrer}: {exc}")

    # Every /start, including repeat starts, shows the same bilingual guide
    # and the user's own personal referral link. Do NOT show Official Channel
    # or Try Again buttons to a user just for starting the bot.
    link = await get_user_referral_link(uid)
    help_message = bilingual(
        "🍿 MY CINE ACCESS — REFERRAL GUIDE\n\n"
        "👋 வணக்கம்! உங்கள் 10 நாள் FREE TRIAL பெற கீழே உள்ள படிகளைப் பின்பற்றுங்கள்.\n\n"
        "📌 எப்படி Join செய்வது?\n"
        "1️⃣ கீழே உள்ள உங்கள் Referral Link-ஐ Copy செய்யுங்கள்.\n"
        "2️⃣ அந்த Link-ஐ புதிய நண்பருக்கு WhatsApp அல்லது Telegram மூலம் அனுப்புங்கள்.\n"
        "3️⃣ உங்கள் நண்பர் அந்த Link-ஐ Click செய்து நமது Bot-ஐ முதல் முறையாக Start செய்ய வேண்டும்.\n"
        "4️⃣ நண்பர் வெற்றிகரமாக Start செய்ததும் உங்களுக்கு Bot-ல் Alert மற்றும் Official Channel Join Link கிடைக்கும்.\n"
        "5️⃣ Official Channel-ல் Join செய்து TRY AGAIN அழுத்துங்கள்.\n"
        "6️⃣ அதன் பிறகு Direct File Channel Link கிடைக்கும்.\n"
        "7️⃣ Direct File Channel-ல் உண்மையாக Join ஆனதும் உங்கள் 10 நாள் FREE TRIAL Activate ஆகும்! 🎉\n\n"
        "⚠️ ஒரே நண்பரை மீண்டும் Referral செய்ய முடியாது. ஒவ்வொரு முறையும் புதிய நண்பர் தேவை.",
        "🍿 MY CINE ACCESS — REFERRAL GUIDE\n\n"
        "👋 Welcome! Follow these steps to unlock your 10-Day FREE TRIAL.\n\n"
        "📌 HOW TO JOIN\n"
        "1️⃣ Copy your personal Referral Link below.\n"
        "2️⃣ Share it with a NEW friend through WhatsApp or Telegram.\n"
        "3️⃣ Your friend must click your link and start our bot for the first time.\n"
        "4️⃣ When your friend successfully starts the bot, you will receive an alert and the Official Channel join link.\n"
        "5️⃣ Join the Official Channel and press TRY AGAIN.\n"
        "6️⃣ You will then receive the Direct File Channel link.\n"
        "7️⃣ Your 10-Day FREE TRIAL activates only after you actually join the Direct File Channel! 🎉\n\n"
        "⚠️ Each referral must be a different new user. Repeated referrals are not accepted."
    )
    await message.answer(
        help_message + f"\n\n🔗 உங்கள் Referral Link / YOUR PERSONAL REFERRAL LINK:\n{link}",
        reply_markup=await referral_link_keyboard(),
        disable_web_page_preview=True,
    )

    # Alert the referrer immediately when a genuinely new friend starts using
    # their link. The alert contains the Official Channel + Try Again buttons.
    # The new friend receives only their own guide and referral link above.
    if created and user and user.get("referred_by"):
        referrer_id = int(user["referred_by"])
        try:
            await bot.send_message(
                referrer_id,
                bilingual(
                    "🎉 உங்கள் நண்பர் உங்கள் Referral Link மூலம் My Cine Access Bot-ஐ முதல் முறையாக Start செய்துள்ளார்!\n\n"
                    "✅ உங்கள் Referral வெற்றிகரமாக பதிவு செய்யப்பட்டது.\n"
                    "📢 இப்போது Official Channel-ல் Join செய்து TRY AGAIN அழுத்துங்கள்.\n"
                    "📂 அதன் பிறகு Direct File Channel Link பெறலாம்.",
                    "🎉 Your friend has started My Cine Access Bot for the first time using your Referral Link!\n\n"
                    "✅ Your referral has been successfully recorded.\n"
                    "📢 Now join the Official Channel and press TRY AGAIN.\n"
                    "📂 You can then receive the Direct File Channel link."
                ),
                reply_markup=await official_join_keyboard(),
                disable_web_page_preview=True,
            )
        except Exception as exc:
            print(f"Could not notify referrer {referrer_id} about new referral: {exc}")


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
    try:
        member = await bot.get_chat_member(OFFICIAL_CHANNEL_ID, uid)
    except Exception as exc:
        await call.answer("Membership check failed. Please try again.", show_alert=True)
        print(f"Official channel membership check failed for {uid}: {exc}")
        return

    if member.status not in ("member", "administrator", "creator"):
        await call.message.answer(OFFICIAL_PENDING, reply_markup=await official_join_keyboard())
        await call.answer("Official Channel-ல் Join செய்த பிறகு Try Again அழுத்துங்கள்.")
        return

    # If an invite was already issued, do not consume another referral or
    # create duplicate invite messages when the user taps Try Again again.
    pending_ids = await db.get_file_link_messages(uid)
    if pending_ids:
        await call.message.answer(bilingual(
            "உங்களுக்கான Direct File Channel Link ஏற்கெனவே அனுப்பப்பட்டுள்ளது. முந்தைய Link Message-ஐ பயன்படுத்துங்கள்.",
            "Your Direct File Channel join link has already been sent. Please use the previous link message."
        ))
        await call.answer()
        return

    # Referral-chain gate: each Direct File invite requires one unused,
    # first-time referral. Official membership alone must never unlock access.
    user = await db.get_user(uid)
    if not user or int(user.get("referral_count") or 0) < 1:
        link = await get_user_referral_link(uid)
        await call.message.answer(
            REFERRAL_REQUIRED + f"\n\nYour Referral Link / உங்கள் Referral Link:\n{link}",
            reply_markup=await referral_link_keyboard(),
        )
        await call.answer("முதலில் புதிய நண்பர் ஒருவர் உங்கள் Referral Link மூலம் Start செய்ய வேண்டும்.", show_alert=True)
        return

    file_link = await db.get_setting("file_link")
    if not file_link:
        await call.message.answer(bilingual(
            "Direct File Channel Link-ஐ Admin இன்னும் அமைக்கவில்லை.",
            "The admin has not configured the Direct File Channel link yet."
        ))
    else:
        # Keep the direct-link message ID so it can be deleted immediately after
        # the user actually joins the File Channel. The URL itself is a button.
        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="📂 Join Direct File Channel", url=file_link)
        ]])
        sent = await call.message.answer(
            bilingual(
                "Official Channel சரிபார்க்கப்பட்டது. கீழே உள்ள Direct File Channel Link மூலம் Join செய்யுங்கள்.",
                "Official Channel verified. Join the Direct File Channel using the button below."
            ),
            reply_markup=markup,
        )
        await db.save_file_link_message(uid, sent.message_id)
        # Consume exactly one successful new referral for this access unlock.
        await db.consume_referral(uid)
    await call.answer()


def admin_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔗 View Set Links", callback_data="admin_view_links")],
    ])


async def admin_dashboard_text():
    async with aiosqlite.connect(DATABASE_PATH) as conn:
        cur = await conn.execute("SELECT COUNT(*) FROM users")
        total_users = (await cur.fetchone())[0]
        cur = await conn.execute("SELECT COUNT(*) FROM users WHERE expires_at IS NOT NULL AND stage IN ('active','file_pending')")
        active_trials = (await cur.fetchone())[0]
        cur = await conn.execute("SELECT COUNT(*) FROM users WHERE stage='expired'")
        expired_users = (await cur.fetchone())[0]
        cur = await conn.execute("SELECT COUNT(*) FROM referrals")
        referrals = (await cur.fetchone())[0]
    return (
        "📊 MY CINE ACCESS — ADMIN DASHBOARD\n\n"
        f"👥 Total Bot Users : {total_users}\n"
        f"🎁 Total Referrals : {referrals}\n"
        f"⏳ Active Trials : {active_trials}\n"
        f"⌛ Expired Users : {expired_users}\n\n"
        "🔗 Set links பார்க்க கீழே உள்ள button-ஐ அழுத்துங்கள்."
    )


async def admin_links_text():
    official_link = await db.get_setting("official_link")
    file_link = await db.get_setting("file_link")
    return (
        "🔗 CURRENTLY SET LINKS\n\n"
        f"📢 Official Channel Link:\n{official_link or 'Not Set'}\n\n"
        f"📂 Direct File Channel Link:\n{file_link or 'Not Set'}\n\n"
        "இந்த link-களை copy செய்து பயன்படுத்தலாம்."
    )


@dp.callback_query(F.data == "admin_view_links")
async def admin_view_links(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Admin only.", show_alert=True)
        return
    await call.message.answer(await admin_links_text())
    await call.answer()


@dp.message(Command("view_links"))
async def view_links_command(message: Message):
    if not is_admin(message.from_user.id):
        return
    await message.answer(await admin_links_text())


@dp.message(Command("status"))
async def status(message: Message):
    if is_admin(message.from_user.id):
        await message.answer(await admin_dashboard_text(), reply_markup=admin_keyboard())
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
        await message.answer("❌ சரியான Telegram link கொடுக்கவும்.\nUsage: /set_official_link https://t.me/+invite")
        return
    await db.set_setting("official_link", value)
    await message.answer(f"✅ Official Channel link saved successfully.\n\n📢 Current link:\n{value}")


@dp.message(Command("set_file_link"))
async def set_file(message: Message):
    if not is_admin(message.from_user.id):
        return
    value = message.text.partition(" ")[2].strip()
    if not value.startswith("https://t.me/"):
        await message.answer("❌ சரியான Telegram invite link கொடுக்கவும்.\nUsage: /set_file_link https://t.me/+invite")
        return

    await db.set_setting("file_link", value)
    # Refresh every outstanding Direct File Channel button immediately.
    updated = 0
    failed = 0
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="📂 Join Direct File Channel", url=value)
    ]])
    for item in await db.pending_file_link_messages():
        try:
            await bot.edit_message_reply_markup(
                chat_id=item["user_id"],
                message_id=item["message_id"],
                reply_markup=markup,
            )
            updated += 1
        except Exception as exc:
            failed += 1
            print(f"Could not refresh pending file-link message for {item['user_id']} message {item['message_id']}: {exc}")

    await message.answer(
        "✅ Direct File Channel Link successfully saved!\n\n"
        f"📂 New Link:\n{value}\n\n"
        f"🔄 Pending buttons updated: {updated}\n"
        f"⚠️ Could not update: {failed}\n\n"
        "இனிமேல் புதிய users-க்கு இந்த latest link தான் அனுப்பப்படும்."
    )


@dp.chat_join_request()
async def file_join_request(request: ChatJoinRequest):
    # A join request is not membership yet. Do not start the trial until Telegram
    # confirms that the user has actually become a member (chat_member update).
    if request.chat.id != FILE_CHANNEL_ID:
        return
    try:
        await bot.send_message(
            request.from_user.id,
            bilingual(
                "உங்கள் Direct File Channel Join Request அனுப்பப்பட்டுள்ளது. அனுமதி கிடைத்ததும் Trial தொடங்கும்.",
                "Your Direct File Channel join request was submitted. Your trial starts after membership is approved."
            )
        )
    except Exception as exc:
        print(f"Could not notify join-request user {request.from_user.id}: {exc}")


@dp.chat_member()
async def file_channel_membership_changed(event: ChatMemberUpdated):
    if event.chat.id != FILE_CHANNEL_ID:
        return
    old_status = event.old_chat_member.status
    new_status = event.new_chat_member.status
    uid = event.new_chat_member.user.id
    became_member = new_status in ("member", "administrator", "creator") and old_status not in ("member", "administrator", "creator")
    if not became_member:
        return

    user = await db.get_user(uid)
    if not user:
        return

    # A real channel join starts a trial only if this bot previously issued
    # the referral-qualified Direct File invite to this user.
    pending_message_ids = await db.get_file_link_messages(uid)
    if not pending_message_ids:
        print(f"Ignoring File Channel join for {uid}: no qualified invite is pending.")
        return

    # Remove the Direct File Channel invite-link message immediately after join.
    for pending_message_id in pending_message_ids:
        try:
            await bot.delete_message(chat_id=uid, message_id=pending_message_id)
        except Exception as exc:
            print(f"Could not delete direct file-link message {pending_message_id} for {uid}: {exc}")
    await db.delete_file_link_message(uid)
    # Never reset an already-running or completed trial by rejoining.
    if user.get("expires_at"):
        return

    joined_at = event.date.replace(tzinfo=timezone.utc).isoformat()
    await db.start_access_timer(uid, joined_at)
    try:
        await bot.send_message(
            uid,
            TRIAL_ACTIVATED
        )
    except Exception as exc:
        print(f"Could not send trial activation to {uid}: {exc}")


async def expiry_worker():
    while True:
        now = datetime.now(timezone.utc)
        users = await db.due_users()
        for user in users:
            if not user.get("expires_at"):
                continue
            expiry = datetime.fromisoformat(user["expires_at"])
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            uid = user["user_id"]

            # Warn exactly two days before the 10-day trial expires.
            if not user.get("warned") and now >= expiry - timedelta(days=2) and now < expiry:
                try:
                    await bot.send_message(uid, bilingual(
                        "⚠️ உங்கள் Free Plan இன்னும் 2 நாட்களில் முடிவடைய உள்ளது.",
                        "⚠️ Your Free Plan will expire in 2 days."
                    ))
                except Exception as exc:
                    print(f"Could not send expiry reminder to {uid}: {exc}")
                await db.mark_warned(uid)

            # At the exact expiry boundary, remove and immediately unban so the
            # user is not left permanently blocked from joining again later.
            if now >= expiry and user.get("stage") != "expired":
                try:
                    member = await bot.get_chat_member(FILE_CHANNEL_ID, uid)
                    if member.status not in ("left", "kicked"):
                        await bot.ban_chat_member(FILE_CHANNEL_ID, uid)
                        await bot.unban_chat_member(FILE_CHANNEL_ID, uid)
                except Exception as exc:
                    print(f"Could not remove/unban expired user {uid}: {exc}")
                await db.set_stage(uid, "expired")
                try:
                    await bot.send_message(uid, bilingual(
                        "உங்கள் 10 நாள் Free Plan முடிந்துவிட்டது. Channel Access நீக்கப்பட்டது.",
                        "Your 10-day Free Plan has expired. Channel access has been removed."
                    ))
                except Exception:
                    pass
        await asyncio.sleep(30)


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
