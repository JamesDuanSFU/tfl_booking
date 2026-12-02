import argparse
import re
import time
from datetime import datetime, timezone

from tfl import login, get_config, get_calendar, parse_buttons, AJAX, BASE

H = {"X-Requested-With": "XMLHttpRequest", "Referer": f"{BASE}/court-booking/"}

ap = argparse.ArgumentParser()
ap.add_argument("--date", default="20261211")
ap.add_argument("--time", default="11")
ap.add_argument("--duration", default="60")
ap.add_argument("--participant", default="10853")
ap.add_argument("--courts", default="63,64,65")
ap.add_argument("--release-utc", default="2026-11-27T19:00:00")
ap.add_argument("--give-up-after", type=float, default=600)
ap.add_argument("--interval", type=float, default=1.0)
ap.add_argument("--dry-run", action="store_true")
args = ap.parse_args()

release = datetime.fromisoformat(args.release_utc).replace(tzinfo=timezone.utc).timestamp()
courts = args.courts.split(",")


def log(*a):
    print(datetime.now().strftime("%H:%M:%S.%f")[:-3], *a, flush=True)


def wait_until(ts):
    while True:
        d = ts - time.time()
        if d <= 0:
            return
        time.sleep(min(d, 30 if d > 60 else 0.05))


def try_book(s, cfg, court):
    r1 = s.post(AJAX, data={"action": "tc_get_available_duration", "date": args.date, "time": args.time,
                            "court": court, "nonce": cfg["nonce"]}, headers=H, timeout=15)
    if r1.status_code != 200 or not r1.text.strip():
        return None, f"step1 {r1.status_code}"
    d = r1.json()
    offered = [int(v) for v in re.findall(r'value="(\d+)"', d.get("options", ""))]
    want = int(args.duration)
    fits = [v for v in offered if v <= want]
    if not fits:
        return None, f"step1 no duration offered: {d.get('options')}"
    duration = str(max(fits))
    if duration != args.duration:
        log(f"court {court}: {args.duration} not offered, using {duration} (offered {offered})")
    r2 = s.post(AJAX, data={"action": "tc_get_booking_participant_options", "security_token": d["token"],
                            "slot_id": d["slot_id"], "court": court, "date": args.date, "time": args.time,
                            "nonce": cfg["nonce"]}, headers=H, timeout=15)
    if r2.status_code != 200:
        return None, f"step2 {r2.status_code} {r2.text[:200]}"
    p = r2.json()
    ptype = "family" if f'data-booking-participant-type="family" value="{args.participant}"' in p["options"] else "user"
    if args.dry_run:
        return True, f"dry run ok: slot {d['slot_id']} participant {args.participant}/{ptype} duration {duration}"
    r3 = s.post(AJAX, data={"action": "tc_book_court", "date": args.date, "time": args.time, "court": court,
                            "security_token": p["token"], "slot_id": d["slot_id"],
                            "booking_participant": args.participant, "duration": duration,
                            "booking_participant_type": ptype},
                headers={"Referer": f"{BASE}/court-booking/"}, timeout=30, allow_redirects=True)
    with open(f"book_result_court{court}.html", "w", encoding="utf-8") as f:
        f.write(r3.text)
    return r3, f"step3 {r3.status_code} final_url={r3.url} history={[h.status_code for h in r3.history]}"


def has_booking(s):
    t = s.get(f"{BASE}/my-account/", timeout=20).text
    return "You do not have any upcoming court bookings" not in t


def session():
    while True:
        try:
            s = login()
            return s, get_config(s)
        except Exception as e:
            log("login error, retrying", repr(e))
            time.sleep(1)


log("logging in")
wait_until(release - 120)
s, cfg = session()
log("logged in, nonce", cfg["nonce"])
wait_until(release - 2)
log("starting attempts")

deadline = release + args.give_up_after
n = 0
failed = set()
while time.time() < deadline:
    n += 1
    for court in [c for c in courts if c not in failed]:
        try:
            r3, msg = try_book(s, cfg, court)
        except Exception as e:
            r3, msg = None, f"error {e!r}"
        if r3 is True:
            log(f"court {court}: {msg}")
            raise SystemExit(0)
        if r3 is not None:
            log(f"court {court}: {msg}")
            if "booking_range_error" in r3.url:
                continue
            if "conflict_error" in r3.url:
                failed.add(court)
                continue
            log("response snippet:", r3.text[:800].replace("\n", " "))
            try:
                booked = has_booking(s)
            except Exception as e:
                log("account check error", repr(e))
                booked = False
            if booked:
                log("BOOKED - upcoming court booking now shows on account")
                raise SystemExit(0)
            log("no upcoming booking visible on account; trying next court")
            failed.add(court)
            continue
        if n % 10 == 1:
            log(f"court {court}: {msg}")
    if time.time() > release + 60 and n % 20 == 0:
        s, cfg = session()
    time.sleep(args.interval)

log("gave up")
