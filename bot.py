import asyncio
json = json = __import__('json')
import logging
import os
import threading
from datetime import datetime, timezone
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# === НАСТРОЙКИ ===
TOKEN = os.getenv("BOT_TOKEN")
DATA_FILE = "data.json"
CHECK_INTERVAL_MINUTES = 30

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

bot = Bot(token=TOKEN)
dp = Dispatcher()


# === ВЕБ-СЕРВЕР ДЛЯ RENDER (ФОНОВЫЙ ПОТОК) ===
async def health_check(request):
    return web.Response(text="Bot is alive!")


def run_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    app.router.add_get("/health", health_check)
    runner = web.AppRunner(app)
    
    async def start():
        await runner.setup()
        port = int(os.environ.get("PORT", 10000))
        site = web.TCPSite(runner, "0.0.0.0", port)
        await site.start()
        logging.info(f"Веб-сервер успешно запущен на порту {port}")

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(start())
    loop.run_forever()


# === РАБОТА С ДАННЫМИ ===
def load_data():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "subscribers": {},
        "sent_post_ids": [],
        "sent_codes": []
    }


def save_data(data):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)


# === УСТАНОВКА КНОПКИ МЕНЮ ДЛЯ БОТА ===
async def set_bot_commands(bot: Bot):
    try:
        commands = [
            types.BotCommand(command="start", description="🏠 Главное меню и запуск"),
            types.BotCommand(command="banners", description="✨ Текущие баннеры"),
            types.BotCommand(command="codes", description="🎁 Актуальные промокоды"),
            types.BotCommand(command="last", description="📢 Последние новости"),
            types.BotCommand(command="settings", description="⚙️ Настройка уведомлений")
        ]
        await bot.set_my_commands(commands)
    except Exception as e:
        logging.error(f"Не удалось установить команды: {e}")


# === ГЛАВНАЯ КЛАВИАТУРА ПОД СООБЩЕНИЕМ ===
def get_main_keyboard():
    builder = ReplyKeyboardBuilder()
    builder.button(text="✨ Баннеры")
    builder.button(text="🎁 Промокоды")
    builder.button(text="📢 Новости")
    builder.button(text="⚙️ Настройки")
    builder.adjust(2, 2)
    return builder.as_markup(resize_keyboard=True)


# === ПАРСИНГ НОВОСТЕЙ HOYOLAB ===
async def fetch_genshin_posts(limit=10):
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
                            if "молитв" in low_subj or "баннер" in low_subj or "воплощение божества" in low_subj or "событи" in low_subj:
                                tag = "✨ Баннер / Ивент"
                                category = "banners"
                            elif "обновлен" in low_subj or "верси" in low_subj:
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
            logging.error(f"Ошибка при запросе к HoYoLAB:
