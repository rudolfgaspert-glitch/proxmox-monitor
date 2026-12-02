"""Blueprint раздела «NAS»: все адреса начинаются с /nas/."""
from __future__ import annotations

from flask import Blueprint

bp = Blueprint("nas", __name__, url_prefix="/nas")
