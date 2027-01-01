import asyncio
import hashlib
import hmac
import json
import os
import random
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher
from aiogram.filters import Command, CommandStart
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup, WebAppInfo
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()
ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
TZ = ZoneInfo(os.getenv("APP_TIMEZONE", "Asia/Tashkent"))
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+asyncpg://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)
# Neon connection strings commonly include sslmode=require; asyncpg uses ssl=require.
DATABASE_URL = DATABASE_URL.replace("sslmode=require", "ssl=require")
if not DATABASE_URL:
    DATABASE_URL = "sqlite+aiosqlite:///./ballzone.db"

engine = create_async_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

class Base(DeclarativeBase):
    pass

class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    username: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    first_name: Mapped[str] = mapped_column(String(120), default="")
    points: Mapped[int] = mapped_column(Integer, default=0)
    spin_count: Mapped[int] = mapped_column(Integer, default=0)
    last_spin_date: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(TZ))

class Product(Base):
    __tablename__ = "products"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(160))
    price_uzs: Mapped[int] = mapped_column(Integer)
    points_price: Mapped[int] = mapped_column(Integer)
    stock: Mapped[int] = mapped_column(Integer, default=0)
    image_url: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)

class Order(Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    product_id: Mapped[int] = mapped_column(Integer, ForeignKey("products.id"))
    product_name: Mapped[str] = mapped_column(String(160))
    points_spent: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(TZ))

class SpinLog(Base):
    __tablename__ = "spin_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    reward: Mapped[int] = mapped_column(Integer)
    spin_number: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(TZ))

async def get_db():
    async with SessionLocal() as session:
        yield session

def verify_init_data(init_data: str) -> dict:
    if not BOT_TOKEN or not init_data:
        raise HTTPException(401, "Telegram tasdiqlash ma'lumoti topilmadi.")
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = pairs.pop("hash", None)
    if not received_hash:
        raise HTTPException(401, "Telegram imzosi topilmadi.")
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    calculated = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated, received_hash):
        raise HTTPException(403, "Telegram ma'lumoti tasdiqlanmadi.")
    auth_date = int(pairs.get("auth_date", "0"))
    if abs(time.time() - auth_date) > 86400:
        raise HTTPException(401, "Telegram sessiyasi eskirgan. Mini App'ni qayta oching.")
    try:
        return json.loads(pairs["user"])
    except Exception:
        raise HTTPException(401, "Foydalanuvchi ma'lumoti noto'g'ri.")

async def current_user(x_telegram_init_data: str = Header(default=""), db: AsyncSession = Depends(get_db)):
    tg = verify_init_data(x_telegram_init_data)
    uid = int(tg["id"])
    user = await db.get(User, uid)
    if user is None:
        user = User(id=uid, username=tg.get("username"), first_name=tg.get("first_name", ""))
        db.add(user)
        await db.commit()
        await db.refresh(user)
    else:
        user.username = tg.get("username")
        user.first_name = tg.get("first_name", user.first_name)
        await db.commit()
    return user

def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS

def product_json(p: Product):
    return {"id": p.id, "name": p.name, "price_uzs": p.price_uzs, "points_price": p.points_price, "stock": p.stock, "image_url": p.image_url}

