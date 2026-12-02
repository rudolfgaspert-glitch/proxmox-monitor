"""Раздел «NAS» (NAS Monitor)."""
from .blueprint import bp
from . import routes, notify_routes  # noqa: F401  (регистрируют маршруты на bp)

__all__ = ["bp"]
