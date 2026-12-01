import aiosqlite
from datetime import datetime
from config import DEFAULT_STATUS

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL,            -- bot | site | admin
    user_id INTEGER,                 -- Telegram ID клієнта (щоб сповіщати про статус)
    username TEXT,
    name TEXT NOT NULL,
    phone TEXT NOT NULL,
    comment TEXT,
    status TEXT NOT NULL DEFAULT 'new',
    plan_json TEXT,                  -- план із сайту (JSON), необов'язково
    plan_filename TEXT,
    estimate INTEGER,
    note TEXT,                       -- нотатка адміністратора
    site_id INTEGER                  -- id заявки в базі сайту (щоб не імпортувати двічі)
)"""


class DB:
    def __init__(self, path: str):
        self.path = path

    async def init(self):
        async with aiosqlite.connect(self.path) as db:
            await db.execute(SCHEMA)
            cols = [r[1] for r in await (await db.execute("PRAGMA table_info(orders)")).fetchall()]
            if "site_id" not in cols:  # міграція зі старої бази
                await db.execute("ALTER TABLE orders ADD COLUMN site_id INTEGER")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status)")
            await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_site ON orders(site_id)")
            await db.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT)")
            await db.commit()

    async def add(self, *, source, name, phone, comment=None, user_id=None, username=None,
                  plan_json=None, plan_filename=None, estimate=None, site_id=None, created_at=None) -> int:
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute(
                "INSERT INTO orders (created_at, source, user_id, username, name, phone, comment, status,"
                " plan_json, plan_filename, estimate, site_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (created_at or datetime.now().strftime("%Y-%m-%d %H:%M"), source, user_id, username, name, phone,
                 comment, DEFAULT_STATUS, plan_json, plan_filename, estimate, site_id))
            await db.commit()
            return cur.lastrowid

    async def _rows(self, sql, args=()):
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(sql, args)
            return [dict(r) for r in await cur.fetchall()]

    async def get(self, order_id: int):
        rows = await self._rows("SELECT * FROM orders WHERE id=?", (order_id,))
        return rows[0] if rows else None

    async def list(self, status=None, limit=8, offset=0):
        cols = "id, created_at, name, status, estimate, (plan_json IS NOT NULL) AS has_plan"
        if status:
            return await self._rows(f"SELECT {cols} FROM orders WHERE status=? ORDER BY id DESC LIMIT ? OFFSET ?",
                                    (status, limit, offset))
        return await self._rows(f"SELECT {cols} FROM orders ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset))

    async def counts(self) -> dict:
        rows = await self._rows("SELECT status, COUNT(*) AS n FROM orders GROUP BY status")
        return {r["status"]: r["n"] for r in rows}

    async def user_orders(self, user_id: int, limit=10):
        return await self._rows("SELECT id, created_at, status FROM orders WHERE user_id=? ORDER BY id DESC LIMIT ?",
                                (user_id, limit))

    async def _exec(self, sql, args):
        async with aiosqlite.connect(self.path) as db:
            await db.execute(sql, args)
            await db.commit()

    async def set_status(self, order_id, status):
        await self._exec("UPDATE orders SET status=? WHERE id=?", (status, order_id))

    async def set_note(self, order_id, note):
        await self._exec("UPDATE orders SET note=? WHERE id=?", (note or None, order_id))

    async def delete(self, order_id):
        await self._exec("DELETE FROM orders WHERE id=?", (order_id,))

    async def get_state(self, key):
        rows = await self._rows("SELECT value FROM state WHERE key=?", (key,))
        return rows[0]["value"] if rows else None

    async def set_state(self, key, value):
        await self._exec("INSERT INTO state (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (key, str(value)))
