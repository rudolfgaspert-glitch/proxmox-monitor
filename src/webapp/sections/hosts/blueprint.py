"""Blueprint раздела «Хосты»: все адреса начинаются с /hosts/."""
from __future__ import annotations

from flask import Blueprint

bp = Blueprint("hosts", __name__, url_prefix="/hosts")
