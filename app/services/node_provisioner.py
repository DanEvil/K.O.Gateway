"""Авто-установка VPN-нод по SSH (Docker + Xray + OpenFlux + Hysteria2)."""

from __future__ import annotations

import asyncio
import logging
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

import asyncssh

from app.core import config

log = logging.getLogger(__name__)

SETUP_SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "node_setup.sh"


@dataclass
class StepResult:
    name: str
    ok: bool
    exit_status: int | None = None
    output: str = ""


@dataclass
class ProvisionResult:
    host: str
    ok: bool
    steps: list[StepResult] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "ok": self.ok,
            "steps": [step.__dict__ for step in self.steps],
        }


INSTALL_STEPS: list[tuple[str, str]] = [
    (
        "docker",
        "command -v docker >/dev/null 2>&1 || "
        "(curl -fsSL https://get.docker.com | sh) && "
        "systemctl enable --now docker && docker --version",
    ),
    (
        "xray",
        "command -v xray >/dev/null 2>&1 || "
        "bash -c \"$(curl -fsSL https://github.com/XTLS/Xray-install/raw/main/install-release.sh)\" @ install && "
        "xray version",
    ),
    (
        "hysteria2",
        "command -v hysteria >/dev/null 2>&1 || "
        "bash -c \"$(curl -fsSL https://get.hy2.sh/)\" && "
        "systemctl enable --now hysteria-server 2>/dev/null || true; hysteria version 2>/dev/null || true",
    ),
    (
        "openflux",
        "command -v openflux >/dev/null 2>&1 || "
        "(curl -fsSL \"${OPENFLUX_INSTALL_URL:-https://raw.githubusercontent.com/OpenFlux/flux/main/install.sh}\" | bash)",
    ),
]


class NodeProvisioner:
    """Подключается к новому VPS и разворачивает стек протоколов."""

    def __init__(self, timeout: int | None = None) -> None:
        self.connect_timeout = int(getattr(config, "SSH_CONNECT_TIMEOUT", 30))
        self.command_timeout = timeout or int(getattr(config, "PANEL_INSTALL_TIMEOUT", 900))

    async def _run(
        self,
        conn: asyncssh.SSHClientConnection,
        name: str,
        command: str,
        *,
        input_text: str | None = None,
        env: dict[str, str] | None = None,
    ) -> StepResult:
        log.info("provision %s: %s", name, command[:120])
        try:
            result = await asyncio.wait_for(
                conn.run(
                    command,
                    check=False,
                    input=input_text,
                    env=env or {"DEBIAN_FRONTEND": "noninteractive"},
                ),
                timeout=self.command_timeout,
            )
        except asyncio.TimeoutError:
            return StepResult(name=name, ok=False, output="timeout")
        except (asyncssh.Error, OSError) as exc:
            return StepResult(name=name, ok=False, output=str(exc))
        output = ((result.stdout or "") + (result.stderr or "")).strip()
        return StepResult(
            name=name,
            ok=(result.exit_status == 0),
            exit_status=result.exit_status,
            output=output[-2000:],
        )

    async def _run_setup_script(
        self,
        conn: asyncssh.SSHClientConnection,
        *,
        domain: str,
        warp: bool,
    ) -> StepResult | None:
        if not SETUP_SCRIPT.is_file():
            return None
        script = SETUP_SCRIPT.read_text(encoding="utf-8")
        env = {
            "DEBIAN_FRONTEND": "noninteractive",
            "DOMAIN": domain or "example.com",
            "RELAY_HOST": str(config.RELAY_HOST),
            "RELAY_PORT": str(config.RELAY_PORT),
            "WARP": "1" if warp else "0",
            "OPENFLUX_INSTALL_URL": str(getattr(config, "OPENFLUX_INSTALL_URL", "") or ""),
        }
        return await self._run(conn, "node_setup.sh", "bash -s", input_text=script, env=env)

    async def provision(
        self,
        host: str,
        *,
        port: int = 22,
        username: str = "root",
        password: str | None = None,
        private_key: str | None = None,
        domain: str = "example.com",
        warp: bool = False,
        extra_commands: list[str] | None = None,
        progress: Callable[[int, str], Awaitable[None]] | None = None,
    ) -> ProvisionResult:
        """Развернуть ноду. progress(percent, stage) — для прогресс-бара админки."""

        async def notify(percent: int, stage: str) -> None:
            if progress is None:
                return
            try:
                await progress(percent, stage)
            except Exception:  # прогресс не должен ломать установку
                log.debug("provision: progress callback failed", exc_info=True)

        connect_kwargs: dict[str, Any] = {
            "host": host,
            "port": int(port),
            "username": username,
            "known_hosts": None,
            "connect_timeout": self.connect_timeout,
        }
        if password:
            connect_kwargs["password"] = password
        if private_key:
            connect_kwargs["client_keys"] = [asyncssh.import_private_key(private_key)]

        log.info("provision: connecting to %s@%s:%s", username, host, port)
        await notify(5, "ssh-connect")
        try:
            async with asyncssh.connect(**connect_kwargs) as conn:
                await notify(15, "connected")
                steps: list[StepResult] = []
                script_step = await self._run_setup_script(conn, domain=domain, warp=warp)
                if script_step is not None:
                    steps.append(script_step)
                    checks = (
                        ("docker", "docker --version"),
                        ("xray", "xray version"),
                        ("sing-box", "sing-box version"),
                        ("hysteria2", "hysteria version"),
                    )
                    for index, (name, command) in enumerate(checks, start=1):
                        steps.append(await self._run(conn, name, command))
                        await notify(15 + int(70 * index / len(checks)), name)
                else:
                    for index, (name, command) in enumerate(INSTALL_STEPS, start=1):
                        steps.append(await self._run(conn, name, command))
                        await notify(15 + int(70 * index / len(INSTALL_STEPS)), name)
                for index, command in enumerate(extra_commands or [], start=1):
                    steps.append(await self._run(conn, f"extra-{index}", command))
                await notify(95, "finalize")
                ok = all(step.ok for step in steps)
                await notify(100, "done" if ok else "failed")
                return ProvisionResult(host=host, ok=ok, steps=steps)
        except (asyncssh.Error, OSError) as exc:
            log.warning("provision: SSH connection to %s failed: %s", host, exc)
            await notify(100, "failed")
            return ProvisionResult(
                host=host,
                ok=False,
                steps=[StepResult(name="ssh-connect", ok=False, output=str(exc))],
            )

    # обратная совместимость с ранним API
    async def provision_node(self, host: str, **kwargs: Any) -> dict[str, Any]:
        return (await self.provision(host, **kwargs)).as_dict()
