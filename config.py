import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = int(os.environ["ADMIN_ID"])
OFFICIAL_CHANNEL_ID = int(os.environ["OFFICIAL_CHANNEL_ID"])
FILE_CHANNEL_ID = int(os.environ["FILE_CHANNEL_ID"])
DATABASE_PATH = os.getenv("DATABASE_PATH", "referral_bot.sqlite3")
