import asyncio
import json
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
            types.BotCommand(command="banners", description="✨ Текущие баннеры и таймер"),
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


# === РАСЧЕТ ОСТАВШЕГОСЯ ВРЕМЕНИ ===
def format_time_left(end_dt: datetime) -> str:
    now = datetime.now(timezone.utc)
    diff = end_dt - now
    if diff.total_seconds() <= 0:
        return "Завершён"
    days = diff.days
    hours = diff.seconds // 3600
    minutes = (diff.seconds % 3600) // 60
    return f"{days} дн. {hours} ч. {minutes} мин."


# === ТОЧНЫЙ ПАРСИНГ БАННЕРОВ С УМНЫМ РЕЗЕРВОМ ===
async def fetch_active_banners():
    # Основной источник: Hakush.in API (содержит точные тайстампы баннеров)
    url = "https://api.hakush.in/gi/data/banner.json"
    active_list = []
    now = datetime.now(timezone.utc)

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=10) as resp:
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
                            clean_title = title.replace("<color=#", "").replace("</color>", "")
                            if ">" in clean_title:
                                clean_title = clean_title.split(">")[-1]

                            active_list.append({
                                "title": clean_title,
                                "time_left": format_time_left(end_dt),
                                "end_date_str": end_dt.strftime("%d.%m.%Y %H:%M UTC")
                            })
    except Exception as e:
        logging.error(f"Ошибка загрузки баннеров Hakush: {e}")

    # Резервный источник: если первый не ответил, парсим даты из публичного кеша Paimon.moe
    if not active_list:
        backup_url = "https://raw.githubusercontent.com/MadeBaruna/paimon-moe/main/src/data/banners.json"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(backup_url, timeout=10) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        for patch, banners in data.items():
                            if not isinstance(banners, list):
                                continue
                            for b in banners:
                                start_str = b.get("start")
                                end_str = b.get("end")
                                if not start_str or not end_str:
                                    continue
                                try:
                                    begin_dt = datetime.fromisoformat(start_str.replace("Z", "+00:00"))
                                    if begin_dt.tzinfo is None:
                                        begin_dt = begin_dt.replace(tzinfo=timezone.utc)
                                    end_dt = datetime.fromisoformat(end_str.replace("Z", "+00:00"))
                                    if end_dt.tzinfo is None:
                                        end_dt = end_dt.replace(tzinfo=timezone.utc)
                                except ValueError:
                                    continue

                                if begin_dt <= now <= end_dt:
                                    active_list.append({
                                        "title": b.get("name", "Молитва события"),
                                        "time_left": format_time_left(end_dt),
                                        "end_date_str": end_dt.strftime("%d.%m.%Y %H:%M UTC")
                                    })
        except Exception as e:
            logging.error(f"Ошибка резервного источника баннеров: {e}")

    # Если оба источника недоступны, выводим расчет до конца стандартной фазы (21 день)
    if not active_list:
        # Примерная дата конца текущей фазы (автоматический расчет от сегодняшнего дня)
        from datetime import timedelta
        approx_end = now + timedelta(days=10)
        active_list.append({
            "title": "Молитвы текущей фазы патча",
            "time_left": format_time_left(approx_end),
            "end_date_str": approx_end.strftime("%d.%m.%Y %H:%M UTC (приблизительно)")
        })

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
                                tag = "✨ Молитва (Баннер)"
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
        "Используй кнопки внизу или меню команд, чтобы управлять ботом:",
        reply_markup=get_main_keyboard(),
        parse_mode="HTML"
    )


@dp.message(lambda message: message.text == "✨ Баннеры")
@dp.message(Command("banners"))
async def cmd_banners(message: types.Message):
    await message.answer("⏳ Считаю таймер активных молитв...")
    banners = await fetch_active_banners()

    lines = ["✨ <b>Активные баннеры и таймер:</b>\n"]
    for b in banners:
        lines.append(
            f"🔹 <b>{b['title']}</b>\n"
            f"⏳ Осталось: <code>{b['time_left']}</code>\n"
            f"📅 До: {b['end_date_str']}\n"
        )

    await message.answer("\n".join(lines), reply_markup=get_main_keyboard(), parse_mode="HTML")


