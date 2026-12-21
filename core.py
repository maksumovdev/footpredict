"""Sof mantiq: ball, sana, o'yin tanlash."""
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=5))  # Toshkent
CLUBS = ["Real Madrid CF", "FC Barcelona", "Club Atlético de Madrid", "Athletic Club",
         "Manchester City FC", "Manchester United FC", "Liverpool FC", "Arsenal FC",
         "Chelsea FC", "Tottenham Hotspur FC", "Newcastle United FC",
         "FC Internazionale Milano", "AC Milan", "Juventus FC", "SSC Napoli", "AS Roma",
         "FC Bayern München", "Borussia Dortmund", "Bayer 04 Leverkusen",
         "Paris Saint-Germain FC"]

def points(ph, pa, h, a):
    sign = lambda x: (x > 0) - (x < 0)
    return (5 * (sign(ph - pa) == sign(h - a)) + 3 * (ph - pa == h - a)
            + (ph == h) + (pa == a))

def day_of(kickoff):
    """Futbol kuni: tungi o'yinlar oldingi kunga kiradi (chegara 06:00)."""
    return (kickoff.astimezone(TZ) - timedelta(hours=6)).date()

def select(matches, clubs, limit=8):
    """Har kunga ko'pi bilan limit ta o'yin."""
    days = {}
    for m in matches:
        n = (m["home"] in clubs) + (m["away"] in clubs)
        if m["hidden"] or (n == 0 and not m["manual"]):
            continue
        prio = 0 if n == 2 or m["manual"] else 1 if m["comp"] == "CL" else 2
        days.setdefault(day_of(m["kickoff"]), []).append((prio, m["kickoff"], m["id"], m))
    return {d: sorted((x[3] for x in sorted(v, key=lambda x: x[:3])[:limit]),
                      key=lambda m: m["kickoff"]) for d, v in sorted(days.items())}

def period(kind, now):
    d = now.astimezone(TZ).replace(hour=6, minute=0, second=0, microsecond=0)
    if now.astimezone(TZ).hour < 6:
        d -= timedelta(days=1)
    if kind == "week":
        start = d - timedelta(days=d.weekday())
        return start, start + timedelta(days=7)
    start = d.replace(day=1)
    return start, (start + timedelta(days=32)).replace(day=1)
