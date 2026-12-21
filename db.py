import asyncpg
from core import CLUBS

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id BIGINT PRIMARY KEY, name TEXT NOT NULL,
 joined TIMESTAMPTZ DEFAULT now(), seen TIMESTAMPTZ DEFAULT now(), ref BIGINT,
 remind BOOL DEFAULT true, blocked BOOL DEFAULT false, best INT, titles INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS matches(id SERIAL PRIMARY KEY, api_id BIGINT UNIQUE,
 comp TEXT, home TEXT, away TEXT, kickoff TIMESTAMPTZ, status TEXT DEFAULT 'open',
 h INT, a INT, hidden BOOL DEFAULT false, manual BOOL DEFAULT false);
CREATE TABLE IF NOT EXISTS preds(user_id BIGINT REFERENCES users, match_id INT REFERENCES matches,
 h INT NOT NULL, a INT NOT NULL, points INT, PRIMARY KEY(user_id, match_id));
CREATE INDEX IF NOT EXISTS preds_match ON preds(match_id);
CREATE TABLE IF NOT EXISTS clubs(name TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS sent(key TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS ads(id SERIAL PRIMARY KEY, text TEXT, url TEXT,
 start DATE, stop DATE, shows INT DEFAULT 0, clicks INT DEFAULT 0);
"""

RANK = """
WITH t AS (SELECT p.user_id, sum(p.points) pts, count(*) FILTER (WHERE p.points=10) exact
  FROM preds p JOIN matches m ON m.id=p.match_id
  WHERE m.kickoff>=$1 AND m.kickoff<$2 AND p.points IS NOT NULL GROUP BY p.user_id),
r AS (SELECT t.*, u.name, row_number() OVER (ORDER BY pts DESC, exact DESC, t.user_id) place
  FROM t JOIN users u ON u.id=t.user_id)
SELECT * FROM r WHERE place<=10 OR user_id=$3 ORDER BY place
"""

async def connect(url):
    pool = await asyncpg.create_pool(url, min_size=0, max_size=5, statement_cache_size=0,
                                     max_inactive_connection_lifetime=60)
    await pool.execute(SCHEMA)
    if not await pool.fetchval("SELECT count(*) FROM clubs"):
        await pool.executemany("INSERT INTO clubs VALUES($1)", [(c,) for c in CLUBS])
    return pool
