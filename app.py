import os, json, time, hmac, hashlib, secrets, re, base64
from datetime import timedelta
import requests
from catalog_seed import APPS
from flask import Flask, request, jsonify, render_template, session, Response

E = os.environ.get
app = Flask(__name__, template_folder="templates")
app.secret_key = E("SECRET_KEY") or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SECURE=True,
                  SESSION_COOKIE_SAMESITE="Strict", PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
                  MAX_CONTENT_LENGTH=64 * 1024)
MARTIAN = (E("MARTIAN_BASE_URL") or "https://martianhosting.net").strip().strip("\"'").rstrip("/")
if not MARTIAN.endswith("/api/v1"): MARTIAN += "/api/v1"
TECHLAND = "https://techland-stk.vercel.app/api/v1"

class Fail(Exception):
    def __init__(self, msg, code=400): self.msg, self.code = msg, code

@app.errorhandler(Fail)
def on_fail(e): return jsonify(error=e.msg), e.code

def why(e):
    url = getattr(getattr(e, "request", None), "url", "") or ""
    name = "Martian Host" if url.startswith(MARTIAN) else "TechLand payments" if "techland" in url else "A service"
    kind = "took too long to answer" if isinstance(e, requests.Timeout) else "could not be reached"
    return f"{name} {kind} ({type(e).__name__})."

@app.errorhandler(requests.RequestException)
def on_net(e): return jsonify(error=why(e)), 502

def where(e):
    """Error type and the place in this file, without the message (it could contain a secret)."""
    import traceback
    spots = [f"{f.name} line {f.lineno}" for f in traceback.extract_tb(e.__traceback__) if f.filename == __file__]
    return type(e).__name__ + (f" in {spots[-1]}" if spots else "")

@app.errorhandler(Exception)
def on_crash(e):
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException): return e
    app.logger.exception(e)
    return jsonify(error=f"Server error: {where(e)}."), 500

@app.get("/api/health")
def health():
    out = {v: bool(clean(v)) for v in ("MARTIAN_API_KEY", "TECHLAND_KEY", "ADMIN_USERNAME", "ADMIN_PASSWORD", "SECRET_KEY")}
    for name, check in (("redis", lambda: db("PING")), ("martian", lambda: martian("GET", "/account"))):
        try: check(); out[name] = "ok"
        except Fail as e: out[name] = e.msg
        except Exception as e: out[name] = why(e) if isinstance(e, requests.RequestException) else where(e)
    out["martian_address"] = MARTIAN
    return jsonify(out)

def alert(text):
    tok, chat = clean("TELEGRAM_BOT_TOKEN"), clean("TELEGRAM_CHAT_ID")
    if tok and chat:
        try: requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", json={"chat_id": chat, "text": "BOT HOST: " + text}, timeout=5)
        except requests.RequestException: pass

def phone_hash(phone):
    p = re.sub(r"^(\+?254|0)", "254", re.sub(r"[\s-]", "", str(phone)))
    return hashlib.sha256((p + clean("SECRET_KEY")).encode()).hexdigest()[:16]

def credits():
    c = db("GET", "credits")
    if c is None:
        try: c = find(martian("GET", "/account"), "credits", "spendableCredits", "balance", "coins")
        except (Fail, requests.RequestException): c = ""
        db("SET", "credits", str(c), "EX", 120)
    try: return float(c)
    except (TypeError, ValueError): return None

def sales_state():
    if db("GET", "paused"): return True, "Sales are paused for maintenance. Please check back soon."
    c, need = credits(), (int(clean("MIN_CREDITS")) if clean("MIN_CREDITS").isdigit() else 20)
    if c is not None and c < need:
        if db("SET", "lowalert", 1, "NX", "EX", 3600): alert(f"Credits are low ({c:g}). Sales paused until you add coins.")
        return True, "Deployments are temporarily unavailable. Please try again later."
    return False, ""

@app.get("/api/status")
def status():
    paused, reason = sales_state()
    return jsonify(paused=paused, reason=reason, support=db("GET", "support") or "")

def clean(name): return (E(name) or "").strip().strip("\"'")

def db(*cmd):
    url = clean("UPSTASH_REDIS_REST_URL") or clean("KV_REST_API_URL")
    tok = clean("UPSTASH_REDIS_REST_TOKEN") or clean("KV_REST_API_TOKEN")
    if not url or not tok: raise Fail("Redis variables are missing in Vercel.", 500)
    url = url.rstrip("/")
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+", url):
        raise Fail("UPSTASH_REDIS_REST_URL is wrong. Paste only the address, like https://name.upstash.io", 500)
    if not re.fullmatch(r"[A-Za-z0-9_=+/.-]+", tok):
        raise Fail("UPSTASH_REDIS_REST_TOKEN is wrong. Paste only the token, without quotes, spaces or its name.", 500)
    try:
        r = requests.post(url, json=list(cmd), headers={"Authorization": "Bearer " + tok}, timeout=10)
    except requests.RequestException:
        raise Fail("Cannot reach Redis. Check UPSTASH_REDIS_REST_URL and that the database exists.", 502)
    if not r.ok: raise Fail(f"Redis refused the request ({r.status_code}). Check UPSTASH_REDIS_REST_TOKEN.", 502)
    return r.json().get("result")

