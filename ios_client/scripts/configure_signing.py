#!/usr/bin/env python3
"""Готовит проект к подписанной сборке: подставляет bundle id, App Group,
профили и команду разработчика, собирает ExportOptions.plist.

Все значения берутся из переменных окружения, ничего не хранится в репозитории.
"""
from __future__ import annotations

import os
import plistlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECT_YML = ROOT / "project.yml"
APP_INFO = ROOT / "Sources/App/Info.plist"
APP_ENTITLEMENTS = ROOT / "Sources/App/RawlineIOS.entitlements"
TUNNEL_INFO = ROOT / "Sources/PacketTunnel/Info.plist"
TUNNEL_ENTITLEMENTS = ROOT / "Sources/PacketTunnel/PacketTunnel.entitlements"
EXPORT_OPTIONS = ROOT / "build/ExportOptions.plist"

DEFAULT_APP_BUNDLE = "ru.yourdomain.rawline"
DEFAULT_EXT_BUNDLE = "ru.yourdomain.rawline.PacketTunnel"
DEFAULT_GROUP = "group.ru.yourdomain.rawline"


def require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        print(f"Не задана переменная окружения {name}", file=sys.stderr)
        raise SystemExit(2)
    return value


def update_project_yml(app_bundle: str, ext_bundle: str, team: str, app_profile: str, ext_profile: str) -> None:
    text = PROJECT_YML.read_text(encoding="utf-8")
    text = text.replace(DEFAULT_EXT_BUNDLE, ext_bundle)
    text = text.replace(DEFAULT_APP_BUNDLE, app_bundle)

    def signing_block(profile: str) -> str:
        return (
            "        CODE_SIGN_STYLE: Manual\n"
            f"        DEVELOPMENT_TEAM: {team}\n"
            f"        PROVISIONING_PROFILE_SPECIFIER: {profile}\n"
        )

    app_anchor = f"        PRODUCT_BUNDLE_IDENTIFIER: {app_bundle}\n"
    ext_anchor = f"        PRODUCT_BUNDLE_IDENTIFIER: {ext_bundle}\n"
    if app_anchor not in text or ext_anchor not in text:
        raise SystemExit("Не нашёл PRODUCT_BUNDLE_IDENTIFIER в project.yml")
    text = text.replace(app_anchor, app_anchor + signing_block(app_profile), 1)
    text = text.replace(ext_anchor, ext_anchor + signing_block(ext_profile), 1)
    PROJECT_YML.write_text(text, encoding="utf-8")


def update_plist(path: Path, updates: dict[str, str]) -> None:
    with path.open("rb") as handle:
        data = plistlib.load(handle)
    data.update(updates)
    with path.open("wb") as handle:
        plistlib.dump(data, handle, sort_keys=False)


def update_entitlements(path: Path, group: str) -> None:
    with path.open("rb") as handle:
        data = plistlib.load(handle)
    data["com.apple.security.application-groups"] = [group]
    with path.open("wb") as handle:
        plistlib.dump(data, handle, sort_keys=False)


def write_export_options(team: str, app_bundle: str, ext_bundle: str, app_profile: str, ext_profile: str) -> None:
    EXPORT_OPTIONS.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "method": "app-store-connect",
        "teamID": team,
        "signingStyle": "manual",
        "uploadSymbols": True,
        "destination": "export",
        "provisioningProfiles": {
            app_bundle: app_profile,
            ext_bundle: ext_profile,
        },
    }
    with EXPORT_OPTIONS.open("wb") as handle:
        plistlib.dump(payload, handle, sort_keys=False)


def main() -> None:
    app_bundle = os.environ.get("APP_BUNDLE_ID", DEFAULT_APP_BUNDLE).strip() or DEFAULT_APP_BUNDLE
    ext_bundle = os.environ.get("EXT_BUNDLE_ID", f"{app_bundle}.PacketTunnel").strip()
    group = os.environ.get("APP_GROUP_ID", DEFAULT_GROUP).strip() or DEFAULT_GROUP
    team = require("DEVELOPMENT_TEAM")
    app_profile = require("APP_PROFILE_NAME")
    ext_profile = require("EXT_PROFILE_NAME")

    update_project_yml(app_bundle, ext_bundle, team, app_profile, ext_profile)
    update_plist(
        APP_INFO,
        {
            "AppGroupIdentifier": group,
            "TunnelBundleIdentifier": ext_bundle,
        },
    )
    update_plist(TUNNEL_INFO, {"AppGroupIdentifier": group})
    update_entitlements(APP_ENTITLEMENTS, group)
    update_entitlements(TUNNEL_ENTITLEMENTS, group)
    write_export_options(team, app_bundle, ext_bundle, app_profile, ext_profile)
    print(f"signing configured: {app_bundle} / {ext_bundle} / {group}")


if __name__ == "__main__":
    main()
