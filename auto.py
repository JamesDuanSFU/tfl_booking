import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, date

try:
    from zoneinfo import ZoneInfo
except ImportError:  # Python 3.7 and 3.8
    from backports.zoneinfo import ZoneInfo

# Mountain time, including daylight saving, no matter what timezone the PC is set to.
LOCAL = ZoneInfo("America/Edmonton")

from tfl import login, get_config, get_calendar, parse_buttons, pay_cart, AJAX, BASE, ACCOUNTS

# Used only when the booking form does not list a participant for the logged-in account.
PARTICIPANT = "10853"
KNOWN_COURTS = ["15", "63", "64", "65"]
NIGHT_DURATIONS = [90]              # 9:30 pm slot: 1.5 hours only
ANY_DURATIONS = [120, 90, 60]       # weekend slots after 10am: any period
ADVANCE = timedelta(days=7)
BURST_SECONDS = 90
H = {"X-Requested-With": "XMLHttpRequest", "Referer": f"{BASE}/court-booking/"}

NIGHT = 21.5                                                 # 9:30 pm
WEEKEND_TIMES = [10 + h / 2 for h in range(26)]              # 10:00 .. 22:30
BOOKED_FILE = "booked_days.txt"


def local_now():
    """Naive Mountain time, so slot math does not depend on the PC's timezone."""
    return datetime.now(LOCAL).replace(tzinfo=None)


def log(*a):
    line = " ".join(str(x) for x in (local_now().strftime("%m-%d %H:%M:%S.%f")[:-3],) + a)
    print(line, flush=True)


def tstr(t):
    return str(int(t)) if t == int(t) else str(t)


def slot_start(d, t):
    return datetime(d.year, d.month, d.day, int(t), 30 if t % 1 else 0)


def targets(d):
    """(start_time, allowed_durations) pairs to try for day d."""
    if d.weekday() >= 5:  # Sat/Sun: 9:30 pm, plus any slot from 10am on, any period
        return [(NIGHT, NIGHT_DURATIONS)] + [(t, ANY_DURATIONS) for t in WEEKEND_TIMES if t != NIGHT]
    return [(NIGHT, NIGHT_DURATIONS)]


def pick_participant(options):
    """Participant id and type from the booking form for the account that is logged in."""
    tags = re.findall(r"<[^>]*data-booking-participant-type[^>]*>", options)
    found = []
    for tag in tags:
        typ = re.search(r'data-booking-participant-type="([^"]*)"', tag)
        val = re.search(r'value="([^"]*)"', tag)
        if typ and val:
            found.append((val.group(1), typ.group(1)))
    for pid, typ in found:
        if pid == PARTICIPANT:
            return pid, typ
    if found:
        return found[0]
    return PARTICIPANT, "user"


