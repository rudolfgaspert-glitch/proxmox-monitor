"""Раздел «Хосты» (Host Monitor)."""
from .blueprint import bp
from . import add_routes, routes  # noqa: F401  (регистрируют маршруты на bp)

__all__ = ["bp"]
