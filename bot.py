import asyncio
import json
import logging
import os
import aiohttp
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# === НАСТРОЙКИ ===
TOKEN = "9045587501:AAG-QBtKZC1rC8h0deIakwVHe6Bwstqik2g"
DATA_FILE = "data.json"
CHECK_INTERVAL_MINUTES = 30  # Как часто проверять новости (в минутах)

# Настройка логов, чтобы видеть в терминале, что происходит
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

bot = Bot(token=TOKEN)
dp = Dispatcher()


# === РАБОТА С СОХРАНЕНИЕМ ДАННЫХ ===
def load_data():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"subscribers": [], "sent_post_ids": []}


def save_data(data):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)


# === ПОЛУЧЕНИЕ НОВОСТЕЙ И БАННЕРОВ С HOYOLAB (RU) ===
async def fetch_genshin_posts(limit=5):
    """
    Запрашивает последние посты из официального раздела Genshin Impact на HoYoLAB.
    type=1 — Анонсы (обновления, баннеры), type=2 — События (ивенты).
    """
    posts_result = []
    headers = {
        "x-rpc-language": "ru-ru",
        "x-rpc-client_type": "4",
        "User-Agent": "Mozilla/5.0"
    }
    
    # Проверяем оба раздела: анонсы/баннеры (type=1) и ивенты (type=2)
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
                            # Берем обложку поста, если она есть
                            cover = post.get("cover") or (post.get("images")[0] if post.get("images") else None)
                            link = f"https://www.hoyolab.com/article/{post_id}"
                            
                            # Определяем метку категории по ключевым словам
                            tag = "📢 Новость"
                            low_subj = subject.lower()
                            if "молитв" in low_subj or "баннер" in low_subj or "воплощение божества" in low_subj:
                                tag = "✨ Баннер (Молитва)"
                            elif "событи" in low_subj or "ивент" in low_subj:
                                tag = "🎉 Ивент"
                            elif "обновлен" in low_subj or "верси" in low_subj or "техническ" in low_subj:
                                tag = "🛠 Обновление"

                            posts_result.append({
                                "id": post_id,
                                "tag": tag,
                                "subject": subject,
                                "cover": cover,
                                "url": link,
                                "created_at": post.get("created_at", 0)
                            })
        except Exception as e:
            logging.error(f"Ошибка при запросе к HoYoLAB (type={post_type}): {e}")

    # Сортируем по дате публикации (от новых к старым) и убираем дубликаты
    unique_posts = {p["id"]: p for p in posts_result}.values()
    sorted_posts = sorted(unique_posts, key=lambda x: x["created_at"], reverse=True)
    return sorted_posts[:limit]


# === ОТПРАВКА ПОСТА ПОЛЬЗОВАТЕЛЮ ===
async def send_post_to_user(chat_id: int, post: dict):
    caption = (
        f"{post['tag']}\n\n"
        f"<b>{post['subject']}</b>\n\n"
        f"🔗 <a href='{post['url']}'>Читать подробнее на HoYoLAB</a>"
    )
    try:
        if post["cover"]:
            await bot.send_photo(chat_id=chat_id, photo=post["cover"], caption=caption, parse_mode="HTML")
        else:
            await bot.send_message(chat_id=chat_id, text=caption, parse_mode="HTML")
    except Exception as e:
        logging.error(f"Не удалось отправить сообщение {chat_id}: {e}")


# === ФОНОВАЯ ПРОВЕРКА ОБНОВЛЕНИЙ ===
async def check_new_posts():
    logging.info("Проверяю новые посты Genshin Impact...")
    data = load_data()
    posts = await fetch_genshin_posts(limit=5)
    
    if not posts:
        return

    # Если это самый первый запуск — просто запоминаем текущие посты, чтобы не заспамить
    if not data["sent_post_ids"]:
        data["sent_post_ids"] = [p["id"] for p in posts]
        save_data(data)
        logging.info("Первичная база постов сохранена.")
        return

    # Ищем посты, которых еще нет в базе
    new_posts = [p for p in posts if p["id"] not in data["sent_post_ids"]]
    
    for post in reversed(new_posts):  # Отправляем в хронологическом порядке
        data["sent_post_ids"].append(post["id"])
        for user_id in data["subscribers"]:
            await send_post_to_user(user_id, post)
            await asyncio.sleep(0.1)  # Небольшая пауза от лимитов Telegram

    # Храним в памяти только последние 50 ID, чтобы файл не разрастался
    data["sent_post_ids"] = data["sent_post_ids"][-50:]
    save_data(data)


# === КОМАНДЫ БОТА ===
@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    data = load_data()
    user_id = message.from_user.id
    if user_id not in data["subscribers"]:
        data["subscribers"].append(user_id)
        save_data(data)
    
    await message.answer(
        "👋 Привет! Я отслеживаю новые <b>баннеры, ивенты и обновления Genshin Impact</b>.\n\n"
        "✅ Вы успешно подписаны на автоматические уведомления!\n"
        "📌 Используйте команду /last, чтобы посмотреть 3 последние новости прямо сейчас.",
        parse_mode="HTML"
    )


@dp.message(Command("last"))
async def cmd_last(message: types.Message):
    await message.answer("⏳ Загружаю последние анонсы и баннеры с HoYoLAB...")
    posts = await fetch_genshin_posts(limit=3)
    if not posts:
        await message.answer("❌ Не удалось получить данные с сервера HoYoLAB. Попробуйте позже.")
        return
    
    for post in posts:
        await send_post_to_user(message.chat.id, post)


# === ЗАПУСК ===
async def main():
    # Сразу при старте сохраняем/проверяем актуальные посты
    await check_new_posts()
    
    scheduler = AsyncIOScheduler()
    scheduler.add_job(check_new_posts, "interval", minutes=CHECK_INTERVAL_MINUTES)
    scheduler.start()
    
    logging.info("Бот запущен и готов к работе!")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())