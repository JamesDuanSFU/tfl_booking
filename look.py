import re
import sys
from tfl import login, get_config, get_calendar, parse_buttons

s = login()
cfg = get_config(s)
print(cfg)
for d in sys.argv[1:]:
    r = get_calendar(s, cfg, d)
    open(f"cal_{d}.html", "w", encoding="utf-8").write(r.text)
    btns = parse_buttons(r.text)
    print(d, r.status_code, "len", len(r.text), "buttons", len(btns))
    for b in btns[:60]:
        print("  ", b)
    if not btns:
        print("  text:", re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.text))[:600])
