import os
import sys
import asyncio
import threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv
load_dotenv()

from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select, delete
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel
from datetime import datetime, timedelta
from typing import Optional

from database import (
    init_db, get_db, AsyncSessionLocal, AvailableSlot, Booking, PaymentLink, StudentNotice,
    now_local, student_label, fmt_dt, LATE_CANCEL_HOURS, LESSON_MINUTES, ARCHIVE_DAYS,
    STATUS_PENDING, STATUS_APPROVED, STATUS_CANCEL_REQUESTED, STATUS_CANCELLED,
    STATUS_REJECTED, ACTIVE_STATUSES, STATUS_LABELS,
)

app = FastAPI(title="Tutor Bot API", version="3.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIR = os.path.join(os.path.dirname(BASE_DIR), "frontend")
STATIC_DIR = os.path.join(FRONTEND_DIR, "static")

# Создаём папки если не существуют
os.makedirs(STATIC_DIR, exist_ok=True)
os.makedirs(os.path.join(STATIC_DIR, "css"), exist_ok=True)
os.makedirs(os.path.join(STATIC_DIR, "js"), exist_ok=True)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
templates = Jinja2Templates(directory=os.path.join(FRONTEND_DIR, "templates"))

API_SECRET_KEY = os.getenv("API_SECRET_KEY", "supersecretkey")
API_BASE_URL = os.getenv("API_BASE_URL", "http://localhost:8000")


ADMIN_TELEGRAM_ID = int(os.getenv("ADMIN_TELEGRAM_ID", "0"))

# Одноразовые сообщения, которые ученик может отметить как прочитанные
KNOWN_NOTICES = {"prepay_info"}


@app.on_event("startup")
async def startup():
    await init_db()
    bot_token = os.getenv("BOT_TOKEN", "")
    if bot_token and "YOUR_BOT_TOKEN" not in bot_token:
        thread = threading.Thread(target=run_bot_thread, daemon=True)
        thread.start()
        print("🤖 Бот запущен в фоновом потоке")
    asyncio.create_task(background_scheduler())
    print("✅ API сервер запущен")


def run_bot_thread():
    """Запускает бота в отдельном потоке с собственным event loop"""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    async def start_bot_no_signals():
        from aiogram import Bot, Dispatcher
        from bot.handlers import admin, client as client_handler
        import bot.main as bot_module

        bot = Bot(token=os.getenv("BOT_TOKEN"))
        # Запоминаем бота и его loop — через них сервер отправляет уведомления
        bot_module.bot = bot
        bot_module.bot_loop = asyncio.get_running_loop()

        dp = Dispatcher()
        dp.include_router(admin.router)
        dp.include_router(client_handler.router)

        # start_polling без signal handlers — важно для работы в потоке
        await dp.start_polling(bot, handle_signals=False)

    loop.run_until_complete(start_bot_no_signals())


async def notify(chat_id: int, text: str, reply_markup=None) -> bool:
    import bot.main as bot_module
    return await bot_module.notify(chat_id, text, reply_markup)


async def background_scheduler():
    """Фоновые задачи (проверка раз в минуту)"""
    last_reminder_block = -1
    last_cleanup_hour = None

    while True:
        await asyncio.sleep(60)
        now = now_local()

        try:
            # ── 1. Убираем свободные слоты, до которых осталось меньше 12 часов ──
            cutoff = now + timedelta(hours=LATE_CANCEL_HOURS)
            async with AsyncSessionLocal() as db:
                expired_slots = (await db.execute(
                    select(AvailableSlot).where(
                        AvailableSlot.is_booked == False,
                        AvailableSlot.slot_datetime <= cutoff,
                        AvailableSlot.slot_datetime > now
                    )
                )).scalars().all()
                for slot in expired_slots:
                    await db.delete(slot)
                if expired_slots:
                    await db.commit()
                    print(f"🗑 Удалено {len(expired_slots)} незабронированных слотов (менее 12ч до начала)")

            # ── 2. Раз в час: стираем архив старше 30 дней (слоты + бронирования) ──
            hour_key = now.strftime("%Y-%m-%d %H")
            if hour_key != last_cleanup_hour:
                last_cleanup_hour = hour_key
                border = now - timedelta(days=ARCHIVE_DAYS)
                async with AsyncSessionLocal() as db:
                    old_slots = await db.execute(delete(AvailableSlot).where(AvailableSlot.slot_datetime < border))
                    old_bookings = await db.execute(delete(Booking).where(Booking.slot_datetime < border))
                    await db.commit()
                    if old_slots.rowcount or old_bookings.rowcount:
                        print(f"🧹 Архив очищен: слотов {old_slots.rowcount}, бронирований {old_bookings.rowcount}")

            # ── 3. Раз в 4 часа: напоминание учителю о неподтверждённых заявках ──
            current_block = now.hour // 4
            if current_block != last_reminder_block:
                last_reminder_block = current_block
                async with AsyncSessionLocal() as db:
                    pending = (await db.execute(
                        select(Booking).where(Booking.status == STATUS_PENDING)
                    )).scalars().all()
                if pending:
                    await notify(
                        ADMIN_TELEGRAM_ID,
                        f"🔔 <b>Напоминание!</b>\n\n"
                        f"У вас {len(pending)} заявок, ожидающих подтверждения.\n"
                        f"Нажмите «📋 Ожидающие подтверждения» в меню бота."
                    )

        except Exception as e:
            print(f"Ошибка планировщика: {e}")


# ─── Модели запросов ──────────────────────────────────────────────────────────

class AddSlotRequest(BaseModel):
    datetime_str: str
    secret: str

class BookSlotRequest(BaseModel):
    slot_id: int
    student_telegram_id: int
    student_username: Optional[str] = None
    student_name: Optional[str] = None

class NoticeSeenRequest(BaseModel):
    telegram_id: int
    key: str


# ─── Страницы календарей ──────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def root():
    return "<h2>Tutor Bot API работает ✅</h2>"

@app.get("/calendar/admin", response_class=HTMLResponse)
async def admin_calendar(request: Request):
    return templates.TemplateResponse("admin_calendar.html", {
        "request": request,
        "api_url": API_BASE_URL,
        "secret": API_SECRET_KEY
    })

@app.get("/calendar/client", response_class=HTMLResponse)
async def client_calendar(request: Request):
    return templates.TemplateResponse("client_calendar.html", {
        "request": request,
        "api_url": API_BASE_URL
    })


# ─── API: Слоты ───────────────────────────────────────────────────────────────

@app.get("/api/slots")
async def get_slots(db: AsyncSession = Depends(get_db)):
    """Будущие слоты для календаря ученика"""
    now = now_local()
    result = await db.execute(
        select(AvailableSlot)
        .where(AvailableSlot.slot_datetime >= now)
        .order_by(AvailableSlot.slot_datetime)
    )
    return [{"id": s.id, "datetime": s.slot_datetime.isoformat(), "is_booked": s.is_booked}
            for s in result.scalars().all()]


@app.get("/api/slots/all")
async def get_all_slots(db: AsyncSession = Depends(get_db)):
    """Все слоты для учителя, разделённые на категории:
    available — будущие свободные, booked — будущие занятые, archive — прошедшие"""
    now = now_local()
    since = now - timedelta(days=ARCHIVE_DAYS)
    slots = (await db.execute(
        select(AvailableSlot)
        .where(AvailableSlot.slot_datetime >= since)
        .order_by(AvailableSlot.slot_datetime)
    )).scalars().all()

    # Активная бронь на каждый слот (отменённые и отклонённые не учитываем)
    bookings = (await db.execute(
        select(Booking).where(Booking.status.in_(ACTIVE_STATUSES))
    )).scalars().all()
    bookings_by_slot = {b.slot_id: b for b in bookings}

    lesson = timedelta(minutes=LESSON_MINUTES)
    response = []
    for s in slots:
        if s.slot_datetime + lesson <= now:
            category = "archive"
        elif s.is_booked:
            category = "booked"
        else:
            category = "available"
        item = {
            "id": s.id,
            "datetime": s.slot_datetime.isoformat(),
            "is_booked": s.is_booked,
            "category": category,
        }
        booking = bookings_by_slot.get(s.id)
        if s.is_booked and booking:
            item["student"] = student_label(booking.student_username, booking.student_name)
            item["booking_status"] = booking.status
        response.append(item)
    return response


@app.post("/api/slots/add")
async def add_slot(req: AddSlotRequest, db: AsyncSession = Depends(get_db)):
    if req.secret != API_SECRET_KEY:
        raise HTTPException(status_code=403, detail="Неверный ключ доступа")
    try:
        dt = datetime.fromisoformat(req.datetime_str)
    except ValueError:
        raise HTTPException(status_code=400, detail="Неверный формат даты")
    if dt < now_local():
        raise HTTPException(status_code=400, detail="Нельзя добавить прошедшее время")
    existing = (await db.execute(select(AvailableSlot).where(AvailableSlot.slot_datetime == dt))).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=409, detail="Этот слот уже существует")
    slot = AvailableSlot(slot_datetime=dt)
    db.add(slot)
    await db.commit()
    await db.refresh(slot)
    return {"id": slot.id, "datetime": slot.slot_datetime.isoformat(), "is_booked": False}


