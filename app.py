"""BOT HOST: accounts, coin wallet (1 coin = KES 5), free deploys, daily maintenance billing."""
import os, json, time, hmac, hashlib, secrets, re, base64, struct, math
from datetime import timedelta
import requests
from werkzeug.security import generate_password_hash, check_password_hash
from catalog_seed import APPS
from flask import Flask, request, jsonify, render_template, session, Response, redirect

E = os.environ.get
def clean(name): return (E(name) or "").strip().strip("\"'")
def cfg_int(name, default):
    v = clean(name)
    return int(v) if v.isdigit() else default

def cfg_float(name, default):
    try:
        x = float(clean(name)); return x if x > 0 else default
    except ValueError: return default

app = Flask(__name__, template_folder="templates")
app.secret_key = clean("SECRET_KEY") or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SECURE=True, SESSION_COOKIE_SAMESITE="Lax",
                  PERMANENT_SESSION_LIFETIME=timedelta(days=14), MAX_CONTENT_LENGTH=1024 * 1024)
MARTIAN = (clean("MARTIAN_BASE_URL") or "https://martianhosting.net").rstrip("/")
if not MARTIAN.endswith("/api/v1"): MARTIAN += "/api/v1"
TECHLAND = "https://techland-stk.vercel.app/api/v1"
COIN_KES = cfg_float("KES_PER_3_COINS", 1.5) / 3   # you set the price of 3 coins in Vercel (KES_PER_3_COINS); 1 coin costs a third of that
DAILY, GRACE = 5, 3 * 86400   # 5 coins a day per running bot; 3 days before a paused bot is deleted
def kes_for(n): return max(1, math.ceil(n * COIN_KES - 1e-9))   # M-Pesa takes whole shillings, so round up
def min_topup(): return cfg_int("MIN_TOPUP_COINS", 20)

# ============================== core ==============================
class Fail(Exception):
    def __init__(self, msg, code=400, **extra): self.msg, self.code, self.extra = msg, code, extra

@app.errorhandler(Fail)
def on_fail(e):
    if e.code == 404 and not request.path.startswith("/api/"): return render_template("404.html"), 404
    return jsonify(error=e.msg, **e.extra), e.code

@app.errorhandler(404)
def not_found(e):
    if request.path.startswith("/api/"): return jsonify(error="Not found."), 404
    return render_template("404.html"), 404

def why(e):
    url = getattr(getattr(e, "request", None), "url", "") or ""
    name = "Martian Host" if url.startswith(MARTIAN) else "TechLand payments" if "techland" in url else "A service"
    return f"{name} {'took too long to answer' if isinstance(e, requests.Timeout) else 'could not be reached'} ({type(e).__name__})."

@app.errorhandler(requests.RequestException)
def on_net(e): return jsonify(error=why(e)), 502

def where(e):
    import traceback
    spots = [f"{f.name} line {f.lineno}" for f in traceback.extract_tb(e.__traceback__) if f.filename == __file__]
    return type(e).__name__ + (f" in {spots[-1]}" if spots else "")

@app.errorhandler(Exception)
def on_crash(e):
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException): return e
    app.logger.exception(e)
    if not request.path.startswith("/api/"): return render_template("error.html"), 500
    return jsonify(error=f"Server error: {where(e)}."), 500

@app.before_request
def json_only():
    if request.method in ("POST", "DELETE") and not request.is_json: raise Fail("JSON requests only.", 415)

@app.after_request
def secure(resp):
    h = resp.headers
    h.setdefault("X-Content-Type-Options", "nosniff"); h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin"); h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    h.setdefault("Content-Security-Policy", "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
    return resp

def db(*cmd):
    url, tok = clean("UPSTASH_REDIS_REST_URL") or clean("KV_REST_API_URL"), clean("UPSTASH_REDIS_REST_TOKEN") or clean("KV_REST_API_TOKEN")
    if not url or not tok: raise Fail("Redis variables are missing in Vercel.", 500)
    url = url.rstrip("/")
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+", url): raise Fail("UPSTASH_REDIS_REST_URL is wrong. Paste only https://name.upstash.io", 500)
    if not re.fullmatch(r"[A-Za-z0-9_=+/.-]+", tok): raise Fail("UPSTASH_REDIS_REST_TOKEN is wrong. Paste only the token.", 500)
    try: r = requests.post(url, json=list(cmd), headers={"Authorization": "Bearer " + tok}, timeout=10)
    except requests.RequestException: raise Fail("Cannot reach Redis. Check UPSTASH_REDIS_REST_URL.", 502)
    if not r.ok: raise Fail(f"Redis refused the request ({r.status_code}). Check UPSTASH_REDIS_REST_TOKEN.", 502)
    return r.json().get("result")

def load(key):
    v = db("GET", key)
    return json.loads(v) if v else None
def save(key, val): db("SET", key, json.dumps(val))
def mload(prefix, ids):
    raws = db("MGET", *[prefix + i for i in ids]) if ids else []
    return [json.loads(r) for r in raws or [] if r]

DEV_ERRORS = {"NOT_APPROVED_DEVELOPER": "Your Martian account is not an approved developer yet. Apply on the Martian dashboard first.",
              "OWNERSHIP_NOT_PROVEN": "Martian could not find cx-platform.json with your code on the main or master branch of that repository.",
              "PREFLIGHT_FAILED": "Martian's checks failed for this repository. Open the Martian dashboard preflight to see why."}

def call(base, key, method, path, **kw):
    r = requests.request(method, base + path, timeout=20, headers={"Authorization": "Bearer " + clean(key), **kw.pop("headers", {})}, **kw)
    try: data = r.json()
    except ValueError:
        raise Fail(f"{'Martian Host' if base == MARTIAN else 'TechLand'} sent a web page instead of data (status {r.status_code}). Check the API address.", 502)
    if not r.ok:
        dd = data if isinstance(data, dict) else {}
        code = str(dd.get("code") or dd.get("errorCode") or "")
        raise Fail(DEV_ERRORS.get(code) or str(dd.get("error") or dd.get("message") or f"Request failed ({r.status_code})"), 502,
                   ack_required=bool(dd.get("appJsonAckRequired")), upstream_status=r.status_code)
    return data
def martian(method, path, optional=False, **kw):
    if optional:   # logs and progress checks back off first, so billing and deploys always have room under Martian's 30 requests a minute
        key = f"mrate:{now() // 60}"
        if db("INCR", key) == 1: db("EXPIRE", key, 120)
        if int(db("GET", key) or 0) > 22: raise Fail("The platform is busy. Try again in a few seconds.", 429)
    return call(MARTIAN, "MARTIAN_API_KEY", method, path, **kw)

def find(obj, *names):
    if isinstance(obj, dict):
        for n in names:
            if obj.get(n) not in (None, ""): return obj[n]
        obj = list(obj.values())
    if isinstance(obj, list):
        for v in obj:
            got = find(v, *names) if isinstance(v, (dict, list)) else None
            if got is not None: return got

def ip(): return request.headers.get("x-real-ip", request.remote_addr)
def limit(name, n, secs, who=None):
    key = f"rl:{name}:{who or ip()}"
    count = db("INCR", key)
    if count == 1: db("EXPIRE", key, secs)
    if count > n: raise Fail("Too many attempts. Wait a while and try again.", 429)
def body(): return request.get_json(silent=True) or {}
def norm(code): return re.sub(r"[^A-Z0-9]", "", str(code or "").upper())[:20]
def now(): return int(time.time())
def whole(v, lo, hi): return int(v) if str(v).isdigit() and lo <= int(v) <= hi else None

def cached(key, ttl, fn):
    raw = db("GET", "c:" + key)
    if raw: return json.loads(raw)
    val = fn(); db("SET", "c:" + key, json.dumps(val), "EX", ttl)
    return val
def uncache():
    for k in ("templates", "status", "pub"): db("DEL", "c:" + k)
def public_json(data, secs):
    r = jsonify(data); r.headers["Cache-Control"] = f"public, s-maxage={secs}, stale-while-revalidate={secs * 4}"
    return r

def mail_on(): return bool(clean("RESEND_API_KEY") and clean("MAIL_FROM"))
def site(): return clean("SITE_URL").rstrip("/") or request.host_url.rstrip("/")
def send_mail(to, subject, text):
    if not mail_on(): return False
    try: return requests.post("https://api.resend.com/emails", headers={"Authorization": "Bearer " + clean("RESEND_API_KEY")},
                              json={"from": clean("MAIL_FROM"), "to": [to], "subject": subject, "text": text}, timeout=8).ok
    except requests.RequestException: return False
def sms_on(): return bool(clean("AT_USERNAME") and clean("AT_API_KEY"))
def send_sms(phone, text):
    if not sms_on(): return False
    base = "https://api.sandbox.africastalking.com" if clean("AT_USERNAME") == "sandbox" else "https://api.africastalking.com"
    data = {"username": clean("AT_USERNAME"), "to": "+" + phone, "message": text[:300]}
    if clean("AT_SENDER"): data["from"] = clean("AT_SENDER")
    try: return requests.post(base + "/version1/messaging", headers={"apiKey": clean("AT_API_KEY"), "Accept": "application/json"}, data=data, timeout=8).ok
    except requests.RequestException: return False

def tiers():
    raw = db("GET", "tiers")
    return json.loads(raw) if raw else [{"min": 100, "pct": 10}, {"min": 200, "pct": 15}, {"min": 500, "pct": 20}]
def tiers_text(): return ",".join(f"{t['min']}:{t['pct']}" for t in tiers())
def bonus_for(n, u=None):
    extra = ((u or {}).get("reseller") or {}).get("bonus", 0)
    return n * (max([t["pct"] for t in tiers() if n >= t["min"]] or [0]) + extra) // 100
def margin():
    try: cost = float(clean("MARTIAN_CREDIT_KES")) * DAILY
    except ValueError: return None
    return {"revenue": DAILY * COIN_KES, "cost": cost, "profit": DAILY * COIN_KES - cost}

COUNTRIES = {"KE": ("Kenya", "254", r"[17]\d{8}"), "UG": ("Uganda", "256", r"7\d{8}"), "TZ": ("Tanzania", "255", r"[67]\d{8}")}
def parse_phone(country, raw):
    cc, pat = COUNTRIES[country][1], COUNTRIES[country][2]
    p = re.sub(r"[\s\-()+]", "", str(raw))
    p = p[len(cc):] if p.startswith(cc) else p[1:] if p.startswith("0") else p
    if not re.fullmatch(pat, p): raise Fail(f"Enter a valid {COUNTRIES[country][0]} phone number.")
    return cc + p

CURRENCY = {"KE": "KES", "UG": "UGX", "TZ": "TZS"}
def rates():
    p = payinfo()
    def num(v, default):
        try: return float(v) if float(v) > 0 else default
        except (TypeError, ValueError): return default
    return {"KE": 1.0, "TZ": num(p.get("rate_tz"), 20.0), "UG": num(p.get("rate_ug"), 28.0)}   # local currency per 1 KES
def suggest_coins(dep):
    n = int(dep["amount"] / (COIN_KES * rates().get(dep.get("country", "KE"), 1.0)))
    return n + bonus_for(n, load("user:" + dep["uid"]))

def min_deploy(): return cfg_int("MIN_DEPLOY_COINS", 15)
PAY_TEXT = ("1. Decide how much you want to pay in your own currency (Uganda: UGX, Tanzania: TZS). The form below shows how many coins that gives you.\n"
            "2. Send the amount to our M-Pesa Kenya or Airtel Money Kenya number below. In Uganda or Tanzania, use your mobile money app's send-money-to-Kenya (international transfer) option and check the fees first.\n"
            "3. Take a screenshot of the payment confirmation message.\n"
            "4. Fill in the form below: attach the screenshot, enter the amount you sent in your currency, your email or username, your active WhatsApp number and a short message.\n"
            "5. We check the payment and add your coins, usually within a few hours. You get a notification here when it is done. Your screenshot is deleted automatically 12 hours after you send it.")
def payinfo():
    return {"rate_tz": "", "rate_ug": "", **(load("payinfo") or {"mpesa": "254115490569", "airtel": "254780307701", "text": PAY_TEXT})}

def referral_reward(uid):
    u = load("user:" + uid)
    if u and u.get("ref_by") and not u.get("ref_paid"):
        bonus = cfg_int("REFERRAL_COINS", 10)
        credit(u["ref_by"], bonus, f"Referral bonus: {u['username']}", "bonus"); notify(u["ref_by"], "Referral bonus", f"{u['username']} bought coins. You earned {bonus} coins.")
        u["ref_paid"] = True; save("user:" + uid, u)

def today(): return time.strftime("%Y-%m-%d", time.gmtime(now() + 3 * 3600))   # Nairobi date

COMMON_PW = {"password", "12345678", "123456789", "1234567890", "qwertyuiop", "11111111", "00000000", "password1", "password123", "iloveyou", "abc12345", "qwerty123", "admin123", "welcome1", "kenya123", "uganda123", "tanzania1", "bothost123"}
def weak_pw(pw, *who):
    low = pw.lower()
    return low in COMMON_PW or len(set(pw)) < 4 or any(low == str(w).lower().split("@")[0] for w in who)

