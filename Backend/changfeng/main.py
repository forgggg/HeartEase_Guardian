"""Backward-compatible ASGI entry point. Start new deployments with Backend.common.main."""

import sys

from ..common import main as _main

# Existing integrations patch the old module's streaming and reviewer hooks.
# Both import paths must share those hooks as well as the app and its lifespan.
sys.modules[__name__] = _main
