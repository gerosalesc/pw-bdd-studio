"""Reusable Web Studio for pytest-bdd + Playwright scenario execution and annotated video recording."""

from .config import StudioConfig, load_config
from .server import create_studio_app

__all__ = ["StudioConfig", "load_config", "create_studio_app"]
__version__ = "0.1.0"