def load(key):
    v = db("GET", key)
    return json.loads(v) if v else None

def save(key, val): db("SET", key, json.dumps(val))

def call(base, key, method, path, **kw):
    r = requests.request(method, base + path, timeout=20,
                         headers={"Authorization": "Bearer " + E(key, ""), **kw.pop("headers", {})}, **kw)
    try: data = r.json()
    except ValueError:
        name = "Martian Host" if base == MARTIAN else "TechLand"
        raise Fail(f"{name} sent a web page instead of data (status {r.status_code}). Check the API address.", 502)
    if not r.ok:
        msg = data.get("error") or data.get("message") if isinstance(data, dict) else None
        raise Fail(str(msg or f"Request failed ({r.status_code})"), 502)
    return data

def martian(method, path, **kw): return call(MARTIAN, "MARTIAN_API_KEY", method, path, **kw)

def limit(name, n, secs):
    ip = request.headers.get("x-real-ip", request.remote_addr)
    key = f"rl:{name}:{ip}"
    count = db("INCR", key)
    if count == 1: db("EXPIRE", key, secs)
    if count > n: raise Fail("Too many attempts. Wait a while and try again.", 429)

def body(): return request.get_json(silent=True) or {}

def bot_info(bid):
    """Repo, Node version and setting NAMES of one bot (values are never kept). Cached 1 hour."""
    info = load(f"info2:{bid}")
    if info: return info
    res = martian("GET", f"/bots/{bid}")
    cfg = find(res, "config", "envVars", "env") or []
    keys = list(cfg) if isinstance(cfg, dict) else [c.get("key") for c in cfg if isinstance(c, dict)]
    info = {"repo": github_url(res), "keys": [k for k in keys if k],
            "node": str(find(res, "nodeVersion", "node_version") or "24"),
            "description": str(find(res, "description") or "")}
    db("SET", f"info2:{bid}", json.dumps(info), "EX", 3600)
    return info

def catalog():
    """Every bot on the Martian Host account, except copies that visitors bought."""
    rows = load("catalog2")
    if rows is None:
        sold, rows, partial, start = set(db("SMEMBERS", "sold") or []), [], False, time.time()
        for b in bot_list():
            bid, name = str(find(b, "id", "_id")), find(b, "name", "botName")
            if name in sold: continue
            try:
                # stop fetching details before Vercel times out; the rest load on the next visit
                if time.time() - start > 25: raise Fail("Still loading")
                rows.append({"id": bid, "name": name, **bot_info(bid)})
            except (Fail, requests.RequestException):
                partial = True
                rows.append({"id": bid, "name": name, "repo": "", "keys": [], "node": "24", "description": ""})
        db("SET", "catalog2", json.dumps(rows), "EX", 60 if partial else 600)
    saved = load("settings") or {}
    default = int(re.sub(r"\D", "", clean("BOT_PRICE").split(".")[0]) or 100)
    if not 1 <= default <= 250000: default = 100
    return [{**r, "price": default, **saved.get(r["id"], {})} for r in rows + (load("extra") or [])]

def templates():
    out = []
    for t in catalog():
        if not t.get("hidden"):
            out.append({**t, "available": bool(t["repo"])})
    return out

def find(obj, *names):
    """Find the first matching field in a nested API response."""
    if isinstance(obj, dict):
        for n in names:
            if obj.get(n) not in (None, ""): return obj[n]
        obj = list(obj.values())
    if isinstance(obj, list):
        for v in obj:
            got = find(v, *names) if isinstance(v, (dict, list)) else None
            if got is not None: return got

def bot_list():
    def rows(x):
        if isinstance(x, list): return [i for i in x if isinstance(i, dict)]
        if isinstance(x, dict):
            for v in x.values():
                got = rows(v)
                if got: return got
        return []
    return rows(martian("GET", "/bots"))

def github_url(record):
    named = find(record, "repoUrl", "repositoryUrl", "githubUrl", "repo_url", "gitUrl", "repository", "repo", "source")
    def strip(x):
        if isinstance(x, dict): return {k: strip(v) for k, v in x.items() if k not in ("config", "envVars", "env")}
        return [strip(v) for v in x] if isinstance(x, list) else x
    for text in (json.dumps(named), json.dumps(strip(record))):
        m = re.search(r"github\.com[/:]([\w.-]+/[\w.-]+)", text)
        if m: return "https://github.com/" + m.group(1).removesuffix(".git")
    return ""