class Client:
    def __init__(self):
        self.s = None
        self.cfg = None
        self.at = 0
        self.account_i = 0

    def ensure(self, max_age=1200):
        while self.s is None or time.time() - self.at > max_age:
            email, password = ACCOUNTS[self.account_i]
            try:
                self.s = login(email, password)
                self.cfg = get_config(self.s)
                self.at = time.time()
                log("logged in as", email, "nonce", self.cfg["nonce"])
            except Exception as e:
                log("login error for", email, repr(e))
                if self.account_i + 1 < len(ACCOUNTS):
                    self.account_i += 1
                    log("switching to", ACCOUNTS[self.account_i][0])
                time.sleep(2)

    def open_courts(self, ds, t):
        try:
            r = get_calendar(self.s, self.cfg, ds)
            if r.status_code != 200:
                return None
            return [b["court"] for b in parse_buttons(r.text) if b.get("time") == tstr(t)]
        except Exception as e:
            log("calendar error", repr(e))
            return None

    def prepare(self, ds, t, court, durations):
        """Steps 1-2. Returns ('ready', payload), or 'retry'/'skip'/'error' with a message."""
        s, cfg, ts = self.s, self.cfg, tstr(t)
        r1 = s.post(AJAX, data={"action": "tc_get_available_duration", "date": ds, "time": ts,
                                "court": court, "nonce": cfg["nonce"]}, headers=H, timeout=15)
        if r1.status_code != 200 or not r1.text.strip():
            return "retry", f"step1 {r1.status_code}"
        d = r1.json()
        offered = [int(v) for v in re.findall(r'value="(\d+)"', d.get("options", ""))]
        dur = next((x for x in durations if x in offered), None)
        if dur is None:
            return "skip", f"durations offered {offered}"
        r2 = s.post(AJAX, data={"action": "tc_get_booking_participant_options", "security_token": d["token"],
                                "slot_id": d["slot_id"], "court": court, "date": ds, "time": ts,
                                "nonce": cfg["nonce"]}, headers=H, timeout=15)
        if r2.status_code != 200:
            return "error", f"step2 {r2.status_code}"
        p = r2.json()
        participant, ptype = pick_participant(p.get("options", ""))
        return "ready", (d["slot_id"], p["token"], participant, ptype, dur)

    def commit(self, ds, t, court, payload):
        """Step 3 plus payment. Returns 'booked', 'range', 'conflict' or 'error'."""
        s, ts = self.s, tstr(t)
        slot_id, token, participant, ptype, dur = payload
        r3 = s.post(AJAX, data={"action": "tc_book_court", "date": ds, "time": ts, "court": court,
                                "security_token": token, "slot_id": slot_id,
                                "booking_participant": participant, "duration": str(dur),
                                "booking_participant_type": ptype},
                    headers={"Referer": f"{BASE}/court-booking/"}, timeout=30, allow_redirects=True)
        if "booking_range_error" in r3.url:
            return "range", "not open yet"
        if "conflict_error" in r3.url:
            return "conflict", "taken"
        if "error" in r3.url:
            return "error", f"url {r3.url}"
        paid, pmsg = pay_cart(s)
        if not paid:
            return "error", f"payment failed: {pmsg}"
        with open(f"booked_{ds}_{ts}_court{court}.html", "w", encoding="utf-8") as f:
            f.write(r3.text)
        return "booked", f"{dur} min, paid, {pmsg}"

    def try_slot(self, ds, t, courts, until, durations):
        """Keep hitting courts for (ds, t) until booked, all taken, or `until`.
        Steps 1-2 run for all courts at once; step 3 and payment run one court at a time,
        because each new booking replaces the cart and must not be paid twice."""
        pending = list(dict.fromkeys(courts))
        with ThreadPoolExecutor(max_workers=max(1, len(pending))) as pool:
            while pending and time.time() < until:
                futures = {pool.submit(self.prepare, ds, t, c, durations): c for c in pending}
                ready = []
                for f in as_completed(futures):
                    court = futures[f]
                    try:
                        res, val = f.result()
                    except Exception as e:
                        res, val = "error", repr(e)
                    if res == "ready":
                        ready.append((court, val))
                        continue
                    log(f"{ds} {tstr(t)} court {court}: {res} ({val})")
                    if res == "skip":
                        pending.remove(court)
                for court, payload in ready:
                    try:
                        res, msg = self.commit(ds, t, court, payload)
                    except Exception as e:
                        res, msg = "error", repr(e)
                    if res != "range":
                        log(f"{ds} {tstr(t)} court {court}: {res} ({msg})")
                    if res == "booked":
                        return True
                    if res == "conflict":
                        pending.remove(court)
                time.sleep(1.0)
        return False


def main():
    c = Client()
    try:
        booked = {date.fromisoformat(x) for x in open(BOOKED_FILE).read().split()}
    except FileNotFoundError:
        booked = set()
    done_events = set()
    log("auto booker started")
    while True:
        today = local_now().date()
        events = []
        for i in range(0, 15):
            d = today + timedelta(days=i)
            for t, durations in targets(d):
                rel = slot_start(d, t) - ADVANCE
                events.append((rel, d, t, durations))
        now = local_now()
        upcoming = sorted(e for e in events
                          if e[0] > now - timedelta(seconds=BURST_SECONDS)
                          and (e[1], e[2]) not in done_events and e[1] not in booked)
        if not upcoming:
            time.sleep(60)
            continue
        rel, d, t, durations = upcoming[0]
        ds = d.strftime("%Y%m%d")

        wait = (rel - local_now()).total_seconds() - 150
        if wait > 0:
            log(f"next: {ds} {tstr(t)} opens {rel:%a %m-%d %H:%M}")
            time.sleep(min(wait, 1800))
            continue

        c.ensure()
        courts = c.open_courts(ds, t)
        if courts is not None and not courts:
            log(f"{ds} {tstr(t)}: no court listed, skipping")
            done_events.add((d, t))
            continue
        courts = courts or KNOWN_COURTS
        while (rel - local_now()).total_seconds() > 0.5:
            time.sleep(0.05)
        log(f"{ds} {tstr(t)}: firing on courts {courts} durations {durations}")
        ok = c.try_slot(ds, t, courts, time.time() + BURST_SECONDS, durations)
        done_events.add((d, t))

        if ok:
            booked.add(d)
            with open(BOOKED_FILE, "a") as f:
                f.write(d.isoformat() + "\n")
            log(f"BOOKED {d:%a %b %d} - won't book more on this day")


if __name__ == "__main__":
    main()
