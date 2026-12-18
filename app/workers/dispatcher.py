"""Start with python -m app.workers.dispatcher after applying migrations."""

import asyncio

from app.config import settings
from app.services.logging_service import get_logger
from app.services.outbox import dispatch_pending

log = get_logger(__name__)


async def main():
    while True:
        try:
            if await dispatch_pending():
                continue
        except Exception as exc:
            log.error("dispatch_error", reason=type(exc).__name__)
        await asyncio.sleep(settings.outbox_poll_seconds)


if __name__ == "__main__":
    asyncio.run(main())
