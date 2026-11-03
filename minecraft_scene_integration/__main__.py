import asyncio

from .runtime import run

try:
    asyncio.run(run())
except KeyboardInterrupt:
    pass
