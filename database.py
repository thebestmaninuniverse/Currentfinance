import os
from datetime import date, timedelta
import datetime
from dotenv import load_dotenv
from sqlalchemy import Date, Float, Integer, String, UniqueConstraint, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

#настройка соед с бд

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL") or "sqlite+aiosqlite:///./rates.db"
engine = create_async_engine(DATABASE_URL, echo=False)
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False)

#скелет бд

class Base(DeclarativeBase):
    pass
class Rates(Base):

    __tablename__ = "rates"
    __table_args__ = (UniqueConstraint("code", "date", name="rate_code_date"),) #на 1 дату нельзя тот же курс

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(3))
    date: Mapped[datetime.date] = mapped_column(Date)
    per_byn: Mapped[float] = mapped_column(Float)

#получение данных и sql запросы

async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

async def get_db():
    async with AsyncSessionLocal() as session:
        yield session

def parse_date(value):
    if isinstance(value, str):
        return date.fromisoformat(value)
    return value

def row_to_dict(row) -> dict:
    return {
        "id": row["id"],
        "code": row["code"],
        "date": parse_date(row["date"]), 
        "per_byn": row["per_byn"],
    }

async def save_rates(code: str, rows: list[dict]) -> None:
    if rows == []: 
        return None

    values = [ 
        {
            "code": code,
            "date": row["date"].isoformat(),
            "per_byn": row["per_byn"],
        }
        for row in rows
    ]

    sql = text("""
        INSERT INTO rates (code, date, per_byn)
        VALUES (:code, :date, :per_byn)
        ON CONFLICT (code, date) DO UPDATE SET per_byn = excluded.per_byn 
    """)

    async with AsyncSessionLocal() as session: 
        await session.execute(sql, values)
        await session.commit()


async def get_last_rates(code: str, limit: int = 2) -> list[dict]:
    sql = text("""
        SELECT id, code, date, per_byn
        FROM rates
        WHERE code = :code
        ORDER BY date DESC
        LIMIT :limit
    """)

    async with AsyncSessionLocal() as session:
        result = await session.execute(sql, {"code": code, "limit": limit})
        rows = result.mappings().all()

    return [row_to_dict(row) for row in rows]


async def get_history(code: str, daysdelta: int = 30) -> list[dict]:
    start_date = date.today() - timedelta(days=daysdelta - 1)

    sql = text("""
        SELECT id, code, date, per_byn
        FROM rates
        WHERE code = :code AND date >= :start_date
        ORDER BY date ASC
    """)


    async with AsyncSessionLocal() as session:
        result = await session.execute(sql,{"code": code, "start_date": start_date.isoformat()},)
        rows = result.mappings().all()
    return [row_to_dict(row) for row in rows]


async def get_latest_date() -> date | None:
    sql = text("SELECT date FROM rates ORDER BY date DESC LIMIT 1")

    async with AsyncSessionLocal() as session:
        result = await session.execute(sql)
        value = result.scalar_one_or_none()

    return parse_date(value)