@app.delete("/api/slots/{slot_id}")
async def delete_slot(slot_id: int, secret: str, db: AsyncSession = Depends(get_db)):
    if secret != API_SECRET_KEY:
        raise HTTPException(status_code=403, detail="Неверный ключ доступа")
    slot = (await db.execute(select(AvailableSlot).where(AvailableSlot.id == slot_id))).scalar_one_or_none()
    if not slot:
        raise HTTPException(status_code=404, detail="Слот не найден")
    if slot.is_booked:
        raise HTTPException(status_code=400, detail="Нельзя удалить забронированный слот")
    await db.delete(slot)
    await db.commit()
    return {"status": "deleted"}


# ─── API: Бронирования ────────────────────────────────────────────────────────

@app.post("/api/book")
async def book_slot(req: BookSlotRequest, db: AsyncSession = Depends(get_db)):
    slot = (await db.execute(select(AvailableSlot).where(AvailableSlot.id == req.slot_id))).scalar_one_or_none()
    if not slot:
        raise HTTPException(status_code=404, detail="Слот не найден")
    if slot.is_booked:
        raise HTTPException(status_code=409, detail="Слот уже занят")
    if slot.slot_datetime < now_local():
        raise HTTPException(status_code=400, detail="Нельзя записаться на прошедшее время")

    slot.is_booked = True
    booking = Booking(
        slot_id=slot.id,
        slot_datetime=slot.slot_datetime,
        student_telegram_id=req.student_telegram_id,
        student_username=req.student_username,
        student_name=req.student_name,
        status=STATUS_PENDING
    )
    db.add(booking)
    await db.commit()
    await db.refresh(booking)

    asyncio.create_task(notify_teacher_new_booking(booking.id))
    return {"booking_id": booking.id, "status": STATUS_PENDING, "message": "Заявка создана. Ожидайте подтверждения."}