class ProductInput(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    price_uzs: int = Field(gt=0)
    points_price: int = Field(gt=0)
    stock: int = Field(ge=0)
    image_url: str = ""

class BuyInput(BaseModel):
    product_id: int

async def bot_worker(bot: Bot):
    dp = Dispatcher()

    @dp.message(CommandStart())
    async def start(message: Message):
        if WEBAPP_URL:
            kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="🎡 BALLZONE'ni ochish", web_app=WebAppInfo(url=WEBAPP_URL))]], resize_keyboard=True)
            await message.answer("🎡 BALLZONE'ga xush kelibsiz! Har kuni aylaning, ball yig'ing va SHOP'dan mukofot tanlang.", reply_markup=kb)
        else:
            await message.answer("BALLZONE ishga tushdi. Admin WEBAPP_URL sozlamasiga Mini App manzilini kiritsin.")

    @dp.message(Command("addproduct"))
    async def add_product(message: Message):
        if not message.from_user or not is_admin(message.from_user.id):
            return await message.answer("Bu buyruq faqat admin uchun.")
        raw = message.text.partition(" ")[2]
        parts = [x.strip() for x in raw.split("|")]
        if len(parts) < 4:
            return await message.answer("Format: /addproduct Nomi|Narxi_so'm|Ball|Soni|Rasm_URL")
        try:
            name, price, points, stock = parts[:4]
            image_url = parts[4] if len(parts) > 4 else ""
            async with SessionLocal() as db:
                db.add(Product(name=name, price_uzs=int(price), points_price=int(points), stock=int(stock), image_url=image_url, active=True))
                await db.commit()
            await message.answer("✅ Mahsulot do'konga qo'shildi.")
        except Exception:
            await message.answer("Ma'lumot xato. Narx, ball va sonni butun son kiriting.")

    @dp.message(Command("orders"))
    async def orders(message: Message):
        if not message.from_user or not is_admin(message.from_user.id):
            return await message.answer("Bu buyruq faqat admin uchun.")
        async with SessionLocal() as db:
            rows = (await db.scalars(select(Order).order_by(Order.id.desc()).limit(15))).all()
        if not rows:
            return await message.answer("Hozircha buyurtmalar yo'q.")
        lines = [f"#{o.id} | {o.product_name} | user {o.user_id} | {o.points_spent} ball | {o.status}" for o in rows]
        await message.answer("\n".join(lines))

    @dp.message(Command("approve"))
    async def approve(message: Message):
        if not message.from_user or not is_admin(message.from_user.id):
            return await message.answer("Bu buyruq faqat admin uchun.")
        try:
            oid = int(message.text.split(maxsplit=1)[1])
            async with SessionLocal() as db:
                order = await db.get(Order, oid)
                if not order or order.status != "pending":
                    return await message.answer("Kutilayotgan buyurtma topilmadi.")
                order.status = "approved"
                await db.commit()
            await message.answer(f"✅ #{oid} buyurtma tasdiqlandi.")
        except Exception:
            await message.answer("Format: /approve ORDER_ID")

    @dp.message(Command("reject"))
    async def reject(message: Message):
        if not message.from_user or not is_admin(message.from_user.id):
            return await message.answer("Bu buyruq faqat admin uchun.")
        try:
            oid = int(message.text.split(maxsplit=1)[1])
            async with SessionLocal() as db:
                order = await db.get(Order, oid)
                if not order or order.status != "pending":
                    return await message.answer("Kutilayotgan buyurtma topilmadi.")
                user = await db.get(User, order.user_id)
                if user:
                    user.points += order.points_spent
                product = await db.get(Product, order.product_id)
                if product:
                    product.stock += 1
                order.status = "rejected"
                await db.commit()
            await message.answer(f"↩️ #{oid} rad etildi, ball qaytarildi.")
        except Exception:
            await message.answer("Format: /reject ORDER_ID")

    await dp.start_polling(bot)

@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    bot_task = None
    bot = None
    if BOT_TOKEN:
        bot = Bot(BOT_TOKEN)
        bot_task = asyncio.create_task(bot_worker(bot))
    yield
    if bot_task:
        bot_task.cancel()
        try:
            await bot_task
        except asyncio.CancelledError:
            pass
    if bot:
        await bot.session.close()
    await engine.dispose()

app = FastAPI(title="BALLZONE API", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="web"), name="static")

@app.get("/", response_class=HTMLResponse)
async def home():
    with open("web/index.html", encoding="utf-8") as f:
        return f.read()

@app.get("/health")
async def health():
    return {"status": "ok", "app": "BALLZONE"}

@app.get("/api/me")
async def me(user: User = Depends(current_user)):
    return {"id": user.id, "first_name": user.first_name, "username": user.username, "points": user.points, "spin_count": user.spin_count, "is_admin": is_admin(user.id), "last_spin_date": user.last_spin_date}

