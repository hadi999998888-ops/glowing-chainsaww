import asyncio
import os
from pathlib import Path

import uvicorn
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / "Token.env")

from server import app
from bot import main as run_bot


async def run():
    config = uvicorn.Config(
        app,
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "3000")),
        log_level="info",
        proxy_headers=True,
        forwarded_allow_ips="*",
    )
    web_server = uvicorn.Server(config)
    await asyncio.gather(web_server.serve(), run_bot())


if __name__ == "__main__":
    asyncio.run(run())
