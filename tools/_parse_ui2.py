from pathlib import Path
import re

html = Path(r"e:\Downloads\BankPolicy Copilot UI.html").read_text(
    encoding="utf-8", errors="replace"
)
print("head", html[:500])
print("---")
# attribute samples
for pat in [
    r"data-testid",
    r"testid",
    r"login-username",
    r"TRF-000101",
    r"CUS-0017",
    r"Sign in",
    r"Dashboard",
    r"<img",
    r"figma",
]:
    print(pat, html.lower().count(pat.lower()) if pat != "<img" else len(re.findall(r"<img", html, re.I)))

# find class-like structure near Sign in
idx = html.find("Answer the customer")
print("answer idx", idx)
if idx > 0:
    print(html[max(0, idx - 200) : idx + 400][:800])

# look for screen labels
for m in re.finditer(r"0[1-9]\s+[A-Z][a-z]+|0[1-9]_[A-Za-z]+|screen[-_ ]?\d+", html[:200000], re.I):
    if m.start() < 50000:
        print("m", m.group(), m.start())
