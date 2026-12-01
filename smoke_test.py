"""Швидка перевірка логіки без Telegram: python smoke_test.py"""
import asyncio, json, os, tempfile
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["ADMIN_IDS"] = "1"; os.environ["WEBHOOK_SECRET"] = "s"
import main, plan as P
from aiohttp.test_utils import TestClient, TestServer
from aiohttp import web

class FakeBot:
    sent = []
    async def send_message(self, chat, text, **kw): self.sent.append((chat, text))

async def run():
    await main.db.init()
    plan = {"app": "smarthome-plan", "rooms": [{}, {}], "devices": [{"type": "lamp"}, {"type": "switch"}, {"type": "ac"}]}
    assert P.parse_plan(json.dumps(plan).encode())["devices"]
    try: P.parse_plan(b"nope"); raise SystemExit("must fail")
    except ValueError: pass
    c = P.counts(plan); assert c == {"rooms": 2, "lamps": 1, "switches": 1, "others": 1}, c
    app = web.Application(); app["bot"] = FakeBot(); app.router.add_post("/lead", main.lead_handler)
    async with TestClient(TestServer(app)) as cl:
        assert (await cl.post("/lead", json={})).status == 403
        r = await cl.post("/lead", json={"name": "Іра", "phone": "+380501234567", "message": "hi", "plan": plan}, headers={"X-Secret": "s"})
        assert r.status == 200, await r.text()
        oid = (await r.json())["id"]
    o = await main.db.get(oid); assert o["status"] == "new" and o["estimate"]
    await main.db.set_status(oid, "processing"); await main.db.set_note(oid, "дзвонити після 18")
    o = await main.db.get(oid); txt = main.card(o); assert "Обробляється" in txt and "нотатка" in txt.lower()
    text, kb = await main.list_view("processing", 0); assert f"#{oid}" in str(kb)
    assert (await main.db.counts()) == {"processing": 1}
    print(txt); print("OK"); 

async def run_sync_test():
    import sitesync, datetime
    class FakeConn:
        rows = [{"id": 5, "name": "Олег", "phone": "+380671112233", "message": None, "estimate": None,
                 "created": datetime.datetime(2026, 11, 22, 10, 0), "plan": json.dumps({"rooms": [{}], "devices": [{"type": "lamp"}]})},
                {"id": 6, "name": "Анна", "phone": "0501234567", "message": "тест", "estimate": 9000, "created": None, "plan": None}]
        async def fetchval(self, q): return 4
        async def fetch(self, q, last): return [r for r in self.rows if r["id"] > last]
    got = []
    async def notify(oid): got.append(oid)
    c = FakeConn()
    assert await sitesync.sync_once(c, main.db, notify) == 0      # перший запуск пропускає старі
    assert await sitesync.sync_once(c, main.db, notify) == 2      # далі імпортує нові
    assert await sitesync.sync_once(c, main.db, notify) == 0      # без дублікатів
    assert len(got) == 2
    assert await sitesync.sync_once(c, main.db, notify) == 0
    await main.db.set_state('last_site_id', 0)           # імітація /import_all: дублікатів немає
    assert await sitesync.sync_once(c, main.db, notify) == 0 and len(got) == 2
    o = await main.db.get(got[0]); assert o["source"] == "site" and o["plan_json"] and o["estimate"] and o["site_id"] == 5
    assert sitesync.clean_dsn("postgres://u:p@h:5432/db?sslmode=require&schema=public&pgbouncer=true") == "postgresql://u:p@h:5432/db?sslmode=require"
    print("SYNC OK")
asyncio.run(run())
asyncio.run(run_sync_test())
