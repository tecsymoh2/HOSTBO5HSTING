import os, json, time, hmac, hashlib, secrets, re
from datetime import timedelta
import requests
from flask import Flask, request, jsonify, render_template, session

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
            order.update(status="payment_failed", error=pay.get("message", "Payment failed"), config=[])
        else:
            order["receipt"] = pay.get("receipt")
            order["status"] = "starting"
            save("order:" + oid, order)
            try: db("HINCRBY", "sales", order.get("tid", "x"), 1)
            except Fail: pass
            try: deploy(order)
            except (Fail, requests.RequestException) as e:
                order.update(status="deploy_failed", error=getattr(e, "msg", "Deploy timed out"))
        save("order:" + oid, order)
    db("DEL", "lock:" + oid)
    return order

def public(o):
    return {k: o.get(k) for k in ("bot", "template", "price", "status", "receipt", "error", "created")}

# ---------- visitor routes ----------
@app.get("/")
def home(): return render_template("index.html")

@app.get("/api/templates")
def list_templates():
    raw = db("HGETALL", "sales") or []
    sold = {raw[i]: int(raw[i + 1]) for i in range(0, len(raw) - 1, 2)}
    public_keys = ("id", "name", "description", "price", "keys", "available", "hints", "prefixes", "repo", "pair", "tutorial", "contact")
    out = [{**{k: t.get(k) or ({} if k in ("hints", "prefixes") else "") for k in public_keys},
            "versions": [v["label"] for v in t.get("versions") or []], "sold": sold.get(t["id"], 0)} for t in templates()]
    return jsonify(sorted(out, key=lambda t: -t["sold"]))

@app.get("/api/notice")
def notice(): return jsonify(text=db("GET", "notice") or "")

@app.post("/api/pay")
def pay():
    limit("pay", 5, 600)
    d = body()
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
    repo, versions = t["repo"], t.get("versions") or []
    try: repo = versions[int(d.get("version"))]["repo"]
    except (TypeError, ValueError, IndexError): pass
    # check the repo deploys before taking money
    check = martian("POST", "/deploy/preflight/github", json={"repoUrl": repo, "botName": name})
    if isinstance(check, dict) and False in (check.get("ok"), check.get("success"), check.get("passed")):
        raise Fail("This bot cannot be deployed right now. You were not charged.")
    oid = secrets.token_urlsafe(12)
    order = {"bot": f"{name}-{secrets.token_hex(2)}", "template": t["name"], "repo": repo, "tid": t["id"],
             "node": node, "desc": str(d.get("description", ""))[:200], "price": t["price"], "status": "pending", "created": int(time.time()),
             "config": [{"key": k, "value": str(given[k])[:4000]} for k in t["keys"]]}
    res = call(TECHLAND, "TECHLAND_KEY", "POST", "/payments", headers={"Idempotency-Key": oid},
               json={"phone": phone, "amount": t["price"], "reference": "BOTHOST", "external_ref": oid})
    order["payment"] = res["id"]
    db("SADD", "sold", order["bot"])
    save("order:" + oid, order)
    db("LPUSH", "orders", oid)
    return jsonify(code=oid)

@app.get("/api/order/<oid>")
def order_status(oid):
    order = advance(oid)
    out = public(order)
    if order.get("deployment"):
        try:
            s = martian("GET", f"/deploy/status/{order['deployment']}")
            out["progress"], out["message"] = find(s, "progress"), find(s, "message", "status")
        except Fail: pass
    return jsonify(out)

@app.post("/api/order/<oid>/<action>")
def order_action(oid, action):
    order = load("order:" + oid)
    if not order or order["status"] != "deploying": raise Fail("No deployed bot for this code.", 404)
    if action not in ("restart", "stop", "logs", "info"): raise Fail("Unknown action.", 404)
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
    links = {n: str(d.get(n, "")).strip() for n in ("pair", "tutorial", "contact")}
    return {"description": str(d.get("description", ""))[:300], "keys": keys, "hints": hints,
            "prefixes": prefixes, "versions": versions,
            **{k: (v if v.startswith("https://") else "") for k, v in links.items()}}

def make_app(d):
    name, repo = str(d.get("name", "")).strip()[:60], str(d.get("repo", "")).strip()
    if not name or not repo.startswith("https://github.com/"): raise Fail("Enter a name and a GitHub URL.")
    return {"id": "x" + secrets.token_hex(4), "name": name, "repo": repo, "node": "24", "extra": True, **parse_fields(d)}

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
        ids = db("LRANGE", "orders", 0, 49) or []
        orders = [{"id": i, **public(o)} for i in ids if (o := load("order:" + i))]
        errors, account, bots, items = [], {}, [], []
        def attempt(fn, fallback):
            try: return fn()
            except (Fail, requests.RequestException) as e:
                errors.append(e.msg if isinstance(e, Fail) else why(e))
                return fallback
        account = attempt(lambda: martian("GET", "/account"), {})
        bots = attempt(lambda: [{"id": find(x, "id", "_id"), "name": find(x, "name", "botName"),
                                 "status": find(x, "status")} for x in bot_list()], [])
        items = attempt(catalog, [])
        return jsonify(catalog=items, orders=orders, bots=bots, errors=sorted(set(errors)),
                       credits=find(account, "credits", "spendableCredits"), notice=db("GET", "notice") or "",
                       earned=sum(o["price"] for o in orders if o["status"] in ("starting", "deploying")))
    if action in ("price", "repo", "hide", "show"):
        saved = load("settings") or {}
        item = saved.setdefault(str(d.get("id")), {})
        value = str(d.get("value", "")).strip()
        if action == "price":
            if not value.isdigit() or not 1 <= int(value) <= 250000: raise Fail("Price must be 1 to 250000.")
            item["price"] = int(value)
        elif action == "repo":
            if not value.startswith("https://github.com/"): raise Fail("Enter a GitHub URL.")
            item["repo"] = value
        else: item["hidden"] = action == "hide"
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
    elif action in ("restart", "stop", "delete"):
        bid = str(d.get("id", ""))
        if not re.fullmatch(r"[\w-]+", bid): raise Fail("Bad bot ID.")
        martian("DELETE", f"/bots/{bid}") if action == "delete" else martian("POST", f"/bots/{bid}/{action}")
    elif action == "logout": session.clear()
    else: raise Fail("Unknown action.", 404)
    return jsonify(ok=True)
