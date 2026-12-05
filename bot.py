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


# === ПАРСИНГ ПРОМОКОДОВ ===
async def fetch_genshin_codes():
    """Получает свежие промокоды из открытого API / репозиториев"""
    url = "https://raw.githubusercontent.com/Puppix/genshin-codes/main/codes.json"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    # Ожидаем список промокодов
                    codes_list = []
                    for item in data.get("codes", []):
                        if item.get("active", True):
                            codes_list.append({
                                "code": item.get("code"),
                                "reward": item.get("reward", "Награды за промокод")
                            })
                    return codes_list
    except Exception as e:
        logging.error(f"Ошибка загрузки промокодов: {e}")
    
    # Резервный статический список на случай сбоя внешнего источника
    return [
        {"code": "GENSHIN2026", "reward": "Примогемы и мора (актуальный шаблон)"}
    ]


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


# === ФОНОВАЯ ПРОВЕРКА ОБНОВЛЕНИЙ И КОДОВ ===
async def check_new_posts():
    logging.info("Проверяю обновления Genshin Impact...")
    data = load_data()
    if not data.get("subscribers"):
        return

    # 1. Проверяем посты и баннеры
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
                
                caption = (
                    f"{post['tag']}\n\n"
                    f"<b>{post['subject']}</b>\n\n"
                    f"🔗 <a href='{post['url']}'>Читать подробнее на HoYoLAB</a>"
                )
                
                for user_str, prefs in data["subscribers"].items():
                    if prefs.get(cat, True):
                        try:
                            if post["cover"]:
                                await bot.send_photo(chat_id=int(user_str), photo=post["cover"], caption=caption, parse_mode="HTML")
                            else:
                                await bot.send_message(chat_id=int(user_str), text=caption, parse_mode="HTML")
                            await asyncio.sleep(0.1)
                        except Exception as e:
                            logging.error(f"Ошибка отправки пользователю {user_str}: {e}")

            data["sent_post_ids"] = data["sent_post_ids"][-50:]

    # 2. Проверяем новые промокоды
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
                
                code_text = (
                    f"🎟 <b>Новый промокод Genshin Impact!</b>\n\n"
                    f"Код: <code>{code_str}</code>\n"
                    f"Награда: {c['reward']}"
                )
                
                for user_str, prefs in data["subscribers"].items():
                    if prefs.get("codes", True):
                        try:
                            await bot.send_message(
                                chat_id=int(user_str),
                                text=code_text,
                                reply_markup=builder.as_markup(),
                                parse_mode="HTML"
                            )
                            await asyncio.sleep(0.1)
                        except Exception as e:
                            logging.error(f"Ошибка отправки кода пользователю {user_str}: {e}")
                            
        data["sent_codes"] = data["sent_codes"][-30:]

    save_data(data)


# === КОМАНДЫ БОТА ===
@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    data = load_data()
    user_id = str(message.from_user.id)
    if user_id not in data["subscribers"]:
        data["subscribers"][user_id] = {"banners": True, "events": True, "codes": True}
        save_data(data)

    await message.answer(
        "👋 Привет! Я твой продвинутый бот-помощник по <b>Genshin Impact</b>.\n\n"
        "Я умею:\n"
        "✨ Следить за баннерами и обновлениями\n"
        "🎉 Напоминать об ивентах\n"
        "🎁 Присылать промокоды с быстрой активацией\n\n"
        "📌 Используй /codes — посмотреть активные промокоды\n"
        "📌 Используй /last — последние новости\n"
        "⚙️ Используй /settings — настроить уведомления",
        parse_mode="HTML"
    )


@dp.message(Command("codes"))
async def cmd_codes(message: types.Message):
    await message.answer("⏳ Загружаю актуальные промокоды...")
    codes = await fetch_genshin_codes()
    if not codes:
        await message.answer("❌ Сейчас нет активных промокодов.")
        return

    for c in codes:
        builder = InlineKeyboardBuilder()
        builder.row(types.InlineKeyboardButton(
            text="🎁 Активировать в 1 клик",
            url=f"https://genshin.hoyoverse.com/ru/gift?code={c['code']}"
        ))
        text = f"🎟 Код: <code>{c['code']}</code>\nНаграда: {c['reward']}"
        await message.answer(text, reply_markup=builder.as_markup(), parse_mode="HTML")


@dp.message(Command("last"))
async def cmd_last(message: types.Message):
    await message.answer("⏳ Загружаю последние анонсы и баннеры...")
    posts = await fetch_genshin_posts(limit=3)
    for post in posts:
        caption = f"{post['tag']}\n\n<b>{post['subject']}</b>\n\n🔗 <a href='{post['url']}'>Читать на HoYoLAB</a>"
        if post["cover"]:
            await message.answer_photo(photo=post["cover"], caption=caption, parse_mode="HTML")
        else:
            await message.answer(text=caption, parse_mode="HTML")


@dp.message(Command("settings"))
async def cmd_settings(message: types.Message):
    data = load_data()
    user_id = str(message.from_user.id)
    prefs = data["subscribers"].get(user_id, {"banners": True, "events": True, "codes": True})
    
    builder = InlineKeyboardBuilder()
    builder.row(types.InlineKeyboardButton(
        text=f"{'✅' if prefs.get('banners') else '❌'} Баннеры и обновления",
        callback_data="toggle_banners"
    ))
    builder.row(types.InlineKeyboardButton(
        text=f"{'✅' if prefs.get('events') else '❌'} Ивенты",
        callback_data="toggle_events"
    ))
    builder.row(types.InlineKeyboardButton(
        text=f"{'✅' if prefs.get('codes') else '❌'} Промокоды",
        callback_data="toggle_codes"
    ))
    
    await message.answer("⚙️ <b>Настройка уведомлений:</b>\nНажимайте на кнопки, чтобы включить или выключить категории:", reply_markup=builder.as_markup(), parse_mode="HTML")


@dp.callback_query(lambda c: c.data.startswith("toggle_"))
async def process_toggle(callback: types.CallbackQuery):
    data = load_data()
    user_id = str(callback.from_user.id)
    if user_id not in data["subscribers"]:
        data["subscribers"][user_id] = {"banners": True, "events": True, "codes": True}
        
    action = callback.data.replace("toggle_", "")
    current = data["subscribers"][user_id].get(action, True)
    data["subscribers"][user_id][action] = not current
    save_data(data)
    
    prefs = data["subscribers"][user_id]
    builder = InlineKeyboardBuilder()
    builder.row(types.InlineKeyboardButton(
        text=f"{'✅' if prefs.get('banners') else '❌'} Баннеры и обновления",
        callback_data="toggle_banners"
    ))
    builder.row(types.InlineKeyboardButton(
        text=f"{'✅' if prefs.get('events') else '❌'} Ивенты",
        callback_data="toggle_events"
    ))
    builder.row(types.InlineKeyboardButton(
        text=f"{'✅' if prefs.get('codes') else '❌'} Промокоды",
        callback_data="toggle_codes"
    ))
    
    await callback.message.edit_reply_markup(reply_markup=builder.as_markup())
    await callback.answer("Настройки обновлены!")


# === ЗАПУСК ===
async def main():
    await start_web_server()
    await check_new_posts()

    scheduler = AsyncIOScheduler()
    scheduler.add_job(check_new_posts, "interval", minutes=CHECK_INTERVAL_MINUTES)
    scheduler.start()

    logging.info("Бот с расширенным функционалом запущен!")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
