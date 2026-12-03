"""Backward-compatible import for link generation utilities."""

import sys

from app.services import sub_generator as _sub_generator

sys.modules[__name__] = _sub_generator
