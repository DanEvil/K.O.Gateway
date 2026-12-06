"""Backward-compatible import for the VLESS server helper."""

import sys

from app.services import vless_server as _vless_server

sys.modules[__name__] = _vless_server
