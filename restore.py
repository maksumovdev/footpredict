"""Bo'sh bazaga tiklash: DATABASE_URL=... python restore.py zaxira.json.gz"""
import asyncio, gzip, json, os, sys
import db

async def main():
    data = json.load(gzip.open(sys.argv[1], "rt"))
    pool = await db.connect(os.environ["DATABASE_URL"])
    async with pool.acquire() as c, c.transaction():
        await c.execute("TRUNCATE preds, users, matches, clubs, sent, ads")
        for t in ("users", "matches", "clubs", "sent", "ads", "preds"):
            if data[t]:
                await c.execute(f"INSERT INTO {t} SELECT * FROM json_populate_recordset(NULL::{t}, $1::json)",
                                json.dumps(data[t]))
        for t in ("matches", "ads"):
            await c.execute(f"SELECT setval('{t}_id_seq', coalesce((SELECT max(id) FROM {t}),0)+1, false)")
    print("Tiklandi")

asyncio.run(main())
