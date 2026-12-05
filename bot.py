import asyncio
import json
import logging
import os
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# === НАСТРОЙКИ ===
TOKEN = os.getenv("BOT_TOKEN")
DATA_FILE = "data.json"
CHECK_INTERVAL_MINUTES = 30

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

bot = Bot(token=TOKEN)
dp = Dispatcher()


# === ВЕБ-СЕРВЕР ДЛЯ RENDER ===
async def health_check(request):
    return web.Response(text="Bot is alive!")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    app.router.add_get("/health", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logging.info(f"Веб-сервер запущен на порту {port}")


# === РАБОТА С ДАННЫМИ (ПОДПИСЧИКИ И НАСТРОЙКИ) ===
def load_data():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "subscribers": {},  # user_id: {"banners": True, "events": True, "codes": True}
        "sent_post_ids": [],
        "sent_codes": []
    }


def save_data(data):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)


# === ПАРСИНГ И ФИЛЬТРАЦИЯ ПРОМОКОДОВ ===
async def fetch_genshin_codes():
    """Получает свежие промокоды и отбирает только реально активные"""
    url = "https://raw.githubusercontent.com/Puppix/genshin-codes/main/codes.json"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    codes_list = []
                    for item in data.get("codes", []):
                        # Проверяем явный флаг активности
                        if item.get("active") is True:
                            codes_list.append({
                                "code": item.get("code"),
                                "reward": item.get("reward", "Награды за промокод")
                            })
                    return codes_list
    except Exception as e:
        logging.error(f"Ошибка загрузки промокодов: {e}")
    
    return []


# === ПОЛУЧЕНИЕ НОВОСТЕЙ С HOYOLAB ===
async def fetch_genshin_posts(limit=5):
    posts_result = []
    headers = {
        "x-rpc-language": "ru-ru",
        "x-rpc-client_type": "4",
        "User-Agent": "Mozilla/5.0"
    }

    for post_type in [1, 2]:
        url = f"https://bbs-api-os.hoyolab.com/community/post/wapi/getNewsList?gids=2&page_size={limit}&type={post_type}"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=headers) as resp:
                    if resp.status == 200:
                        raw = await resp.json()
                        items = raw.get("data", {}).get("list", [])
                        for item in items:
                            post = item.get("post", {})
                            post_id = str(post.get("post_id"))
                            subject = post.get("subject", "Без заголовка")
                            cover = post.get("cover") or (post.get("images")[0] if post.get("images") else None)
                            link = f"https://www.hoyolab.com/article/{post_id}"

                            category = "banners"
                            tag = "📢 Новость"
                            low_subj = subject.lower()
                            if "молитв" in low_subj or "баннер" in low_subj or "воплощение божества" in low_subj:
                                tag = "✨ Баннер (Молитва)"
                                category = "banners"
                            elif "событи" in low_subj or "ивент" in low_subj:
                                tag = "🎉 Ивент"
                                category = "events"
                            elif "обновлен" in low_subj or "верси" in low_subj or "техническ" in low_subj:
                                tag = "🛠 Обновление"
                                category = "banners"

                            posts_result.append({
                                "id": post_id,
                                "category": category,
                                "tag": tag,
                                "subject": subject,
                                "cover": cover,
                                "url": link,
                                "created_at": post.get("created_at", 0)
                            })
        except Exception as e:
            logging.error(f"Ошибка при запросе к HoYoLAB (type={post_type}): {e}")

    unique_posts = {p["id"]: p for p in posts_result}.values()
    return sorted(unique_posts, key=lambda x: x["created_at"], reverse=True)[:limit]


# === ФОНОВАЯ ПРОВЕР