@app.post("/api/spin")
async def spin(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    today = datetime.now(TZ).date().isoformat()
    locked = await db.scalar(select(User).where(User.id == user.id).with_for_update())
    if locked.last_spin_date == today:
        raise HTTPException(409, "Bugungi aylantirishdan foydalanib bo'ldingiz.")
    spin_number = locked.spin_count + 1
    reward = 10 if spin_number % 5 == 0 else random.choices([1, 3, 6, 8, 10], weights=[55, 25, 12, 6, 2], k=1)[0]
    locked.points += reward
    locked.spin_count = spin_number
    locked.last_spin_date = today
    db.add(SpinLog(user_id=locked.id, reward=reward, spin_number=spin_number))
    await db.commit()
    return {"reward": reward, "points": locked.points, "spin_count": spin_number, "guaranteed": spin_number % 5 == 0}

@app.get("/api/products")
async def products(db: AsyncSession = Depends(get_db)):
    rows = (await db.scalars(select(Product).where(Product.active == True).order_by(Product.id.desc()))).all()
    return [product_json(p) for p in rows]

@app.post("/api/buy")
async def buy(payload: BuyInput, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    product = await db.scalar(select(Product).where(Product.id == payload.product_id).with_for_update())
    if not product or not product.active:
        raise HTTPException(404, "Mahsulot topilmadi.")
    if product.stock < 1:
        raise HTTPException(409, "Mahsulot qolmagan.")
    locked_user = await db.scalar(select(User).where(User.id == user.id).with_for_update())
    if locked_user.points < product.points_price:
        raise HTTPException(400, "Ball yetarli emas.")
    locked_user.points -= product.points_price
    product.stock -= 1
    order = Order(user_id=user.id, product_id=product.id, product_name=product.name, points_spent=product.points_price)
    db.add(order)
    await db.commit()
    return {"ok": True, "order_id": order.id, "points": user.points, "message": "Buyurtma admin tasdig'iga yuborildi."}

@app.get("/api/history")
async def history(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    spins = (await db.scalars(select(SpinLog).where(SpinLog.user_id == user.id).order_by(SpinLog.id.desc()).limit(20))).all()
    orders = (await db.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.id.desc()).limit(20))).all()
    return {"spins": [{"reward": s.reward, "spin_number": s.spin_number, "created_at": s.created_at.isoformat()} for s in spins], "orders": [{"id": o.id, "product_name": o.product_name, "points_spent": o.points_spent, "status": o.status} for o in orders]}

@app.post("/api/admin/products")
async def admin_add_product(payload: ProductInput, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    if not is_admin(user.id):
        raise HTTPException(403, "Faqat admin uchun.")
    product = Product(**payload.model_dump(), active=True)
    db.add(product)
    await db.commit()
    await db.refresh(product)
    return product_json(product)

@app.get("/api/admin/orders")
async def admin_orders(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    if not is_admin(user.id):
        raise HTTPException(403, "Faqat admin uchun.")
    rows = (await db.scalars(select(Order).order_by(Order.id.desc()).limit(100))).all()
    return [{"id": o.id, "user_id": o.user_id, "product_name": o.product_name,
             "points_spent": o.points_spent, "status": o.status,
             "created_at": o.created_at.isoformat()} for o in rows]

@app.post("/api/admin/orders/{order_id}/{decision}")
async def admin_decide_order(order_id: int, decision: str,
                             user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    if not is_admin(user.id):
        raise HTTPException(403, "Faqat admin uchun.")
    if decision not in {"approve", "reject"}:
        raise HTTPException(400, "Qaror noto'g'ri.")
    order = await db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if not order or order.status != "pending":
        raise HTTPException(404, "Kutilayotgan buyurtma topilmadi.")
    if decision == "approve":
        order.status = "approved"
    else:
        customer = await db.scalar(select(User).where(User.id == order.user_id).with_for_update())
        product = await db.scalar(select(Product).where(Product.id == order.product_id).with_for_update())
        if customer:
            customer.points += order.points_spent
        if product:
            product.stock += 1
        order.status = "rejected"
    await db.commit()
    return {"ok": True, "order_id": order.id, "status": order.status}
