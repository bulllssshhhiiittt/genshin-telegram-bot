import asyncio
import json
import logging
import os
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


# === ВЕБ-СЕРВЕР ДЛЯ RENDER (ФОНОВЫЙ ЗАПУСК) ===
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
    logging.info(f"Веб-сервер успешно запущен на порту {port}")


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
    commands = [
        types.BotCommand(command="start", description="🏠 Главное меню и запуск"),
        types.BotCommand(command="banners", description="✨ Текущие баннеры и таймер"),
        types.BotCommand(command="codes", description="🎁 Актуальные промокоды"),
        types.BotCommand(command="last", description="📢 Последние новости"),
        types.BotCommand(command="settings", description="⚙️ Настройка уведомлений")
    ]
    await bot.set_my_commands(commands)


# === ГЛАВНАЯ КЛАВИАТУРА ПОД СООБЩЕНИЕМ ===
def get_main_keyboard():
    builder = ReplyKeyboardBuilder()
    builder.button(text="✨ Баннеры")
    builder.button(text="🎁 Промокоды")
    builder.button(text="📢 Новости")
    builder.button(text="⚙️ Настройки")
    builder.adjust(2, 2)
    return builder.as_markup(resize_keyboard=True)


# === ПАРСИНГ ТЕКУЩИХ БАННЕРОВ И ТАЙМЕРА ===
def format_time_left(end_dt: datetime) -> str:
    now = datetime.now(timezone.utc)
    diff = end_dt - now
    if diff.total_seconds() <= 0:
        return "Завершён"
    days = diff.days
    hours = diff.seconds // 3600
    minutes = (diff.seconds % 3600) // 60
    return f"{days} дн. {hours} ч. {minutes} мин."


async def fetch_active_banners():
    """Загружает актуальные баннеры из открытой базы данных трекера"""
    url = "https://raw.githubusercontent.com/MadeBaruna/paimon-moe/main/src/data/banners.js"
    # Резервный JSON-источник с расписанием баннеров
    json_url = "https://api.hakush.in/gi/data/banner.json"
    active_list = []
    now = datetime.now(timezone.utc)

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(json_url, timeout=10) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    for banner_id, info in data.items():
                        begin_str = info.get("begin")
                        end_str = info.get("end")
                        if not begin_str or not end_str:
                            continue
                        try:
                            begin_dt = datetime.fromisoformat(begin_str.replace("Z", "+00:00"))
                            if begin_dt.tzinfo is None:
                                begin_dt = begin_dt.replace(tzinfo=timezone.utc)
                            end_dt = datetime.fromisoformat(end_str.replace("Z", "+00:00"))
                            if end_dt.tzinfo is None:
                                end_dt = end_dt.replace(tzinfo=timezone.utc)
                        except ValueError:
                            continue

                        if begin_dt <= now <= end_dt:
                            title = info.get("title", "Молитва события")
                            # Очищаем HTML-теги из названий HoYo
                            clean_title = title.replace("<color=#", "").replace("</color>", "")
                            if ">" in clean_title:
                                clean_title = clean_title.split(">")[-1]

                            active_list.append({
                                "title": clean_title,
                                "end_dt": end_dt,
                                "time_left": format_time_left(end_dt),
                                "end_date_str": end_dt.strftime("%d.%m.%Y %H:%M UTC")
                            })
    except Exception as e:
        logging.error(f"Ошибка загрузки баннеров: {e}")

    return active_list


# === ПАРСИНГ ПРОМОКОДОВ ===
async def fetch_genshin_codes():
    url = "https://hoyo-codes.seria.moe/codes?game=genshin"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=10) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    codes_list = []
                    for item in data.get("codes", []):
                        code_val = item.get("code")
                        rewards = item.get("rewards", "Примогемы и ресурсы")
                        if code_val:
                            codes_list.append({
                                "code": code_val,
                                "reward": rewards
                            })
                    return codes_list
    except Exception as e:
        logging.error(f"Ошибка загрузки промокодов: {e}")
    return []


# === ПАРСИНГ НОВОСТЕЙ HOYOLAB ===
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
            logging.error(f"Ошибка при запросе к HoYoLAB: {e}")

    unique_posts = {p["id"]: p for p in posts_result}.values()
    return sorted(unique_posts, key=lambda x: x["created_at"], reverse=True)[:limit]


# === ФОНОВАЯ ПРОВЕРКА ===
async def check_new_posts():
    logging.info("Проверяю обновления Genshin Impact...")
    data = load_data()
    if not data.get("subscribers"):
        return

    posts = await fetch_genshin_posts(limit=5)
    if posts:
        if not data["sent_post_ids"]:
            data["sent_post_ids"] = [p["id"] for p in posts]
            save_data(data)
        else:
            new_posts = [p for p in posts if p["id"] not in data["sent_post_ids"]]
            for post in reversed(new_posts):
                data["sent_post_ids"].append(post["id"])
                cat = post["category"]
                caption = f"{post['tag']}\n\n<b>{post['subject']}</b>\n\n🔗 <a href='{post['url']}'>Читать на HoYoLAB</a>"

                for user_str, prefs in data["subscribers"].items():
                    if prefs.get(cat, True):
                        try:
                            if post["cover"]:
                                await bot.send_photo(chat_id=int(user_str), photo=post["cover"], caption=caption, parse_mode="HTML")
                            else:
                                await bot.send_message(chat_id=int(user_str), text=caption, parse_mode="HTML")
                            await asyncio.sleep(0.1)
                        except Exception as e:
                            logging.error(f"Ошибка отправки: {e}")
            data["sent_post_ids"] = data["sent_post_ids"][-50:]

    codes = await fetch_genshin_codes()
    if codes:
        if "sent_codes" not in data:
            data["sent_codes"] = []

        for c in codes:
            code_str = c["code"]
            if code_str not in data["sent_codes"]:
                data["sent_codes"].append(code_str)
                builder = InlineKeyboardBuilder()
                builder.row(types.InlineKeyboardButton(
                    text="🎁 Активировать в 1 клик",
                    url=f"https://genshin.hoyoverse.com/ru/gift?code={code_str}"
                ))
                code_text = f"🎟 <b>Новый промокод!</b>\n\nКод: <code>{code_str}</code>\nНаграда: {c['reward']}"

                for user_str, prefs in data["subscribers"].items():
                    if prefs.get("codes", True):
                        try:
                            await bot.send_message(chat_id=int(user_str), text=code_text, reply_markup=builder.as_markup(), parse_mode="HTML")
                            await asyncio.sleep(0.1)
                        except Exception as e:
                            logging.error(f"Ошибка отправки кода: {e}")
        data["sent_codes"] = data["sent_codes"][-30:]

    save_data(data)


# === ОБРАБОТЧИКИ КОМАНД И КНОПОК ===
@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    data = load_data()
    user_id = str(message.from_user.id)
    if user_id not in data["subscribers"]:
        data["subscribers"][user_id] = {"banners": True, "events": True, "codes": True}
        save_data(data)

    await message.answer(
        "👋 Привет! Я твой бот-помощник по <b>Genshin Impact</b>.\n\n"
        "Используй кнопки в
