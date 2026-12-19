"""Перевірка Mini App: шукає однакові глобальні назви в різних js-файлах.

Файли webapp/static/js/*.js підключаються звичайними <script> і ділять спільний простір імен,
тож дві функції з однаковою назвою мовчки перекривають одна одну.

Запуск: python scripts/check_frontend.py
"""

import re
import sys
from collections import defaultdict
from pathlib import Path

JS_DIR = Path(__file__).resolve().parent.parent / "webapp" / "static" / "js"
GLOBAL = re.compile(r"^(?:async\s+)?(?:function\s+([A-Za-z_$][\w$]*)|(?:const|let|var)\s+([A-Za-z_$][\w$]*))", re.M)

names = defaultdict(list)
for path in sorted(JS_DIR.glob("*.js")):
    for match in GLOBAL.finditer(path.read_text(encoding="utf-8")):
        names[match.group(1) or match.group(2)].append(path.name)

duplicates = {name: files for name, files in names.items() if len(files) > 1}
if duplicates:
    for name, files in sorted(duplicates.items()):
        print(f"❌ {name}: {', '.join(files)}")
    sys.exit(1)
print(f"✅ Збігів немає ({len(names)} глобальних назв у {len(list(JS_DIR.glob('*.js')))} файлах)")