# ---------- deploy after payment ----------
def deploy(order):
    res = martian("POST", "/deploy/github", json={
        "repoUrl": order["repo"], "botName": order["bot"], "nodeVersion": order["node"], **({"description": order["desc"]} if order.get("desc") else {}),
        "config": order["config"]})
    order.update(status="deploying", deployment=find(res, "deploymentId", "id"), config=[], error="")

def advance(oid):
    order = load("order:" + oid)
    if not order: raise Fail("Order not found.", 404)
    if order["status"] != "pending": return order
    pay = call(TECHLAND, "TECHLAND_KEY", "GET", "/payments/" + order["payment"])["payment"]
    if pay["status"] == "PENDING": return order
    if not db("SET", "lock:" + oid, 1, "NX", "EX", 120): return order
    order = load("order:" + oid)
    if order["status"] == "pending":
        if pay["status"] != "SUCCESS" or int(pay["amount"]) < order["price"]:
            if order.get("coupon"): db("INCR", "couponleft:" + order["coupon"])
            order.update(status="payment_failed", error=pay.get("message", "Payment failed"), config=[])
        else:
            order["receipt"] = pay.get("receipt")
            order["status"] = "starting"
            order["expires"] = int(time.time()) + 30 * 86400 * order.get("months", 1)
            order["ref"] = norm("REF" + oid)[:9]
            save("order:" + oid, order)
            try:
                db("HINCRBY", "sales", order.get("tid", "x"), 1)
                db("SET", "coupon:" + order["ref"], 10); db("SET", "couponleft:" + order["ref"], 20)
                if order["receipt"]: db("SET", "receipt:" + norm(order["receipt"]), oid)
            except Fail: pass
            alert(f"New order: {order['template']}, KES {order['price']} ({order['bot']})")
            try: deploy(order)
            except (Fail, requests.RequestException) as e:
                order.update(status="deploy_failed", error=getattr(e, "msg", "Deploy timed out"))
                alert(f"Deploy FAILED for paid order {order['bot']}. Open /admin to retry or refund.")
        save("order:" + oid, order)
    db("DEL", "lock:" + oid)
    return order

def public(o):
    return {k: o.get(k) for k in ("bot", "template", "price", "status", "receipt", "error", "created", "expires", "ref", "reviewed")}

# ---------- visitor routes ----------
@app.get("/")
def home(): return render_template("index.html")

def icon_map():
    raw = db("HGETALL", "icons") or []
    return {raw[i]: raw[i + 1] for i in range(0, len(raw) - 1, 2)}

@app.get("/api/templates")
def list_templates():
    raw = db("HGETALL", "sales") or []
    sold = {raw[i]: int(raw[i + 1]) for i in range(0, len(raw) - 1, 2)}
    icons = icon_map()
    rr = db("HGETALL", "ratings") or []
    rates = {rr[i]: int(rr[i + 1]) for i in range(0, len(rr) - 1, 2)}
    public_keys = ("id", "name", "description", "price", "keys", "available", "hints", "prefixes", "repo", "pair", "tutorial", "contact", "category", "featured")
    out = [{**{k: t.get(k) or ({} if k in ("hints", "prefixes") else "") for k in public_keys},
            "versions": [v["label"] for v in t.get("versions") or []], "sold": sold.get(t["id"], 0), "reviews": rates.get(t["id"] + ":n", 0),
            "rating": round(rates.get(t["id"] + ":sum", 0) / rates[t["id"] + ":n"], 1) if rates.get(t["id"] + ":n") else 0,
            "icon": f"/api/icon/{t['id']}?v={icons[t['id']]}" if t["id"] in icons else ""} for t in templates()]
    return jsonify(sorted(out, key=lambda t: (not t["featured"], -t["sold"])))