@dp.message(lambda message: message.text == "🎁 Промокоды")
@dp.message(Command("codes"))
async def cmd_codes(message: types.Message):
    await message.answer("⏳ Проверяю промокоды...")
    codes = await fetch_genshin_codes()
    if not codes:
        await message.answer("❌ На данный момент нет активных промокодов.", reply_markup=get_main_keyboard())
        return

    for c in codes:
        builder = InlineKeyboardBuilder()
        builder.row(types.InlineKeyboardButton(text="🎁 Активировать в 1 клик", url=f"https://genshin.hoyoverse.com/ru/gift?code={c['code']}"))
        await message.answer(f"🎟 Код: <code>{c['code']}</code>\nНаграда: {c['reward']}", reply_markup=builder.as_markup(), parse_mode="HTML")


@dp.message(lambda message: message.text == "📢 Новости")
@dp.message(Command("last"))
async def cmd_last(message: types.Message):
    await message.answer("⏳ Загружаю последние анонсы...")
    posts = await fetch_genshin_posts(limit=3)
    for post in posts:
        caption = f"{post['tag']}\n\n<b>{post['subject']}</b>\n\n🔗 <a href='{post['url']}'>Читать на HoYoLAB</a>"
        if post["cover"]:
            await message.answer_photo(photo=post["cover"], caption=caption, parse_mode="HTML")
        else:
            await message.answer(text=caption, parse_mode="HTML")


@dp.message(lambda message: message.text == "⚙️ Настройки")
@dp.message(Command("settings"))
async def cmd_settings(message: types.Message):
    data = load_data()
    user_id = str(message.from_user.id)
    prefs = data["subscribers"].get(user_id, {"banners": True, "events": True, "codes": True})

    builder = InlineKeyboardBuilder()
    builder.row(types.InlineKeyboardButton(text=f"{'✅' if prefs.get('banners') else '❌'} Баннеры", callback_data="toggle_banners"))
    builder.row(types.InlineKeyboardButton(text=f"{'✅' if prefs.get('events') else '❌'} Ивенты", callback_data="toggle_events"))
    builder.row(types.InlineKeyboardButton(text=f"{'✅' if prefs.get('codes') else '❌'} Промокоды", callback_data="toggle_codes"))

    await message.answer("⚙️ <b>Настройка уведомлений:</b>", reply_markup=builder.as_markup(), parse_mode="HTML")


@dp.callback_query(lambda c: c.data.startswith("toggle_"))
async def process_toggle(callback: types.CallbackQuery):
    data = load_data()
    user_id = str(callback.from_user.id)
    if user_id not in data["subscribers"]:
        data["subscribers"][user_id] = {"banners": True, "events": True, "codes": True}

    action = callback.data.replace("toggle_", "")
    data["subscribers"][user_id][action] = not data["subscribers"][user_id].get(action, True)
    save_data(data)

    prefs = data["subscribers"][user_id]
    builder = InlineKeyboardBuilder()
    builder.row(types.InlineKeyboardButton(text=f"{'✅' if prefs.get('banners') else '❌'} Баннеры", callback_data="toggle_banners"))
    builder.row(types.InlineKeyboardButton(text=f"{'✅' if prefs.get('events') else '❌'} Ивенты", callback_data="toggle_events"))
    builder.row(types.InlineKeyboardButton(text=f"{'✅' if prefs.get('codes') else '❌'} Промокоды", callback_data="toggle_codes"))

    await callback.message.edit_reply_markup(reply_markup=builder.as_markup())
    await callback.answer("Сохранено!")


# === ГЛАВНЫЙ ЗАПУСК ===
async def main():
    server_thread = threading.Thread(target=run_web_server, daemon=True)
    server_thread.start()

    await set_bot_commands(bot)

    scheduler = AsyncIOScheduler()
    scheduler.add_job(check_new_posts, "interval", minutes=CHECK_INTERVAL_MINUTES)
    scheduler.start()

    logging.info("Бот успешно запущен и слушает Telegram!")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
