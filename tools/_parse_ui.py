import re
from pathlib import Path

html = Path(r"e:\Downloads\BankPolicy Copilot UI.html").read_text(
    encoding="utf-8", errors="replace"
)
print("len", len(html))
ids = sorted(set(re.findall(r'data-testid="([^"]+)"', html)))
print("testids", len(ids))
for i in ids:
    print(i)
print("---screens---")
for m in re.finditer(r"Screen\s+\d+[^\n<]{0,100}", html):
    print(m.group(0)[:120])
