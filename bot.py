"""Backward-compatible import for the Telegram bot handlers."""

import sys

from app.bot.handlers import user as _user

sys.modules[__name__] = _user

if __name__ == "__main__":
    import asyncio

    asyncio.run(_user.main())
