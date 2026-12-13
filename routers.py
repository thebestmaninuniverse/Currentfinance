import asyncio
import logging
import os
import datetime
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import database

#

load_dotenv()

router = APIRouter()

NBRB_API_URL = (os.getenv("NBRB_API_URL"))
NBRB_TIMEOUT = float(os.getenv("NBRB_TIMEOUT"))
FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"
HISTORY_DAYS = 30

CURRENCIES = {
    "EUR": "Евро",
    "CNY": "Юань",
    "RUB": "Российский рубль",
    "BYN": "Белорусский рубль",
}

logger = logging.getLogger("routers")


#модели ответов

class CurrencyRate(BaseModel): #один курс одной валюты
    code: str = Field(description= "Код валюты: EUR, CNY, RUB или BYN")
    name: str = Field(description= "Название валюты")
    date: datetime.date = Field(description="Дата, на которую действует курс")
    per_byn: float = Field(description="Сколько единиц валюты дают за 1 BYN")


class RatesResponse(BaseModel): #ответ /api/rates: все валюты на одну дату
    date: datetime.date | None = Field(default=None, description= "Самая свежая дата в базе")
    rates: list[CurrencyRate]


class HistoryPoint(BaseModel): #одна точка истории
    date: datetime.date
    per_byn: float


class HistoryResponse(BaseModel): #ответ /api/history/{code}
    code: str
    name: str
    days: int
    points: list[HistoryPoint]


class HealthResponse(BaseModel): #ответ /api/health
    status: str
    last_update: datetime.date | None = None


class RefreshResponse(BaseModel): #ответ /api/refresh
    updated: int = Field(description="Сколько строк сохранили или обновили")
    message: str


#загрузка курсов с НБРБ

async def fetch_nbrb(client: httpx.AsyncClient, path: str, params: dict | None = None): # один get запрос к апи
    url = f"{NBRB_API_URL}/exrates{path}"
    response = await client.get(url, params=params)
    response.raise_for_status()
    return response.json()

async def load_currency(client: httpx.AsyncClient, item: dict) -> int: 
    code = item["Cur_Abbreviation"]

    if code not in CURRENCIES or code == "BYN":
        return 0
    
    cur_id = item["Cur_ID"]
    scale = float(item["Cur_Scale"])
    today = datetime.date.fromisoformat(item["Date"][:10])

    end_date = datetime.date.today()
    start_date = end_date - datetime.timedelta(days=HISTORY_DAYS - 1)

    data = await fetch_nbrb(client, f"/rates/dynamics/{cur_id}",
        {
            "startdate": start_date.isoformat(),
            "enddate": end_date.isoformat(),
        }
    )
    by_date = {}
    for point in data:
        day = datetime.date.fromisoformat(point["Date"][:10])
        by_date[day] = point["Cur_OfficialRate"]

    by_date[today] = item["Cur_OfficialRate"]

    rows = []
    for day in sorted(by_date):
        official_rate = by_date[day]
        if official_rate <= 0:
            continue
        rows.append(
            {
                "date": day,
                "per_byn": scale / official_rate,
            }
        )

    await database.save_rates(code, rows)
    return len(rows)


refresh_lock = asyncio.Lock()


async def refresh_rates() -> int:
    async with refresh_lock:
        async with httpx.AsyncClient(timeout=NBRB_TIMEOUT) as client:
            rates = await fetch_nbrb(client, "/rates", {"periodicity": 0}) # periodicity=0 курсы на сегодня

            updated = 0
            for item in rates:
                updated += await load_currency(client, item)

        return updated


async def refresh_rates_safe() -> None:
    try:
        updated = await refresh_rates()
        logger.info("Курсы НБРБ обновлены, записей: %s", updated)
    except Exception as error:
        logger.warning("Не удалось загрузить курсы НБРБ: %s", error)


NO_DATA_MESSAGE = "Курсы ещё не загружены. Попробуйте позже или вызовите POST /api/refresh"


# эндпоинты

@router.get("/", include_in_schema=False) #отдаём главную страницу сайта
async def index():
    file = FRONTEND_DIR / "index.html"
    if not file.exists():
        raise HTTPException(
            status_code=404,
            detail="Файл frontend/index.html ещё не создан",
        )
    return FileResponse(file)


@router.get("/api/health", response_model=HealthResponse) 
async def health():
    return HealthResponse(
        status="ok",
        last_update=await database.get_latest_date(),
    )


@router.get("/api/rates", response_model=RatesResponse) #курсы валют относительно 1 byn
async def get_rates():
    rates = []
    latest_day = None

    for code, name in CURRENCIES.items():
        if code == "BYN": 
            day = await database.get_latest_date() or datetime.date.today()
            rates.append(
                CurrencyRate(
                    code=code,
                    name=name,
                    date=day,
                    per_byn=1.0,
                )
            )
            continue

        rows = await database.get_last_rates(code, 2)
        if not rows:
            raise HTTPException(status_code=503, detail=NO_DATA_MESSAGE)

        current = rows[0]

        rates.append(
            CurrencyRate(
                code=code,
                name=name,
                date=current["date"],
                per_byn=current["per_byn"]
            )
        )

        if latest_day is None or current["date"] > latest_day:
            latest_day = current["date"]

    return RatesResponse(date=latest_day, rates=rates)


@router.get("/api/history/{code}", response_model=HistoryResponse)
async def get_history(
    code: str,
    days: int = Query(HISTORY_DAYS, ge=1, le=365),
):
    code = code.upper()

    if code not in CURRENCIES:
        raise HTTPException(
            status_code=404,
            detail=f"Валюта {code} не отслеживается",
        )

    name = CURRENCIES[code]

    if code == "BYN": #у BYN история 1,0 на каждый день
        today = datetime.date.today()
        points = [
            HistoryPoint(
                date=today - datetime.timedelta(days=days - 1 - i),
                per_byn=1.0,
            )
            for i in range(days)
        ]
        return HistoryResponse(code=code, name=name, days=days, points=points)

    rows = await database.get_history(code, days)
    if not rows:
        raise HTTPException(status_code=503, detail=NO_DATA_MESSAGE)

    points = [
        HistoryPoint(date=row["date"], per_byn=round(row["per_byn"], 4))
        for row in rows
    ]
    return HistoryResponse(code=code, name=name, days=days, points=points)


@router.post("/api/refresh", response_model=RefreshResponse) #принудительное обновление курсов с НБРБ
async def force_refresh():
    try:
        updated = await refresh_rates()
    except Exception as error:
        raise HTTPException(
            status_code=503,
            detail=f"API НБРБ недоступен: {error}",
        )

    if updated == 0:
        raise HTTPException(
            status_code=503,
            detail="НБРБ не вернул данные по нужным валютам",
        )
    return RefreshResponse(
        updated=updated,
        message="Курсы обновлены",
    )