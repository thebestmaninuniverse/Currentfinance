import asyncio
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

import database
import routers


@asynccontextmanager
async def lifespan(app: FastAPI):
    await database.init_db()
    refresh_task = asyncio.create_task(routers.refresh_rates_safe())
    yield

    # при остановке отменяем обновление и закрываем базу
    refresh_task.cancel()
    try:
        await refresh_task
    except asyncio.CancelledError:
        pass

    await database.engine.dispose()


app = FastAPI(
    title="Курсы валют НБРБ",
    description="API с актуальными курсами валют НБРБ",
    version="1",
    lifespan=lifespan,
)

app.include_router(routers.router)

app.mount(
    "/static",
    StaticFiles(directory=routers.FRONTEND_DIR),
    name="static",
)


if __name__ == "__main__":
    uvicorn.run("main:app", host="127.0.0.1", port=8000)