def make_receipt(uid, coins_total, bonus, amount, currency, method, ref):
    u = load("user:" + uid) or {}
    rid = secrets.token_hex(6)
    save("rcpt:" + rid, {"id": rid, "uid": uid, "user": u.get("username", ""), "email": u.get("email", ""), "coins": coins_total, "bonus": bonus,
                         "amount": amount, "currency": currency, "method": method, "ref": str(ref or ""), "ts": now()})
    return rid

def after_credit(uid, coins_total):
    u = load("user:" + uid)
    if not u: return
    if not u.get("paid_once"):
        u["paid_once"] = True; save("user:" + uid, u); db("HINCRBY", "paid:" + today(), u.get("country", "KE"), 1)
    ref = u.get("ref_by")
    r = load("user:" + ref) if ref else None
    pct = ((r or {}).get("reseller") or {}).get("commission", 0)
    if r and pct and coins_total * pct // 100 > 0:
        c = coins_total * pct // 100
        credit(ref, c, f"Commission: {u['username']}", "bonus"); db("INCRBY", "commission:" + ref, c)
        notify(ref, "Commission earned", f"{u['username']} bought coins. You earned {c} coins.")
    referral_reward(uid); resume_paused(uid)

def remind_deposits():
    if not db("SET", "remind:lock", 1, "NX", "EX", 21600): return 0
    old = [x for x in mload("dep:", db("LRANGE", "deposits", 0, 99) or []) if x["status"] == "pending" and now() - x["ts"] > 21600]
    if old: alert(f"{len(old)} deposit(s) have waited more than 6 hours. Screenshots are deleted after 12 hours. Open /admin, then deposits.")
    return len(old)

# ---- Neon Auth (managed sign-up and sign-in). Used only when NEON_AUTH_BASE_URL is set.
def neon_on(): return bool(clean("NEON_AUTH_BASE_URL"))

def neon(path, payload=None, method="POST"):
    try:
        r = requests.request(method, clean("NEON_AUTH_BASE_URL").rstrip("/") + path, json=payload if method == "POST" else None,
                             headers={"Content-Type": "application/json", "Origin": site()}, timeout=15)
    except requests.RequestException: raise Fail("The sign-in service is not responding. Please try again shortly.", 502)
    try: data = r.json()
    except ValueError: data = {}
    return r.status_code, data if isinstance(data, dict) else {}

def neon_msg(status, data):
    code, text = str(data.get("code", "")).upper(), str(data.get("message") or data.get("error") or "")
    if "ORIGIN" in code or "origin" in text.lower(): return "Sign-in is not set up for this website address yet. The owner must add it to the Neon Auth trusted origins."
    if "ALREADY_EXISTS" in code or "already exists" in text.lower(): return "That email is already registered."
    if "NOT_VERIFIED" in code or "not verified" in text.lower(): return "Please verify your email first. Enter the 6-digit code we sent you."
    if status == 429: return "Too many attempts. Wait a while and try again."
    if code.startswith("INVALID") or status in (400, 401): return "Wrong email, username or password."
    return text[:150] or "The sign-in service refused that request."

def neon_forgot(email):   # sends a 6-digit reset code (Neon "Verification code" mode)
    for path, payload in (("/email-otp/request-password-reset", {"email": email}), ("/forget-password/email-otp", {"email": email}),
                          ("/email-otp/send-verification-otp", {"email": email, "type": "forget-password"})):
        st, _ = neon(path, payload)
        if st != 404: return st < 400
    return False

def alert(text):
    tok, chat = clean("TELEGRAM_BOT_TOKEN"), clean("TELEGRAM_CHAT_ID")
    if tok and chat:
        try: requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", json={"chat_id": chat, "text": "BOT HOST: " + text}, timeout=5)
        except requests.RequestException: pass

