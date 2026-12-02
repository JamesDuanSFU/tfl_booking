import os
import re
try:
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass
import requests

BASE = "https://tennisforlife.ca"
AJAX = f"{BASE}/wp-admin/admin-ajax.php"
ACCOUNTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "accounts.txt")


def load_accounts():
    """One 'email password' pair per line in accounts.txt (kept out of git).
    The booker switches to the next account only if a login is rejected."""
    accounts = []
    try:
        with open(ACCOUNTS_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    email, password = line.split(None, 1)
                    accounts.append((email, password))
    except FileNotFoundError:
        pass
    if not accounts:
        raise SystemExit(f"No accounts found. Put 'email password' lines in {ACCOUNTS_FILE}")
    return accounts


ACCOUNTS = load_accounts()
EMAIL, PASSWORD = ACCOUNTS[0]
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def login(email=None, password=None):
    email = email or EMAIL
    password = password or PASSWORD
    s = requests.Session()
    s.headers["User-Agent"] = UA
    r = s.get(f"{BASE}/my-account/", timeout=20)
    nonce = re.search(r'woocommerce-login-nonce" value="([^"]+)"', r.text).group(1)
    s.post(f"{BASE}/my-account/", data={
        "username": email, "password": password,
        "woocommerce-login-nonce": nonce, "_wp_http_referer": "/my-account/", "login": "Sign in",
    }, timeout=20)
    if not any(c.name.startswith("wordpress_logged_in") for c in s.cookies):
        raise RuntimeError("login failed for " + email)
    return s


def get_config(s):
    page = s.get(f"{BASE}/court-booking/", timeout=20).text
    return requests.compat.json.loads(re.search(r"var CourtBooking\s*=\s*(\{.*?\});", page, re.S).group(1))


def get_calendar(s, cfg, date):
    r = s.get(AJAX, params={
        "action": "tc_get_calendar", "date": date,
        "the_cat": cfg["scheduleType"], "nonce": cfg["nonce"],
    }, headers={"X-Requested-With": "XMLHttpRequest", "Referer": f"{BASE}/court-booking/"}, timeout=20)
    return r


def parse_buttons(html):
    out = []
    for tag in re.findall(r"<[^>]*book_button[^>]*>", html):
        attrs = dict(re.findall(r'data-([a-z_]+)="([^"]*)"', tag))
        out.append(attrs)
    return out


def pay_cart(s):
    """Check out whatever is in the cart using the saved card on the checkout form.
    Returns (ok, message). Does nothing if the checkout form isn't there (empty cart)."""
    from bs4 import BeautifulSoup
    page = s.get(f"{BASE}/checkout/", timeout=20)
    soup = BeautifulSoup(page.text, "html.parser")
    form = soup.find("form", attrs={"name": "checkout"})
    if form is None:
        return False, f"no checkout form at {page.url}"
    data = {}
    for inp in form.find_all(["input", "select", "textarea"]):
        name = inp.get("name")
        if not name:
            continue
        if inp.name == "input":
            typ = inp.get("type", "text")
            if typ in ("submit", "button"):
                continue
            if typ in ("checkbox", "radio") and not inp.has_attr("checked"):
                continue
            data[name] = inp.get("value", "")
        elif inp.name == "select":
            sel = inp.find("option", selected=True) or inp.find("option")
            data[name] = sel.get("value", "") if sel else ""
        else:
            data[name] = inp.get_text()
    if not data.get("wc-moneris-payment-token"):
        return False, "no saved card token on checkout form"
    data["woocommerce_checkout_place_order"] = "Pay"
    r = s.post(f"{BASE}/checkout/", data=data, headers={"Referer": f"{BASE}/checkout/"},
               timeout=90, allow_redirects=True)
    if "/checkout/" in r.url:
        return False, f"still on checkout after pay ({r.status_code})"
    return True, f"paid, final_url={r.url}"
