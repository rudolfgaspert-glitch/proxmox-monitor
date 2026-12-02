#!/usr/bin/env python3
"""
Покрытие переводов: каждая русская строка в _()/translate()/gettext() (Python)
и _('...') (шаблоны) должна быть ключом CATALOG с непустыми EN и ZH.

Запуск: python3 -X utf8 src/webapp/tests/test_i18n_coverage.py
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP))

from core.i18n import CATALOG  # noqa: E402

CYR = re.compile("[А-Яа-яЁё]")
FUNCS = {"_", "translate", "gettext"}
SKIP_DIRS = {".venv", "tests", "demo", "screenshots", "__pycache__"}
TPL = re.compile(r"""\b_\(\s*(?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)")""")


def py_files():
    for p in sorted(APP.rglob("*.py")):
        rel = p.relative_to(APP).parts
        if SKIP_DIRS & set(rel) or p.name.startswith("i18n_"):
            continue
        yield p


def collect() -> list[tuple[str, int, str]]:
    found = []
    for p in py_files():
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            f = node.func
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
            a = node.args[0]
            if name in FUNCS and isinstance(a, ast.Constant) and isinstance(a.value, str):
                found.append((str(p.relative_to(APP)), node.lineno, a.value))
    for p in sorted((APP / "templates").rglob("*.html")):
        text = p.read_text(encoding="utf-8")
        for m in TPL.finditer(text):
            raw = m.group(1) if m.group(1) is not None else m.group(2)
            s = raw.replace("\'", "'").replace('\"', '"').replace("\\", "\\")
            found.append((str(p.relative_to(APP)), text.count("\n", 0, m.start()) + 1, s))
    return found


def main() -> int:
    missing = []
    total = 0
    for path, line, s in collect():
        if not CYR.search(s):
            continue
        total += 1
        pair = CATALOG.get(s)
        if not pair or len(pair) < 2 or not pair[0].strip() or not pair[1].strip():
            missing.append((path, line, s))
    for path, line, s in missing:
        print(f"MISSING {path}:{line}: {s!r}")
    if missing:
        print(f"\nПРОВАЛЕНО: нет перевода для {len(missing)} из {total} строк")
        return 1
    print(f"ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ ({total} строк)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
