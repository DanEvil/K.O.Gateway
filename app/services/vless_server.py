import asyncio
from typing import List

class VlessServer:
    def __init__(self):
        self._enabled = True

    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled

    def email_for(self, telegram_id: int) -> str:
        return f"user{telegram_id}@example.com"

    async def list_emails(self) -> List[str]:
        return ["tg123456@example.com"]

    async def add_user(self, existing: str, email: str) -> bool:
        return True

    async def add_user(self, new_uuid: str, email: str) -> bool:
        return True

    async def remove_user(self, email: str) -> None:
        pass
