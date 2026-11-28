import os
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery
from sqlalchemy import select
from database import AsyncSessionLocal, Booking, PaymentLink, now_local, fmt_dt, STATUS_LABELS
from bot.keyboards.client_kb import client_main_menu
from datetime import timedelta

router = Router()

ADMIN_TELEGRAM_ID = int(os.getenv("ADMIN_TELEGRAM_ID", "0"))


RULES_TEXT = (
    "📜 <b>Правила бронювання занять</b>\n\n"
    "💳 <b>Передоплата</b>\n"
    "Заняття оплачується до того, як викладач підтвердить бронювання. "
    "Оплата проводиться поза ботом.\n\n"
    "✅ <b>Підтвердження</b>\n"
    "Надіслана заявка ще не означає, що заняття заброньоване остаточно. "
    "Бронювання діє після підтвердження викладачем — про це вам прийде повідомлення в боті.\n\n"
    "⏱ <b>Тривалість</b>\n"
    "Одне заняття триває 50 хвилин.\n\n"
    "🔄 <b>Скасування за 12 годин і раніше</b>\n"
    "Оплату можна повернути або зберегти для наступного заняття.\n\n"
    "⚠️ <b>Пізнє скасування (менше ніж за 12 годин)</b>\n"
    "За загальним правилом оплата не повертається. Ви можете надіслати запит "
    "на скасування — викладач розгляне його індивідуально.\n\n"
    "🕐 <b>Зміна часу</b>\n"
    "У разі пізнього скасування можна попросити перенести заняття на 30 або 60 хвилин "
    "раніше чи пізніше. Це можливо лише за погодженням з викладачем і за наявності вільного часу."
)


async def send_client_menu(message: Message):
    await message.answer(
        "👋 <b>Привет!</b>\n\nЯ помогу вам записаться на урок. Выберите действие:",
        reply_markup=client_main_menu(),
        parse_mode="HTML"
    )


@router.callback_query(F.data == "client_my_lessons")
async def client_my_lessons(callback: CallbackQuery):
    now = now_local()
    week_ago = now - timedelta(weeks=1)
    week_ahead = now + timedelta(weeks=1)

    async with AsyncSessionLocal() as db:
        bookings = (await db.execute(
            select(Booking).where(
                Booking.student_telegram_id == callback.from_user.id,
                Booking.slot_datetime >= week_ago,
                Booking.slot_datetime <= week_ahead,
            ).order_by(Booking.slot_datetime)
        )).scalars().all()

    if not bookings:
        await callback.message.answer(
            "📋 <b>Ваши уроки за ±1 неделю</b>\n\nУ вас нет записей на эту неделю.",
            parse_mode="HTML", reply_markup=client_main_menu()
        )
    else:
        text = "📋 <b>Ваши уроки за ±1 неделю:</b>\n\n"
        for b in bookings:
            label = STATUS_LABELS.get(b.status, b.status)
            text += f"<b>{fmt_dt(b.slot_datetime)}</b>\n{label}\n\n"
        text += "<i>Отменить урок можно в календаре: «📅 Выбрать дату и время урока» → «Мои записи».</i>"
        await callback.message.answer(text, parse_mode="HTML", reply_markup=client_main_menu())
    await callback.answer()


@router.callback_query(F.data == "client_payment")
async def client_payment(callback: CallbackQuery):
    async with AsyncSessionLocal() as db:
        links = (await db.execute(
            select(PaymentLink).where(PaymentLink.is_active == True)
        )).scalars().all()

    if not links:
        await callback.message.answer(
            "💳 Ссылки на оплату пока не добавлены.\nСвяжитесь с учителем напрямую.",
            reply_markup=client_main_menu()
        )
    else:
        text = "💳 <b>Способы оплаты:</b>\n\n"
        for link in links:
            text += f"• <a href='{link.url}'>{link.title}</a>\n"
        text += "\n⚠️ <b>Важно:</b> при оплате обязательно укажите в примечании к платежу, за какие даты урока вы платите."
        await callback.message.answer(text, parse_mode="HTML", reply_markup=client_main_menu())
    await callback.answer()


@router.callback_query(F.data == "client_rules")
async def client_rules(callback: CallbackQuery):
    await callback.message.answer(RULES_TEXT, parse_mode="HTML", reply_markup=client_main_menu())
    await callback.answer()
