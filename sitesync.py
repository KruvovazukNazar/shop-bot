"""Синхронізація заявок із сайту: бот читає таблицю Lead у Postgres сайту й додає нові замовлення у свою базу."""
import asyncio
import json
import logging
import sqlite3
from datetime import timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import asyncpg

import plan as planlib
from config import IMPORT_OLD, SITE_DATABASE_URL, SYNC_INTERVAL

SQL = ('SELECT l.id, l.name, l.phone, l.message, l.estimate, l."createdAt" AS created, p.data AS plan '
       'FROM "Lead" l LEFT JOIN "Plan" p ON p."leadId" = l.id WHERE l.id > $1 ORDER BY l.id LIMIT 50')


def clean_dsn(url: str) -> str:
    """asyncpg не розуміє додаткових параметрів Prisma (schema, pgbouncer...) — залишаємо лише sslmode."""
    p = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(p.query) if k == "sslmode"]
    return urlunsplit(("postgresql", p.netloc, p.path, urlencode(q), ""))


async def sync_once(conn, db, notify) -> int:
    """Імпортує нові заявки. conn — зʼєднання asyncpg (або схожий об'єкт). Повертає кількість імпортованих."""
    last = await db.get_state("last_site_id")
    if last is None:
        if IMPORT_OLD:
            last = 0
        else:  # перший запуск: старі заявки пропускаємо, щоб не засипати адміністраторів
            await db.set_state("last_site_id", await conn.fetchval('SELECT COALESCE(MAX(id), 0) FROM "Lead"'))
            return 0
    imported = 0
    for r in await conn.fetch(SQL, int(last)):
        plan_json = None
        if r["plan"]:
            try:
                plan_json = json.dumps(planlib.parse_plan(r["plan"].encode("utf-8")), ensure_ascii=False)
            except ValueError:
                pass
        est = r["estimate"]
        if plan_json and not est:
            est = planlib.estimate(planlib.counts(json.loads(plan_json)))
        created = r["created"]
        created = created.replace(tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M") if created else None
        try:
            oid = await db.add(source="site", site_id=r["id"], name=r["name"], phone=r["phone"], comment=r["message"],
                               plan_json=plan_json, plan_filename="plan-from-site.json" if plan_json else None,
                               estimate=est, created_at=created)
            imported += 1
            await notify(oid)
        except sqlite3.IntegrityError:
            pass  # вже імпортовано
        await db.set_state("last_site_id", r["id"])
    return imported


async def run_sync(db, notify, reset: bool = False):
    """Повертає (імпортовано, усього заявок на сайті, найбільший id). reset=True — імпортувати все з початку."""
    conn = await asyncpg.connect(clean_dsn(SITE_DATABASE_URL), timeout=15)
    try:
        if reset:
            await db.set_state("last_site_id", 0)
        n = await sync_once(conn, db, notify)
        total = await conn.fetchval('SELECT COUNT(*) FROM "Lead"')
        top = await conn.fetchval('SELECT COALESCE(MAX(id), 0) FROM "Lead"')
        return n, total, top
    finally:
        await conn.close()


async def loop(db, notify):
    logging.info("Синхронізація заявок із сайту кожні %s с", SYNC_INTERVAL)
    while True:
        try:
            n = (await run_sync(db, notify))[0]
            if n:
                logging.info("Імпортовано заявок із сайту: %s", n)
        except Exception as e:
            logging.warning("Синхронізація з сайтом: %s", e)
        await asyncio.sleep(SYNC_INTERVAL)
