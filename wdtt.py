"""Backward-compatible import for the WDTT node client."""

import sys

from app.services import node_manager as _node_manager

sys.modules[__name__] = _node_manager