async def notify_teacher_new_booking(booking_id: int):
    async with AsyncSessionLocal() as db:
        booking = (await db.execute(select(Booking).where(Booking.id == booking_id))).scalar_one_or_none()
    if not booking:
        return
    from bot.keyboards.admin_kb import booking_approval_kb
    await notify(
        ADMIN_TELEGRAM_ID,
        f"🔔 <b>Новая заявка на урок!</b>\n\n"
        f"👤 Ученик: {student_label(booking.student_username, booking.student_name)}\n"
        f"📅 Дата: <b>{fmt_dt(booking.slot_datetime)}</b>\n"
        f"🆔 Заявка: #{booking.id}",
        reply_markup=booking_approval_kb(booking.id)
    )


@app.api_route("/api/bookings/{booking_id}/cancel", methods=["POST", "DELETE"])
async def cancel_booking(booking_id: int, student_telegram_id: int, db: AsyncSession = Depends(get_db)):
    """Отмена урока учеником.
    - Заявка ещё не подтверждена → отменяется сразу, учитель получает уведомление.
    - Урок подтверждён → создаётся запрос на отмену, решение принимает учитель."""
    booking = (await db.execute(
        select(Booking).where(
            Booking.id == booking_id,
            Booking.student_telegram_id == student_telegram_id
        )
    )).scalar_one_or_none()

    if not booking:
        raise HTTPException(status_code=404, detail="Бронирование не найдено")
    if booking.status == STATUS_CANCEL_REQUESTED:
        raise HTTPException(status_code=400, detail="Запрос на отмену уже отправлен учителю")
    if booking.status not in (STATUS_PENDING, STATUS_APPROVED):
        raise HTTPException(status_code=400, detail="Это бронирование уже отменено")

    now = now_local()
    if booking.slot_datetime <= now:
        raise HTTPException(status_code=400, detail="Урок уже начался")

    if booking.status == STATUS_PENDING:
        booking.status = STATUS_CANCELLED
        slot = (await db.execute(select(AvailableSlot).where(AvailableSlot.id == booking.slot_id))).scalar_one_or_none()
        if slot:
            slot.is_booked = False
        await db.commit()
        asyncio.create_task(notify_teacher_pending_cancelled(booking.id))
        return {"status": STATUS_CANCELLED, "message": "Заявка отменена"}

    # Подтверждённый урок — только через запрос учителю
    late = booking.slot_datetime - now < timedelta(hours=LATE_CANCEL_HOURS)
    booking.status = STATUS_CANCEL_REQUESTED
    await db.commit()
    asyncio.create_task(notify_teacher_cancel_request(booking.id, late))
    return {"status": STATUS_CANCEL_REQUESTED, "message": "Запрос на отмену отправлен учителю"}


