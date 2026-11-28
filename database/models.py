from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy import Column, Integer, String, DateTime, Boolean, Text, UniqueConstraint
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import os

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+aiosqlite:////app/data/tutor_bot.db")

engine = create_async_engine(DATABASE_URL, echo=False)
AsyncSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


# ─── Время ────────────────────────────────────────────────────────────────────
# Время уроков хранится так, как его вводит учитель (по местному времени).
# Поэтому и «сейчас» нужно считать по местному времени, а не по UTC сервера.
TIMEZONE = os.getenv("TIMEZONE", "Europe/Kyiv")
try:
    _TZ = ZoneInfo(TIMEZONE)
except Exception:
    print(f"⚠️ Неизвестный часовой пояс '{TIMEZONE}', используется Europe/Kyiv")
    _TZ = ZoneInfo("Europe/Kyiv")


def now_local() -> datetime:
    """Текущее местное время без информации о поясе (как хранятся уроки)"""
    return datetime.now(_TZ).replace(tzinfo=None)


LATE_CANCEL_HOURS = 12      # меньше этого — поздняя отмена
LESSON_MINUTES = 50         # длительность урока
ARCHIVE_DAYS = 30           # сколько дней хранится архив


# ─── Статусы бронирования ─────────────────────────────────────────────────────
STATUS_PENDING = "pending"                    # 🟡 ждёт подтверждения учителем
STATUS_APPROVED = "approved"                  # 🟢 подтверждено
STATUS_CANCEL_REQUESTED = "cancel_requested"  # 🟠 ученик просит отменить
STATUS_CANCELLED = "cancelled"                # 🔴 отменено
STATUS_REJECTED = "rejected"                  # 🔴 учитель отклонил заявку

ACTIVE_STATUSES = (STATUS_PENDING, STATUS_APPROVED, STATUS_CANCEL_REQUESTED)

STATUS_LABELS = {
    STATUS_PENDING: "🟡 Ожидает подтверждения",
    STATUS_APPROVED: "🟢 Подтверждено",
    STATUS_CANCEL_REQUESTED: "🟠 Ожидает отмены",
    STATUS_CANCELLED: "🔴 Отменено",
    STATUS_REJECTED: "🔴 Отменено",
}


class Base(DeclarativeBase):
    pass


class AvailableSlot(Base):
    __tablename__ = "available_slots"
    id = Column(Integer, primary_key=True, index=True)
    slot_datetime = Column(DateTime, nullable=False, unique=True)
    is_booked = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class Booking(Base):
    __tablename__ = "bookings"
    id = Column(Integer, primary_key=True, index=True)
    slot_id = Column(Integer, nullable=False)
    slot_datetime = Column(DateTime, nullable=False)
    student_telegram_id = Column(Integer, nullable=False)
    student_username = Column(String, nullable=True)
    student_name = Column(String, nullable=True)
    status = Column(String, default=STATUS_PENDING)  # см. статусы выше
    created_at = Column(DateTime, default=datetime.utcnow)


class PaymentLink(Base):
    __tablename__ = "payment_links"
    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, nullable=False)
    url = Column(Text, nullable=False)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class AdminSession(Base):
    __tablename__ = "admin_sessions"
    id = Column(Integer, primary_key=True, index=True)
    telegram_id = Column(Integer, nullable=False, unique=True)
    is_authenticated = Column(Boolean, default=False)
    login_step = Column(String, default="none")


class StudentNotice(Base):
    """Какие одноразовые сообщения ученик уже видел (новая таблица, создаётся сама)"""
    __tablename__ = "student_notices"
    __table_args__ = (UniqueConstraint("telegram_id", "notice_key"),)
    id = Column(Integer, primary_key=True, index=True)
    telegram_id = Column(Integer, nullable=False, index=True)
    notice_key = Column(String, nullable=False)
    seen_at = Column(DateTime, default=datetime.utcnow)


def student_label(username, name) -> str:
    if username:
        return f"@{username}"
    if name:
        return name
    return "Неизвестно"


def fmt_dt(dt: datetime) -> str:
    return dt.strftime("%d.%m.%Y в %H:%M")


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_db():
    async with AsyncSessionLocal() as session:
        yield session