def totp_ok(secret, code):
    try: key = base64.b32decode(secret.upper().replace(" ", "") + "=" * (-len(secret.replace(" ", "")) % 8))
    except ValueError: return False
    for off in (-1, 0, 1):
        h = hmac.new(key, struct.pack(">Q", now() // 30 + off), "sha1").digest()
        n = (int.from_bytes(h[h[-1] & 15:(h[-1] & 15) + 4], "big") & 0x7fffffff) % 10 ** 6
        if hmac.compare_digest(f"{n:06d}", str(code).strip()): return True
    return False

@app.get("/api/health")
def health():
    if not admin_ok(): return jsonify(ok=True)
    out = {v: bool(clean(v)) for v in ("MARTIAN_API_KEY", "TECHLAND_KEY", "ADMIN_USERNAME", "ADMIN_PASSWORD", "SECRET_KEY", "CRON_SECRET", "NEON_AUTH_BASE_URL")}
    for name, check in (("redis", lambda: db("PING")), ("martian", lambda: martian("GET", "/account"))):
        try: check(); out[name] = "ok"
        except Fail as e: out[name] = e.msg
        except Exception as e: out[name] = why(e) if isinstance(e, requests.RequestException) else where(e)
    try: out["neon_auth"] = f"HTTP {neon('/ok', method='GET')[0]}" if neon_on() else "off (using built-in sign-in)"
    except Fail as e: out["neon_auth"] = e.msg
    out["martian_address"] = MARTIAN
    return jsonify(out)

# ============================== Martian helpers ==============================
def bot_list():
    def rows(x):
        if isinstance(x, list): return [i for i in x if isinstance(i, dict)]
        if isinstance(x, dict):
            for v in x.values():
                got = rows(v)
                if got: return got
        return []
    return rows(martian("GET", "/bots"))

def live_bots():
    raw = db("GET", "botlist")
    if raw: return json.loads(raw)
    rows = {find(b, "name", "botName"): {"id": str(find(b, "id", "_id")), "status": str(find(b, "status") or ""), "url": str(find(b, "herokuAppUrl", "appUrl") or "")} for b in bot_list()}
    db("SET", "botlist", json.dumps(rows), "EX", 20)
    return rows

def bot_mid(b):
    if b.get("mid"): return b["mid"]
    m = live_bots().get(b["name"])
    if not m: raise Fail("Your bot is not ready yet. Try again in a minute.", 404)
    b["mid"] = m["id"]
    return b["mid"]

def stop_bot(b):
    try: martian("POST", f"/bots/{bot_mid(b)}/stop")
    except Fail as e:
        if e.code != 404: raise
def start_bot(b):
    try: martian("POST", f"/bots/{bot_mid(b)}/start")
    except Fail as e:
        if e.code == 404: raise
def delete_bot(b):
    try: martian("DELETE", f"/bots/{bot_mid(b)}")
    except Fail as e:
        if e.code != 404: raise
def safe(fn, b):
    try: fn(b); return True
    except (Fail, requests.RequestException): return False

def credits():
    c = db("GET", "credits")
    if c is None:
        try: c = find(martian("GET", "/account"), "spendableCoins", "credits", "spendableCredits", "coins")
        except (Fail, requests.RequestException): c = ""
        db("SET", "credits", str(c), "EX", 120)
    try: return float(c)
    except (TypeError, ValueError): return None

def sales_state():
    if db("GET", "paused"): return True, "Deployments are paused for maintenance. Please check back soon."
    c = credits()
    if c is not None and c < cfg_int("MIN_CREDITS", 20):
        if db("SET", "lowalert", 1, "NX", "EX", 3600): alert(f"Martian credits are low ({c:g}). New deployments are paused.")
        return True, "New deployments are temporarily unavailable. Please try again later."
    return False, ""

# ============================== accounts ==============================
def notify(uid, title, text, email=False):
    db("LPUSH", "notes:" + uid, json.dumps({"id": secrets.token_hex(4), "ts": now(), "title": title, "text": text})); db("LTRIM", "notes:" + uid, 0, 99)
    if email and mail_on():
        u = load("user:" + uid)
        if u and u.get("verified") and db("INCR", "mailcap:" + time.strftime("%Y-%m-%d")) <= 300: send_mail(u["email"], "BOT HOST: " + title, text + "\n\n" + site())

def alert_user(uid, title, text):
    notify(uid, title, text, email=True)
    u = load("user:" + uid)
    if u and u.get("sms") and u.get("phone") and db("SET", "smsd:" + uid, 1, "NX", "EX", 72000): send_sms(u["phone"], f"BOT HOST: {title}. {text}")

def me(required=True):
    u = load("user:" + session["uid"]) if session.get("uid") else None
    if not u or u.get("banned") or session.get("pwv", 0) != u.get("pwv", 0):
        session.pop("uid", None)
        if required: raise Fail("Please sign in.", 401)
        return None
    return u

def coins(uid): return int(db("GET", "wallet:" + uid) or 0)
def tx(uid, kind, n, note, rid=None):
    db("LPUSH", "tx:" + uid, json.dumps({"ts": now(), "kind": kind, "coins": n, "note": note, **({"rid": rid} if rid else {})})); db("LTRIM", "tx:" + uid, 0, 99)
def credit(uid, n, note, kind="credit", rid=None):
    v = db("INCRBY", "wallet:" + uid, n); tx(uid, kind, n, note, rid); return v

def ann_id(a): return a.get("id") or str(a["ts"])
def nid(n): return n.get("id") or hashlib.sha1(f"{n['ts']}|{n['title']}|{n['text']}".encode()).hexdigest()[:10]

def mine_ann(u, n=10, hidden=False):
    gone = set(u.get("hidden_ann", []))   # updates this user deleted from their own account
    return [a for a in (json.loads(x) for x in db("LRANGE", "announcements", 0, n - 1) or [])
            if a.get("to", "all") in ("all", u.get("country", "KE")) and (hidden or ann_id(a) not in gone)]

def unread(u):
    items = [json.loads(x) for x in db("LRANGE", "notes:" + u["id"], 0, 29) or []] + mine_ann(u)
    return sum(1 for i in items if i["ts"] > u.get("seen", 0))

def me_payload(u):
    return {"user": {"username": u["username"], "email": u["email"], "created": u["created"]}, "coins": coins(u["id"]), "unread": unread(u),
            "verified": bool(u.get("verified")), "mail": mail_on() or neon_on(), "phone": u.get("phone", ""), "sms": bool(u.get("sms")),
            "country": u.get("country", "KE"), "lang": u.get("lang", "en"), "reseller": u.get("reseller"), "neon": bool(u.get("neon_id"))}

@app.post("/api/register")
def register():
    limit("register", 30, 3600)
    d = body()
    email, name, pw = str(d.get("email", "")).strip().lower(), str(d.get("username", "")).strip(), str(d.get("password", ""))
    if not re.fullmatch(r"[^@\s]{1,60}@[^@\s]+\.[^@\s]{2,}", email) or len(email) > 120: raise Fail("Enter a valid email address.")
    if not re.fullmatch(r"[A-Za-z0-9_]{3,20}", name): raise Fail("Username: 3 to 20 letters, numbers or underscores.")
    if not 8 <= len(pw) <= 100: raise Fail("Password must be 8 to 100 characters.")
    if weak_pw(pw, name, email): raise Fail("That password is too easy to guess. Choose a stronger one.")
    if not d.get("accept"): raise Fail("Please accept the Terms and the Privacy policy.")
    country = str(d.get("country", "")).strip().upper()
    if country not in COUNTRIES: raise Fail("Choose your country: Kenya, Uganda or Tanzania.")
    phone = parse_phone(country, d.get("phone", ""))
    lang = "sw" if country == "TZ" and d.get("lang") == "sw" else "en"
    uid = secrets.token_hex(6)
    if not db("SET", "email:" + email, uid, "NX"): raise Fail("That email is already registered.")
    if not db("SET", "uname:" + name.lower(), uid, "NX"):
        db("DEL", "email:" + email); raise Fail("That username is taken.")
    def release(): db("DEL", "email:" + email); db("DEL", "uname:" + name.lower()); db("DEL", "pending:" + email)
    ref = db("GET", "uname:" + str(d.get("ref", "")).strip().lower()) if d.get("ref") else None
    u = {"id": uid, "username": name, "email": email, "created": now(), "seen": now(), "ref_by": ref or "", "pwv": 0, "country": country, "phone": phone, "lang": lang,
         "ip": hashlib.sha256((ip() + clean("SECRET_KEY")).encode()).hexdigest()[:12]}
    needs_verify = False
    if neon_on():
        db("SET", "pending:" + email, json.dumps({"uid": uid, "u": u}), "EX", 86400)   # lets us finish setup if anything fails after the account is created
        try: st, data = neon("/sign-up/email", {"email": email, "password": pw, "name": name, "callbackURL": site() + "/"})
        except Fail: release(); raise
        if st >= 400: release(); raise Fail(neon_msg(st, data))
        nu = data.get("user") or {}
        u["neon_id"], u["verified"] = str(nu.get("id") or ""), bool(nu.get("emailVerified"))
        needs_verify = not data.get("token")   # no session token means the email must be confirmed first
    else:
        u["pw"] = generate_password_hash(pw, method="pbkdf2:sha256")
    if ref: db("INCR", "refcount:" + ref)
    save("user:" + uid, u); db("RPUSH", "users", uid); db("HINCRBY", "signups:" + today(), country, 1); db("DEL", "pending:" + email)
    if mail_on() and not neon_on(): send_local_code(u, "v")
    notify(uid, "Welcome to BOT HOST", f"Your account is ready. Add at least {min_deploy()} coins in Wallet, then deploy for free. Each running bot costs {DAILY} coins a day.")
    if needs_verify: return jsonify(verify_email=True, message="Account created. We sent a 6-digit code to your email. Enter it to verify.", email=email)
    session.clear(); session["uid"] = uid; session["pwv"] = 0; session.permanent = True
    return jsonify(me_payload(u))

def recover_pending(email, nu):
    p = load("pending:" + email)
    if not p: return None
    u = {**p["u"], "neon_id": str(nu.get("id") or ""), "verified": bool(nu.get("emailVerified"))}
    save("user:" + p["uid"], u); db("RPUSH", "users", p["uid"]); db("DEL", "pending:" + email)
    return u

@app.post("/api/login")
def login():
    limit("login", 60, 900)   # generous: many people share one mobile-network address
    d = body()
    ident, pw = str(d.get("id", "")).strip().lower()[:120], str(d.get("password", ""))
    limit("loginid", 8, 900, ident)
    uid = db("GET", ("email:" if "@" in ident else "uname:") + ident)
    u = load("user:" + uid) if uid else None
    wrong = Fail("Wrong email, username or password.", 401)
    if neon_on() and not (u and u.get("pw") and not u.get("neon_id")):   # accounts made before Neon Auth still use their old password below
        email = u["email"] if u else ident if "@" in ident else ""
        if not email: raise wrong
        st, data = neon("/sign-in/email", {"email": email, "password": pw})
        if st >= 400:
            if st == 403 and "NOT_VERIFIED" in str(data.get("code", "")).upper():   # unverified: make sure a code is on its way
                try: cooldown("v:" + email); neon("/email-otp/send-verification-otp", {"email": email, "type": "email-verification"})
                except Fail: pass
                raise Fail("Please verify your email. Enter the 6-digit code we sent you.", 403, need_code=True, email=email)
            raise Fail(neon_msg(st, data), 403 if st == 403 else 401)
        nu = data.get("user") or {}
        if not u: u = recover_pending(email, nu)
        if not u: raise Fail("No BOT HOST account found for this email. Please create an account.", 404)
        uid = u["id"]
        if (nu.get("emailVerified") and not u.get("verified")) or (nu.get("id") and not u.get("neon_id")):
            u.update(verified=u.get("verified") or bool(nu.get("emailVerified")), neon_id=u.get("neon_id") or str(nu.get("id") or "")); save("user:" + uid, u)
    elif not u or not u.get("pw") or not check_password_hash(u["pw"], pw): raise wrong
    if u.get("banned"): raise Fail("This account has been suspended. Contact support.", 403)
    session.clear(); session["uid"] = uid; session["pwv"] = u.get("pwv", 0); session.permanent = True
    return jsonify(me_payload(u))

@app.post("/api/logout")
def logout():
    session.clear(); return jsonify(ok=True)

@app.get("/api/me")
def whoami():
    u = me(False); maybe_bill_safe()
    return jsonify(me_payload(u) if u else {"user": None})

@app.post("/api/password")
def password():
    u = me(); limit("pw", 5, 900, u["id"])
    d = body()
    if u.get("neon_id") and neon_on():
        cooldown("r:" + u["email"]); neon_forgot(u["email"])
        return jsonify(ok=True, message="We emailed you a 6-digit code. Enter it below with your new password.")
    if not u.get("pw"): raise Fail("Use the reset email option to change your password.")
    if not check_password_hash(u["pw"], str(d.get("old", ""))): raise Fail("Your current password is wrong.")
    if not 8 <= len(str(d.get("new", ""))) <= 100: raise Fail("New password must be 8 to 100 characters.")
    if weak_pw(str(d["new"]), u["username"], u["email"]): raise Fail("That password is too easy to guess. Choose a stronger one.")
    u["pw"] = generate_password_hash(str(d["new"]), method="pbkdf2:sha256"); u["pwv"] = u.get("pwv", 0) + 1
    save("user:" + u["id"], u); session["pwv"] = u["pwv"]
    return jsonify(ok=True)

@app.get("/api/notifications")
def notifications():
    u = me()
    items = [{**n, "id": nid(n), "kind": "you"} for n in (json.loads(x) for x in db("LRANGE", "notes:" + u["id"], 0, 49) or [])]
    items += [{**a, "id": ann_id(a), "kind": "admin"} for a in mine_ann(u, 20) if a["ts"] >= u["created"]]
    items.sort(key=lambda i: -i["ts"])
    out = [{**i, "new": i["ts"] > u.get("seen", 0)} for i in items[:50]]
    u["seen"] = now(); save("user:" + u["id"], u)
    return jsonify(out)

@app.post("/api/notifications/delete")
def note_delete():
    u = me(); i = str(body().get("id", ""))[:20]
    for raw in db("LRANGE", "notes:" + u["id"], 0, 99) or []:   # only this account's own list is ever searched
        if nid(json.loads(raw)) == i: db("LREM", "notes:" + u["id"], 0, raw); return jsonify(ok=True)
    if any(ann_id(a) == i for a in mine_ann(u, 50)):   # an update from the admin: hide it for this user only
        u["hidden_ann"] = (u.get("hidden_ann", []) + [i])[-100:]; save("user:" + u["id"], u); return jsonify(ok=True)
    raise Fail("Notification not found.", 404)

@app.post("/api/notifications/clear")
def note_clear():
    u = me(); db("DEL", "notes:" + u["id"])
    u["hidden_ann"] = ([ann_id(a) for a in mine_ann(u, 50)] + u.get("hidden_ann", []))[:100]; u["seen"] = now(); save("user:" + u["id"], u)
    return jsonify(ok=True)

# ---- email codes: verification and password reset use 6-digit codes, never links
def make_code(): return f"{secrets.randbelow(10 ** 6):06d}"
def code_hash(uid, kind, code): return hashlib.sha256(f"{uid}:{kind}:{code}:{clean('SECRET_KEY')}".encode()).hexdigest()
def cooldown(key, secs=45):
    if not db("SET", "cool:" + key, 1, "NX", "EX", secs): raise Fail("Please wait a minute before asking for another code.", 429)

def send_local_code(u, kind):   # built-in sign-in: kind "v" = verify email, "r" = reset password
    code = make_code(); db("SET", f"{kind}code:" + u["id"], code_hash(u["id"], kind, code), "EX", 900)
    what = "verify your email" if kind == "v" else "reset your password"
    send_mail(u["email"], f"Your BOT HOST code: {code}", f"Use this code to {what}: {code}\n\nIt expires in 15 minutes. If you did not ask for it, you can ignore this email.")

def local_code_ok(u, kind, code):
    h = db("GET", f"{kind}code:" + u["id"])
    ok = bool(h) and hmac.compare_digest(h, code_hash(u["id"], kind, code))
    if ok: db("DEL", f"{kind}code:" + u["id"])   # one use only
    return ok

def send_verify(u):
    if neon_on() and u.get("neon_id"): return neon("/email-otp/send-verification-otp", {"email": u["email"], "type": "email-verification"})[0] < 400
    send_local_code(u, "v"); return True

def find_user(email):
    uid = db("GET", "email:" + email) if email else None
    return load("user:" + uid) if uid else None

@app.post("/api/verify")
def verify():
    limit("verify", 40, 3600)
    d = body(); email, code = str(d.get("email", "")).strip().lower()[:120], re.sub(r"\D", "", str(d.get("code", "")))[:8]
    limit("vcheck", 8, 900, email or ip())   # stops guessing the code
    u = find_user(email)
    if not u or len(code) < 4: raise Fail("Enter the code we emailed you.")
    if u.get("neon_id") and neon_on():
        if neon("/email-otp/verify-email", {"email": email, "otp": code})[0] >= 400: raise Fail("That code is wrong or has expired.")
    elif not local_code_ok(u, "v", code): raise Fail("That code is wrong or has expired.")
    u["verified"] = True; save("user:" + u["id"], u)
    return jsonify(ok=True, message="Email verified.")

@app.post("/api/verify/resend")
def verify_resend():
    u = me(); limit("vresend", 5, 3600, u["id"])
    if u.get("verified"): raise Fail("Your email is already verified.")
    if not (neon_on() and u.get("neon_id")) and not mail_on(): raise Fail("Email is not set up yet.")
    cooldown("v:" + u["email"])
    if not send_verify(u): raise Fail("Could not send the code. Try again later.", 502)
    return jsonify(ok=True, message="We sent a new code to your email.")

@app.post("/api/verify/send")
def verify_send():
    limit("vsend", 20, 3600)
    email = str(body().get("email", "")).strip().lower()
    u = find_user(email)
    if u and not u.get("verified") and ((neon_on() and u.get("neon_id")) or mail_on()):
        try: cooldown("v:" + email); send_verify(u)
        except Fail: pass   # stay silent so this cannot reveal which emails have accounts
    return jsonify(message="If that email still needs verifying, we sent a new code.")

@app.post("/api/forgot")
def forgot():
    limit("forgot", 20, 3600)
    email = str(body().get("email", "")).strip().lower()
    fu = find_user(email)
    if not neon_on() and not mail_on(): return jsonify(message="Password reset by email is not set up yet. Use the Help button to contact support.")
    if fu:
        try:
            cooldown("r:" + email)
            if fu.get("neon_id") and neon_on(): neon_forgot(email)
            elif fu.get("pw") and mail_on(): send_local_code(fu, "r")
        except Fail: pass
    return jsonify(message="If that email has an account, we sent a 6-digit code. It expires in 15 minutes.")

@app.post("/api/reset")
def reset():
    limit("reset", 20, 3600)
    d = body(); email, code, pw = str(d.get("email", "")).strip().lower()[:120], re.sub(r"\D", "", str(d.get("code", "")))[:8], str(d.get("password", ""))
    limit("rcheck", 8, 900, email or ip())
    u = find_user(email)
    if not u or len(code) < 4: raise Fail("Enter your email and the 6-digit code we sent.")
    if not 8 <= len(pw) <= 100: raise Fail("Password must be 8 to 100 characters.")
    if weak_pw(pw, u["username"], u["email"]): raise Fail("That password is too easy to guess. Choose a stronger one.")
    if u.get("neon_id") and neon_on():
        if neon("/email-otp/reset-password", {"email": email, "otp": code, "password": pw})[0] >= 400: raise Fail("That code is wrong or has expired.")
    else:
        if not local_code_ok(u, "r", code): raise Fail("That code is wrong or has expired.")
        u["pw"] = generate_password_hash(pw, method="pbkdf2:sha256")
    u["pwv"] = u.get("pwv", 0) + 1; u["verified"] = True   # a correct code proves the email is theirs; older sign-ins end
    save("user:" + u["id"], u)
    return jsonify(ok=True)

@app.post("/api/profile")
def profile():
    u = me(); d = body()
    if "phone" in d: u["phone"] = parse_phone(u.get("country", "KE"), d.get("phone", ""))
    if "sms" in d: u["sms"] = bool(d["sms"]) and bool(u.get("phone"))
    if d.get("lang") in ("en", "sw"): u["lang"] = d["lang"]
    save("user:" + u["id"], u)
    return jsonify(ok=True)

@app.get("/api/export")
def export_me():
    u = me()
    data = {"account": {k: v for k, v in u.items() if k not in ("pw", "ip")}, "coins": coins(u["id"]),
            "transactions": [json.loads(x) for x in db("LRANGE", "tx:" + u["id"], 0, 99) or []],
            "notifications": [json.loads(x) for x in db("LRANGE", "notes:" + u["id"], 0, 99) or []],
            "bots": [bot_view(b) for b in my_bots(u["id"])]}
    return Response(json.dumps(data, indent=1), mimetype="application/json", headers={"Content-Disposition": "attachment; filename=my-bothost-data.json"})

@app.post("/api/account/delete")
def delete_account():
    u = me(); limit("delacc", 3, 3600, u["id"])
    pw = str(body().get("password", ""))
    if u.get("neon_id") and neon_on():
        if neon("/sign-in/email", {"email": u["email"], "password": pw})[0] >= 400: raise Fail("Wrong password.")
    elif not u.get("pw") or not check_password_hash(u["pw"], pw): raise Fail("Wrong password.")
    bots = my_bots(u["id"])
    for b in bots:
        if b["status"] not in ("deleted", "failed") and not safe(delete_bot, b): raise Fail("Could not delete your bots right now. Try again in a few minutes.", 502)
    for b in bots: db("LREM", "allbots", 0, b["id"]); db("DEL", "bot:" + b["id"])
    for k in ("user:", "wallet:", "notes:", "tx:", "ubots:", "utopups:", "utickets:"): db("DEL", k + u["id"])
    db("DEL", "email:" + u["email"]); db("DEL", "uname:" + u["username"].lower()); db("LREM", "users", 0, u["id"])
    session.clear(); alert(f"Account deleted: {u['username']}")
    return jsonify(ok=True)

# ============================== apps (catalog) ==============================
def parse_fields(d):
    lines = [x.strip() for x in str(d.get("keys", "")).splitlines() if x.strip()]
    if len(lines) == 1 and "|" not in lines[0]: lines = [x.strip() for x in lines[0].split(",") if x.strip()]
    keys, hints, prefixes, versions, fixed = [], {}, {}, [], {}
    for line in lines:
        k, _, rest = line.partition("|")
        h, _, pre = rest.partition("|")
        k = re.sub(r"[^A-Za-z0-9_]", "", k)[:60]
        if k:
            keys.append(k); hints[k] = h.strip()[:200]; prefixes[k] = [x.strip()[:40] for x in pre.split(",") if x.strip()]
    for line in str(d.get("versions", "")).splitlines():
        label, _, url = line.partition("|")
        if label.strip() and url.strip().startswith("https://github.com/"): versions.append({"label": label.strip()[:40], "repo": url.strip()})
    for line in str(d.get("fixed", "")).splitlines():
        k, _, v = line.partition("=")
        k = re.sub(r"[^A-Za-z0-9_]", "", k)[:60]
        if k and v.strip(): fixed[k] = v.strip()[:500]
    links = {n: str(d.get(n, "")).strip() for n in ("pair", "tutorial", "contact")}
    return {"fixed": fixed, "category": str(d.get("category", "")).strip()[:30], "description": str(d.get("description", ""))[:300],
            "keys": keys, "hints": hints, "prefixes": prefixes, "versions": versions, **{k: (v if v.startswith("https://") else "") for k, v in links.items()}}

def make_app(d):
    name, repo = str(d.get("name", "")).strip()[:60], str(d.get("repo", "")).strip()
    if not name or not repo.startswith("https://github.com/"): raise Fail("Enter a name and a GitHub URL.")
    return {"id": "x" + secrets.token_hex(4), "name": name, "repo": repo, "node": "24", "extra": True, **parse_fields(d)}

def all_apps():
    saved = load("settings") or {}
    return [{**x, **saved.get(x["id"], {})} for x in load("extra") or []]
def templates(): return [{**t, "available": bool(t.get("repo"))} for t in all_apps() if not t.get("hidden")]

def hmap(key):
    raw = db("HGETALL", key) or []
    return {raw[i]: raw[i + 1] for i in range(0, len(raw) - 1, 2)}

def build_templates():
    sold, icons, rates = hmap("sales"), hmap("icons"), hmap("ratings")
    pk = ("id", "name", "description", "keys", "available", "hints", "prefixes", "repo", "pair", "tutorial", "contact", "category", "featured")
    out = []
    for t in templates():
        n = int(rates.get(t["id"] + ":n", 0))
        out.append({**{k: t.get(k) or ({} if k in ("hints", "prefixes") else "") for k in pk},
                    "versions": [v["label"] for v in t.get("versions") or []], "sold": int(sold.get(t["id"], 0)), "reviews": n,
                    "rating": round(int(rates.get(t["id"] + ":sum", 0)) / n, 1) if n else 0,
                    "icon": f"/api/icon/{t['id']}?v={icons[t['id']]}" if t["id"] in icons else ""})
    return sorted(out, key=lambda t: (not t["featured"], -t["sold"]))

@app.get("/api/templates")
def list_templates(): return public_json(cached("templates", 60, build_templates), 30)

@app.get("/api/icon/<iid>")
def icon(iid):
    data = db("GET", "icon:" + iid) if re.fullmatch(r"[\w-]+", iid) else None
    m = re.fullmatch(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", data or "")
    if not m: raise Fail("No icon.", 404)
    return Response(base64.b64decode(m.group(2)), mimetype="image/" + m.group(1),
                    headers={"Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"})

def build_status():
    paused, reason = sales_state()
    return dict(paused=paused, reason=reason, support=db("GET", "support") or "", notice=db("GET", "notice") or "", daily=DAILY, coin_kes=round(COIN_KES, 4), min_topup=min_topup(), max_bots=cfg_int("MAX_BOTS", 5), grace_days=GRACE // 86400, tiers=tiers(), mail=mail_on(), sms=sms_on(), pay=payinfo(), min_deploy=min_deploy(), rates=rates(), currency=CURRENCY, auth="neon" if neon_on() else "local")

@app.get("/api/status")
def status(): return public_json(cached("status", 30, build_status), 15)

@app.get("/api/reviews/<tid>")
def reviews(tid): return jsonify([json.loads(x) for x in db("LRANGE", "reviews:" + re.sub(r"[^\w-]", "", tid), 0, 9) or []])

# ============================== bots ==============================
def my_bots(uid): return mload("bot:", db("LRANGE", "ubots:" + uid, 0, 49) or [])

def owned(u, bid):
    b = load("bot:" + re.sub(r"[^\w-]", "", bid))
    if not b or b["uid"] != u["id"]: raise Fail("Bot not found.", 404)
    return b

def sync(bots):
    try: live = live_bots()
    except (Fail, requests.RequestException): return bots
    for b in bots:
        l = live.get(b["name"])
        if b["status"] == "deploying":
            if l and l["status"] == "running":
                b.update(status="running", mid=l["id"], url=l["url"] if l["url"].startswith("https://") else ""); save("bot:" + b["id"], b)
                notify(b["uid"], "Your bot is live", f"{b['name']} ({b['app']}) is now running.")
            elif not l and now() - b["created"] > 1200:
                b["status"] = "failed"; save("bot:" + b["id"], b)
                notify(b["uid"], "Deployment failed", f"{b['name']} did not start. Use Redeploy and check your settings. It is free.")
        elif l and not b.get("url") and l["url"].startswith("https://") and b["status"] in ("running", "stopped", "paused"):
            b["url"] = l["url"]; save("bot:" + b["id"], b)
    return bots

def bot_view(b):
    return {k: b.get(k) for k in ("id", "name", "app", "tid", "status", "created", "paused_at", "url")} | {"delete_at": b["paused_at"] + GRACE if b.get("paused_at") and b["status"] == "paused" else None}

@app.get("/api/bots")
def bots():
    u = me(); bill_user(u)
    return jsonify([bot_view(b) for b in sync(my_bots(u["id"])) if b["status"] != "deleted"])

def launch(u, t, base, d, count=True):
    given = d.get("config") or {}
    missing = [k for k in t["keys"] if not str(given.get(k, "")).strip()]
    if missing: raise Fail("Fill in: " + ", ".join(missing))
    for k, starts in (t.get("prefixes") or {}).items():
        if starts and not any(str(given[k]).strip().startswith(x) for x in starts): raise Fail(f"{k} must begin with " + " or ".join(starts))
    repo, versions = t["repo"], t.get("versions") or []
    try: repo = versions[int(d.get("version"))]["repo"]
    except (TypeError, ValueError, IndexError): pass
    node = str(d.get("nodeVersion") or t["node"])
    if node not in ("18", "20", "22", "24", "26"): node = t["node"]
    bname = f"{base}-{secrets.token_hex(2)}"
    check = martian("POST", "/deploy/preflight/github", json={"repoUrl": repo, "botName": bname})
    if isinstance(check, dict) and False in (check.get("ok"), check.get("success"), check.get("passed")): raise Fail("This app cannot be deployed right now. Try again later.")
    config = [{"key": k, "value": v} for k, v in (t.get("fixed") or {}).items() if k not in t["keys"]] + [{"key": k, "value": str(given[k])[:4000]} for k in t["keys"]]
    desc = str(d.get("description", ""))[:200]
    res = martian("POST", "/deploy/github", json={"repoUrl": repo, "botName": bname, "nodeVersion": node, "config": config, **({"description": desc} if desc else {})})
    b = {"id": secrets.token_hex(5), "uid": u["id"], "owner": u["username"], "name": bname, "app": t["name"], "tid": t["id"],
         "status": "deploying", "created": now(), "deployment": find(res, "deploymentId", "id")}
    save("bot:" + b["id"], b); db("LPUSH", "ubots:" + u["id"], b["id"]); db("LPUSH", "allbots", b["id"])
    if count: db("HINCRBY", "sales", t["id"], 1)
    return b

@app.post("/api/bots")
def deploy_bot():
    u = me(); limit("deploy", 6, 3600, u["id"])
    d = body()
    paused, reason = sales_state()
    if paused: raise Fail(reason, 503)
    t = next((t for t in templates() if t["id"] == d.get("app") and t["available"]), None)
    name = re.sub(r"[^a-z0-9-]", "", str(d.get("botName", "")).lower())[:20]
    if not t or len(name) < 3: raise Fail("Pick an app and a name of at least 3 letters or numbers.")
    if coins(u["id"]) < min_deploy(): raise Fail(f"You need at least {min_deploy()} coins in your wallet to deploy. Deploying itself is free. Add coins in Wallet.")
    if len([b for b in my_bots(u["id"]) if b["status"] != "deleted"]) >= cfg_int("MAX_BOTS", 5): raise Fail("You have reached the bot limit. Delete a bot first.")
    b = launch(u, t, name, d)
    notify(u["id"], "Deployment started", f"{b['name']} ({t['name']}) is being deployed. It usually takes a few minutes.")
    alert(f"New bot: {t['name']} by {u['username']}")
    return jsonify(id=b["id"])

@app.post("/api/bots/<bid>/redeploy")
def redeploy(bid):
    u = me(); b = owned(u, bid); limit("redeploy", 6, 3600, u["id"])
    if b["status"] in ("deleted", "deploying"): raise Fail("This bot cannot be redeployed right now.")
    paused, reason = sales_state()
    if paused: raise Fail(reason, 503)
    if coins(u["id"]) < DAILY: raise Fail(f"Add coins to your wallet first. A running bot costs {DAILY} coins a day.")
    t = next((t for t in templates() if t["id"] == b["tid"] and t["available"]), None)
    if not t: raise Fail("This app is no longer available to redeploy. Contact support.")
    nb = launch(u, t, re.sub(r"-[0-9a-f]{4}$", "", b["name"]), body(), count=False)
    if b["status"] != "failed" and not safe(delete_bot, b): b["delete_pending"] = True
    b.update(status="deleted", deleted_at=now(), replaced_by=nb["id"]); save("bot:" + b["id"], b)
    notify(u["id"], "Redeploying", f"{nb['name']} is starting with your new settings. {b['name']} is being removed.")
    return jsonify(id=nb["id"])

@app.get("/api/bots/<bid>/progress")
def bot_progress(bid):
    u = me(); b = owned(u, bid); limit("progress", 200, 3600, u["id"])
    sync([b])
    out = {"status": b["status"], "progress": None, "message": "", "lines": []}
    if b["status"] == "deploying" and b.get("deployment"):
        try:
            st = martian("GET", f"/deploy/status/{b['deployment']}", optional=True)
            p = find(st, "progress")
            out["progress"] = p if isinstance(p, (int, float)) and not isinstance(p, bool) else None
            m = find(st, "message", "status"); out["message"] = str(m)[:200] if isinstance(m, (str, int, float)) else ""
            logs = find(st, "logs", "logEntries", "entries", "recentLogs")
            if isinstance(logs, list): out["lines"] = [str(x.get("message") if isinstance(x, dict) and x.get("message") else x)[:160] for x in logs[-8:]]
        except (Fail, requests.RequestException): pass
    return jsonify(out)

def bot_details(b):
    """Details from Martian for one bot. Setting NAMES and lengths only: the saved values are never passed on."""
    res = martian("GET", f"/bots/{bot_mid(b)}", optional=True)
    res = res if isinstance(res, dict) else {}
    rec = res.get("bot") if isinstance(res.get("bot"), dict) else res.get("data") if isinstance(res.get("data"), dict) else res
    cfg = rec.get("config") if rec.get("config") is not None else rec.get("envVars", rec.get("env"))
    items = ([(str(k), v) for k, v in cfg.items()] if isinstance(cfg, dict) else
             [(str(c.get("key")), c.get("value")) for c in cfg if isinstance(c, dict)] if isinstance(cfg, list) else [])
    stats = rec.get("stats") if isinstance(rec.get("stats"), dict) else {}
    url = str(rec.get("herokuAppUrl") or rec.get("appUrl") or rec.get("url") or "")
    url = url if url.startswith("https://") else ""
    if url and not b.get("url"): b["url"] = url; save("bot:" + b["id"], b)
    return {"name": b["name"], "app": b["app"], "status": b["status"], "live_status": str(rec.get("status") or ""), "url": url,
            "created": str(rec.get("createdAt") or ""), "updated": str(rec.get("updatedAt") or ""),
            "stats": [{"k": str(k)[:30], "v": str(v)[:40]} for k, v in stats.items() if isinstance(v, (str, int, float, bool))][:8],
            "settings": [{"key": k[:60], "set": v not in (None, ""), "length": len(str(v)) if v not in (None, "") else 0} for k, v in items][:60]}

@app.get("/api/bots/<bid>/details")
def bot_details_route(bid):
    u = me(); b = owned(u, bid); limit("details", 60, 3600, u["id"])
    if b["status"] not in ("running", "stopped", "paused"): raise Fail("Details are available once the bot is running, stopped or paused.")
    return jsonify(bot_details(b))

@app.post("/api/bots/<bid>/<action>")
def bot_action(bid, action):
    u = me(); b = owned(u, bid)
    if action not in ("start", "stop", "restart", "logs", "info", "delete"): raise Fail("Unknown action.", 404)
    limit(action, 400 if action in ("logs", "info") else 10, 3600, u["id"])
    if b["status"] in ("deleted", "failed", "deploying") and action != "delete": raise Fail("This bot is not ready for that.")
    if action in ("start", "restart") and coins(u["id"]) < DAILY: raise Fail(f"Add coins to your wallet first. A running bot costs {DAILY} coins a day.")
    text = ""
    if action == "info": text = f"Status: {b['status']}"
    elif action == "logs":
        res = martian("GET", f"/bots/{bot_mid(b)}/logs?lines={whole(body().get('lines'), 20, 300) or 100}", optional=True)
        logs = find(res, "logs", "raw") or res
        text = logs if isinstance(logs, str) else json.dumps(logs, indent=1)
    elif action == "start": start_bot(b); b.update(status="running"); [b.pop(k, None) for k in ("paused_at", "warned", "stop_pending")]; text = "Started."
    elif action == "restart": martian("POST", f"/bots/{bot_mid(b)}/restart"); b["status"] = "running"; text = "Restart requested."
    elif action == "stop": stop_bot(b); b["status"] = "stopped"; text = "Stopped. A stopped bot is not charged."
    elif action == "delete":
        if b["status"] not in ("failed",): delete_bot(b)
        b.update(status="deleted", deleted_at=now()); text = "Deleted."
    save("bot:" + b["id"], b)
    return jsonify(text=text)

@app.post("/api/review")
def review():
    u = me(); limit("review", 10, 3600, u["id"])
    d = body()
    tid, stars = str(d.get("tid", "")), whole(d.get("stars"), 1, 5)
    t = next((t for t in all_apps() if t["id"] == tid), None)
    if not t or not stars or not any(b["tid"] == tid for b in my_bots(u["id"])): raise Fail("Choose 1 to 5 stars. You can only review apps you deployed.")
    if not db("SET", f"reviewed:{u['id']}:{tid}", 1, "NX"): raise Fail("You already reviewed this app.")
    db("HINCRBY", "ratings", tid + ":sum", stars); db("HINCRBY", "ratings", tid + ":n", 1)
    entry = json.dumps({"id": secrets.token_hex(4), "tid": tid, "app": t["name"], "stars": stars, "text": str(d.get("text", ""))[:200]})
    for key in ("reviews:" + tid, "allreviews"): db("LPUSH", key, entry); db("LTRIM", key, 0, 99)
    return jsonify(ok=True)

# ============================== wallet ==============================
def resume_paused(uid):
    for b in [b for b in my_bots(uid) if b["status"] == "paused"][:5]:
        if coins(uid) < DAILY: break
        if safe(start_bot, b):
            b.update(status="running"); [b.pop(k, None) for k in ("paused_at", "warned", "stop_pending")]
            save("bot:" + b["id"], b); notify(uid, "Bot resumed", f"{b['name']} is running again.")

def advance_topup(tid):
    t = load("topup:" + tid)
    if not t or t["status"] != "pending": return
    pay = call(TECHLAND, "TECHLAND_KEY", "GET", "/payments/" + t["payment"])["payment"]
    if pay["status"] == "PENDING": return
    if not db("SET", "lock:T" + tid, 1, "NX", "EX", 120): return
    t = load("topup:" + tid)
    if t["status"] == "pending":
        uid = t["uid"]
        if pay["status"] == "SUCCESS" and int(pay["amount"]) >= t["amount"]:
            if db("SET", "credited:" + tid, 1, "NX"):
                credit(uid, t["coins"] + t.get("bonus", 0), f"Bought {t['coins']} coins" + (f" +{t['bonus']} bonus" if t.get("bonus") else "") + f", KES {t['amount']} ({pay.get('receipt') or 'M-Pesa'})", "topup", rid=make_receipt(uid, t["coins"] + t.get("bonus", 0), t.get("bonus", 0), t["amount"], "KES", "M-Pesa", pay.get("receipt")))
                db("LPUSH", "alltopups", json.dumps({"ts": now(), "amount": t["amount"], "coins": t["coins"], "uid": uid})); db("LTRIM", "alltopups", 0, 999)
            t.update(status="done", receipt=pay.get("receipt")); save("topup:" + tid, t)
            notify(uid, "Coins added", f"{t['coins'] + t.get('bonus', 0)} coins were added to your wallet (KES {t['amount']}).")
            u = load("user:" + uid); after_credit(uid, t["coins"] + t.get("bonus", 0))
            alert(f"Top-up KES {t['amount']} by {u['username']}")
        else:
            t["status"] = "failed"; save("topup:" + tid, t)
            notify(uid, "Payment not completed", f"Your M-Pesa payment of KES {t['amount']} did not go through. No coins were added.")
    db("DEL", "lock:T" + tid)

@app.get("/api/wallet")
def wallet():
    u = me(); uid = u["id"]; remind_deposits(); bill_user(u)
    pend = []
    for t in mload("topup:", db("LRANGE", "utopups:" + uid, 0, 4) or []):
        if t["status"] == "pending":
            advance_topup(t["id"]); t = load("topup:" + t["id"])
        if t["status"] == "pending": pend.append(t["coins"])
    n = coins(uid); running = len([b for b in my_bots(uid) if b["status"] in ("running", "deploying")])
    return jsonify(coins=n, pending=pend, running=running, per_day=running * DAILY, days_left=(n // (running * DAILY)) if running else None,
                   tx=[json.loads(x) for x in db("LRANGE", "tx:" + uid, 0, 39) or []], ref=u["username"],
                   refs=int(db("GET", "refcount:" + uid) or 0), earned=int(db("GET", "commission:" + uid) or 0), reseller=u.get("reseller"))

@app.post("/api/wallet/topup")
def topup():
    u = me(); limit("topup", 5, 600, u["id"])
    if u.get("country", "KE") != "KE": raise Fail("M-Pesa STK push works in Kenya only. Please use the manual deposit form below.")
    d = body()
    n = whole(d.get("coins"), min_topup(), 5000)
    phone = re.sub(r"[\s-]", "", str(d.get("phone", "")))
    if not n: raise Fail(f"Choose between {min_topup()} and 5000 coins.")
    if not re.fullmatch(r"(\+?254|0)[17]\d{8}", phone): raise Fail("Enter a valid M-Pesa number.")
    amt = kes_for(n)
    tid = secrets.token_urlsafe(10)
    res = call(TECHLAND, "TECHLAND_KEY", "POST", "/payments", headers={"Idempotency-Key": "T" + tid},
               json={"phone": phone, "amount": amt, "reference": "BOTHOST", "external_ref": "T" + tid})
    save("topup:" + tid, {"id": tid, "uid": u["id"], "coins": n, "bonus": bonus_for(n, u), "amount": amt, "payment": res["id"], "status": "pending", "ts": now()})
    db("LPUSH", "utopups:" + u["id"], tid)
    return jsonify(ok=True, amount=amt)

@app.post("/api/wallet/promo")
def promo():
    u = me(); limit("promo", 8, 3600, u["id"])
    code = norm(body().get("code"))
    n = db("GET", "promo:" + code) if code else None
    if not n: raise Fail("That promo code is not valid.")
    if not db("SET", f"redeemed:{u['id']}:{code}", 1, "NX"): raise Fail("You already used this code.")
    if db("DECR", "promoleft:" + code) < 0:
        db("INCR", "promoleft:" + code); db("DEL", f"redeemed:{u['id']}:{code}"); raise Fail("This code has been used up.")
    credit(u["id"], int(n), f"Promo code {code}", "bonus"); notify(u["id"], "Promo applied", f"{n} coins were added with code {code}.")
    return jsonify(coins=int(n))

@app.post("/api/deposits")
def new_deposit():
    u = me(); limit("deposit", 5, 3600, u["id"])
    if u.get("country", "KE") == "KE": raise Fail("Manual deposits are for Uganda and Tanzania accounts. Kenya accounts pay with the M-Pesa prompt in Wallet.")
    d = body()
    country = u.get("country", "KE"); cur, rate = CURRENCY[country], rates()[country]
    lo = max(20, int(20 * rate))
    amount, wa, shot = whole(d.get("amount"), lo, int(500000 * rate)), re.sub(r"[\s\-()+]", "", str(d.get("whatsapp", ""))), str(d.get("shot", ""))
    if d.get("method") not in ("mpesa", "airtel") or not amount: raise Fail(f"Choose how you paid and enter the amount you sent in {cur} (at least {lo}).")
    if not re.fullmatch(r"\d{9,15}", wa): raise Fail("Enter your active WhatsApp number with country code, for example 2567XXXXXXXX.")
    if not re.fullmatch(r"data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/=]{100,700000}", shot): raise Fail("Attach a screenshot of your payment (an image under about 500 KB).")
    if len([x for x in mload("dep:", db("LRANGE", "udeposits:" + u["id"], 0, 9) or []) if x["status"] == "pending"]) >= 3:
        raise Fail("You already have 3 deposits waiting. Please wait for them to be confirmed.")
    ref = norm(d.get("ref"))
    if len(ref) < 6: raise Fail("Enter the transaction code from your payment message.")
    sh = hashlib.sha256(shot.encode()).hexdigest()[:24]
    if not db("SET", "usedref:" + ref, 1, "NX", "EX", 7776000): raise Fail("This transaction code was already submitted. If this is a mistake, contact support.")
    if not db("SET", "usedshot:" + sh, 1, "NX", "EX", 2592000):
        db("DEL", "usedref:" + ref); raise Fail("This screenshot was already used for another deposit.")
    dep = {"id": secrets.token_hex(5), "uid": u["id"], "username": u["username"], "email": u["email"], "country": country, "currency": cur, "shot_until": now() + 43200,
           "method": d["method"], "amount": amount, "ref": ref, "refkey": ref, "shotkey": sh, "contact": clip(d.get("contact"), 80) or u["username"],
           "whatsapp": wa, "message": clip(d.get("message"), 500), "status": "pending", "ts": now()}
    save("dep:" + dep["id"], dep); db("SET", "depshot:" + dep["id"], shot, "EX", 43200)   # screenshots are deleted after 12 hours
    db("LPUSH", "deposits", dep["id"]); db("LTRIM", "deposits", 0, 499); db("LPUSH", "udeposits:" + u["id"], dep["id"])
    notify(u["id"], "Deposit received", f"We received your {cur} {amount} deposit details. We will confirm it and add your coins soon.")
    alert(f"Manual deposit: {cur} {amount} from {u['username']} ({dep['country']}). Open /admin → deposits.")
    remind_deposits()
    return jsonify(ok=True)

@app.get("/api/deposits")
def my_deposits():
    u = me()
    return jsonify([{k: x.get(k) for k in ("id", "method", "amount", "currency", "status", "coins", "note", "ts")} for x in mload("dep:", db("LRANGE", "udeposits:" + u["id"], 0, 9) or [])])

@app.get("/admin/shot/<did>")
def admin_shot(did):
    if not admin_ok(): raise Fail("Sign in first.", 401)
    m = re.fullmatch(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", db("GET", "depshot:" + re.sub(r"[^\w-]", "", did)) or "")
    if not m: raise Fail("No screenshot.", 404)
    try: raw = base64.b64decode(m.group(2), validate=True)
    except ValueError: raise Fail("The screenshot could not be read.", 404)
    return Response(raw, mimetype="image/" + m.group(1), headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"})

@app.post("/api/webhook")
def webhook():
    ts, sig, secret = request.headers.get("X-Techland-Timestamp", ""), request.headers.get("X-Techland-Signature", ""), clean("TECHLAND_WEBHOOK_SECRET")
    mac = "sha256=" + hmac.new(secret.encode(), ts.encode() + b"." + request.get_data(), hashlib.sha256).hexdigest()
    if not secret or not ts.isdigit() or abs(time.time() - int(ts)) > 300 or not hmac.compare_digest(mac.encode(), sig.encode()): raise Fail("Bad signature", 401)
    ref = str(find(body(), "external_ref") or "")
    if ref[:1] == "T" and load("topup:" + ref[1:]): advance_topup(ref[1:])
    return jsonify(ok=True)

# ============================== support tickets ==============================
@app.post("/api/tickets")
def new_ticket():
    u = me(); limit("ticket", 5, 3600, u["id"])
    d = body()
    subject, text = str(d.get("subject", "")).strip()[:80], str(d.get("text", "")).strip()[:1000]
    if not subject or not text: raise Fail("Add a subject and a message.")
    t = {"id": secrets.token_hex(4), "uid": u["id"], "user": u["username"], "subject": subject, "status": "open", "ts": now(), "msgs": [{"from": "you", "text": text, "ts": now()}]}
    save("ticket:" + t["id"], t); db("LPUSH", "tickets", t["id"]); db("LPUSH", "utickets:" + u["id"], t["id"])
    alert(f"New ticket from {u['username']}: {subject}")
    return jsonify(ok=True)

@app.get("/api/tickets")
def my_tickets():
    u = me()
    return jsonify(mload("ticket:", db("LRANGE", "utickets:" + u["id"], 0, 19) or []))

@app.post("/api/tickets/<tid>/reply")
def ticket_reply(tid):
    u = me(); limit("treply", 20, 3600, u["id"])
    t = load("ticket:" + re.sub(r"[^\w-]", "", tid))
    text = str(body().get("text", "")).strip()[:1000]
    if not t or t["uid"] != u["id"] or not text: raise Fail("Write a message.")
    t["msgs"].append({"from": "you", "text": text, "ts": now()}); t["status"] = "open"; save("ticket:" + t["id"], t)
    return jsonify(ok=True)

# ============================== daily billing ==============================
def cron_auth():
    secret = clean("CRON_SECRET")
    if not secret or not hmac.compare_digest(request.headers.get("Authorization", ""), "Bearer " + secret): raise Fail("Not allowed.", 401)

@app.get("/api/cron/remind")
def cron_remind():
    cron_auth(); db("DEL", "remind:lock")
    return jsonify(waiting=remind_deposits())

def eat_seconds(): return (now() + 3 * 3600) % 86400   # seconds since midnight in Nairobi

def daily_note(uid, day):
    if db("SET", f"dnote:{day}:{uid}", 1, "NX", "EX", 172800):
        notify(uid, "Daily maintenance", f"{DAILY} coins were charged for each of your running bots. Open Wallet to see your balance.")
    if not db("GET", f"lowbal:{day}:{uid}"):
        per = DAILY * (len([b for b in my_bots(uid) if b["status"] in ("running", "deploying")]) or 1); n = coins(uid)
        if n < per * 3 and db("SET", f"lowbal:{day}:{uid}", 1, "NX", "EX", 172800):
            alert_user(uid, "Low balance", f"Your coins last about {n // per} more day(s). Buy coins so your bots do not pause.")

def bill_bot(b, day, t0, stat):
    """Charge, pause or clean up one bot. Safe to run twice: a bot is charged only once per day."""
    uid, st = b["uid"], b["status"]
    try:
        if st in ("running", "deploying"):
            if not db("SET", f"billed:{day}:{b['id']}", 1, "NX", "EX", 172800): return
            if db("DECRBY", "wallet:" + uid, DAILY) >= 0:
                tx(uid, "fee", -DAILY, f"Daily maintenance: {b['name']}"); stat["charged"] += DAILY; daily_note(uid, day)
            else:
                db("INCRBY", "wallet:" + uid, DAILY)
                b.update(status="paused", paused_at=t0); b.pop("warned", None); db("HINCRBY", "churn:" + day, "paused", 1)
                if not safe(stop_bot, b): b["stop_pending"] = True
                save("bot:" + b["id"], b); stat["paused"] += 1
                alert_user(uid, "Bot paused: out of coins", f"{b['name']} was paused because your wallet is empty. Add coins within {GRACE // 86400} days or it will be deleted.")
        elif st == "paused":
            age = t0 - b.get("paused_at", t0)
            if b.get("stop_pending") and safe(stop_bot, b): b.pop("stop_pending"); save("bot:" + b["id"], b)
            if age >= GRACE:
                if safe(delete_bot, b):
                    b.update(status="deleted", deleted_at=t0); save("bot:" + b["id"], b); stat["deleted"] += 1; db("HINCRBY", "churn:" + day, "deleted", 1)
                    alert_user(uid, "Bot deleted", f"{b['name']} was deleted after {GRACE // 86400} days without coins.")
            elif age >= GRACE - 86400 and not b.get("warned"):
                b["warned"] = True; save("bot:" + b["id"], b)
                alert_user(uid, "Last chance", f"{b['name']} will be deleted within 24 hours unless you add coins.")
        elif st == "deleted":
            if b.get("delete_pending"):
                if safe(delete_bot, b): b.pop("delete_pending"); save("bot:" + b["id"], b)
            elif t0 - b.get("deleted_at", t0) > 30 * 86400:
                db("LREM", "allbots", 0, b["id"]); db("DEL", "bot:" + b["id"])
    except (Fail, requests.RequestException): pass

def run_billing(via):
    t0, day, stat = now(), today(), {"charged": 0, "paused": 0, "deleted": 0}
    for b in mload("bot:", db("LRANGE", "allbots", 0, -1) or []): bill_bot(b, day, t0, stat)
    db("SET", "lastbill", json.dumps({"ts": t0, "day": day, "via": via, **stat})); db("SET", "billdone:" + day, 1, "EX", 172800)
    return day, stat

_bill_day, _bill_users = "", {}
def maybe_bill():
    """Backup for the scheduled job: the first visits after 00:01 Nairobi time bill everyone in small batches."""
    global _bill_day
    day = today()
    if _bill_day == day or eat_seconds() < 60: return
    if db("GET", "billdone:" + day): _bill_day = day; return
    key = "billcur:" + day
    end = db("INCRBY", key, 10)
    if end == 10: db("EXPIRE", key, 172800)
    ids = db("LRANGE", "allbots", end - 10, end - 1) or []
    if not ids:
        db("SET", "billdone:" + day, 1, "EX", 172800); db("SET", "lastbill", json.dumps({"ts": now(), "day": day, "via": "visits"})); _bill_day = day; return
    stat = {"charged": 0, "paused": 0, "deleted": 0}
    for b in mload("bot:", ids): bill_bot(b, day, now(), stat)

def maybe_bill_safe():
    try: maybe_bill()
    except Exception: pass

def bill_user(u):
    """Make sure this user's own bots are charged for today as soon as they open the app after 00:01."""
    day = today()
    if eat_seconds() < 60 or _bill_users.get(u["id"]) == day: return
    stat = {"charged": 0, "paused": 0, "deleted": 0}
    for b in my_bots(u["id"]): bill_bot(b, day, now(), stat)
    if len(_bill_users) > 3000: _bill_users.clear()
    _bill_users[u["id"]] = day

@app.get("/api/cron")
def cron():
    cron_auth()
    day, stat = run_billing("cron")
    rw = runway()
    if rw["days"] is not None and rw["days"] <= 3 and db("SET", "runwaywarn:" + day, 1, "NX", "EX", 172800):
        alert(f"Martian balance is low: {rw['coins']} coins covers about {rw['days']} day(s) for {rw['running']} running bot(s). Top up your Martian account.")
    if rw["debt"] and db("SET", "debtwarn:" + day, 1, "NX", "EX", 172800): alert(f"Your Martian account has an outstanding debt of {rw['debt']} coins.")
    remind_deposits()
    alert(f"Billing {day}: {stat['charged']} coins charged, {stat['paused']} paused, {stat['deleted']} deleted.")
    return jsonify(stat)

# ============================== admin ==============================
def admin_ok(): return session.get("admin", 0) > now()
def role(): return session.get("role", "owner")
HELPER_OK = {"whoami", "deposits", "dep_ok", "dep_no", "tickets", "treply", "tclose", "users", "logout"}
READS = {"dev_list", "whoami", "overview", "analytics", "users", "bots", "apps", "tickets", "deposits", "settings"}

@app.post("/api/admin/login")
def admin_login():
    limit("alogin", 8, 900)
    d = body(); secret = clean("ADMIN_TOTP_SECRET")
    ok = all(clean(env) and hmac.compare_digest(str(d.get(f, "")).strip().encode(), clean(env).encode()) for f, env in (("username", "ADMIN_USERNAME"), ("password", "ADMIN_PASSWORD")))
    ok = bool(ok and clean("SECRET_KEY") and (not secret or totp_ok(secret, d.get("code", ""))))
    helper = None
    if not ok:
        nm = str(d.get("username", "")).strip().lower()
        h = load("helper:" + nm) if re.fullmatch(r"[a-z0-9_]{3,20}", nm) and clean("SECRET_KEY") else None
        if h and check_password_hash(h["pw"], str(d.get("password", ""))): helper = nm
    db("LPUSH", "adminlog", json.dumps({"ts": now(), "ip": ip(), "ok": ok or bool(helper), "who": helper or "owner"})); db("LTRIM", "adminlog", 0, 29)
    if not ok and not helper: raise Fail("Wrong login details, or admin variables are not set.", 401)
    session["admin"] = now() + 8 * 3600; session["role"] = "owner" if ok else "helper"; session["who"] = helper or "owner"
    return jsonify(ok=True, totp=bool(secret), role=session["role"])

def admin_apps():
    icons = hmap("icons")
    return [{**t, "icon": t["id"] in icons} for t in all_apps()]

def clip(v, n=200): return str(v or "")[:n]

def audit_log(action, target=""):
    db("LPUSH", "audit", json.dumps({"ts": now(), "who": session.get("who", "owner"), "action": action, "target": clip(target, 30)})); db("LTRIM", "audit", 0, 199)

def rows_of(x):
    if isinstance(x, list): return [i for i in x if isinstance(i, dict)]
    if isinstance(x, dict):
        for v in x.values():
            got = rows_of(v)
            if got: return got
    return []

def martian_balance():
    try:
        a = martian("GET", "/account")
        return {"coins": find(a, "spendableCoins", "coins"), "debt": find(a, "outstandingDebt") or 0}
    except (Fail, requests.RequestException): return {"coins": None, "debt": 0}

def runway():
    """How long your Martian balance lasts at today's number of running bots."""
    acct = cached("macct", 120, martian_balance)
    running = sum(1 for b in mload("bot:", db("LRANGE", "allbots", 0, -1) or []) if b["status"] in ("running", "deploying"))
    per, coins_ = running * DAILY, acct.get("coins")
    return {"coins": coins_, "debt": acct.get("debt") or 0, "running": running, "per_day": per,
            "days": int(coins_ // per) if per and isinstance(coins_, (int, float)) else None}

@app.post("/api/admin/<action>")
def admin(action):
    if not admin_ok(): raise Fail("Sign in first.", 401)
    d = body()
    if role() != "owner":
        if action not in HELPER_OK: raise Fail("Your role cannot do that.", 403)
        if not db("GET", "helper:" + session.get("who", "")): session.pop("admin", None); raise Fail("Sign in first.", 401)
    if action == "whoami": return jsonify(role=role(), who=session.get("who", "owner"))
    if action == "analytics": return jsonify(cached("analytics", 300, build_analytics))
    if action == "overview":
        bots = mload("bot:", db("LRANGE", "allbots", 0, -1) or [])
        counts = {}
        for b in bots: counts[b["status"]] = counts.get(b["status"], 0) + 1
        daily = {}
        for x in (json.loads(r) for r in db("LRANGE", "alltopups", 0, 299) or []):
            k = time.strftime("%Y-%m-%d", time.gmtime(x["ts"])); daily[k] = daily.get(k, 0) + x["amount"]
        pend = [x for x in mload("dep:", db("LRANGE", "deposits", 0, 99) or []) if x["status"] == "pending"]; remind_deposits()
        c = credits()
        return jsonify(users=db("LLEN", "users"), bots=counts, revenue=sorted(daily.items())[-14:], total=sum(daily.values()), credits=c,
                       paused=bool(db("GET", "paused")), log=[json.loads(x) for x in db("LRANGE", "adminlog", 0, 7) or []], totp=bool(clean("ADMIN_TOTP_SECRET")), margin=margin(), mail=mail_on(), sms=sms_on(),
                       deposits_pending=len(pend), deposits_old=sum(1 for x in pend if now() - x["ts"] > 21600), last_backup=int(db("GET", "lastbackup") or 0),
                       lastbill=load("lastbill"), martian=runway(), cron_secret=bool(clean("CRON_SECRET")), billed_today=bool(db("GET", "billdone:" + today())))
    if action == "users":
        users = mload("user:", db("LRANGE", "users", 0, 199) or [])
        wallets = db("MGET", *["wallet:" + u["id"] for u in users]) if users else []
        return jsonify([{"id": u["id"], "username": u["username"], "email": u["email"], "created": u["created"], "banned": bool(u.get("banned")), "coins": int(w or 0), "country": u.get("country", "KE"), "phone": u.get("phone", ""), "reseller": u.get("reseller"), "auth": "neon" if u.get("neon_id") else "local"} for u, w in zip(users, wallets)])
    if action == "bots": return jsonify([bot_view(b) | {"owner": b.get("owner")} for b in mload("bot:", db("LRANGE", "allbots", 0, 99) or [])])
    if action == "apps": return jsonify(admin_apps())
    if action == "tickets": return jsonify(mload("ticket:", db("LRANGE", "tickets", 0, 49) or []))
    if action == "deposits":
        return jsonify([{**x, "currency": x.get("currency", "KES"), "suggest": suggest_coins(x)} for x in mload("dep:", db("LRANGE", "deposits", 0, 99) or [])])
    if action == "settings":
        return jsonify(notice=db("GET", "notice") or "", support=db("GET", "support") or "", reviews=[json.loads(x) for x in db("LRANGE", "allreviews", 0, 29) or []],
                       announcements=[{**a, "id": ann_id(a)} for a in (json.loads(x) for x in db("LRANGE", "announcements", 0, 9) or [])],
                       pay=payinfo(), tiers=tiers_text(), legal={k: legal_text(k) for k in LEGAL},
                       promos=[{"code": k, **json.loads(v), "left": int(db("GET", "promoleft:" + k) or 0)} for k, v in list(hmap("promolist").items())[:30]],
                       helpers=sorted(hmap("helpers")), audit=[json.loads(x) for x in db("LRANGE", "audit", 0, 39) or []])
    if action == "abot_details":
        b = load("bot:" + clip(d.get("id"), 20))
        if not b: raise Fail("Bot not found.", 404)
        audit_log("abot_details", b["name"]); out = bot_details(b); out["owner"] = b.get("owner")
        return jsonify(out)
    if action == "dev_list":
        have = {x["repo"] for x in load("extra") or []}
        items = [{"id": find(r, "id"), "repo": str(find(r, "repoUrl", "repo_url", "repo") or ""), "name": str(find(r, "displayName", "display_name", "name") or ""),
                  "status": str(find(r, "status") or "").lower(), "reason": str(find(r, "rejectionReason", "rejection_reason", "reason") or ""),
                  "description": str(find(r, "description") or "")} for r in rows_of(martian("GET", "/developer/bot-requests"))]
        return jsonify(items=[{**i, "in_store": i["repo"].rstrip("/") in have} for i in items])
    if action == "dev_start":
        repo = clip(d.get("repo"), 200).strip().rstrip("/")
        if not re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+", repo): raise Fail("Enter the GitHub link of your bot, like https://github.com/you/your-bot")
        limit("devapi", 20, 3600, "admin"); audit_log("dev_start", repo[-30:])
        code = find(martian("POST", "/developer/bot-requests/start", json={"repoUrl": repo}), "code", "ownershipCode", "ownership_code")
        if not code: raise Fail("Martian did not return a code. Check that your account is an approved developer.")
        return jsonify(ok=True, code=str(code), file="cx-platform.json", content=json.dumps({"code": str(code)}), minutes=30)
    if action == "dev_submit":
        repo, code, name = clip(d.get("repo"), 200).strip().rstrip("/"), clip(d.get("code"), 80).strip(), clip(d.get("name"), 80).strip()
        if not re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+", repo) or not code or not name: raise Fail("Enter the repository link, your ownership code and a display name.")
        payload = {"repoUrl": repo, "code": code, "displayName": name, "processType": "worker" if d.get("processType") == "worker" else "web"}
        if clip(d.get("description"), 500).strip(): payload["description"] = clip(d.get("description"), 500).strip()
        for k, field in (("pair", "pairCodeUrl"), ("contact", "contactUrl"), ("tutorial", "tutorialUrl")):
            v = clip(d.get(k), 300).strip()
            if v and not v.startswith("https://"): raise Fail(f"The {k} link must start with https://")
            if v: payload[field] = v
        if d.get("ack"): payload["appJsonAcknowledged"] = True
        limit("devapi", 20, 3600, "admin"); audit_log("dev_submit", repo[-30:])
        res = martian("POST", "/developer/bot-requests", json=payload)
        return jsonify(ok=True, id=find(res, "id"), status=str(find(res, "status") or "pending"))
    if action == "dev_add":
        e = make_app({"name": clip(d.get("name"), 60) or clip(d.get("repo"), 200).rstrip("/").split("/")[-1], "repo": clip(d.get("repo"), 200).rstrip("/"), "description": clip(d.get("description"), 300)})
        if any(x["repo"] == e["repo"] for x in load("extra") or []): raise Fail("This app is already in your store.")
        save("extra", (load("extra") or []) + [e]); audit_log("dev_add", e["repo"][-30:]); uncache()
        return jsonify(ok=True, note="Added to your store. Open the Apps tab to choose what buyers must fill in.")
    if action == "billnow":
        db("LPUSH", "audit", json.dumps({"ts": now(), "who": session.get("who", "owner"), "action": action, "target": ""})); db("LTRIM", "audit", 0, 199)
        day, stat = run_billing("admin")
        return jsonify(ok=True, stat=stat, day=day)
    msg = note = None
    if action not in READS: db("LPUSH", "audit", json.dumps({"ts": now(), "who": session.get("who", "owner"), "action": action, "target": clip(d.get("id") or d.get("code") or d.get("username") or "", 30)})); db("LTRIM", "audit", 0, 199)
    if action in ("adjust", "ban", "unban", "resetpw"):
        u = load("user:" + clip(d.get("id"), 20))
        if not u: raise Fail("User not found.", 404)
        if action == "adjust":
            n = int(d["coins"]) if re.fullmatch(r"-?\d{1,6}", str(d.get("coins", ""))) else 0
            if not n: raise Fail("Enter a number of coins (negative to remove).")
            if db("INCRBY", "wallet:" + u["id"], n) < 0: db("SET", "wallet:" + u["id"], 0)
            tx(u["id"], "admin", n, clip(d.get("note")) or "Adjustment by admin"); notify(u["id"], "Wallet updated", f"An admin {'added' if n > 0 else 'removed'} {abs(n)} coins. {clip(d.get('note'))}")
            if n > 0: resume_paused(u["id"])
        elif action in ("ban", "unban"):
            u["banned"] = action == "ban"; save("user:" + u["id"], u)
            if u["banned"]:
                for b in [b for b in my_bots(u["id"]) if b["status"] in ("running", "deploying")][:10]:
                    if safe(stop_bot, b): b["status"] = "stopped"; save("bot:" + b["id"], b)
        elif u.get("neon_id") and neon_on():
            neon_forgot(u["email"]); msg = "Reset email sent with a 6-digit code. The user enters it on the Forgot password screen."
        else:
            msg = secrets.token_urlsafe(9); u["pw"] = generate_password_hash(msg, method="pbkdf2:sha256"); save("user:" + u["id"], u)
    elif action in ("abot_stop", "abot_delete"):
        b = load("bot:" + clip(d.get("id"), 20))
        if not b: raise Fail("Bot not found.", 404)
        if action == "abot_stop": stop_bot(b); b["status"] = "stopped"
        else: delete_bot(b); b.update(status="deleted", deleted_at=now())
        save("bot:" + b["id"], b)
    elif action == "announce":
        title, text = clip(d.get("title"), 80), clip(d.get("text"), 500)
        if not title or not text: raise Fail("Add a title and a message.")
        db("LPUSH", "announcements", json.dumps({"id": secrets.token_hex(4), "ts": now(), "title": title, "text": text, "to": d.get("to") if d.get("to") in COUNTRIES else "all"})); db("LTRIM", "announcements", 0, 49)
    elif action == "promo":
        code, n, uses = norm(d.get("code")), whole(d.get("coins"), 0, 5000), whole(d.get("uses") or 1, 0, 10000)
        if len(code) < 3: raise Fail("Enter a code of at least 3 letters or numbers, for example WELCOME.")
        if n is None or uses is None: raise Fail("Enter coins (1 to 5000) and the number of uses.")
        if n == 0: db("DEL", "promo:" + code); db("DEL", "promoleft:" + code); db("HDEL", "promolist", code)
        else:
            if uses < 1: raise Fail("Uses must be at least 1.")
            db("SET", "promo:" + code, n); db("SET", "promoleft:" + code, uses); db("HSET", "promolist", code, json.dumps({"coins": n, "uses": uses, "ts": now()}))
    elif action == "notice":
        text = clip(d.get("text"), 300).strip(); db("SET", "notice", text) if text else db("DEL", "notice")
    elif action == "support":
        url = clip(d.get("url"), 300).strip()
        if url and not url.startswith("https://"): raise Fail("The support link must start with https://")
        db("SET", "support", url) if url else db("DEL", "support")
    elif action == "pause": db("SET", "paused", 1) if d.get("on") else db("DEL", "paused")
    elif action == "treply":
        t = load("ticket:" + clip(d.get("id"), 20)); text = clip(d.get("text"), 1000).strip()
        if not t or not text: raise Fail("Write a reply.")
        t["msgs"].append({"from": "support", "text": text, "ts": now()}); t["status"] = "answered"; save("ticket:" + t["id"], t)
        notify(t["uid"], "Support replied", f"Your ticket “{t['subject']}” has a new reply.")
    elif action == "tclose":
        t = load("ticket:" + clip(d.get("id"), 20))
        if t: t["status"] = "closed"; save("ticket:" + t["id"], t)
    elif action == "add": save("extra", (load("extra") or []) + [make_app(d)])
    elif action == "edit":
        fields = parse_fields(d)
        name, repo = clip(d.get("name"), 60).strip(), clip(d.get("repo"), 300).strip()
        if repo and not repo.startswith("https://github.com/"): raise Fail("Enter a GitHub URL.")
        if name: fields["name"] = name
        if repo: fields["repo"] = repo
        bid = clip(d.get("id"), 20)
        save("extra", [{**x, **fields} if x["id"] == bid else x for x in load("extra") or []])
    elif action == "remove": save("extra", [x for x in load("extra") or [] if x["id"] != d.get("id")])
    elif action in ("hide", "show", "feature", "unfeature"):
        saved = load("settings") or {}; item = saved.setdefault(clip(d.get("id"), 20), {})
        if action in ("hide", "show"): item["hidden"] = action == "hide"
        else: item["featured"] = action == "feature"
        save("settings", saved)
    elif action == "seed":   # adds new approved apps and refreshes the setup fields of ones you already have (your descriptions, icons and links are kept)
        extra = load("extra") or []; by_repo = {x["repo"]: x for x in extra}; added = updated = 0
        for app_ in APPS:
            cur = by_repo.get(app_["repo"])
            if not cur:
                extra.append({"id": "x" + secrets.token_hex(4), "extra": True, "node": "24", **app_}); by_repo[app_["repo"]] = extra[-1]; added += 1
            else:
                tech = {k: app_[k] for k in ("keys", "hints", "prefixes", "fixed")}
                if any(cur.get(k) != v for k, v in tech.items()): cur.update(tech); updated += 1
        save("extra", extra); note = f"Added {added} new app(s). Updated the settings of {updated} existing app(s)."
    elif action == "ann_del":   # removes an update for every user
        i = clip(d.get("id"), 20)
        for raw in db("LRANGE", "announcements", 0, 49) or []:
            if ann_id(json.loads(raw)) == i: db("LREM", "announcements", 0, raw); break
        else: raise Fail("Update not found.", 404)
    elif action == "notes_clear":   # clears one user's personal notifications
        db("DEL", "notes:" + clip(d.get("id"), 20))
    elif action == "reseller":
        u = load("user:" + clip(d.get("id"), 20))
        bn, cm = whole(d.get("bonus") or 0, 0, 50), whole(d.get("commission") or 0, 0, 50)
        if not u or bn is None or cm is None: raise Fail("Enter bonus and commission between 0 and 50.")
        if bn or cm: u["reseller"] = {"bonus": bn, "commission": cm}
        else: u.pop("reseller", None)
        save("user:" + u["id"], u); notify(u["id"], "Reseller account", f"Your account now earns {bn}% extra bonus on purchases and {cm}% commission on coins bought by people you refer." if (bn or cm) else "Your reseller benefits were removed.")
    elif action == "helper_add":
        nm, pw = clip(d.get("username"), 20).strip().lower(), str(d.get("password", ""))
        if not re.fullmatch(r"[a-z0-9_]{3,20}", nm) or nm == clean("ADMIN_USERNAME").lower() or len(pw) < 10: raise Fail("Username: 3 to 20 letters or numbers. Password: at least 10 characters.")
        save("helper:" + nm, {"pw": generate_password_hash(pw, method="pbkdf2:sha256"), "created": now()}); db("HSET", "helpers", nm, now())
    elif action == "helper_del":
        nm = clip(d.get("username"), 20).strip().lower(); db("DEL", "helper:" + nm); db("HDEL", "helpers", nm)
    elif action == "bulk":
        added = []
        for line in str(d.get("text", "")).splitlines()[:50]:
            name, _, rest = line.partition("|"); repo, _, desc = rest.partition("|")
            try: added.append(make_app({"name": name, "repo": repo, "description": desc}))
            except Fail: pass
        if not added: raise Fail("No valid lines. Use: Name | https://github.com/owner/repo | description")
        save("extra", (load("extra") or []) + added)
    elif action == "icon":
        data, iid = str(d.get("data", "")), clip(d.get("id"), 20)
        if not re.fullmatch(r"data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/=]{20,60000}", data) or not re.fullmatch(r"[\w-]+", iid): raise Fail("Send a small PNG, JPEG or WebP image.")
        db("SET", "icon:" + iid, data); db("HSET", "icons", iid, now())
    elif action == "noicon":
        iid = clip(d.get("id"), 20)
        if re.fullmatch(r"[\w-]+", iid): db("HDEL", "icons", iid); db("DEL", "icon:" + iid)
    elif action == "delreview":
        raw = next((x for x in db("LRANGE", "allreviews", 0, 99) or [] if json.loads(x).get("id") == str(d.get("id"))), None)
        if not raw: raise Fail("Review not found.", 404)
        e = json.loads(raw)
        db("LREM", "allreviews", 0, raw); db("LREM", "reviews:" + e["tid"], 0, raw)
        db("HINCRBY", "ratings", e["tid"] + ":sum", -e["stars"]); db("HINCRBY", "ratings", e["tid"] + ":n", -1)
    elif action == "restore":
        data = d.get("data") or {}
        if isinstance(data.get("extra"), list): save("extra", data["extra"])
        if isinstance(data.get("settings"), dict): save("settings", data["settings"])
        have = db("LRANGE", "users", 0, -1) or []
        for u in data.get("users") or []:
            if isinstance(u, dict) and re.fullmatch(r"[0-9a-f]{12}", str(u.get("id", ""))) and u.get("email") and u.get("username"):
                save("user:" + u["id"], u); db("SET", "email:" + u["email"], u["id"]); db("SET", "uname:" + u["username"].lower(), u["id"])
                if u["id"] not in have: db("RPUSH", "users", u["id"])
        for uid, n in (data.get("wallets") or {}).items():
            if re.fullmatch(r"[0-9a-f]{12}", str(uid)) and isinstance(n, int): db("SET", "wallet:" + uid, n)
    elif action == "dep_ok":
        dep, n = load("dep:" + clip(d.get("id"), 20)), whole(d.get("coins"), 1, 100000)
        if not dep or dep["status"] != "pending" or not n: raise Fail("Enter the number of coins to add. Only waiting deposits can be approved.")
        if role() != "owner" and n > cfg_int("HELPER_MAX_COINS", 500): raise Fail(f"Approvals above {cfg_int('HELPER_MAX_COINS', 500)} coins need the owner.")
        if not db("SET", "depcr:" + dep["id"], 1, "NX"): raise Fail("This deposit was already processed.")
        cur = dep.get("currency", "KES")
        credit(dep["uid"], n, f"Manual deposit {cur} {dep['amount']}", "topup", rid=make_receipt(dep["uid"], n, 0, dep["amount"], cur, dep["method"], dep.get("ref")))
        dep.update(status="approved", coins=n, done=now(), by=session.get("who", "owner")); save("dep:" + dep["id"], dep)
        db("LPUSH", "alltopups", json.dumps({"ts": now(), "amount": int(dep["amount"] / rates().get(dep.get("country", "KE"), 1.0)), "coins": n, "uid": dep["uid"]})); db("LTRIM", "alltopups", 0, 999)
        alert_user(dep["uid"], "Deposit confirmed", f"{n} coins were added to your wallet for your {cur} {dep['amount']} payment.")
        after_credit(dep["uid"], n)
    elif action == "dep_no":
        dep = load("dep:" + clip(d.get("id"), 20))
        if not dep or dep["status"] != "pending": raise Fail("Deposit not found or already processed.")
        dep.update(status="rejected", note=clip(d.get("reason"), 200), done=now(), by=session.get("who", "owner")); save("dep:" + dep["id"], dep)
        db("DEL", "usedref:" + str(dep.get("refkey", "x"))); db("DEL", "usedshot:" + str(dep.get("shotkey", "x")))   # let them resubmit a corrected deposit
        alert_user(dep["uid"], "Deposit not confirmed", f"We could not confirm your {dep.get('currency', 'KES')} {dep['amount']} deposit. {dep['note']} Contact support with your payment details.")
    elif action == "payinfo":
        rate = lambda v: re.sub(r"[^0-9.]", "", clip(v, 10))
        save("payinfo", {"mpesa": re.sub(r"\D", "", clip(d.get("mpesa"), 20)), "airtel": re.sub(r"\D", "", clip(d.get("airtel"), 20)),
                         "text": clip(d.get("text"), 2000).strip() or PAY_TEXT, "rate_tz": rate(d.get("rate_tz")), "rate_ug": rate(d.get("rate_ug"))})
    elif action == "tiers":
        out = []
        for part in str(d.get("text", "")).split(","):
            m, _, p = part.partition(":")
            if whole(m.strip(), 1, 5000) and whole(p.strip(), 1, 100): out.append({"min": int(m), "pct": int(p)})
        db("SET", "tiers", json.dumps(sorted(out, key=lambda t: t["min"])))
    elif action == "legal":
        kind, text = clip(d.get("kind"), 20), clip(d.get("text"), 6000).strip()
        if kind not in LEGAL: raise Fail("Unknown page.")
        db("SET", "legal:" + kind, text) if text else db("DEL", "legal:" + kind)
    elif action == "logout": session.pop("admin", None)
    else: raise Fail("Unknown action.", 404)
    uncache()
    return jsonify(ok=True, password=msg, note=note)

@app.get("/admin/backup.json")
def backup():
    if not admin_ok() or role() != "owner": raise Fail("Owner sign-in required.", 401)
    db("SET", "lastbackup", now())
    ids = db("LRANGE", "users", 0, -1) or []
    wl = db("MGET", *["wallet:" + i for i in ids]) if ids else []
    return Response(json.dumps({"extra": load("extra") or [], "settings": load("settings") or {}, "users": mload("user:", ids),
                                "wallets": {i: int(w or 0) for i, w in zip(ids, wl)}}), mimetype="application/json",
                    headers={"Content-Disposition": "attachment; filename=bothost-backup.json"})

@app.get("/admin/export.csv")
def export():
    if not admin_ok() or role() != "owner": raise Fail("Owner sign-in required.", 401)
    q = lambda v: '"' + ("'" if str(v)[:1] in "=+-@" else "") + str(v).replace('"', '""') + '"'
    lines = ["time,user,kes,coins"]
    for r in db("LRANGE", "alltopups", 0, 999) or []:
        x = json.loads(r); lines.append(",".join(q(x.get(k, "")) for k in ("ts", "uid", "amount", "coins")))
    return Response("\n".join(lines), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=topups.csv"})

_trk = {}
@app.post("/api/track")
def track():
    maybe_bill_safe()
    d, k = body(), (ip(), now() // 60)
    if len(_trk) > 5000: _trk.clear()
    _trk[k] = _trk.get(k, 0) + 1
    if _trk[k] > 40: return jsonify(ok=True)   # per-address cap, kept in memory so it costs no Redis commands
    day = today()
    db("PFADD", "vis:" + day, hashlib.sha256(f"{ip()}|{request.headers.get('User-Agent', '')}|{day}|{clean('SECRET_KEY')}".encode()).hexdigest()[:16])
    name = re.sub(r"[^\w-]", "", str(d.get("p", "")))[:30]
    if d.get("t") == "page" and name: db("HINCRBY", "pv:" + day, name, 1)
    elif d.get("t") == "app" and name and d.get("a") in ("view", "click", "share", "compare"): db("HINCRBY", "appc:" + day, name + ":" + d["a"], 1)
    if d.get("new"): db("HINCRBY", "ctry:" + day, (request.headers.get("x-vercel-ip-country", "") or "??")[:2].upper(), 1)
    return jsonify(ok=True)

def build_analytics():
    base = now() + 3 * 3600
    days = [time.strftime("%Y-%m-%d", time.gmtime(base - i * 86400)) for i in range(13, -1, -1)]
    vis = [int(db("PFCOUNT", "vis:" + x) or 0) for x in days]
    pages, apps, ctry, signups, paid, churn = {}, {}, {}, {}, {}, {"paused": 0, "deleted": 0}
    for x in days:
        for k, v in hmap("pv:" + x).items(): pages[k] = pages.get(k, 0) + int(v)
        for k, v in hmap("appc:" + x).items():
            tid, _, a = k.partition(":"); apps.setdefault(tid, {})[a] = apps.get(tid, {}).get(a, 0) + int(v)
        for src, dst in (("ctry:", ctry), ("signups:", signups), ("paid:", paid), ("churn:", churn)):
            for k, v in hmap(src + x).items(): dst[k] = dst.get(k, 0) + int(v)
    names, sold = {t["id"]: t["name"] for t in all_apps()}, hmap("sales")
    top = sorted(({"name": names.get(t, t), "click": a.get("click", 0), "view": a.get("view", 0), "share": a.get("share", 0), "compare": a.get("compare", 0), "deploys": int(sold.get(t, 0))} for t, a in apps.items()), key=lambda r: -(r["click"] + r["view"]))[:15]
    return {"days": list(zip(days, vis)), "today": vis[-1], "week": int(db("PFCOUNT", *["vis:" + x for x in days[-7:]]) or 0),
            "fortnight": int(db("PFCOUNT", *["vis:" + x for x in days]) or 0), "pages": sorted(pages.items(), key=lambda p: -p[1]), "apps": top,
            "countries": sorted(ctry.items(), key=lambda p: -p[1]), "signups": {"total": sum(signups.values()), "by": signups},
            "paid": {"total": sum(paid.values()), "by": paid}, "churn": {"paused": churn.get("paused", 0), "deleted": churn.get("deleted", 0)},
            "deploys": sum(int(v) for v in sold.values())}

@app.get("/receipt/<rid>")
def receipt(rid):
    u = me(False)
    if not u: return redirect("/#/auth")
    r = load("rcpt:" + re.sub(r"[^\w-]", "", rid))
    if not r or r["uid"] != u["id"]: raise Fail("Receipt not found.", 404)
    return render_template("receipt.html", r=r, when=time.strftime("%d %b %Y, %H:%M", time.gmtime(r["ts"] + 3 * 3600)))

# ============================== pages ==============================
LEGAL = {
 "terms": ("Terms of service", [f"Deploying a bot is free, but you need at least {cfg_int('MIN_DEPLOY_COINS', 15)} coins in your wallet to start one. Each running bot costs 5 coins per day, charged at 00:01 Nairobi time. 3 coins cost KES {COIN_KES * 3:g}. In Uganda and Tanzania coins are paid for in UGX and TZS at the rate we set.",
   "If your wallet cannot cover the charge, your bot is paused. A paused bot is deleted after 3 days unless you add coins.",
   "You are responsible for the apps you deploy and the settings you provide. Do not use bots for spam, fraud or abuse. We may suspend accounts that do.",
   "Service is provided as is. We may change prices or features with notice on this site."]),
 "privacy": ("Privacy policy", ["We store your email, username, country, phone number and a hashed password, your wallet history and your bots' names. We do not keep the settings or session IDs you enter when deploying; they are sent straight to the hosting platform.",
   "Payments are handled through M-Pesa, Airtel Money or manual deposits. We keep your payment amount, receipt number and, for manual deposits, the WhatsApp number you send and the payment screenshot, which is deleted automatically 12 hours after you send it. We never see your PIN.", "Contact support from your account to ask for your data to be deleted."]),
 "refunds": ("Refund policy", ["Coins are not refundable once purchased, except when a payment was taken but the coins were not added. Contact support with your M-Pesa receipt and we will fix it.",
   "Unused coins stay in your wallet and do not expire."])}

@app.get("/")
def home(): return render_template("index.html")
@app.get("/admin")
def admin_page(): return render_template("admin.html")
def legal_text(kind): return db("GET", "legal:" + kind) or "\n".join(LEGAL[kind][1])

@app.get("/<kind>")
def legal(kind):
    if kind not in LEGAL: raise Fail("Page not found.", 404)
    return render_template("legal.html", title=LEGAL[kind][0], lines=[l for l in legal_text(kind).split("\n") if l.strip()])

@app.get("/status")
def status_page(): return render_template("status.html")

@app.get("/api/public-status")
def public_status():
    def build():
        paused, reason = sales_state()
        running = sum(1 for b in mload("bot:", db("LRANGE", "allbots", 0, -1) or []) if b["status"] == "running")
        return {"running": running, "deployments": "paused" if paused else "open", "reason": reason, "time": now()}
    return public_json(cached("pub", 300, build), 60)

@app.get("/app/<aid>")
def app_page(aid):
    t = next((t for t in templates() if t["id"] == re.sub(r"[^\w-]", "", aid)), None)
    if not t: raise Fail("App not found.", 404)
    db("HINCRBY", "appc:" + today(), t["id"] + ":view", 1)
    return render_template("appview.html", t=t, base=site(), daily=DAILY)

@app.get("/sitemap.xml")
def sitemap():
    urls = [site() + "/", site() + "/status"] + [f"{site()}/app/{t['id']}" for t in templates()]
    return Response('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + "".join(f"<url><loc>{u}</loc></url>" for u in urls) + "</urlset>", mimetype="application/xml")

@app.get("/robots.txt")
def robots(): return Response(f"User-agent: *\nAllow: /\nDisallow: /admin\nDisallow: /api/\nSitemap: {site()}/sitemap.xml\n", mimetype="text/plain")

@app.get("/manifest.webmanifest")
def manifest():
    return jsonify(name="BOT HOST", short_name="BOT HOST", start_url="/", display="standalone", background_color="#10271d", theme_color="#10271d",
                   icons=[{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}])
@app.get("/icon.svg")
def icon_svg():
    return Response('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" rx="22" fill="#10271d"/><text x="50" y="64" font-size="46" font-weight="800" text-anchor="middle" fill="#c9f26b" font-family="sans-serif">BH</text></svg>', mimetype="image/svg+xml")
@app.get("/sw.js")
def sw(): return Response("self.addEventListener('fetch',()=>{});", mimetype="text/javascript", headers={"Cache-Control": "no-cache"})
