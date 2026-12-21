# Hisob bashorati boti

## Ishga tushirish
1. @BotFather → /newbot → token.
2. ADMIN_ID: @userinfobot orqali ID raqamingizni oling.
3. https://console.neon.tech/signup → loyiha → Connect → postgresql://... manzili.
4. https://www.football-data.org/client/register → API kalit.
5. Kodni **private** GitHub repo'ga yuklang.
6. Render → New → Web Service → Free.
   Build: `pip install -r requirements.txt`  Start: `python bot.py`
7. Environment: BOT_TOKEN, ADMIN_ID, DATABASE_URL, FOOTBALL_KEY,
   WEBHOOK_SECRET (uzun tasodifiy matn: faqat harf va raqam).
8. https://cron-job.org → har 10 daqiqada `https://SIZNING-XIZMAT.onrender.com/` ga so'rov.
9. Botga /start, keyin /sinxron va /admin.

## Eslatmalar
- O'yinlar avtomatik qo'shiladi; keraksizini /yashir bilan olib tashlaysiz.
- Qo'lda kiritilgan natijani API o'zgartirmaydi.
- Zaxira har kuni Telegramga keladi.
- Reklamadan oldin football-data.org tijoriy shartlarini tekshiring.