@app.get("/api/icon/<iid>")
def icon(iid):
    data = db("GET", "icon:" + iid) if re.fullmatch(r"[\w-]+", iid) else None
    m = re.fullmatch(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", data or "")
    if not m: raise Fail("No icon.", 404)
    return Response(base64.b64decode(m.group(2)), mimetype="image/" + m.group(1),
                    headers={"Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"})

def plan_price(unit, months):
    return max(1, unit * months * (100 - {3: 10, 6: 20}.get(months, 0)) // 100)

def norm(code): return re.sub(r"[^A-Z0-9]", "", str(code or "").upper())[:20]

def price_for(t, code):
    if not code: return t["price"]
    pct = db("GET", "coupon:" + code)
    if not pct or not str(pct).isdigit(): raise Fail("That coupon code is not valid.")
    left = db("GET", "couponleft:" + code)
    if not left or int(left) < 1: raise Fail("This coupon has been used up.")
    return max(1, t["price"] * (100 - int(pct)) // 100)

@app.get("/api/coupon")
def coupon():
    limit("coupon", 20, 600)
    t = next((t for t in templates() if t["id"] == request.args.get("template")), None)
    if not t: raise Fail("Pick an app first.")
    return jsonify(price=price_for(t, norm(request.args.get("code"))))

@app.get("/api/notice")
def notice(): return jsonify(text=db("GET", "notice") or "")

@app.post("/api/pay")
def pay():
    limit("pay", 5, 600)
    d = body()
    paused, reason = sales_state()
    if paused: raise Fail(reason, 503)
    months = int(d["months"]) if str(d.get("months")).isdigit() and 1 <= int(d["months"]) <= 6 else 1
    t = next((t for t in templates() if t["id"] == d.get("template") and t["available"]), None)
    name = re.sub(r"[^a-z0-9-]", "", str(d.get("botName", "")).lower())[:20]
    phone = re.sub(r"[\s-]", "", str(d.get("phone", "")))
    if not t or len(name) < 3: raise Fail("Pick a bot and a name of at least 3 letters or numbers.")
    if not re.fullmatch(r"(\+?254|0)[17]\d{8}", phone): raise Fail("Enter a valid M-Pesa number.")
    node = str(d.get("nodeVersion") or t["node"])
    if node not in ("18", "20", "22", "24", "26"): node = t["node"]
    given = d.get("config") or {}
    missing = [k for k in t["keys"] if not str(given.get(k, "")).strip()]
    if missing: raise Fail("Fill in: " + ", ".join(missing))
    for k, starts in (t.get("prefixes") or {}).items():
        if starts and not any(str(given[k]).strip().startswith(x) for x in starts):
            raise Fail(f"{k} must begin with " + " or ".join(starts))
    code = norm(d.get("coupon"))
    price = plan_price(price_for(t, code), months)
    repo, versions = t["repo"], t.get("versions") or []
    try: repo = versions[int(d.get("version"))]["repo"]
    except (TypeError, ValueError, IndexError): pass
    # check the repo deploys before taking money
    check = martian("POST", "/deploy/preflight/github", json={"repoUrl": repo, "botName": name})
    if isinstance(check, dict) and False in (check.get("ok"), check.get("success"), check.get("passed")):
        raise Fail("This bot cannot be deployed right now. You were not charged.")
    oid = secrets.token_urlsafe(12)
    order = {"bot": f"{name}-{secrets.token_hex(2)}", "template": t["name"], "repo": repo, "tid": t["id"], "coupon": code, "months": months, "list": t["price"], "phone_h": phone_hash(phone),
             "node": node, "desc": str(d.get("description", ""))[:200], "price": price, "status": "pending", "created": int(time.time()),
             "config": [{"key": k, "value": v} for k, v in (t.get("fixed") or {}).items() if k not in t["keys"]] + [{"key": k, "value": str(given[k])[:4000]} for k in t["keys"]]}
    if code:
        if db("DECR", "couponleft:" + code) < 0:
            db("INCR", "couponleft:" + code); raise Fail("This coupon has been used up.")
    try:
        res = call(TECHLAND, "TECHLAND_KEY", "POST", "/payments", headers={"Idempotency-Key": oid},
                   json={"phone": phone, "amount": price, "reference": "BOTHOST", "external_ref": oid})
    except Exception:
        if code: db("INCR", "couponleft:" + code)
        raise
    order["payment"] = res["id"]
    db("SADD", "sold", order["bot"])
    save("order:" + oid, order)
    db("LPUSH", "orders", oid)
    return jsonify(code=oid)

@app.get("/api/order/<oid>")
def order_status(oid):
    order = advance(oid)
    if order.get("renewal"):
        advance_renewal(order["renewal"])
        order = load("order:" + oid)
    out = public(order)
    out["renewing"] = bool(order.get("renewal"))
    if order.get("deployment"):
        try:
            s = martian("GET", f"/deploy/status/{order['deployment']}")
            out["progress"], out["message"] = find(s, "progress"), find(s, "message", "status")
        except Fail: pass
    return jsonify(out)

def start_bot(bid):
    try: martian("POST", f"/bots/{bid}/start")
    except Fail: pass  # 409 means it is already running

def bot_of(order):
    bot = next((b for b in bot_list() if find(b, "name", "botName") == order["bot"]), None)
    return find(bot, "id", "_id") if bot else None

def advance_renewal(rid):
    r = load("renew:" + rid)
    if not r or r["status"] != "pending": return
    pay = call(TECHLAND, "TECHLAND_KEY", "GET", "/payments/" + r["payment"])["payment"]
    if pay["status"] == "PENDING": return
    if not db("SET", "lock:R" + rid, 1, "NX", "EX", 120): return
    r = load("renew:" + rid)
    if r["status"] == "pending":
        o = load("order:" + r["oid"])
        if pay["status"] == "SUCCESS" and int(pay["amount"]) >= r["price"]:
            o["expires"] = max(int(time.time()), o.get("expires", 0)) + 30 * 86400 * r["months"]
            if o["status"] == "expired":
                bid = bot_of(o)
                if bid: start_bot(bid)
                o["status"] = "deploying"
            r["status"] = "done"
            alert(f"Renewal: {o['bot']} +{30 * r['months']} days, KES {r['price']}")
        else: r["status"] = "failed"
        o["renewal"] = None
        save("order:" + r["oid"], o); save("renew:" + rid, r)
    db("DEL", "lock:R" + rid)

@app.post("/api/order/<oid>/renew")
def renew(oid):
    limit("renew", 5, 600)
    d, order = body(), load("order:" + oid)
    if not order or order["status"] not in ("deploying", "expired"): raise Fail("This bot cannot be renewed.", 404)
    phone = re.sub(r"[\s-]", "", str(d.get("phone", "")))
    if not re.fullmatch(r"(\+?254|0)[17]\d{8}", phone): raise Fail("Enter a valid M-Pesa number.")
    months = int(d["months"]) if str(d.get("months")).isdigit() and 1 <= int(d["months"]) <= 6 else 1
    price, rid = plan_price(order["list"], months), secrets.token_urlsafe(10)
    res = call(TECHLAND, "TECHLAND_KEY", "POST", "/payments", headers={"Idempotency-Key": "R" + rid},
               json={"phone": phone, "amount": price, "reference": "BOTHOST", "external_ref": "R" + rid})
    save("renew:" + rid, {"oid": oid, "months": months, "price": price, "payment": res["id"], "status": "pending"})
    order["renewal"] = rid
    save("order:" + oid, order)
    return jsonify(ok=True)

@app.post("/api/lookup")
def lookup():
    limit("lookup", 5, 600)
    d = body()
    oid = db("GET", "receipt:" + norm(d.get("receipt")))
    o = load("order:" + oid) if oid else None
    if not o or o.get("phone_h") != phone_hash(d.get("phone", "")): raise Fail("No order matches those details.", 404)
    return jsonify(code=oid)

@app.post("/api/review")
def review():
    limit("review", 5, 3600)
    d = body()
    o = load("order:" + str(d.get("code", "")))
    stars = int(d["stars"]) if str(d.get("stars")).isdigit() and 1 <= int(d["stars"]) <= 5 else 0
    if not o or o["status"] not in ("deploying", "expired") or not stars:
        raise Fail("Choose 1 to 5 stars. Only paying customers can review.")
    if o.get("reviewed"): raise Fail("You already reviewed this app.")
    o["reviewed"] = True
    save("order:" + d["code"], o)
    db("HINCRBY", "ratings", o["tid"] + ":sum", stars); db("HINCRBY", "ratings", o["tid"] + ":n", 1)
    entry = json.dumps({"id": secrets.token_hex(4), "tid": o["tid"], "app": o["template"], "stars": stars, "text": str(d.get("text", ""))[:200]})
    for key in ("reviews:" + o["tid"], "allreviews"):
        db("LPUSH", key, entry); db("LTRIM", key, 0, 99)
    return jsonify(ok=True)

@app.get("/api/reviews/<tid>")
def reviews(tid): return jsonify([json.loads(x) for x in db("LRANGE", "reviews:" + re.sub(r"[^\w-]", "", tid), 0, 9) or []])

@app.get("/api/cron")
def cron():
    secret = clean("CRON_SECRET")
    if not secret or not hmac.compare_digest(request.headers.get("Authorization", ""), "Bearer " + secret): raise Fail("Not allowed.", 401)
    now, stopped, deleted, active = int(time.time()), 0, 0, []
    ids = db("LRANGE", "orders", 0, 299) or []
    raws = db("MGET", *["order:" + i for i in ids]) if ids else []
    for oid, raw in zip(ids, raws):
        o = json.loads(raw) if raw else None
        if not o or not o.get("expires"): continue
        if o["status"] == "deploying": active.append(o)
        if stopped + deleted >= 20: continue
        try:
            if o["status"] == "deploying" and o["expires"] < now:
                bid = bot_of(o)
                if bid: martian("POST", f"/bots/{bid}/stop")
                o["status"] = "expired"; stopped += 1
            elif o["status"] == "expired" and o["expires"] + 7 * 86400 < now:
                bid = bot_of(o)
                if bid: martian("DELETE", f"/bots/{bid}")
                o["status"] = "deleted"; deleted += 1
            else: continue
            save("order:" + oid, o)
        except (Fail, requests.RequestException): continue
    try:
        live = {find(b, "name", "botName"): str(find(b, "status") or "") for b in bot_list()}
        down = [o["bot"] for o in active if o["status"] == "deploying" and live.get(o["bot"], "running") not in ("running", "unknown")]
        if down: alert("Bots not running: " + ", ".join(down[:8]))
    except (Fail, requests.RequestException): pass
    if stopped or deleted: alert(f"Expiry run: {stopped} bot(s) stopped, {deleted} deleted.")
    return jsonify(stopped=stopped, deleted=deleted)

@app.post("/api/order/<oid>/<action>")
def order_action(oid, action):
    order = load("order:" + oid)
    if not order or order["status"] != "deploying": raise Fail("No deployed bot for this code.", 404)
    if action not in ("start", "restart", "stop", "logs", "info"): raise Fail("Unknown action.", 404)
    limit(action, 20 if action in ("logs", "info") else 4, 3600)
    bot = next((b for b in bot_list() if find(b, "name", "botName") == order["bot"]), None)
    if not bot: raise Fail("Your bot is not listed yet. Try again in a minute.", 404)
    bid = find(bot, "id", "_id")
    if action == "info": return jsonify(text=f"Status: {find(bot, 'status') or 'unknown'}\n{find(bot, 'url') or ''}")
    if action == "logs":
        res = martian("GET", f"/bots/{bid}/logs?lines=100")
        logs = find(res, "logs", "raw") or res
        return jsonify(text=logs if isinstance(logs, str) else json.dumps(logs, indent=1))
    martian("POST", f"/bots/{bid}/{action}")
    return jsonify(text=f"{action.title()} requested.")

@app.post("/api/webhook")
def webhook():
    ts = request.headers.get("X-Techland-Timestamp", "")
    sig = request.headers.get("X-Techland-Signature", "")
    secret = E("TECHLAND_WEBHOOK_SECRET", "")
    mac = "sha256=" + hmac.new(secret.encode(), ts.encode() + b"." + request.get_data(), hashlib.sha256).hexdigest()
    if not secret or not ts.isdigit() or abs(time.time() - int(ts)) > 300 or not hmac.compare_digest(mac.encode(), sig.encode()):
        raise Fail("Bad signature", 401)
    ref = find(body(), "external_ref")
    if ref and load("order:" + ref): advance(ref)
    elif ref and ref[:1] == "R" and load("renew:" + ref[1:]): advance_renewal(ref[1:])
    return jsonify(ok=True)

# ---------- admin ----------
def parse_fields(d):
    lines = [x.strip() for x in str(d.get("keys", "")).splitlines() if x.strip()]
    if len(lines) == 1 and "|" not in lines[0]: lines = [x.strip() for x in lines[0].split(",") if x.strip()]
    keys, hints, prefixes, versions = [], {}, {}, []
    for line in lines:
        k, _, rest = line.partition("|")
        h, _, pre = rest.partition("|")
        k = re.sub(r"[^A-Za-z0-9_]", "", k)[:60]
        if k:
            keys.append(k); hints[k] = h.strip()[:200]
            prefixes[k] = [x.strip()[:40] for x in pre.split(",") if x.strip()]
    for line in str(d.get("versions", "")).splitlines():
        label, _, url = line.partition("|")
        if label.strip() and url.strip().startswith("https://github.com/"):
            versions.append({"label": label.strip()[:40], "repo": url.strip()})
    fixed = {}
    for line in str(d.get("fixed", "")).splitlines():
        k, _, v = line.partition("=")
        k = re.sub(r"[^A-Za-z0-9_]", "", k)[:60]
        if k and v.strip(): fixed[k] = v.strip()[:500]
    links = {n: str(d.get(n, "")).strip() for n in ("pair", "tutorial", "contact")}
    return {"fixed": fixed, "category": str(d.get("category", "")).strip()[:30], "description": str(d.get("description", ""))[:300], "keys": keys, "hints": hints,
            "prefixes": prefixes, "versions": versions,
            **{k: (v if v.startswith("https://") else "") for k, v in links.items()}}

def make_app(d):
    name, repo = str(d.get("name", "")).strip()[:60], str(d.get("repo", "")).strip()
    if not name or not repo.startswith("https://github.com/"): raise Fail("Enter a name and a GitHub URL.")
    return {"id": "x" + secrets.token_hex(4), "name": name, "repo": repo, "node": "24", "extra": True, **parse_fields(d)}

@app.get("/admin/export.csv")
def export():
    if not session.get("admin"): raise Fail("Sign in first.", 401)
    ids = db("LRANGE", "orders", 0, 299) or []
    raws = db("MGET", *["order:" + i for i in ids]) if ids else []
    q = lambda v: '"' + ("'" if str(v)[:1] in "=+-@" else "") + str(v).replace('"', '""') + '"'
    lines = ["created,bot,app,price,status,receipt,expires"]
    for r in raws:
        o = json.loads(r) if r else None
        if o: lines.append(",".join(q(o.get(k, "")) for k in ("created", "bot", "template", "price", "status", "receipt", "expires")))
    return Response("\n".join(lines), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=orders.csv"})

@app.get("/manifest.webmanifest")
def manifest():
    return jsonify(name="BOT HOST", short_name="BOT HOST", start_url="/", display="standalone", background_color="#10271d",
                   theme_color="#10271d", icons=[{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}])

@app.get("/icon.svg")
def icon_svg():
    return Response('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" rx="22" fill="#10271d"/><text x="50" y="64" font-size="46" font-weight="800" text-anchor="middle" fill="#c9f26b" font-family="sans-serif">BH</text></svg>', mimetype="image/svg+xml")

@app.get("/sw.js")
def sw(): return Response("self.addEventListener('fetch',()=>{});", mimetype="text/javascript", headers={"Cache-Control": "no-cache"})

@app.get("/admin")
def admin_page(): return render_template("admin.html")

@app.post("/api/admin/login")
def login():
    limit("login", 10, 900)
    d = body()
    ok = all(clean(env) and hmac.compare_digest(str(d.get(f, "")).strip().encode(), clean(env).encode())
             for f, env in (("username", "ADMIN_USERNAME"), ("password", "ADMIN_PASSWORD")))
    if not ok or not E("SECRET_KEY"): raise Fail("Wrong login, or admin variables are not set.", 401)
    session.permanent = True
    session["admin"] = True
    db("DEL", "rl:login:" + request.headers.get("x-real-ip", request.remote_addr))
    return jsonify(ok=True)

@app.post("/api/admin/<action>")
def admin(action):
    if not session.get("admin") or not request.is_json: raise Fail("Sign in first.", 401)
    d = body()
    if action == "data":
        ids = db("LRANGE", "orders", 0, 299) or []
        raws = db("MGET", *["order:" + i for i in ids]) if ids else []
        full = [(i, json.loads(r)) for i, r in zip(ids, raws) if r]
        orders = [{"id": i, **public(o)} for i, o in full[:50]]
        daily, top = {}, {}
        for _, o in full:
            if o["status"] in ("starting", "deploying", "expired", "deleted", "deploy_failed"):
                day = time.strftime("%Y-%m-%d", time.gmtime(o["created"]))
                daily[day] = daily.get(day, 0) + o["price"]
                top[o["template"]] = top.get(o["template"], 0) + 1
        stats = {"daily": sorted(daily.items())[-14:], "top": sorted(top.items(), key=lambda x: -x[1])[:5]}
        errors, account, bots, items = [], {}, [], []
        def attempt(fn, fallback):
            try: return fn()
            except (Fail, requests.RequestException) as e:
                errors.append(e.msg if isinstance(e, Fail) else why(e))
                return fallback
        account = attempt(lambda: martian("GET", "/account"), {})
        bots = attempt(lambda: [{"id": find(x, "id", "_id"), "name": find(x, "name", "botName"),
                                 "status": find(x, "status")} for x in bot_list()], [])
        icons = icon_map()
        items = [{**i, "icon": i["id"] in icons} for i in attempt(catalog, [])]
        return jsonify(catalog=items, orders=orders, bots=bots, errors=sorted(set(errors)),
                       credits=find(account, "credits", "spendableCredits", "spendableCoins", "coins"), notice=db("GET", "notice") or "",
                       earned=sum(daily.values()), stats=stats, paused=bool(db("GET", "paused")),
                       attention=sum(1 for _, o in full if o["status"] == "deploy_failed"),
                       reviews=[json.loads(x) for x in db("LRANGE", "allreviews", 0, 29) or []], support=db("GET", "support") or "")
    if action in ("price", "repo", "hide", "show", "feature", "unfeature"):
        saved = load("settings") or {}
        item = saved.setdefault(str(d.get("id")), {})
        value = str(d.get("value", "")).strip()
        if action == "price":
            if not value.isdigit() or not 1 <= int(value) <= 250000: raise Fail("Price must be 1 to 250000.")
            item["price"] = int(value)
        elif action == "repo":
            if not value.startswith("https://github.com/"): raise Fail("Enter a GitHub URL.")
            item["repo"] = value
        elif action in ("hide", "show"): item["hidden"] = action == "hide"
        else: item["featured"] = action == "feature"
        save("settings", saved)
    elif action == "add": save("extra", (load("extra") or []) + [make_app(d)])
    elif action == "edit":
        fields = parse_fields(d)
        name, repo = str(d.get("name", "")).strip()[:60], str(d.get("repo", "")).strip()
        if repo and not repo.startswith("https://github.com/"): raise Fail("Enter a GitHub URL.")
        if name: fields["name"] = name
        if repo: fields["repo"] = repo
        bid, extra = str(d.get("id", "")), load("extra") or []
        if any(x["id"] == bid for x in extra):
            save("extra", [{**x, **fields} if x["id"] == bid else x for x in extra])
        else:
            saved = load("settings") or {}
            saved.setdefault(bid, {}).update(fields)
            save("settings", saved)
    elif action == "icon":
        data, iid = str(d.get("data", "")), str(d.get("id", ""))
        if not re.fullmatch(r"data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/=]{20,60000}", data) or not re.fullmatch(r"[\w-]+", iid):
            raise Fail("Send a small PNG, JPEG or WebP image.")
        db("SET", "icon:" + iid, data); db("HSET", "icons", iid, int(time.time()))
    elif action == "noicon":
        iid = str(d.get("id", ""))
        if re.fullmatch(r"[\w-]+", iid): db("HDEL", "icons", iid); db("DEL", "icon:" + iid)
    elif action == "coupon":
        code = norm(d.get("code"))
        pct, uses = [int(x) if str(x).isdigit() else 0 for x in (d.get("percent"), d.get("uses"))]
        if not code: raise Fail("Enter a code.")
        if pct == 0: db("DEL", "coupon:" + code); db("DEL", "couponleft:" + code)
        elif 1 <= pct <= 90 and 1 <= uses <= 10000: db("SET", "coupon:" + code, pct); db("SET", "couponleft:" + code, uses)
        else: raise Fail("Percent 1 to 90 and uses 1 to 10000, or percent 0 to delete the code.")
    elif action == "pause": db("SET", "paused", 1) if d.get("on") else db("DEL", "paused")
    elif action == "refunded":
        o = load("order:" + str(d.get("id")))
        if not o or o["status"] != "deploy_failed": raise Fail("Only failed deploys can be marked refunded.")
        o["status"] = "refunded"; save("order:" + d["id"], o)
    elif action == "gift":
        o = load("order:" + str(d.get("id")))
        days = int(d["days"]) if str(d.get("days")).isdigit() and 1 <= int(d["days"]) <= 365 else 0
        if not o or not days or o["status"] not in ("deploying", "expired"): raise Fail("Enter 1 to 365 days for an active or expired order.")
        o["expires"] = max(int(time.time()), o.get("expires", 0)) + days * 86400
        if o["status"] == "expired":
            bid = bot_of(o)
            if bid: start_bot(bid)
            o["status"] = "deploying"
        save("order:" + d["id"], o)
    elif action == "support":
        url = str(d.get("url", "")).strip()
        if url and not url.startswith("https://"): raise Fail("The support link must start with https://")
        db("SET", "support", url) if url else db("DEL", "support")
    elif action == "delreview":
        raw = next((x for x in db("LRANGE", "allreviews", 0, 99) or [] if json.loads(x).get("id") == str(d.get("id"))), None)
        if not raw: raise Fail("Review not found.", 404)
        e = json.loads(raw)
        db("LREM", "allreviews", 0, raw); db("LREM", "reviews:" + e["tid"], 0, raw)
        db("HINCRBY", "ratings", e["tid"] + ":sum", -e["stars"]); db("HINCRBY", "ratings", e["tid"] + ":n", -1)
    elif action == "seed":
        have = {x["repo"] for x in load("extra") or []}
        new = [{"id": "x" + secrets.token_hex(4), "extra": True, "node": "24", **a} for a in APPS if a["repo"] not in have]
        save("extra", (load("extra") or []) + new)
    elif action == "bulk":
        added = []
        for line in str(d.get("text", "")).splitlines()[:50]:
            name, _, rest = line.partition("|")
            repo, _, desc = rest.partition("|")
            try: added.append(make_app({"name": name, "repo": repo, "description": desc}))
            except Fail: pass
        if not added: raise Fail("No valid lines. Use: Name | https://github.com/owner/repo | description")
        save("extra", (load("extra") or []) + added)
    elif action == "notice":
        text = str(d.get("text", "")).strip()[:300]
        db("SET", "notice", text) if text else db("DEL", "notice")
    elif action == "remove": save("extra", [x for x in load("extra") or [] if x["id"] != d.get("id")])
    elif action == "fields":
        def shape(x):
            if isinstance(x, dict): return {k: shape(v) for k, v in x.items() if k not in ("config", "envVars", "env")}
            if isinstance(x, list): return [shape(x[0])] if x else []
            return type(x).__name__
        first = bot_list()[:1]
        detail = martian("GET", f"/bots/{find(first[0], 'id', '_id')}") if first else None
        return jsonify(text=json.dumps({"list": shape(first), "detail": shape(detail)}, indent=1))
    elif action == "refresh":
        for r in load("catalog2") or []: db("DEL", "info2:" + r["id"])
        db("DEL", "catalog2")
    elif action == "retry":
        order = load("order:" + str(d.get("id")))
        if not order or order["status"] != "deploy_failed": raise Fail("Only failed deploys can be retried.")
        if not db("SET", "lock:" + d["id"], 1, "NX", "EX", 120): raise Fail("Already retrying.")
        deploy(order); save("order:" + d["id"], order); db("DEL", "lock:" + d["id"])
    elif action in ("start", "restart", "stop", "delete"):
        bid = str(d.get("id", ""))
        if not re.fullmatch(r"[\w-]+", bid): raise Fail("Bad bot ID.")
        martian("DELETE", f"/bots/{bid}") if action == "delete" else martian("POST", f"/bots/{bid}/{action}")
    elif action == "logout": session.clear()
    else: raise Fail("Unknown action.", 404)
    return jsonify(ok=True)
