import asyncio
import os
from aiohttp import web
from datetime import datetime, timedelta, timezone
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, ChatJoinRequest
from aiogram.utils.deep_linking import create_start_link, decode_payload
from config import BOT_TOKEN, ADMIN_ID, OFFICIAL_CHANNEL_ID, FILE_CHANNEL_ID
import db
from messages import *

bot = Bot(BOT_TOKEN)
dp = Dispatcher()

def is_admin(user_id):
    return user_id == ADMIN_ID

def status_text(user):
    if not user:
        return bilingual("முதலில் /start அழுத்துங்கள்.", "Please send /start first.")
    if user["expires_at"]:
        expiry = datetime.fromisoformat(user["expires_at"])
        remaining = max(0, (expiry - datetime.now(timezone.utc)).days)
        if user["stage"] in ("active", "file_pending"):
            return bilingual(
                f"உங்கள் Access நிலை: {user['stage']}\\nமீதமுள்ள நாட்கள்: {remaining}",
                f"Your access status: {user['stage']}\\nDays remaining: {remaining}"
            )
    return bilingual("உங்கள் நிலை: Referral / Join process இன்னும் முடிவடையவில்லை.", "Your status: Referral / join process is not completed yet.")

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

    # Existing users only see status; /start never resets their progress.
    if not created:
        await message.answer(status_text(user))
        return

    link = await create_start_link(bot, f"ref_{uid}", encode=True)
    await message.answer(WELCOME + f"\\n\\nஉங்கள் Referral Link / Your referral link:\\n{link}")

    # If this is a valid newly referred user, tell the referrer that a new referral arrived.
    if user and user.get("referred_by"):
        ref = await db.get_user(user["referred_by"])
        if ref:
            await bot.send_message(user["referred_by"], REFERRAL_DONE)

@dp.callback_query(F.data == "try_again")
async def try_again(call: CallbackQuery):
    uid = call.from_user.id
    member = await bot.get_chat_member(OFFICIAL_CHANNEL_ID, uid)
    if member.status not in ("member", "administrator", "creator"):
        await call.message.answer(OFFICIAL_PENDING)
        await call.answer()
        return

    file_link = await db.get_setting("file_link")
    if not file_link:
        await call.message.answer(bilingual("File Channel Link இன்னும் Admin அமைக்கவில்லை.", "The admin has not configured the File Channel link yet."))
    else:
        await call.message.answer(OFFICIAL_OK + f"\\n\\n{file_link}")
        await db.set_stage(uid, "file_link_sent")
    await call.answer()

@dp.message(Command("status"))
async def status(message: Message):
    if is_admin(message.from_user.id):
        await message.answer("Admin: use /status for a quick overview. User status is available through /start.")
        return
    await message.answer(status_text(await db.get_user(message.from_user.id)))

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

@dp.message(Command("status"))
async def admin_status(message: Message):
    if not is_admin(message.from_user.id):
        return
    await message.answer("Admin controls are restricted to the configured ADMIN_ID.")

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
    await db.init_db()
    runner = await start_health_server()
    expiry_task = asyncio.create_task(expiry_worker())
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        expiry_task.cancel()
        await runner.cleanup()
        await bot.session.close()

if __name__ == "__main__":
    asyncio.run(main())
