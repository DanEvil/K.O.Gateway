"""One-time migration of plaintext server credentials to Fernet ciphertext."""

import asyncio

from app.core.config import DB_ENCRYPTION_KEY
from app.core.security import DataEncryptor
from app.db.database import conn, encrypt_sensitive


async def encrypt_server_passwords() -> int:
    if not DB_ENCRYPTION_KEY:
        raise ValueError("Set DB_ENCRYPTION_KEY before encrypting server credentials")

    encryptor = DataEncryptor(DB_ENCRYPTION_KEY)
    updated = 0
    async with conn() as db:
        rows = await (await db.execute(
            "SELECT id, password, ssh_password FROM servers ORDER BY id"
        )).fetchall()
        for row in rows:
            for field in ("password", "ssh_password"):
                value = row[field]
                if value and value.startswith("gAAAA") and encryptor.decrypt(value) == value:
                    raise ValueError(
                        f"Server {row['id']} has ciphertext that cannot be decrypted with DB_ENCRYPTION_KEY"
                    )
            password = encrypt_sensitive(row["password"])
            ssh_password = encrypt_sensitive(row["ssh_password"])
            if password == row["password"] and ssh_password == row["ssh_password"]:
                continue
            await db.execute(
                "UPDATE servers SET password = ?, ssh_password = ? WHERE id = ?",
                (password, ssh_password, row["id"]),
            )
            updated += 1
    return updated


if __name__ == "__main__":
    print(f"Encrypted credentials for {asyncio.run(encrypt_server_passwords())} server(s).")
