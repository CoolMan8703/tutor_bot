import asyncio
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")

# Глобальный экземпляр бота и его event loop.
# Бот работает в отдельном потоке, поэтому сообщения из сервера (API)
# нужно отправлять через его собственный loop — иначе они не уходят.
bot = None
bot_loop = None


async def _send(chat_id: int, text: str, reply_markup=None):
    await bot.send_message(
        chat_id, text,
        parse_mode="HTML",
        reply_markup=reply_markup,
        disable_web_page_preview=True,
    )


async def notify(chat_id: int, text: str, reply_markup=None) -> bool:
    """Безопасно отправляет сообщение из любой части программы"""
    if bot is None or bot_loop is None:
        print("⚠️ Бот ещё не запущен, сообщение не отправлено")
        return False
    try:
        if asyncio.get_running_loop() is bot_loop:
            await _send(chat_id, text, reply_markup)
        else:
            future = asyncio.run_coroutine_threadsafe(_send(chat_id, text, reply_markup), bot_loop)
            await asyncio.wait_for(asyncio.wrap_future(future), timeout=30)
        return True
    except Exception as e:
        print(f"⚠️ Не удалось отправить сообщение {chat_id}: {e}")
        return False


async def main():
    """Запуск только бота (без API), для локальной проверки"""
    global bot, bot_loop
    from aiogram import Bot, Dispatcher
    from database import init_db
    from bot.handlers import admin, client

    await init_db()
    print("✅ База данных инициализирована")
    bot = Bot(token=BOT_TOKEN)
    bot_loop = asyncio.get_running_loop()
    dp = Dispatcher()
    dp.include_router(admin.router)
    dp.include_router(client.router)
    print("🤖 Бот запущен...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    if not BOT_TOKEN or "YOUR_BOT_TOKEN" in BOT_TOKEN:
        print("❌ Укажите BOT_TOKEN в файле .env!")
        sys.exit(1)
    asyncio.run(main())
