"""Compatibility import for the active VLESS server integration."""

import sys

from app.services import vless_server as _vless_server

sys.modules[__name__] = _vless_server