async def notify_teacher_pending_cancelled(booking_id: int):
    async with AsyncSessionLocal() as db:
        booking = (await db.execute(select(Booking).where(Booking.id == booking_id))).scalar_one_or_none()
    if not booking:
        return
    await notify(
        ADMIN_TELEGRAM_ID,
        f"ℹ️ <b>Ученик отменил заявку</b>\n\n"
        f"👤 Ученик: {student_label(booking.student_username, booking.student_name)}\n"
        f"📅 Дата: <b>{fmt_dt(booking.slot_datetime)}</b>\n\n"
        f"Заявка ещё не была подтверждена, слот снова свободен."
    )


async def notify_teacher_cancel_request(booking_id: int, late: bool):
    async with AsyncSessionLocal() as db:
        booking = (await db.execute(select(Booking).where(Booking.id == booking_id))).scalar_one_or_none()
    if not booking:
        return
    from bot.keyboards.admin_kb import cancel_request_kb
    late_note = "\n⚠️ <b>Поздняя отмена</b> — до урока меньше 12 часов." if late else ""
    await notify(
        ADMIN_TELEGRAM_ID,
        f"🟠 <b>Запрос на отмену урока</b>\n\n"
        f"👤 Ученик: {student_label(booking.student_username, booking.student_name)}\n"
        f"📅 Дата: <b>{fmt_dt(booking.slot_datetime)}</b>{late_note}",
        reply_markup=cancel_request_kb(booking.id)
    )


@app.get("/api/bookings/my/{telegram_id}")
async def get_my_bookings(telegram_id: int, db: AsyncSession = Depends(get_db)):
    """Будущие бронирования ученика для блока «Мои записи» в календаре"""
    now = now_local()
    bookings = (await db.execute(
        select(Booking).where(
            Booking.student_telegram_id == telegram_id,
            Booking.slot_datetime > now,
        ).order_by(Booking.slot_datetime)
    )).scalars().all()
    late_border = now + timedelta(hours=LATE_CANCEL_HOURS)
    return [
        {
            "id": b.id,
            "datetime": b.slot_datetime.isoformat(),
            "status": b.status,
            "status_label": STATUS_LABELS.get(b.status, b.status),
            "can_cancel": b.status in (STATUS_PENDING, STATUS_APPROVED),
            "late": b.status == STATUS_APPROVED and b.slot_datetime <= late_border,
        }
        for b in bookings
    ]


@app.get("/api/bookings/student/{telegram_id}")
async def get_student_bookings(telegram_id: int, db: AsyncSession = Depends(get_db)):
    now = now_local()
    result = await db.execute(
        select(Booking).where(
            Booking.student_telegram_id == telegram_id,
            Booking.slot_datetime >= now - timedelta(weeks=1),
            Booking.slot_datetime <= now + timedelta(weeks=1),
        ).order_by(Booking.slot_datetime)
    )
    return [{"id": b.id, "datetime": b.slot_datetime.isoformat(), "status": b.status}
            for b in result.scalars().all()]


# ─── API: Одноразовые сообщения ученику ───────────────────────────────────────

@app.get("/api/notices/{telegram_id}")
async def get_seen_notices(telegram_id: int, db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(
        select(StudentNotice.notice_key).where(StudentNotice.telegram_id == telegram_id)
    )).scalars().all()
    return {"seen": list(rows)}


@app.post("/api/notices/seen")
async def mark_notice_seen(req: NoticeSeenRequest, db: AsyncSession = Depends(get_db)):
    if req.key not in KNOWN_NOTICES:
        raise HTTPException(status_code=400, detail="Неизвестное сообщение")
    existing = (await db.execute(
        select(StudentNotice).where(
            StudentNotice.telegram_id == req.telegram_id,
            StudentNotice.notice_key == req.key
        )
    )).scalar_one_or_none()
    if not existing:
        db.add(StudentNotice(telegram_id=req.telegram_id, notice_key=req.key))
        await db.commit()
    return {"status": "ok"}


# ─── API: Ссылки на оплату ────────────────────────────────────────────────────

@app.get("/api/payment-links")
async def get_payment_links(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(PaymentLink).where(PaymentLink.is_active == True))
    return [{"id": l.id, "title": l.title, "url": l.url} for l in result.scalars().all()]


if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)
