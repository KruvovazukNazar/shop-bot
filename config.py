import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}
DB_PATH = os.getenv("DB_PATH", "orders.db")
WEB_PORT = int(os.getenv("PORT") or os.getenv("WEB_PORT") or 0)
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
SITE_DATABASE_URL = os.getenv("SITE_DATABASE_URL", "")
SYNC_INTERVAL = int(os.getenv("SYNC_INTERVAL") or 20)
IMPORT_OLD = os.getenv("IMPORT_OLD") == "1"

# Статуси замовлення. Ключ зберігається в базі, текст показується в боті.
# Щоб додати або перейменувати статус — змініть цей словник (перший елемент — статус за замовчуванням).
STATUSES = {
    "new": "🆕 Нове",
    "processing": "🔧 Обробляється",
    "done": "✅ Зроблено",
}
DEFAULT_STATUS = next(iter(STATUSES))

# Орієнтовні ціни (грн) — тримайте синхронно з lib/prices.js на сайті
PRICES = {"hub": 5000, "room": 2000, "lamp": 800, "switch": 600, "device": 1500}
