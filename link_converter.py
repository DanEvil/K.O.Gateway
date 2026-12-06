"""Backward-compatible import for link generation utilities."""

import sys

from app.services import link_converter as _link_converter

sys.modules[__name__] = _link_converter
