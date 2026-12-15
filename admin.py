# admin.py (2026-12-11) — แผงแอดมินบนเว็บ: สั่งคำสั่ง Vantage เข้าแมพ รวมมิจของtangsan โดยไม่ต้องเข้าเกม
#   • ส่งคำสั่ง : Open Cloud Messaging → topic "VantageWeb" (เกม: ServerScriptService.Vantage.WebConsole)
#   • รายชื่อเซิร์ฟ: MemoryStore VantageWeb_Servers (key = JobId) · ผลคำสั่ง: VantageWeb_Results (key = id:JobId)
#   • แบนคนที่ไม่อยู่ในเกม: Open Cloud User Restrictions (แบนจริงของ Roblox)
# API key: env ROBLOX_API_KEY (ถ้าไม่มี ใช้ API_KEY เดิม) · เข้าหน้าได้ด้วยรหัสเว็บ (PASSWORD) เท่านั้น
import json, time, uuid, threading, urllib.request, urllib.parse, urllib.error
from concurrent.futures import ThreadPoolExecutor

TOPIC = "VantageWeb"
SERVERS_MAP = "VantageWeb_Servers"
RESULTS_MAP = "VantageWeb_Results"

_cfg = {"key": "", "universe": "", "owner": 0}
_hist = []          # ประวัติคำสั่งจากเว็บ (หายตอน deploy ใหม่)
_hlock = threading.Lock()
_fails = {}         # ip -> [count, until] กันเดารหัส
_flock = threading.Lock()


def setup(api_key, universe_id, owner_id):
    _cfg["key"] = api_key or ""
    _cfg["universe"] = str(universe_id or "")
    _cfg["owner"] = int(owner_id or 0)


# ---------- กันเดารหัสผ่าน ----------
def locked(ip):
    with _flock:
        e = _fails.get(ip)
        return bool(e and e[1] > time.time())


def note_fail(ip):
    with _flock:
        e = _fails.get(ip) or [0, 0]
        e[0] += 1
        if e[0] >= 5:
            e = [0, time.time() + 600]  # ผิด 5 ครั้ง = ล็อก 10 นาที
        _fails[ip] = e


def note_ok(ip):
    with _flock:
        _fails.pop(ip, None)


# ---------- Open Cloud ----------
def _req(method, url, body=None, what="", allow404=False):
    data = None if body is None else json.dumps(body).encode()
    headers = {"x-api-key": _cfg["key"]}
    if data is not None:
        headers["Content-Type"] = "application/json"
    last = None
    for attempt in range(3):
        if attempt:
            time.sleep(0.5 * attempt)
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read().decode()
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as e:
            if e.code == 404 and allow404:
                return None
            try:
                msg = e.read().decode()[:300]
            except Exception:
                msg = ""
            if e.code in (429, 500, 502, 503, 504):
                last = RuntimeError(f"{what} HTTP {e.code}")
                continue
            print(f"[admin] {what} HTTP {e.code} {msg}")
            if e.code in (401, 403):
                raise RuntimeError(f"{what}: API key ไม่มีสิทธิ์ (HTTP {e.code}) — เช็คสิทธิ์ของ key ใน Creator Hub")
            raise RuntimeError(f"{what} HTTP {e.code} {msg}")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = RuntimeError(f"{what}: {e}")
            continue
    raise last


def _map_items(name):
    base = f"https://apis.roblox.com/cloud/v2/universes/{_cfg['universe']}/memory-store/sorted-maps/{name}/items"
    out, token = [], ""
    for _ in range(5):
        q = {"maxPageSize": 100}
        if token:
            q["pageToken"] = token
        d = _req("GET", base + "?" + urllib.parse.urlencode(q), what="อ่านรายชื่อเซิร์ฟ") or {}
        out += d.get("items") or d.get("memoryStoreSortedMapItems") or []
        token = d.get("nextPageToken") or ""
        if not token:
            break
    return out


def _map_get(name, key):
    url = (f"https://apis.roblox.com/cloud/v2/universes/{_cfg['universe']}/memory-store/sorted-maps/{name}/items/"
           + urllib.parse.quote(key, safe=""))
    d = _req("GET", url, what="อ่านผลคำสั่ง", allow404=True)
    if not d:
        return None
    v = d.get("value")
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except Exception:
            return None
    return v if isinstance(v, dict) else None


def servers():
    now = time.time()
    out = []
    for it in _map_items(SERVERS_MAP):
        v = it.get("value")
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except Exception:
                continue
        if not isinstance(v, dict) or now - (v.get("t") or 0) > 100:
            continue
        out.append(v)
    out.sort(key=lambda s: (s.get("studio") is True, -(s.get("count") or 0)))
    return out


# ---------- (2026-12-15) รูปแนบประกาศเต็มจอ: ฝากในหน่วยความจำชั่วคราว (ไม่ลงดิสก์) · เกมดึงด้วยรหัสสุ่ม · หมดอายุ 3 นาที ----------
import base64 as _b64, secrets as _secrets, hmac as _hmac
_imgs = {}
_ilock = threading.Lock()
IMG_TTL = 180
IMG_MAX_W, IMG_MAX_H = 1024, 576


def _img_purge(now):
    for k in [k for k, v in _imgs.items() if v["exp"] < now]:
        del _imgs[k]


def img_put(w, h, b64):
    """รับรูป RGB ดิบ (base64) ขนาด w×h → คืน {id, k} ไว้แนบกับคำสั่ง alert"""
    try:
        w, h = int(w), int(h)
    except Exception:
        raise ValueError("ขนาดรูปไม่ถูกต้อง")
    if not (8 <= w <= IMG_MAX_W and 8 <= h <= IMG_MAX_H):
        raise ValueError("รูปใหญ่เกินไป")
    if not isinstance(b64, str) or len(b64) > 4 * (IMG_MAX_W * IMG_MAX_H * 3) // 3 + 8:
        raise ValueError("ข้อมูลรูปใหญ่เกินไป")
    try:
        raw = _b64.b64decode(b64, validate=True)
    except Exception:
        raise ValueError("ข้อมูลรูปเสีย")
    if len(raw) != w * h * 3:
        raise ValueError("ข้อมูลรูปไม่ครบ")
    now = time.time()
    iid, key = _secrets.token_urlsafe(9), _secrets.token_urlsafe(16)
    with _ilock:
        _img_purge(now)
        if len(_imgs) >= 40:
            raise ValueError("ส่งรูปถี่เกินไป รอสักครู่")
        _imgs[iid] = {"k": key, "w": w, "h": h, "b64": b64, "exp": now + IMG_TTL}
    return {"i": iid, "k": key}


def img_get(iid, key):
    """เกมดึงรูป (ไม่ต้องใช้รหัสผ่านเว็บ แต่ต้องมีรหัสสุ่มของรูปนั้น) → dict หรือ None"""
    now = time.time()
    with _ilock:
        _img_purge(now)
        e = _imgs.get(str(iid or ""))
        if not e or not _hmac.compare_digest(e["k"].encode(), str(key or "").encode()):
            return None
        return {"w": e["w"], "h": e["h"], "b64": e["b64"]}


def publish(line, job="", img=None, dur=None):
    line = (line or "").strip()[:400]
    if not line:
        raise ValueError("พิมพ์คำสั่งก่อน")
    mid = uuid.uuid4().hex[:16]
    body = {"v": 1, "id": mid, "t": int(time.time()), "kind": "cmd", "line": line, "job": job or ""}
    imgs = img if isinstance(img, list) else ([img] if isinstance(img, dict) else [])
    ok_imgs = [{"i": str(x["i"]), "k": str(x["k"])} for x in imgs[:5] if isinstance(x, dict) and img_get(x.get("i"), x.get("k"))]
    if ok_imgs and line.split(" ")[0] == "alert":
        body["imgs"] = ok_imgs  # (2026-12-15) หลายรูป → ในเกมกด ◀ ▶
    try:
        dur = int(dur) if dur not in (None, "") else None
    except Exception:
        dur = None
    if dur and line.split(" ")[0] == "alert" and 3 <= dur <= 120:
        body["dur"] = dur  # (2026-12-15) เวลาแสดงประกาศเต็มจอ (วินาที)
    msg = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    if len(msg.encode()) > 1000:
        raise ValueError("ข้อความยาวเกินไป" + (" (มีรูปหลายรูป ลองย่อข้อความหรือลดจำนวนรูป)" if body.get("imgs") else ""))
    url = f"https://apis.roblox.com/messaging-service/v1/universes/{_cfg['universe']}/topics/{TOPIC}"
    _req("POST", url, {"message": msg}, what="ส่งคำสั่งเข้าเกม")
    with _hlock:
        _hist.insert(0, {"id": mid, "line": line, "job": job or "", "t": int(time.time())})
        del _hist[60:]
    return mid


def results(mid, jobs):
    jobs = [j for j in jobs if isinstance(j, str) and 0 < len(j) <= 80][:40]
    out = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {j: ex.submit(_map_get, RESULTS_MAP, f"{mid}:{j}") for j in jobs}
        for j, f in futs.items():
            try:
                r = f.result()
            except Exception:
                r = None
            if r:
                out[j] = {"ok": r.get("ok"), "msg": r.get("msg"), "count": r.get("count")}
    return out


def history():
    with _hlock:
        return list(_hist)


def user_id_from_name(name):
    name = (name or "").strip().lstrip("@")
    if name.isdigit():
        return int(name), name
    req = urllib.request.Request("https://users.roblox.com/v1/usernames/users",
                                 data=json.dumps({"usernames": [name], "excludeBannedUsers": False}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        d = json.loads(r.read().decode())
    for u in d.get("data") or []:
        return int(u["id"]), u.get("name") or name
    raise ValueError(f"ไม่เจอชื่อ {name}")


def ban(user, seconds=0, reason="", unban=False):
    uid, uname = user_id_from_name(user)
    if uid == _cfg["owner"]:
        raise ValueError("แบนเจ้าของแมพไม่ได้")
    gjr = {"active": not unban}
    if not unban:
        gjr["displayReason"] = (reason or "Banned by staff")[:400]
        gjr["privateReason"] = "Banned from web admin"
        gjr["excludeAltAccounts"] = False
        if seconds and seconds > 0:
            gjr["duration"] = f"{int(seconds)}s"
    url = (f"https://apis.roblox.com/cloud/v2/universes/{_cfg['universe']}/user-restrictions/{uid}"
           "?updateMask=gameJoinRestriction")
    _req("PATCH", url, {"gameJoinRestriction": gjr}, what="แบนผู้เล่น")
    with _hlock:
        _hist.insert(0, {"id": "", "line": ("unban " if unban else "ban ") + f"{uname} ({uid})", "job": "", "t": int(time.time())})
        del _hist[60:]
    return {"userId": uid, "name": uname}


ADMIN_HTML = r"""<!DOCTYPE html>
<html lang="th"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>แผงจัดการ · รวมมิจของtangsan</title><link rel="icon" type="image/png" href="data:image/png;base64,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"><link rel="apple-touch-icon" href="data:image/png;base64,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">
<style>
*{box-sizing:border-box;margin:0;padding:0}
:root{--bg0:#fbeff7;--bg1:#fff7fb;--bg2:#f6e9f8;--bg3:#eeddf6;--line:#f2c9e2;--tx:#4a3a63;--dim:#7a6890;--ac:#9b5de5;--ok:#2e9e6a;--bad:#d9466b;--warn:#b07400}
body{background:var(--bg0);color:var(--tx);font-family:'Segoe UI',system-ui,sans-serif;font-size:14px}
button,input,select{font:inherit;color:inherit}
.app{display:flex;min-height:100vh}
aside{width:230px;background:var(--bg1);border-right:1.5px solid var(--line);padding:18px 12px;display:flex;flex-direction:column;gap:4px;position:sticky;top:0;height:100vh}
.logo{display:flex;align-items:center;gap:10px;font-weight:800;font-size:16px;padding:4px 8px 16px}
.logo span{width:34px;height:34px;border-radius:10px;background:var(--ac);color:#fff;display:grid;place-items:center;font-size:18px}
.nav{display:flex;align-items:center;gap:10px;padding:10px 12px;border-radius:12px;border:none;background:none;cursor:pointer;text-align:left;font-weight:600;color:var(--dim)}
.nav:hover{background:var(--bg2)}.nav.on{background:var(--bg3);color:var(--tx)}
.nav i{font-style:normal;width:20px;text-align:center}
.me{margin-top:auto;background:var(--bg2);border-radius:12px;padding:10px 12px;font-size:12px;color:var(--dim)}
.me b{color:var(--tx);font-size:13px}
main{flex:1;padding:22px 26px;min-width:0}
.head{display:flex;justify-content:space-between;align-items:flex-start;gap:10px;margin-bottom:16px}
h1{font-size:22px;font-weight:800}.sub{color:var(--dim);font-size:13px;margin-top:2px}
h3{font-size:12px;font-weight:800;color:var(--dim);margin:16px 0 8px;letter-spacing:.3px}
.card{background:var(--bg1);border:1.5px solid var(--line);border-radius:16px;padding:14px}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}
.stat .l{color:var(--dim);font-size:12px;font-weight:600}.stat .v{font-size:26px;font-weight:800;margin-top:4px}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.btn{border:none;border-radius:11px;padding:9px 14px;cursor:pointer;font-weight:700;background:var(--bg3);color:var(--tx);display:inline-flex;align-items:center;gap:6px}
.btn:hover{filter:brightness(.97)}.btn:disabled{opacity:.5;cursor:default}
.btn.pri{background:var(--ac);color:#fff}.btn.red{background:#ffd9e1;color:var(--bad)}.btn.sm{padding:6px 10px;font-size:12px}
.in{background:#fff;border:1.5px solid var(--bg3);border-radius:11px;padding:9px 11px;min-width:0}
.in:focus{outline:none;border-color:var(--ac)}
.grid2{display:grid;grid-template-columns:330px 1fr;gap:14px;align-items:start}
@media(max-width:900px){aside{display:none}.grid2,.stats{grid-template-columns:1fr}.mnav{display:flex!important}}
.mnav{display:none;gap:6px;overflow:auto;margin-bottom:12px}
.list{display:flex;flex-direction:column;gap:6px;max-height:68vh;overflow:auto}
.pl{display:flex;align-items:center;gap:10px;padding:8px 10px;border-radius:12px;cursor:pointer;border:1.5px solid transparent;background:#fff}
.pl:hover{border-color:var(--line)}.pl.on{border-color:var(--ac);background:var(--bg2)}
.pl img,.av{width:36px;height:36px;border-radius:50%;background:var(--bg2);flex:none}
.pl .n{font-weight:700}.dim{color:var(--dim);font-size:12px}
.tag{font-size:11px;font-weight:800;border-radius:999px;padding:2px 8px;background:var(--bg3);color:#6b3fb0}
.tag.y{background:#fff1d1;color:var(--warn)}.tag.g{background:#dff5ea;color:var(--ok)}
.acts{display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:8px}
.act{background:#fff;border:1.5px solid var(--bg3);border-radius:12px;padding:10px 8px;cursor:pointer;text-align:center;font-weight:700;font-size:13px}
.act:hover{border-color:var(--ac)}.act.live{border-color:var(--ac);background:var(--bg2);color:#6b3fb0}.act .e{font-size:20px;display:block;margin-bottom:3px}.act.red{color:var(--bad)}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin:10px 0}
.chip{border:1.5px solid var(--bg3);background:#fff;border-radius:999px;padding:6px 12px;cursor:pointer;font-weight:700;font-size:12px;color:var(--dim)}
.chip.on{background:var(--ac);border-color:var(--ac);color:#fff}
.cmd{display:flex;gap:10px;align-items:center;padding:9px 10px;border-radius:11px;cursor:pointer;background:#fff;border:1.5px solid transparent}
.cmd:hover{border-color:var(--line)}.cmd.on{border-color:var(--ac);background:var(--bg2)}
.cmd b{font-size:13px}.cmd code{font-size:11px;color:var(--dim)}
.f{margin-bottom:12px}.f label{display:block;font-weight:700;font-size:12px;margin-bottom:5px}.f .in{width:100%}
.avs{display:flex;flex-wrap:wrap;gap:8px;align-items:center}.avp{position:relative;cursor:pointer}.avp img{width:46px;height:46px;border-radius:50%;border:3px solid transparent;background:var(--bg2);display:block}.avp:hover img{border-color:var(--line)}.avp.on img{border-color:var(--ac)}.avp .tip{display:none;position:absolute;bottom:54px;left:50%;transform:translateX(-50%);background:var(--tx);color:#fff;font-size:11px;line-height:1.4;padding:5px 9px;border-radius:8px;white-space:nowrap;z-index:3;text-align:center}.avp:hover .tip{display:block}.avs .chip.on{background:var(--ac);border-color:var(--ac);color:#fff}.selname{margin-top:6px;font-weight:700;font-size:13px}
.empty{text-align:center;color:var(--dim);padding:40px 10px}
.feed{position:fixed;right:16px;bottom:16px;width:340px;max-height:46vh;overflow:auto;display:flex;flex-direction:column;gap:8px;z-index:5}
.res{background:#fff;border:1.5px solid var(--line);border-radius:12px;padding:10px 12px;font-size:12px;box-shadow:0 4px 14px rgba(155,93,229,.12)}
.res b{font-size:13px}.ok{color:var(--ok)}.bad{color:var(--bad)}
.res .x{float:right;cursor:pointer;color:var(--dim)}
.modal{position:fixed;inset:0;background:rgba(74,58,99,.35);display:none;align-items:center;justify-content:center;z-index:8;padding:16px}
.modal .box{background:var(--bg1);border:1.5px solid var(--line);border-radius:18px;padding:18px;width:100%;max-width:400px}
.imList{display:flex;gap:8px;overflow-x:auto;margin-top:10px}.imItem{position:relative;flex:0 0 auto}.imItem canvas{height:84px;width:auto;border-radius:10px;border:1.5px solid var(--line);display:block;background:#000}.imX{position:absolute;top:3px;right:3px;background:rgba(0,0,0,.6);color:#fff;border-radius:50%;width:20px;height:20px;font-size:11px;display:grid;place-items:center;cursor:pointer}.imN{position:absolute;left:4px;bottom:3px;background:rgba(155,93,229,.9);color:#fff;border-radius:8px;padding:0 6px;font-size:11px;font-weight:700}
.modal h2{font-size:17px;font-weight:800;margin-bottom:6px}.modal .row{justify-content:flex-end;margin-top:14px}
.star{border:none;background:none;cursor:pointer;font-size:16px;opacity:.35;padding:2px}.star.on{opacity:1}
#upd{font-size:12px;color:var(--dim);margin-right:8px}
@media(max-width:900px){main{padding:16px 12px 90px}.mnav{position:fixed;left:0;right:0;bottom:0;z-index:6;background:var(--bg1);border-top:1.5px solid var(--line);justify-content:space-around;padding:6px 4px;margin:0}.mnav .chip{border:none;background:none;display:flex;flex-direction:column;align-items:center;font-size:11px;padding:4px 6px}.mnav .chip.on{color:var(--ac)}.mnav .chip i{font-style:normal;font-size:20px}.feed{bottom:76px;right:8px;left:8px;width:auto}}
#login{position:fixed;inset:0;background:rgba(251,239,247,.97);display:none;align-items:center;justify-content:center;z-index:9}
.page{display:none}.page.on{display:block}
</style></head><body>
<div id="login"><div class="card" style="width:320px;text-align:center"><div style="font-size:30px">🛡️</div><h1 style="font-size:18px;margin:6px 0">แผงจัดการ</h1><p class="sub">ใส่รหัสผ่านเว็บ (เจ้าของเท่านั้น)</p>
<div class="row" style="justify-content:center;margin-top:12px"><input id="pw" class="in" type="password" placeholder="รหัสผ่าน" onkeydown="if(event.key==='Enter')login()"><button class="btn pri" onclick="login()">เข้า</button></div>
<p id="lerr" class="bad" style="margin-top:8px;font-size:13px"></p></div></div>
<div class="app">
<aside><div class="logo"><span>🛡️</span>รวมมิจของtangsan</div>
<button class="nav on" data-p="home"><i>🏠</i>หน้าแรก</button>
<button class="nav" data-p="players"><i>👥</i>ผู้เล่น</button>
<button class="nav" data-p="cmds"><i>⌨️</i>คำสั่งทั้งหมด</button>
<button class="nav" data-p="joins"><i>🚪</i>ประวัติคนเข้า</button>
<button class="nav" data-p="ac"><i>🚨</i>สงสัยใช้โปร <span class="tag y" id="acN" style="margin-left:auto"></span></button>
<button class="nav" data-p="ban"><i>🚫</i>แบน / ปลดแบน</button>
<button class="nav" data-p="hist"><i>🕘</i>ประวัติคำสั่ง</button>
<div class="me"><b>TungsanSL</b><br>Owner · สั่งจากเว็บ<br><a href="#" onclick="logout();return false" style="color:var(--ac)">ออกจากระบบ</a></div></aside>
<main>
<div class="mnav" id="mnav"></div>
<div class="head"><div><h1 id="title">หน้าแรก</h1><div class="sub" id="subt"></div></div><div class="row"><span id="upd"></span><button class="btn sm" onclick="loadServers(true)">🔄 รีเฟรช</button></div></div>

<section class="page on" id="p-home">
<div class="stats"><div class="card stat"><div class="l">🌐 เซิร์ฟที่เปิดอยู่</div><div class="v" id="sSrv">-</div></div>
<div class="card stat"><div class="l">👥 คนออนไลน์</div><div class="v" id="sPl">-</div></div>
<div class="card stat"><div class="l">🚪 คนเข้าวันนี้ <span class="dim" id="sNew"></span></div><div class="v" id="sToday">-</div></div>
<div class="card stat" style="cursor:pointer" onclick="go('ac')"><div class="l">🚨 สงสัยใช้โปร (7 วัน)</div><div class="v" id="sAc">-</div></div></div>
<h3>ทางลัด · ส่งทุกเซิร์ฟ</h3>
<div class="card"><div class="row"><input id="qMsg" class="in" style="flex:1;min-width:200px" placeholder="พิมพ์ข้อความประกาศ..." onkeydown="if(event.key==='Enter')quick('announce')">
<button class="btn pri" onclick="quick('announce')">📢 ประกาศ</button><button class="btn" onclick="quick('alert')">🖥️ เต็มจอ</button><button class="btn" onclick="openImg()">🖼️ เต็มจอ + รูป</button></div>
<div class="row" style="margin-top:10px"><button class="btn sm" onclick="askCountdown()">⏱️ นับถอยหลัง</button><button class="btn sm" onclick="send('stopcountdown','','หยุดนับถอยหลัง')">⏹️ หยุดนับ</button>
<button class="btn sm" onclick="send('day','','กลางวัน')">☀️ กลางวัน</button><button class="btn sm" onclick="send('night','','กลางคืน')">🌙 กลางคืน</button>
<button class="btn sm" onclick="send('serverlock','','ล็อกเซิร์ฟ')">🔒 ล็อกเซิร์ฟ</button><button class="btn sm" onclick="send('serverunlock','','ปลดล็อกเซิร์ฟ')">🔓 ปลดล็อก</button>
<button class="btn sm" onclick="send('clean','','เก็บของบนพื้น')">🧹 เก็บของบนพื้น</button></div></div>
<h3>⭐ คำสั่งโปรด</h3><div class="card" id="favBox"></div>
<h3>เซิร์ฟที่เปิดอยู่</h3><div id="srvList"></div>
</section>

<section class="page" id="p-players"><div class="grid2">
<div class="card"><input id="pSearch" class="in" style="width:100%" placeholder="🔍 ค้นหาชื่อผู้เล่น" oninput="renderPlayers()"><div class="list" id="pList" style="margin-top:10px"></div></div>
<div class="card" id="pDetail"><div class="empty">👈 เลือกผู้เล่นจากรายชื่อ<br>เพื่อดูข้อมูลและสั่งการ</div></div>
</div></section>

<section class="page" id="p-cmds"><div class="grid2">
<div class="card"><input id="cSearch" class="in" style="width:100%" placeholder="🔍 ค้นหาคำสั่ง" oninput="renderCmds()"><div class="chips" id="cCats"></div><div class="list" id="cList"></div></div>
<div class="card" id="cForm"><div class="empty">👈 เลือกคำสั่ง<br>กรอกตัวเลือกแล้วกดใช้ได้เลย ไม่ต้องพิมพ์</div></div>
</div></section>

<section class="page" id="p-joins"><div class="card"><div class="row"><input id="jq" class="in" style="flex:1;min-width:180px" placeholder="🔍 ค้นหาชื่อ / ID" oninput="renderJoins()"></div>
<div class="chips" id="jFil"></div><div id="jBody"></div></div></section>
<section class="page" id="p-ac"><div class="card"><div class="row"><input id="aq" class="in" style="flex:1;min-width:180px" placeholder="🔍 ค้นหาชื่อ / ID" oninput="renderAc()"></div>
<div class="chips" id="aFil"></div><div id="aBody"></div></div></section>
<section class="page" id="p-ban"><div class="card" style="max-width:560px">
<p class="sub" style="margin-bottom:12px">แบนจริงของ Roblox ใช้ได้แม้คนนั้นไม่อยู่ในเกม · แบนเจ้าของแมพไม่ได้</p>
<div class="f"><label>เลือกจากคนที่ออนไลน์ <span class="dim">(หรือพิมพ์ชื่อด้านล่าง ถ้าไม่อยู่ในเกม)</span></label><div class="avs" id="banAvs"></div></div>
<div class="f"><label>ชื่อผู้ใช้ หรือ UserId</label><input id="bUser" class="in" placeholder="เช่น Builderman" oninput="document.querySelectorAll('#banAvs .avp').forEach(x=>x.classList.remove('on'))"></div>
<div class="f"><label>ระยะเวลา</label><select id="bDur" class="in"><option value="0">ถาวร</option><option value="3600">1 ชั่วโมง</option><option value="86400">1 วัน</option><option value="604800">7 วัน</option><option value="2592000">30 วัน</option></select></div>
<div class="f"><label>เหตุผล (ผู้เล่นจะเห็น)</label><input id="bReason" class="in" placeholder="เช่น ใช้โปร"></div>
<div class="row"><button class="btn red" onclick="ban(false)">🚫 แบน</button><button class="btn" onclick="ban(true)">↩️ ปลดแบน</button></div>
<p id="bMsg" class="dim" style="margin-top:10px"></p></div>
<h3>แบนจากเว็บล่าสุด</h3><div class="card" style="max-width:560px" id="banList"><div class="empty">ยังไม่มี</div></div></section>

<section class="page" id="p-hist"><div class="card" id="histBox"><div class="empty">-</div></div></section>
</main></div>
<div class="feed" id="feed"></div>
<div class="modal" id="imgModal"><div class="box" style="max-width:460px"><h2>🖼️ ประกาศเต็มจอ + รูป</h2><div class="dim">รูปแสดงครั้งเดียว ไม่อัปขึ้น Roblox · เว็บลบรูปเองใน 3 นาที</div>
<input id="imMsg" class="in" style="width:100%;margin-top:10px" placeholder="ข้อความประกาศ (ต้องใส่)" maxlength="200">
<label class="btn" style="display:block;text-align:center;margin-top:10px;cursor:pointer">📁 เลือกรูปจากเครื่อง (ได้หลายรูป สูงสุด 5)<input id="imFile" type="file" accept="image/*" multiple style="display:none" onchange="imgPick(this)"></label>
<div id="imList" class="imList"></div><div class="dim" id="imInfo" style="margin-top:4px"></div>
<div class="row" style="justify-content:flex-start;margin-top:10px;gap:6px"><span class="dim">ความคมชัด:</span><select id="imQ" class="in" onchange="imgDraw()"><option value="320">ปกติ 320×180 (ไวสุด ~1-2 วิ)</option><option value="480">คมขึ้น 480×270 (~2-4 วิ)</option><option value="640">คมมาก 640×360 (~3-6 วิ)</option><option value="800" selected>HD 800×450 (~5-10 วิ)</option><option value="1024">สูงสุด 1024×576 (~8-15 วิ · มือถือเก่าอาจไม่ขึ้น)</option></select><select id="imSrv" class="in"></select></div>
<div class="row" style="justify-content:flex-start;margin-top:8px;gap:6px"><span class="dim">แสดงนาน:</span><select id="imDur" class="in"><option value="">อัตโนมัติ (ตามความยาวข้อความ)</option><option value="5">5 วินาที</option><option value="10">10 วินาที</option><option value="15">15 วินาที</option><option value="20">20 วินาที</option><option value="30">30 วินาที</option><option value="45">45 วินาที</option><option value="60">1 นาที</option><option value="90">1 นาทีครึ่ง</option><option value="120">2 นาที</option></select></div>
<div class="row"><button class="btn" onclick="closeImg()">ยกเลิก</button><button class="btn pri" id="imGo" onclick="sendImg()">ประกาศ 🖥️</button></div></div></div>
<div class="modal" id="modal"><div class="box"><div class="row" style="justify-content:flex-start;margin:0 0 8px" id="mHead"></div><h2 id="mTitle"></h2><div class="dim" id="mText"></div><div id="mPresets" class="chips"></div><input id="mIn" class="in" style="width:100%;display:none"><div class="row"><button class="btn" id="mNo">ยกเลิก</button><button class="btn pri" id="mYes">ตกลง</button></div></div></div>
<script>
const CMDS=[{"i":"flame","c":"player","a":[{"t":"player","n":"player"},{"t":"color","o":true,"n":"color"}],"tg":true,"n":"fire"},{"i":"cloud","c":"player","a":[{"t":"player","n":"player"},{"t":"color","o":true,"n":"color"}],"tg":true,"n":"smoke"},{"i":"sparkles","c":"player","a":[{"t":"player","n":"player"},{"t":"color","o":true,"n":"color"}],"tg":true,"n":"sparkles"},{"i":"shield","c":"player","a":[{"t":"player","n":"player"}],"al":["ff"],"tg":true,"n":"forcefield"},{"i":"person-standing","h":true,"c":"player","a":[{"t":"player","n":"player"}],"n":"sit"},{"i":"flag","c":"player","a":[{"t":"player","n":"player"},{"t":"team","n":"team"}],"n":"team"},{"i":"heart","c":"player","a":[{"t":"player","n":"player"},{"min":1,"d":100,"max":100000,"t":"number","n":"amount"}],"al":["hp"],"n":"health"},{"i":"scissors","h":true,"c":"player","a":[{"t":"player","n":"player"}],"al":["unhat"],"n":"removehats"},{"i":"eraser","h":true,"c":"player","a":[{"t":"player","n":"player"}],"al":["cleartools"],"n":"strip"},{"i":"gift","c":"player","a":[{"t":"player","n":"player"},{"t":"tool","n":"tool"}],"n":"give"},{"i":"list","c":"player","a":[{"t":"player","n":"player"}],"n":"tools"},{"i":"megaphone","c":"comms","a":[{"t":"text","n":"message"}],"al":["m"],"n":"announce"},{"i":"mail","c":"comms","a":[{"t":"player","n":"player"},{"t":"text","n":"message"}],"al":["pm"],"n":"message"},{"i":"bell","c":"comms","a":[{"t":"text","n":"message"}],"n":"hint"},{"i":"siren","c":"comms","a":[{"t":"text","n":"message"}],"n":"alert"},{"i":"alarm-clock","c":"comms","a":[{"min":1,"d":10,"max":3600,"t":"integer","n":"seconds"},{"d":"Countdown","t":"text","o":true,"n":"label"}],"n":"countdown"},{"i":"circle-x","c":"comms","a":[],"n":"stopcountdown"},{"i":"bell-ring","c":"comms","a":[{"t":"player","n":"player"},{"t":"enum","n":"kind"},{"t":"text","n":"message"}],"n":"notify"},{"i":"bomb","h":true,"c":"fun","a":[{"t":"player","n":"player"},{"t":"boolean","o":true,"n":"deadly"}],"al":["boom"],"n":"explode"},{"i":"footprints","h":true,"c":"fun","a":[{"t":"player","n":"player"}],"n":"trip"},{"i":"rocket","h":true,"c":"fun","a":[{"t":"player","n":"player"},{"min":20,"d":150,"max":400,"t":"number","n":"power"}],"n":"rocket"},{"i":"rotate-cw","h":true,"c":"fun","a":[{"t":"player","n":"player"},{"min":1,"d":4,"max":15,"t":"number","n":"seconds"},{"min":1,"d":12,"max":30,"t":"number","n":"speed"}],"n":"spin"},{"i":"wind","h":true,"c":"fun","a":[{"t":"player","n":"player"},{"min":20,"d":150,"max":400,"t":"number","n":"power"}],"n":"fling"},{"i":"arrow-up-down","h":true,"c":"fun","a":[{"t":"player","n":"player"},{"min":1,"d":5,"max":10,"t":"integer","n":"bounces"},{"min":20,"d":90,"max":200,"t":"number","n":"power"}],"n":"bounce"},{"i":"activity","h":true,"c":"fun","a":[{"t":"player","n":"player"},{"min":1,"d":4,"max":30,"t":"number","n":"seconds"},{"min":0.1,"d":1,"max":3,"t":"number","n":"strength"}],"n":"shake"},{"i":"hand","h":true,"c":"fun","a":[{"t":"player","n":"player"},{"min":0,"d":10,"max":100,"t":"number","n":"damage"}],"n":"slap"},{"i":"activity","c":"info","a":[{"s":true,"t":"player","n":"player"}],"n":"ping"},{"i":"calendar","c":"info","a":[{"s":true,"t":"player","n":"player"}],"n":"age"},{"i":"hash","c":"info","a":[{"t":"string","n":"username"}],"n":"userid"},{"i":"at-sign","c":"info","a":[{"min":1,"t":"integer","n":"userid"}],"n":"username"},{"i":"clock","c":"info","a":[],"n":"servertime"},{"i":"chart-bar","c":"info","a":[{"s":true,"t":"player","n":"player"}],"n":"stats"},{"i":"locate","c":"info","a":[{"s":true,"t":"player","n":"player"}],"al":["pos"],"n":"position"},{"i":"calendar-clock","c":"info","a":[{"s":true,"t":"player","n":"player"}],"n":"joined"},{"i":"log-out","h":true,"c":"moderation","a":[{"t":"player","n":"player"},{"d":"Removed by staff","t":"text","o":true,"n":"reason"}],"n":"kick"},{"i":"ban","h":true,"c":"moderation","a":[{"t":"player","n":"player"},{"d":0,"t":"duration","o":true,"n":"duration"},{"d":"Banned by staff","t":"text","o":true,"n":"reason"}],"n":"ban"},{"i":"triangle-alert","h":true,"c":"moderation","a":[{"t":"player","n":"player"},{"t":"text","n":"reason"}],"n":"warn"},{"i":"file-warning","c":"moderation","a":[{"s":true,"t":"player","n":"player"}],"n":"warnings"},{"i":"eraser","h":true,"c":"moderation","a":[{"t":"player","n":"player"}],"n":"clearwarns"},{"i":"volume-x","h":true,"c":"moderation","a":[{"t":"player","n":"player"},{"d":0,"t":"duration","o":true,"n":"duration"}],"tg":true,"n":"mute"},{"i":"sticky-note","c":"moderation","a":[{"s":true,"t":"player","n":"player"},{"t":"text","n":"note"}],"n":"note"},{"i":"lock","h":true,"c":"moderation","a":[{"t":"player","n":"player"},{"d":0,"t":"duration","o":true,"n":"duration"}],"tg":true,"n":"jail"},{"i":"eraser","h":true,"c":"moderation","a":[{"s":true,"t":"player","n":"player"}],"n":"unwarn"},{"i":"volume-x","c":"moderation","a":[],"n":"muted"},{"i":"clipboard-list","c":"moderation","a":[{"s":true,"t":"player","n":"player"}],"n":"notes"},{"i":"map-pin","h":true,"c":"movement","a":[{"t":"player","n":"player"},{"t":"string","n":"to"}],"n":"tp"},{"i":"snowflake","h":true,"c":"movement","a":[{"t":"player","n":"player"}],"tg":true,"n":"freeze"},{"i":"feather","c":"movement","a":[{"t":"player","n":"player"},{"min":1,"d":60,"max":500,"t":"number","o":true,"n":"speed"}],"tg":true,"n":"fly"},{"i":"ghost","c":"movement","a":[{"t":"player","n":"player"}],"tg":true,"n":"noclip"},{"i":"arrow-up","c":"movement","a":[{"t":"player","n":"player"}],"n":"unstuck"},{"i":"flag","h":true,"c":"movement","a":[{"t":"player","n":"player"}],"n":"spawn"},{"i":"arrow-left-right","h":true,"c":"movement","a":[{"t":"player","n":"player"},{"t":"string","n":"other"}],"n":"swap"},{"i":"rocket","h":true,"c":"movement","a":[{"t":"player","n":"player"},{"min":10,"d":100,"max":500,"t":"number","o":true,"n":"power"}],"n":"launch"},{"i":"gauge","c":"player","a":[{"t":"player","n":"player"},{"min":0,"d":50,"max":500,"t":"number","n":"speed"}],"n":"speed"},{"i":"arrow-up","c":"player","a":[{"t":"player","n":"player"},{"min":0,"d":100,"max":500,"t":"number","n":"power"}],"n":"jump"},{"i":"heart-pulse","c":"player","a":[{"t":"player","n":"player"}],"n":"heal"},{"i":"skull","h":true,"c":"player","a":[{"t":"player","n":"player"}],"n":"kill"},{"i":"refresh-cw","c":"player","a":[{"t":"player","n":"player"}],"n":"respawn"},{"i":"shield-check","c":"player","a":[{"t":"player","n":"player"}],"tg":true,"n":"god"},{"i":"scaling","c":"player","a":[{"t":"player","n":"player"},{"min":0.25,"d":2,"max":6,"t":"number","n":"scale"}],"n":"size"},{"i":"eye-off","c":"player","a":[{"t":"player","n":"player"}],"tg":true,"n":"invisible"},{"i":"refresh-cw","h":true,"c":"server","a":[{"t":"player","n":"player"}],"n":"rejoin"},{"i":"users","c":"server","a":[],"n":"players"},{"i":"power","c":"server","a":[{"d":"This server is shutting down","t":"text","o":true,"n":"reason"}],"n":"shutdown"},{"i":"server","c":"server","a":[],"n":"serverinfo"},{"i":"timer","c":"server","a":[],"n":"uptime"},{"i":"activity","c":"server","a":[],"n":"fps"},{"i":"lock","c":"server","a":[],"n":"serverlock"},{"i":"lock-open","c":"server","a":[],"n":"serverunlock"},{"i":"hash","c":"server","a":[],"n":"version"},{"i":"clock","c":"world","a":[{"min":0,"d":14,"max":24,"t":"number","n":"hour"}],"n":"time"},{"i":"sun","c":"world","a":[],"n":"day"},{"i":"moon","c":"world","a":[],"n":"night"},{"i":"arrow-down","c":"world","a":[{"min":0,"d":196.2,"max":400,"t":"number","n":"gravity"}],"n":"gravity"},{"i":"cloud-fog","c":"world","a":[{"min":0,"d":300,"max":100000,"t":"number","n":"distance"}],"n":"fog"},{"i":"lightbulb","c":"world","a":[{"min":0,"d":2,"max":10,"t":"number","n":"level"}],"n":"brightness"},{"i":"trash-2","c":"world","a":[],"n":"clean"},{"i":"scan-eye","h":true,"c":"world","a":[{"t":"player","n":"player"},{"min":1,"d":90,"max":120,"t":"number","n":"fov"}],"n":"fov"}];const TH={"fire":["ไฟลุก","ใส่ไฟรอบตัว (กดซ้ำ = ปิด)"],"smoke":["ควัน","ใส่ควันรอบตัว (กดซ้ำ = ปิด)"],"sparkles":["ประกายวิบวับ","ใส่ประกายรอบตัว (กดซ้ำ = ปิด)"],"forcefield":["เกราะ","เกราะกันดาเมจ (กดซ้ำ = ปิด)"],"sit":["นั่งลง","สั่งให้นั่ง"],"team":["ย้ายทีม","ย้ายไปทีมอื่น"],"health":["ตั้งเลือด","ตั้งเลือดสูงสุด"],"removehats":["ถอดของแต่ง","ถอดไอเทมแต่งตัวออกหมด"],"strip":["เก็บของถือ","เอาไอเทมถือออกหมด"],"give":["แจกของถือ","แจกไอเทมถือจากคลัง"],"tools":["ดูของถือ","ดูว่าถือไอเทมอะไรบ้าง"],"announce":["ประกาศ","แถบข้อความให้ทุกคน"],"message":["ส่งข้อความส่วนตัว","ข้อความถึงผู้เล่นคนเดียว"],"hint":["โน้ตสั้น","โน้ตเด้งสั้นๆ ให้ทุกคน"],"alert":["ประกาศเต็มจอ","ข้อความเต็มจอให้ทุกคน"],"countdown":["นับถอยหลัง","ตัวนับถอยหลังให้ทุกคนเห็น"],"stopcountdown":["หยุดนับถอยหลัง","เอาตัวนับถอยหลังออก"],"notify":["แจ้งเตือน","โน้ตเด้งถึงคนเดียว"],"explode":["ระเบิด","ระเบิดใส่ (ไม่ตายถ้าไม่เปิด deadly)"],"trip":["ทำให้ล้ม","ล้มลงพื้น"],"rocket":["จรวด","ยิงขึ้นฟ้า"],"spin":["หมุนติ้ว","หมุนสักพัก"],"fling":["เหวี่ยง","เหวี่ยงออกไปไกลๆ"],"bounce":["เด้งดึ๋ง","เด้งสูงทุกครั้งที่ตกพื้น"],"shake":["สั่นจอ","จอสั่นสักพัก"],"slap":["ตบ","ตบกระเด็น เลือดลดนิดหน่อย"],"ping":["ดูปิง","ความหน่วงเน็ต"],"age":["อายุบัญชี","บัญชีสร้างมานานแค่ไหน"],"userid":["หา UserId","จากชื่อผู้ใช้"],"username":["หาชื่อผู้ใช้","จาก UserId"],"servertime":["เวลาเซิร์ฟ","วันเวลาเซิร์ฟ (UTC)"],"stats":["ข้อมูลตัวละคร","เลือด ความเร็ว ทีม ตำแหน่ง"],"position":["ตำแหน่ง","ยืนอยู่ตรงไหน"],"joined":["เข้ามานานเท่าไร","อยู่ในเซิร์ฟมานานแค่ไหน"],"kick":["เตะออก","เตะออกจากเซิร์ฟ"],"ban":["แบน","แบนออกจากเกม (ถาวร/ตั้งเวลา)"],"warn":["เตือน","เตือนและจดไว้"],"warnings":["ดูคำเตือน","คำเตือนของผู้เล่น"],"clearwarns":["ลบคำเตือนทั้งหมด","ล้างคำเตือน"],"mute":["ปิดแชท","ปิดแชท (กดซ้ำ = เปิด)"],"note":["จดโน้ตลับ","โน้ตที่เห็นแค่ทีมงาน"],"jail":["ขังคุก","ขังลอยฟ้า (กดซ้ำ = ปล่อย)"],"unwarn":["ลบคำเตือนล่าสุด","ลบคำเตือนอันล่าสุด"],"muted":["ใครถูกปิดแชท","รายชื่อคนที่ถูกปิดแชท"],"notes":["ดูโน้ตลับ","โน้ตของผู้เล่น"],"tp":["วาร์ปไปหาคนอื่น","วาร์ปคนหนึ่งไปหาอีกคน"],"freeze":["แช่แข็ง","ขยับไม่ได้ (กดซ้ำ = ปล่อย)"],"fly":["ให้บินได้","บินได้ (กดซ้ำ = ปิด)"],"noclip":["ทะลุกำแพง","เดินทะลุกำแพง (กดซ้ำ = ปิด)"],"unstuck":["ช่วยตัวติด","ดึงออกจากพื้น/กำแพง"],"spawn":["ส่งกลับจุดเกิด","วาร์ปไปจุดเกิด"],"swap":["สลับตำแหน่ง","สลับที่ 2 คน"],"launch":["โยนขึ้นฟ้า","โยนขึ้นตรงๆ"],"speed":["ความเร็วเดิน","ตั้งความเร็ว (ปกติ 16)"],"jump":["แรงกระโดด","ตั้งแรงกระโดด (ปกติ 50)"],"heal":["เติมเลือด","เลือดเต็ม"],"kill":["ฆ่า","เลือดหมด"],"respawn":["เกิดใหม่","โหลดตัวละครใหม่"],"god":["อมตะ","ไม่ตาย (กดซ้ำ = ปิด)"],"size":["ย่อ/ขยายตัว","เปลี่ยนขนาดตัว (ปกติ 1)"],"invisible":["ล่องหน","มองไม่เห็นตัว (กดซ้ำ = ปิด)"],"rejoin":["รีจอย","ออกแล้วเข้าเซิร์ฟเดิมใหม่"],"players":["รายชื่อคนในเซิร์ฟ","ใครอยู่ในเซิร์ฟบ้าง"],"shutdown":["ปิดเซิร์ฟ","ปิดเซิร์ฟ เตะทุกคน"],"serverinfo":["ข้อมูลเซิร์ฟ","จำนวนคน เวลาเปิด รหัส"],"uptime":["เซิร์ฟเปิดมานาน","เปิดมานานเท่าไร"],"fps":["FPS เซิร์ฟ","ความลื่นของเซิร์ฟ"],"serverlock":["ล็อกเซิร์ฟ","ไม่ให้คนนอกเข้า"],"serverunlock":["ปลดล็อกเซิร์ฟ","ให้ทุกคนเข้าได้"],"version":["เวอร์ชันแมพ","เวอร์ชันที่เซิร์ฟใช้"],"time":["ตั้งเวลา","เวลาในแมพ 0-24"],"day":["กลางวัน","ตั้งเป็นเที่ยงวัน"],"night":["กลางคืน","ตั้งเป็นเที่ยงคืน"],"gravity":["แรงโน้มถ่วง","ปกติ 196.2"],"fog":["หมอก","ระยะมองเห็น (0 = ไม่มีหมอก)"],"brightness":["ความสว่าง","0-10"],"clean":["เก็บของบนพื้น","ของที่ตกบนพื้นออก"],"fov":["มุมกล้อง","FOV ของผู้เล่น"]};
const CATS=[['all','ทั้งหมด'],['moderation','ดูแลเซิร์ฟ'],['fun','สนุก'],['player','ผู้เล่น'],['movement','เคลื่อนที่'],['comms','สื่อสาร'],['world','โลก'],['server','เซิร์ฟ'],['info','ข้อมูล'],['other','อื่นๆ']];
const DANGER=new Set(['kick','ban','kill','shutdown','warn','clearwarns','jail']);
const OTHER=new Set(['version','fps','uptime','servertime','userid','username','serverinfo','players','muted','tools','team','give','health','fov','gravity','brightness','fog']);CMDS.forEach(c=>{if(OTHER.has(c.n))c.c='other'});
const REASONS=['ใช้โปร','พูดจาไม่ดี','ก่อกวนคนอื่น','สแปมแชท','ชื่อ/ชุดไม่เหมาะสม'];
let FAV=(()=>{try{return JSON.parse(localStorage.getItem('ph_admin_fav'))||['announce','countdown','spin','rejoin']}catch(e){return ['announce','countdown','spin','rejoin']}})();let LAST=0;
const ARGTH={player:'ผู้เล่น',reason:'เหตุผล',duration:'ระยะเวลา',message:'ข้อความ',seconds:'วินาที',label:'ชื่อตัวนับ',power:'แรง',speed:'ความเร็ว',strength:'ความแรง',damage:'ดาเมจ',bounces:'จำนวนเด้ง',amount:'จำนวน',color:'สี',team:'ชื่อทีม',tool:'ชื่อของถือ',kind:'สีของโน้ต',deadly:'ตายจริงไหม',username:'ชื่อผู้ใช้',userid:'UserId',note:'โน้ต',to:'ไปหาใคร (ชื่อ)',other:'สลับกับใคร (ชื่อ)',scale:'ขนาด',hour:'ชั่วโมง',gravity:'แรงโน้มถ่วง',distance:'ระยะ',level:'ระดับ',fov:'องศา'};
let PW=localStorage.getItem('ph_admin_pw')||'';let SERVERS=[];let PLAYERS=[];let SEL=null;let CAT='all';let CSEL=null;let SENT=0;
const PAGES={home:['หน้าแรก','ภาพรวมเซิร์ฟและทางลัด'],players:['ผู้เล่น','ทุกคนที่ออนไลน์ในทุกเซิร์ฟ · กดชื่อเพื่อสั่งการ'],cmds:['คำสั่งทั้งหมด','เลือกคำสั่ง กรอกตัวเลือก แล้วกดใช้'],ban:['แบน / ปลดแบน','สำหรับคนที่ไม่อยู่ในเกม'],joins:['ประวัติคนเข้า','ใครเข้า-ออกแมพ ย้อนหลัง 7 วัน (ไม่นับคุณ)'],ac:['สงสัยใช้โปร','คนที่ระบบกันโปรจับได้ ย้อนหลัง 7 วัน'],hist:['ประวัติคำสั่ง','คำสั่งที่สั่งจากเว็บ (หายเมื่อเว็บรีสตาร์ท)']};
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function go(p){document.querySelectorAll('.nav').forEach(b=>b.classList.toggle('on',b.dataset.p===p));document.querySelectorAll('.mnav .chip').forEach(b=>b.classList.toggle('on',b.dataset.m===p));document.querySelectorAll('.page').forEach(s=>s.classList.toggle('on',s.id==='p-'+p));
 document.getElementById('title').textContent=PAGES[p][0];document.getElementById('subt').textContent=PAGES[p][1];if(p==='hist'||p==='ban')loadHist();if(p==='joins')renderJoins();if(p==='ac')renderAc()}
document.querySelectorAll('.nav').forEach(b=>b.onclick=()=>go(b.dataset.p));
const MI={home:'🏠',players:'👥',cmds:'⌨️',joins:'🚪',ac:'🚨',ban:'🚫',hist:'🕘'};const MS={home:'หน้าแรก',players:'ผู้เล่น',cmds:'คำสั่ง',joins:'คนเข้า',ac:'โปร',ban:'แบน',hist:'ประวัติ'};
document.getElementById('mnav').innerHTML=Object.keys(PAGES).map(p=>'<button class="chip" data-m="'+p+'" onclick="go(\''+p+'\')"><i>'+MI[p]+'</i>'+MS[p]+'</button>').join('');
function showLogin(){document.getElementById('login').style.display='flex'}
async function api(path,opt){opt=opt||{};opt.headers=Object.assign({'X-Password':PW},opt.headers||{});const r=await fetch(path,opt);
 const d=await r.json().catch(()=>({}));if(r.status===401||r.status===423){showLogin();document.getElementById('lerr').textContent=d.message||'';throw new Error('auth')}
 if(!r.ok)throw new Error(d.message||('HTTP '+r.status));return d}
async function login(){PW=document.getElementById('pw').value;try{await api('/api/admin/servers');localStorage.setItem('ph_admin_pw',PW);document.getElementById('login').style.display='none';boot()}catch(e){if(e.message!=='auth')document.getElementById('lerr').textContent=e.message}}
function logout(){localStorage.removeItem('ph_admin_pw');PW='';showLogin()}
function ago(t){const s=Math.max(0,Math.floor(Date.now()/1000-t));if(s<60)return s+' วิ';if(s<3600)return Math.floor(s/60)+' นาที';return Math.floor(s/3600)+' ชม. '+Math.floor(s%3600/60)+' นาที'}
function srvName(job){const i=SERVERS.findIndex(s=>s.job===job);return i>=0?'เซิร์ฟ '+(i+1):'เซิร์ฟ ?'}
const AV={};function head(id){return esc(AV[id])||'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22/%3E'}
let HIST=[];const AVP=new Set();async function loadAv(extra){const ids=[...new Set(PLAYERS.map(p=>p.id).concat(extra||[]))].filter(id=>!AV[id]&&!AVP.has(id));ids.forEach(id=>AVP.add(id));if(!ids.length)return;try{const r=await fetch('/api/joins/avatars?ids='+ids.slice(0,100).join(','),{headers:{'X-Password':PW}});const d=await r.json();let n=0;for(const k in d){if(d[k]){AV[k]=d[k];n++}}if(n){renderHome();renderPlayers();renderBan();renderHist();if(CSEL)renderForm()}}catch(e){}}
let JD={};let GRP={};
async function loadServers(manual){try{const [d,jd]=await Promise.all([api('/api/admin/servers'),api('/api/joins?mode=both').catch(()=>({}))]);JD=jd||{};
 const by={};(d.servers||[]).forEach(s=>{by[s.job]=Object.assign({},s,{old:false})});
 (JD.servers||[]).forEach(v=>{const ps=(v.p||[]).map(p=>({id:p.u,n:p.n,d:p.d||p.n,t:p.t}));const ex=by[v.j];
  if(ex){(ex.players||[]).forEach(p=>{const q=ps.find(x=>x.id===p.id);if(q)p.t=q.t});ex.kind=v.k;ex.pn=v.pn}
  else by[v.j]={job:v.j,count:ps.length,max:null,players:ps,started:v.st,old:true,private:v.k==='private',kind:v.k,pn:v.pn}});
 SERVERS=Object.values(by).sort((a,b)=>(a.studio===true)-(b.studio===true)||(a.old===true)-(b.old===true)||(b.count||0)-(a.count||0));
 PLAYERS=[];SERVERS.forEach(s=>(s.players||[]).forEach(p=>PLAYERS.push(Object.assign({job:s.job,old:!!s.old},p))));
 if(SEL&&!PLAYERS.find(p=>p.id===SEL.id))SEL=Object.assign({},SEL,{off:true});else if(SEL)SEL=PLAYERS.find(p=>p.id===SEL.id);
 LAST=Date.now();renderHome();renderPlayers();renderBan();renderFav();renderJoinStats();if(CSEL)renderForm();
 if(document.getElementById('p-joins').classList.contains('on'))renderJoins();if(document.getElementById('p-ac').classList.contains('on'))renderAc();
 loadAv((JD.ac||[]).slice(0,80).map(e=>e.u));loadGrp(PLAYERS.map(p=>p.id));if(manual)toast('รีเฟรชแล้ว')}catch(e){if(e.message!=='auth')toast('⚠️ '+e.message,true)}}
async function loadGrp(ids){ids=[...new Set(ids)].filter(id=>GRP[id]===undefined).slice(0,50);if(!ids.length)return;ids.forEach(id=>GRP[id]=null);try{const d=await api('/api/joins/groups?ids='+ids.join(','));Object.assign(GRP,d||{});renderPlayers();if(document.getElementById('p-joins').classList.contains('on'))renderJoins()}catch(e){}}
function grpTag(id){const g=GRP[id];return g===true?'<span class="tag g">เข้ากลุ่มแล้ว</span>':(g===false?'<span class="tag" style="background:#ffe1e6;color:var(--bad)">ยังไม่เข้ากลุ่ม</span>':'')}
const DS=off=>{const d=new Date();d.setHours(0,0,0,0);d.setDate(d.getDate()-off);return d.getTime()/1000};
const HM=t=>{const d=new Date(t*1000);return String(d.getHours()).padStart(2,'0')+':'+String(d.getMinutes()).padStart(2,'0')};
const DAY=t=>new Date(t*1000).toLocaleDateString('th-TH',{weekday:'short',day:'numeric',month:'short'});
const DUR=s=>{s=Math.max(0,Math.floor(s));if(s<60)return s+' วิ';const m=Math.floor(s/60);if(m<60)return m+' นาที';return Math.floor(m/60)+' ชม. '+(m%60)+' นาที'};
function renderJoinStats(){const L=JD.list||[];const t0=DS(0);const td=L.filter(e=>e.t>=t0);document.getElementById('sToday').textContent=JD.histError?'-':new Set(td.map(e=>e.u)).size;
 const nf=new Set(td.filter(e=>e.f).map(e=>e.u)).size;document.getElementById('sNew').textContent=nf?'· ใหม่ '+nf:'';
 const A=JD.ac||[];const all=new Set(A.map(e=>e.u)).size,red=new Set(A.filter(e=>e.cf==='r').map(e=>e.u)).size;document.getElementById('sAc').textContent=JD.acError?'-':all+(red?' (🔴'+red+')':'');document.getElementById('acN').textContent=red?'🔴'+red:(all||'')}
function personBtns(id,n){const on=PLAYERS.find(p=>p.id===id);return '<div class="row">'+(on&&!on.old?'<button class="btn sm pri" onclick="pick('+id+')">⚡ สั่งการ</button>':'')+'<a class="btn sm" href="https://www.roblox.com/users/'+id+'/profile" target="_blank" rel="noopener">👤 โปรไฟล์</a><button class="btn sm red" onclick="banPrefill(\''+esc(n)+'\')">🚫 แบน</button></div>'}
function banPrefill(n){go('ban');document.getElementById('bUser').value=n;renderBan()}
let JF={r:0,k:''};
function renderJoins(){const F=document.getElementById('jFil');F.innerHTML=[[0,'ทั้งหมด'],[1,'วันนี้'],[2,'เมื่อวาน']].map(x=>'<span class="chip'+(JF.r===x[0]?' on':'')+'" onclick="JF.r='+x[0]+';renderJoins()">'+x[1]+'</span>').join('')+' · '+[['','ทุกเซิร์ฟ'],['private','เซิร์ฟส่วนตัว'],['first','✨ มาครั้งแรก']].map(x=>'<span class="chip'+(JF.k===x[0]?' on':'')+'" onclick="JF.k=\''+x[0]+'\';renderJoins()">'+x[1]+'</span>').join('');
 const B=document.getElementById('jBody');if(JD.histError){B.innerHTML='<div class="empty bad">⚠️ '+esc(JD.histError)+'</div>';return}
 const q=document.getElementById('jq').value.trim().toLowerCase();let L=(JD.list||[]).slice();
 if(JF.r===1)L=L.filter(e=>e.t>=DS(0));if(JF.r===2)L=L.filter(e=>e.t>=DS(1)&&e.t<DS(0));if(JF.k==='private')L=L.filter(e=>e.k==='private');if(JF.k==='first')L=L.filter(e=>e.f);
 if(q)L=L.filter(e=>(String(e.n||'')+' '+String(e.d||'')+' '+e.u).toLowerCase().includes(q));
 if(!L.length){B.innerHTML='<div class="empty">ไม่พบรายการ</div>';return}
 const sh=L.slice(0,300);let h='',last='';const onl=new Set(PLAYERS.map(p=>p.id));
 sh.forEach(e=>{const d=DAY(e.t);if(d!==last){h+='<h3>📅 '+d+'</h3>';last=d}
  const out=e.l?'ออก '+HM(e.l)+' · อยู่ '+DUR(e.l-e.t):(onl.has(e.u)?'<span class="tag g">ยังอยู่ในเซิร์ฟ</span>':'<span class="dim">ไม่ทราบเวลาออก</span>');
  h+='<div class="cmd" style="cursor:default;flex-wrap:wrap"><img class="av" src="'+head(e.u)+'"><div style="flex:1;min-width:160px"><b>'+esc(e.d||e.n)+'</b> '+grpTag(e.u)+(e.f?' <span class="tag y">✨ ครั้งแรก</span>':'')+(e.k==='private'?' <span class="tag">เซิร์ฟส่วนตัว'+(e.pn?' ของ @'+esc(e.pn):'')+'</span>':'')+'<div class="dim">@'+esc(e.n)+' · ID '+e.u+(e.c?' · มาแล้ว '+e.c+' ครั้ง':'')+'</div></div><div class="dim" style="text-align:right;min-width:120px">เข้า '+HM(e.t)+'<br>'+out+'</div>'+personBtns(e.u,e.n)+'</div>'});
 if(L.length>sh.length)h+='<p class="dim" style="text-align:center;margin:10px">แสดง '+sh.length+' จาก '+L.length+' รายการ · พิมพ์ค้นหาเพื่อหาคนที่ต้องการ</p>';
 B.innerHTML=h;loadAv(sh.map(e=>e.u));loadGrp(sh.map(e=>e.u))}
const ACK={speed:['⚡','วิ่งเร็ว'],teleport:['🌀','วาร์ป'],fly:['🕊️','บิน'],jump:['🦘','กระโดดสูง'],noclip:['🧱','ทะลุกำแพง'],parts:['👻','ตัวละครผิดปกติ'],fling:['🌪️','หมุน/ดีดคน'],honeypot:['🪤','ติดกับดัก (ยิง Remote ปลอม)']};let AF='all';
function acVal(e){const v=Number(e.v)||0,l=e.lim!=null?Number(e.lim):null;switch(e.k){case'speed':return 'เร็วสุด '+Math.floor(v)+(l?' (เกณฑ์ '+Math.floor(l)+')':'');case'teleport':return 'ไกล '+Math.floor(v)+' studs';case'fly':return 'ลอย '+v.toFixed(1)+' วิ';case'jump':return 'สูง '+Math.floor(v)+(l?' (เกณฑ์ '+Math.floor(l)+')':'');case'noclip':return 'ทะลุกำแพงทึบ';case'parts':return 'ชิ้นส่วนตัวหาย';case'fling':return 'หมุน '+Math.floor(v)+' rad/วิ';case'honeypot':return 'ยิง '+String(e.info||'Remote กับดัก')}return String(v)}
function renderAc(){const F=document.getElementById('aFil');F.innerHTML=[['all','ทั้งหมด'],['red','🔴 น่าจะโปร'],['today','วันนี้'],['online','ยังอยู่ในเซิร์ฟ']].map(x=>'<span class="chip'+(AF===x[0]?' on':'')+'" onclick="AF=\''+x[0]+'\';renderAc()">'+x[1]+'</span>').join('');
 const B=document.getElementById('aBody');if(JD.acError){B.innerHTML='<div class="empty bad">⚠️ '+esc(JD.acError)+'</div>';return}
 const q=document.getElementById('aq').value.trim().toLowerCase();const onl=new Set(PLAYERS.map(p=>p.id));const G=new Map();
 (JD.ac||[]).forEach(e=>{if(AF==='red'&&e.cf!=='r')return;if(AF==='today'&&e.tl<DS(0))return;if(AF==='online'&&!onl.has(e.u))return;if(q&&!(String(e.n||'')+' '+String(e.d||'')+' '+e.u).toLowerCase().includes(q))return;
  let g=G.get(e.u);if(!g){g={u:e.u,n:e.n,d:e.d,evs:[],kinds:{},red:false,total:0,tl:0};G.set(e.u,g)}g.evs.push(e);g.kinds[e.k]=(g.kinds[e.k]||0)+(e.c||1);g.total+=(e.c||1);if(e.cf==='r')g.red=true;if(e.tl>g.tl)g.tl=e.tl});
 const A=[...G.values()].sort((a,b)=>(a.red!==b.red)?(a.red?-1:1):b.tl-a.tl);
 if(!A.length){B.innerHTML='<div class="empty">'+((JD.ac||[]).length?'ไม่มีคนที่ตรงกับที่ค้น/กรอง':'ยังไม่พบใครใช้โปร 🎉')+'</div>';return}
 B.innerHTML=A.slice(0,150).map(g=>{const ks=Object.keys(ACK).filter(k=>g.kinds[k]).map(k=>ACK[k][0]+' '+ACK[k][1]+' '+g.kinds[k]).join(' · ');
  const ev=g.evs.slice(0,30).map(e=>{const k=ACK[e.k]||['❓',e.k];return '<div class="dim" style="padding:3px 0">'+(e.cf==='r'?'🔴':'🟡')+' '+DAY(e.tl)+' '+HM(e.tl)+' · '+k[0]+' '+k[1]+((e.c||1)>1?' ×'+e.c:'')+' · '+esc(acVal(e))+(e.sk==='private'?' · เซิร์ฟส่วนตัว':'')+'</div>'}).join('');
  return '<div class="card" style="margin-bottom:8px;'+(g.red?'border-color:#f7b4c2':'')+'"><div class="row"><img class="av" src="'+head(g.u)+'"><div style="flex:1;min-width:160px"><b>'+esc(g.d||g.n)+'</b> <span class="tag '+(g.red?'':'y')+'" style="'+(g.red?'background:#ffe1e6;color:var(--bad)':'')+'">'+(g.red?'🔴 น่าจะโปร':'🟡 น่าสงสัย')+'</span>'+(onl.has(g.u)?' <span class="tag g">ยังอยู่ในเซิร์ฟ</span>':'')+'<div class="dim">@'+esc(g.n)+' · '+ks+'</div><div class="dim">ล่าสุด '+DAY(g.tl)+' '+HM(g.tl)+' · รวม '+g.total+' ครั้ง</div></div>'+personBtns(g.u,g.n)+'</div><details style="margin-top:6px"><summary class="dim" style="cursor:pointer">ดูทีละครั้ง ('+g.evs.length+')</summary>'+ev+'</details></div>'}).join('');
 loadAv(A.slice(0,150).map(g=>g.u))}
function renderHome(){document.getElementById('sSrv').textContent=SERVERS.length;document.getElementById('sPl').textContent=PLAYERS.length;
 const b=document.getElementById('srvList');if(!SERVERS.length){b.innerHTML='<div class="card empty">ตอนนี้ไม่มีเซิร์ฟที่เปิดอยู่</div>';return}
 b.innerHTML=SERVERS.map((s,i)=>'<div class="card" style="margin-bottom:10px"><div class="row" style="justify-content:space-between"><div class="row"><b>เซิร์ฟ '+(i+1)+'</b><span class="tag g">'+(s.count||0)+'/'+(s.max||'?')+' คน</span>'+(s.studio?'<span class="tag y">Studio</span>':'')+(s.private?'<span class="tag">ส่วนตัว'+(s.pn?' ของ @'+esc(s.pn):'')+'</span>':'')+(s.old?'<span class="tag" style="background:#ffe1e6;color:var(--bad)">เวอร์ชันเก่า · สั่งคำสั่งไม่ได้</span>':'')+'<span class="dim">'+(s.ver?'v'+esc(s.ver)+' · ':'')+'เปิดมา '+ago(s.started||0)+'</span></div>'+
 (s.old?'<span class="dim">รอเซิร์ฟนี้ปิด หรือกด Migrate to Latest Update</span>':'<div class="row"><button class="btn sm" onclick="askSend(\'announce\',\''+s.job+'\')">📢 ประกาศเซิร์ฟนี้</button><button class="btn sm" onclick="send(\'serverlock\',\''+s.job+'\',\'ล็อกเซิร์ฟ\')">🔒</button><button class="btn sm" onclick="send(\'serverunlock\',\''+s.job+'\',\'ปลดล็อก\')">🔓</button><button class="btn sm red" onclick="confirmShut(\''+s.job+'\','+(i+1)+')">⏻</button></div>')+'</div>'+
 '<div class="row" style="margin-top:10px">'+((s.players||[]).map(p=>'<span class="pl" style="padding:4px 10px 4px 4px" onclick="pick('+p.id+')"><img src="'+head(p.id)+'" style="width:26px;height:26px" loading="lazy"><span>'+esc(p.d)+'</span></span>').join('')||'<span class="dim">ไม่มีคน</span>')+'</div></div>').join('')}
function pick(id){SEL=PLAYERS.find(p=>p.id===id)||null;go('players');renderPlayers()}
function renderPlayers(){const q=document.getElementById('pSearch').value.toLowerCase();const L=document.getElementById('pList');
 const list=PLAYERS.filter(p=>!q||p.n.toLowerCase().includes(q)||p.d.toLowerCase().includes(q));
 L.innerHTML=list.map(p=>'<div class="pl'+(SEL&&SEL.id===p.id?' on':'')+'" onclick="pick('+p.id+')"><img src="'+head(p.id)+'" loading="lazy"><div style="min-width:0"><div class="n">'+esc(p.d)+' '+badges(p)+'</div><div class="dim">@'+esc(p.n)+' · '+srvName(p.job)+(p.t?' · อยู่มา '+DUR(Date.now()/1000-p.t):'')+'</div><div>'+grpTag(p.id)+'</div></div></div>').join('')||'<div class="empty">ไม่มีผู้เล่นออนไลน์</div>';
 const D=document.getElementById('pDetail');if(!SEL){D.innerHTML='<div class="empty">👈 เลือกผู้เล่นจากรายชื่อ<br>เพื่อดูข้อมูลและสั่งการ</div>';return}
 const p=SEL;const isOwner=p.id===8486039661;const st=new Set(p.s||[]);const T=(k,on,off)=>st.has(k)?on:off;
 const G=(t,arr)=>'<h3>'+t+'</h3><div class="acts">'+arr.map(a=>'<div class="act'+(a[3]?' red':'')+(a[4]?' live':'')+'" onclick="pAct(\''+a[2].replace(/'/g,"\\'")+'\','+(a[3]?1:0)+',\''+a[1]+'\')"><span class="e">'+a[0]+'</span>'+a[1]+'</div>').join('')+'</div>';
 D.innerHTML='<div class="row"><img class="av" src="'+head(p.id)+'" style="width:56px;height:56px"><div><div style="font-size:18px;font-weight:800">'+esc(p.d)+'</div><div class="dim">@'+esc(p.n)+' · '+(p.off?'<span class="bad">ออกจากเกมแล้ว</span>':srvName(p.job))+(isOwner?' · <span class="tag">เจ้าของแมพ (ป้องกันไว้)</span>':'')+'</div><div style="margin-top:4px">'+badges(p)+'</div></div></div>'+
 G('ดูแลเซิร์ฟ',[['👢','เตะออก','kick {n} ?เหตุผลที่เตะ',1],['🚫','แบน 1 วัน','ban {n} 1d ?เหตุผลที่แบน',1],['⛔','แบนถาวร','ban {n} perm ?เหตุผลที่แบน',1],T('mute',['🔊','เปิดแชท','mute {n} off',0,1],['🔇','ปิดแชท 10 นาที','mute {n} 10m on']),['⚠️','เตือน','warn {n} ?ข้อความเตือน'],T('freeze',['🔥','ปล่อยแช่แข็ง','freeze {n} off',0,1],['🧊','แช่แข็ง','freeze {n} on']),T('jail',['🔓','ปล่อยจากคุก','jail {n} off',0,1],['🔒','ขังคุก','jail {n} on'])])+
 G('แกล้งเล่น',[['🌀','หมุนติ้ว','spin {n}'],['🚀','จรวด','rocket {n}'],['🌪️','เหวี่ยง','fling {n}'],['💣','ระเบิด','explode {n}'],['🏀','เด้งดึ๋ง','bounce {n}'],['✋','ตบ','slap {n}'],['📳','สั่นจอ','shake {n}'],['🍌','ทำให้ล้ม','trip {n}'],['⬆️','โยนขึ้นฟ้า','launch {n}'],['🪑','นั่งลง','sit {n}']])+
 G('ตัวละคร',[['❤️','เติมเลือด','heal {n}'],['💀','ฆ่า','kill {n}',1],['🔁','เกิดใหม่','respawn {n}'],['🏁','กลับจุดเกิด','spawn {n}'],['🧗','ช่วยตัวติด','unstuck {n}'],['🔄','รีจอย','rejoin {n}'],T('god',['🛡️','ปิดอมตะ','god {n} off',0,1],['🛡️','อมตะ','god {n} on']),T('invisible',['👻','เลิกล่องหน','invisible {n} off',0,1],['👻','ล่องหน','invisible {n} on']),T('fly',['🕊️','เลิกบิน','fly {n} off',0,1],['🕊️','ให้บินได้','fly {n} on']),T('noclip',['🧱','เลิกทะลุกำแพง','noclip {n} off',0,1],['🧱','ทะลุกำแพง','noclip {n} on']),['📏','ย่อ/ขยายตัว','size {n} ?ขนาด (เช่น 0.5 หรือ 2)'],['🏃','ความเร็ว','speed {n} ?ความเร็ว (ปกติ 16)']])+
 G('ดูข้อมูล',[['📊','ข้อมูลตัวละคร','stats {n}'],['📶','ปิง','ping {n}'],['🎂','อายุบัญชี','age {n}'],['⏱️','อยู่มานาน','joined {n}'],['📋','คำเตือน','warnings {n}'],['🗒️','โน้ตลับ','notes {n}']])+
 '<h3>ส่งข้อความส่วนตัว</h3><div class="row"><input id="pmTxt" class="in" style="flex:1" placeholder="ข้อความถึง '+esc(p.d)+'"><button class="btn pri" onclick="const v=document.getElementById(\'pmTxt\').value.trim();if(v){pRun(\'message '+esc(p.n)+' \'+v,\'ส่งข้อความ\');document.getElementById(\'pmTxt\').value=\'\'}">✉️ ส่ง</button></div>';
 if(p.old){D.querySelectorAll('.acts,h3').forEach(e=>e.remove());const pm=document.getElementById('pmTxt');if(pm)pm.parentNode.remove();D.insertAdjacentHTML('beforeend','<div class="card" style="margin-top:14px;background:#fff6dc;border-color:#f3d48a"><b>⚠️ เซิร์ฟนี้ยังเป็นเวอร์ชันเก่า</b><div class="dim" style="margin:4px 0 10px">สั่งคำสั่งจากเว็บไม่ได้ จนกว่าเซิร์ฟนี้จะปิด หรือกด Migrate to Latest Update ใน Creator Hub</div>'+personBtns(p.id,p.n)+'</div>')}}
async function pAct(tpl,danger,label){if(!SEL)return;const u=SEL;let line=tpl.replace('{n}',u.n);const m=line.match(/\?(.+)$/);
 if(m||danger){const q=m?m[1]:'';const pre=/เหตุผล|เตือน/.test(q)?REASONS:/ขนาด/.test(q)?['0.5','1','1.5','2','3']:/ความเร็ว/.test(q)?['16','30','50','100']:[];
  const v=await ask({title:label,user:u,text:danger?'⚠️ แน่ใจไหม? ทำแล้วย้อนกลับไม่ได้':'',input:m?q:null,required:!!m&&!danger,presets:pre,danger:!!danger,ok:label});
  if(v===null)return;line=line.replace(/\s*\?.+$/,(typeof v==='string'&&v)?' '+v:'')}
 pRun(line,label)}
function fillDefaults(line){const t=line.split(' ');const c=CMDS.find(x=>x.n===t[0]);if(!c)return line;let st='';if(c.tg&&['on','off','toggle'].includes(t[t.length-1]))st=t.pop();
 const given=t.length-1;for(let i=given;i<c.a.length;i++){const a=c.a[i];if(a.o)break;if(a.d==null)break;t.push(a.t==='duration'&&!a.d?'perm':String(a.d))}if(st)t.push(st);return t.join(' ')}
function pRun(line,label){if(SEL.off){toast('คนนี้ออกจากเกมแล้ว',true);return}send(fillDefaults(line),SEL.job,label+' · '+SEL.d);setTimeout(loadServers,3500)}
const STH={freeze:'🧊 แช่แข็ง',mute:'🔇 ปิดแชท',jail:'🔒 ขังคุก',fly:'🕊️ บิน',noclip:'🧱 ทะลุกำแพง',god:'🛡️ อมตะ',invisible:'👻 ล่องหน'};
function badges(p){return (p.s||[]).map(k=>'<span class="tag'+(['freeze','mute','jail'].includes(k)?' y':'')+'">'+(STH[k]||k)+'</span>').join(' ')}
function renderCmds(){const q=document.getElementById('cSearch').value.toLowerCase();
 document.getElementById('cCats').innerHTML=CATS.map(c=>'<span class="chip'+(CAT===c[0]?' on':'')+'" onclick="CAT=\''+c[0]+'\';renderCmds()">'+c[1]+'</span>').join('');
 const list=CMDS.filter(c=>((CAT==='all'?(q||c.c!=='other'):c.c===CAT))&&(!q||c.n.includes(q)||(TH[c.n]||[''])[0].includes(q)||(TH[c.n]||['',''])[1].includes(q)));
 document.getElementById('cList').innerHTML=list.map(c=>'<div class="cmd'+(CSEL===c?' on':'')+'" onclick="CSEL=CMDS['+CMDS.indexOf(c)+'];renderCmds();renderForm()"><div style="flex:1;min-width:0"><b>'+esc((TH[c.n]||[c.n])[0])+'</b> <code>'+c.n+'</code><div class="dim">'+esc((TH[c.n]||['',''])[1])+'</div></div>'+(DANGER.has(c.n)?'<span class="tag y">⚠️ อันตราย</span>':'')+'<button class="star'+(FAV.includes(c.n)?' on':'')+'" title="ปักเป็นคำสั่งโปรด" onclick="event.stopPropagation();toggleFav(\''+c.n+'\')">⭐</button></div>').join('')||'<div class="empty">ไม่เจอคำสั่ง</div>'}
function plOptions(){return '<option value="">-- เลือกผู้เล่น --</option>'+PLAYERS.map(p=>'<option value="'+esc(p.n)+'" data-job="'+p.job+'">'+esc(p.d)+' (@'+esc(p.n)+') · '+srvName(p.job)+'</option>').join('')+'<option value="all">👥 ทุกคน (all)</option><option value="others">👥 ทุกคนยกเว้นเจ้าของ (others)</option><option value="random">🎲 สุ่ม 1 คน</option>'}
function renderForm(){const c=CSEL;const F=document.getElementById('cForm');if(!c)return;const keep={};F.querySelectorAll('[data-k]').forEach(e=>keep[e.dataset.k]=e.value);
 let h='<div style="font-size:18px;font-weight:800">'+esc((TH[c.n]||[c.n])[0])+' <code class="dim">'+c.n+'</code></div><div class="dim" style="margin-bottom:14px">'+esc((TH[c.n]||['',''])[1])+'</div>';
 c.a.forEach((a,i)=>{const lab=(ARGTH[a.n]||a.n)+(a.o?' <span class="dim">(ไม่ใส่ก็ได้)</span>':'');let inp='';
  const two=a.t==='string'&&(a.n==='to'||a.n==='other');if(a.t==='player'||two){inp='<input type="hidden" data-k="'+i+'" value=""><div class="avs" data-for="'+i+'">'+PLAYERS.map(p=>'<div class="avp" data-v="'+esc(p.n)+'" data-job="'+p.job+'" data-label="'+esc(p.d)+' (@'+esc(p.n)+') · '+srvName(p.job)+'" onclick="pickAv(this)"><img src="'+head(p.id)+'"><span class="tip">'+esc(p.d)+'<br>@'+esc(p.n)+' · '+srvName(p.job)+'</span></div>').join('')+(PLAYERS.length?'':'<span class="dim">ไม่มีผู้เล่นออนไลน์</span>')+(two?'':'<span class="chip" data-v="all" data-label="👥 ทุกคน" onclick="pickAv(this)">👥 ทุกคน</span><span class="chip" data-v="others" data-label="👥 ทุกคนยกเว้นเจ้าของ" onclick="pickAv(this)">ยกเว้นเจ้าของ</span><span class="chip" data-v="random" data-label="🎲 สุ่ม 1 คน" onclick="pickAv(this)">🎲 สุ่ม</span>')+'</div><div class="selname" data-name="'+i+'"><span class="dim">ชี้ที่รูปเพื่อดูชื่อ · กดเพื่อเลือก</span></div>'}
  else if(a.t==='duration'){inp='<select class="in" data-k="'+i+'"><option value="">ถาวร</option><option>10m</option><option>30m</option><option>1h</option><option>1d</option><option>7d</option></select>'}
  else if(a.t==='enum'&&a.n==='kind'){inp='<select class="in" data-k="'+i+'"><option value="info">ℹ️ ข้อมูล (ฟ้า)</option><option value="ok">✅ สำเร็จ (เขียว)</option><option value="warn">⚠️ เตือน (เหลือง)</option><option value="error">⛔ ผิดพลาด (แดง)</option></select>'}
  else if(a.t==='boolean'){inp='<select class="in" data-k="'+i+'"><option value="">ไม่</option><option value="true">ใช่</option></select>'}
  else if(a.t==='color'){inp='<select class="in" data-k="'+i+'"><option value="">ค่าเริ่มต้น</option>'+['red','orange','yellow','green','blue','purple','pink','white','black'].map(x=>'<option>'+x+'</option>').join('')+'</select>'}
  else if(a.t==='number'||a.t==='integer'){inp='<input class="in" type="number" data-k="'+i+'" '+(a.min!=null?'min="'+a.min+'"':'')+(a.max!=null?' max="'+a.max+'"':'')+' step="'+(a.t==='integer'?1:'any')+'" placeholder="'+(a.d!=null?'ค่าเริ่มต้น '+a.d:'')+'">'}
  else inp='<input class="in" data-k="'+i+'" placeholder="'+(a.d!=null?esc(a.d):'')+'">';
  h+='<div class="f"><label>'+lab+'</label>'+inp+'</div>'});
 if(c.tg)h+='<div class="f"><label>เปิด / ปิด</label><select class="in" data-k="state"><option value="toggle">สลับ (เปิดอยู่ = ปิด)</option><option value="on">เปิด</option><option value="off">ปิด</option></select></div>';
 h+='<div class="f"><label>ส่งไปที่เซิร์ฟ</label><select class="in" data-k="srv" id="fSrv"><option value="">ทุกเซิร์ฟ ('+SERVERS.length+')</option>'+SERVERS.map((s,i)=>'<option value="'+s.job+'">เซิร์ฟ '+(i+1)+' · '+(s.count||0)+' คน'+(s.studio?' (Studio)':'')+'</option>').join('')+'</select></div>';
 h+='<div class="row"><button class="btn pri" onclick="runForm()">▶️ ใช้คำสั่ง</button><code class="dim" id="preview"></code></div>';
 F.innerHTML=h;F.querySelectorAll('[data-k]').forEach(e=>{if(keep[e.dataset.k]!=null&&[...(e.options||[{value:keep[e.dataset.k]}])].some(o=>o.value===keep[e.dataset.k]))e.value=keep[e.dataset.k];e.addEventListener('input',prev);e.addEventListener('change',prev)});
 F.querySelectorAll('.avs').forEach(box=>{const h=F.querySelector('[data-k="'+box.dataset.for+'"]');let el=h.value?box.querySelector('[data-v="'+CSS.escape(h.value)+'"]'):null;if(!el&&!h.value&&box.dataset.for==='0'&&SEL&&!SEL.off)el=box.querySelector('[data-v="'+CSS.escape(SEL.n)+'"]');if(el)pickAv(el,true)});prev()}
function pickAv(el,quiet){const box=el.closest('.avs');const k=box.dataset.for;box.querySelectorAll('.avp,.chip').forEach(x=>x.classList.toggle('on',x===el));const F=document.getElementById('cForm');F.querySelector('[data-k="'+k+'"]').value=el.dataset.v;F.querySelector('[data-name="'+k+'"]').textContent='✔ '+el.dataset.label;if(el.dataset.job&&k==='0')document.getElementById('fSrv').value=el.dataset.job;else if(!el.dataset.job&&k==='0'&&!quiet)document.getElementById('fSrv').value='';prev()}
function autoSrv(sel){const o=sel.selectedOptions[0];const j=o&&o.dataset.job;if(j)document.getElementById('fSrv').value=j;prev()}
function buildLine(){const c=CSEL;const F=document.getElementById('cForm');const vals=c.a.map((a,i)=>{const e=F.querySelector('[data-k="'+i+'"]');return e?e.value.trim():''});
 for(let i=0;i<c.a.length;i++){if(!c.a[i].o&&!vals[i]&&c.a[i].d==null)return {err:'ใส่ '+(ARGTH[c.a[i].n]||c.a[i].n)+' ก่อน'}}
 let last=-1;vals.forEach((v,i)=>{if(v)last=i});const parts=[c.n];
 for(let i=0;i<c.a.length;i++){let v=vals[i];if(!v){if(i>last&&c.a[i].o)break;v=c.a[i].t==='duration'?'perm':(c.a[i].d!=null?String(c.a[i].d):'')}if(v)parts.push(v)}
 const st=F.querySelector('[data-k="state"]');if(st&&st.value!=='toggle')parts.push(st.value);return {line:parts.join(' ')}}
function prev(){const r=buildLine();document.getElementById('preview').textContent=r.line?'→ '+r.line:''}
async function runForm(){const r=buildLine();if(r.err){toast(r.err,true);return}const c=CSEL;if(DANGER.has(c.n)&&!(await ask({title:'ใช้คำสั่ง "'+(TH[c.n]||[c.n])[0]+'"?',text:'<code>'+esc(r.line)+'</code><br>⚠️ ทำแล้วย้อนกลับไม่ได้',danger:true,ok:'ใช้คำสั่ง'})))return;
 send(r.line,document.getElementById('fSrv').value,(TH[c.n]||[c.n])[0])}
async function askSend(cmd,job){const v=await ask({title:'📢 ประกาศ'+(job?' · '+srvName(job):' · ทุกเซิร์ฟ'),input:'พิมพ์ข้อความประกาศ',required:true,ok:'ประกาศ'});if(v)send(cmd+' '+v,job,'ประกาศ')}
async function askCountdown(job){const v=await ask({title:'⏱️ นับถอยหลัง'+(job?' · '+srvName(job):' · ทุกเซิร์ฟ'),text:'ใส่จำนวนวินาที (1 - 3600)',input:'เช่น 10',required:true,presets:['5','10','30','60','120','300'],ok:'ต่อไป'});if(!v)return;
 const n=Math.floor(Number(v));if(!(n>=1&&n<=3600)){toast('ใส่ตัวเลข 1 - 3600 วินาที',true);return}
 const lab=await ask({title:'ชื่อตัวนับ (ไม่ใส่ก็ได้)',text:'ข้อความที่ขึ้นเหนือตัวเลข',input:'เช่น เริ่มเกมใน',presets:['เริ่มเกมใน','แจกของใน','ปิดเซิร์ฟใน','ไลฟ์เริ่มใน'],ok:'เริ่มนับ ⏱️'});if(lab===null)return;
 send('countdown '+n+(lab?' '+lab:''),job||'','นับถอยหลัง '+n+' วิ')}
async function confirmShut(job,n){if(await ask({title:'ปิดเซิร์ฟ '+n+'?',text:'⚠️ ทุกคนในเซิร์ฟนี้จะโดนเตะออก',danger:true,ok:'ปิดเซิร์ฟ'}))send('shutdown',job,'ปิดเซิร์ฟ')}
function quick(cmd){const i=document.getElementById('qMsg');const v=i.value.trim();if(!v){toast('พิมพ์ข้อความก่อน',true);i.focus();return}send(cmd+' '+v,'',cmd==='alert'?'ประกาศเต็มจอ':'ประกาศ');i.value=''}
// (2026-12-15) ประกาศเต็มจอ + รูป: ย่อรูปในเบราว์เซอร์ → RGB ดิบ → ฝากเว็บชั่วคราว → แนบรหัสไปกับคำสั่ง alert
let IMBMPS=[];const IMG_MAX_N=5;
function openImg(){const q=document.getElementById('qMsg');document.getElementById('imMsg').value=(q&&q.value.trim())||'';
 document.getElementById('imSrv').innerHTML='<option value="">ทุกเซิร์ฟ ('+SERVERS.filter(s=>!s.old).length+')</option>'+SERVERS.filter(s=>!s.old).map(s=>'<option value="'+s.job+'">'+esc(srvName(s.job))+' · '+(s.count||0)+' คน</option>').join('');
 document.getElementById('imgModal').style.display='flex'}
function closeImg(){document.getElementById('imgModal').style.display='none'}
// (2026-12-15) เลือกได้หลายรูป (สูงสุด 5) → ในเกมกด ◀ ▶ เลื่อนดู
async function imgPick(inp){const fs=Array.from(inp.files||[]);if(!fs.length)return;if(IMBMPS.length+fs.length>IMG_MAX_N)toast('ใส่ได้สูงสุด '+IMG_MAX_N+' รูป',true);
 for(const f of fs.slice(0,IMG_MAX_N-IMBMPS.length)){try{IMBMPS.push(await createImageBitmap(f))}catch(e){toast('เปิดรูป '+f.name+' ไม่ได้',true)}}inp.value='';imgDraw()}
function imgSize(b){const W=+document.getElementById('imQ').value,H=Math.round(W*9/16);const sc=Math.min(W/b.width,H/b.height,1)||1;return [Math.max(8,Math.round(b.width*sc)),Math.max(8,Math.round(b.height*sc))]}
function imgDraw(){const box=document.getElementById('imList');box.innerHTML='';
 IMBMPS.forEach((b,i)=>{const [w,h]=imgSize(b);const wrap=document.createElement('div');wrap.className='imItem';const cv=document.createElement('canvas');cv.width=w;cv.height=h;const g=cv.getContext('2d');g.fillStyle='#000';g.fillRect(0,0,w,h);g.drawImage(b,0,0,w,h);
  wrap.appendChild(cv);const x=document.createElement('span');x.className='imX';x.textContent='✕';x.onclick=()=>{IMBMPS.splice(i,1);imgDraw()};wrap.appendChild(x);const n=document.createElement('span');n.className='imN';n.textContent=(i+1)+'';wrap.appendChild(n);box.appendChild(wrap)});
 document.getElementById('imInfo').textContent=IMBMPS.length?('รูป '+IMBMPS.length+'/'+IMG_MAX_N+' · ขนาดสูงสุด '+imgSize(IMBMPS[0]).join('×')+' พิกเซล'+(IMBMPS.length>1?' · ในเกมกด ◀ ▶ เลื่อนดูได้':'')):'ยังไม่ได้เลือกรูป (ไม่ใส่ก็ได้)'}
function imgRGB(b){const [w,h]=imgSize(b);const cv=document.createElement('canvas');cv.width=w;cv.height=h;const g=cv.getContext('2d');g.fillStyle='#000';g.fillRect(0,0,w,h);g.drawImage(b,0,0,w,h);const d=g.getImageData(0,0,w,h).data;const n=w*h;const o=new Uint8Array(n*3);
 for(let i=0,j=0;i<n;i++,j+=4){o[i*3]=d[j];o[i*3+1]=d[j+1];o[i*3+2]=d[j+2]}let bin='';for(let i=0;i<o.length;i+=8192)bin+=String.fromCharCode.apply(null,o.subarray(i,i+8192));return {w,h,b64:btoa(bin)}}
async function sendImg(){const msg=document.getElementById('imMsg').value.trim();if(!msg){toast('พิมพ์ข้อความประกาศก่อน',true);return}const job=document.getElementById('imSrv').value;const B=document.getElementById('imGo');
 const imgs=[];if(IMBMPS.length){B.disabled=true;try{for(let i=0;i<IMBMPS.length;i++){B.textContent='กำลังส่งรูป '+(i+1)+'/'+IMBMPS.length+'...';imgs.push(await api('/api/admin/img',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(imgRGB(IMBMPS[i]))}))}}
  catch(e){B.disabled=false;B.textContent='ประกาศ 🖥️';if(e.message!=='auth')toast('ส่งรูปไม่สำเร็จ: '+e.message,true);return}}
 B.disabled=false;B.textContent='ประกาศ 🖥️';closeImg();const dur=+document.getElementById('imDur').value||null;
 send('alert '+msg,job,(imgs.length?'ประกาศเต็มจอ + รูป'+(imgs.length>1?' '+imgs.length+' รูป':''):'ประกาศเต็มจอ')+(dur?' · '+dur+' วิ':''),imgs.length?imgs:null,dur);
 IMBMPS=[];imgDraw();const q=document.getElementById('qMsg');if(q)q.value=''}
function toast(t,bad){const f=document.getElementById('feed');const e=document.createElement('div');e.className='res';e.innerHTML='<span class="'+(bad?'bad':'')+'">'+esc(t)+'</span>';f.prepend(e);setTimeout(()=>e.remove(),3000)}
async function send(line,job,label,img,dur){if(job&&(SERVERS.find(s=>s.job===job)||{}).old){toast('เซิร์ฟนี้ยังเป็นเวอร์ชันเก่า สั่งจากเว็บไม่ได้',true);return}const jobs=job?[job]:SERVERS.filter(s=>!s.old).map(s=>s.job);if(!jobs.length){toast('ไม่มีเซิร์ฟเวอร์ชันใหม่ที่รับคำสั่งได้',true);return}
 const f=document.getElementById('feed');const e=document.createElement('div');e.className='res';e.innerHTML='<span class="x" onclick="this.parentNode.remove()">✕</span><b>'+esc(label||line)+'</b><div class="dim">'+esc(line)+' → '+(job?srvName(job):'ทุกเซิร์ฟ')+'</div><div class="out dim">⏳ กำลังส่ง...</div>';f.prepend(e);
 try{const d=await api('/api/admin/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({line,job,img:img||null,dur:dur||null})});SENT++;poll(d.id,jobs,e,0)}
 catch(err){if(err.message!=='auth')e.querySelector('.out').innerHTML='<span class="bad">⚠️ '+esc(err.message)+'</span>'}}
async function poll(id,jobs,e,n){try{const d=await api('/api/admin/result?id='+encodeURIComponent(id)+'&jobs='+encodeURIComponent(jobs.join(',')));const R=d.results||{};const got=Object.keys(R).length;
 e.querySelector('.out').innerHTML=jobs.map(j=>{const r=R[j];return r?'<div class="'+(r.ok?'ok':'bad')+'">'+(r.ok?'✅ ':'⚠️ ')+srvName(j)+': '+esc(thMsg(r.msg))+'</div>':'<div>⏳ '+srvName(j)+': รอผล...</div>'}).join('');
 if(got<jobs.length&&n<8)setTimeout(()=>poll(id,jobs,e,n+1),1500);else{if(got<jobs.length)e.querySelector('.out').insertAdjacentHTML('beforeend','<div class="dim">บางเซิร์ฟไม่ตอบ (อาจยังเป็นเวอร์ชันเก่า)</div>');setTimeout(()=>e.remove(),20000)}}catch(err){}}
async function ban(unban){const user=document.getElementById('bUser').value.trim();if(!user){toast('ใส่ชื่อผู้ใช้ก่อน',true);return}
 if(!unban&&!(await ask({title:'แบน '+user+'?',text:'⚠️ แบนจริงของ Roblox · '+document.getElementById('bDur').selectedOptions[0].text,danger:true,ok:'แบน'})))return;const m=document.getElementById('bMsg');m.textContent='กำลังส่ง...';
 try{const d=await api('/api/admin/ban',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({user,seconds:+document.getElementById('bDur').value,reason:document.getElementById('bReason').value,unban})});
  m.innerHTML='<span class="ok">✅ '+(unban?'ปลดแบน ':'แบน ')+esc(d.name)+' ('+d.userId+') แล้ว</span>';loadHist()}catch(e){if(e.message!=='auth')m.innerHTML='<span class="bad">⚠️ '+esc(e.message)+'</span>'}}
function hUser(h){const m=h.line.match(/\((\d+)\)\s*$/);if(m)return {id:+m[1],n:h.line.split(' ')[1]};const t=h.line.split(' ');for(const w of t.slice(1)){const p=PLAYERS.find(x=>x.n.toLowerCase()===w.toLowerCase());if(p)return {id:p.id,n:p.n,d:p.d}}return null}
async function loadHist(){try{const d=await api('/api/admin/history');HIST=d.history||[];renderHist();renderBan();loadAv(HIST.map(hUser).filter(Boolean).map(u=>u.id))}catch(e){}}
function renderHist(){const B=document.getElementById('histBox');if(!B)return;B.innerHTML=HIST.length?HIST.map(h=>{const u=hUser(h);const c=CMDS.find(x=>x.n===h.line.split(' ')[0]);const lab=c?(TH[c.n]||[c.n])[0]:(h.line.startsWith('unban')?'ปลดแบน':h.line.startsWith('ban')?'แบน':'');
 return '<div class="cmd" style="cursor:default">'+(u?'<img class="av" src="'+head(u.id)+'" title="'+esc(u.d||u.n)+'">':'<span class="av" style="display:grid;place-items:center">⌨️</span>')+'<div style="min-width:0;flex:1"><b>'+esc(lab||h.line.split(' ')[0])+'</b>'+(u?' · '+esc(u.d||u.n):'')+'<div><code style="font-size:12px">'+esc(h.line)+'</code></div></div><span class="dim">'+ago(h.t)+'ที่แล้ว<br>'+(h.job?srvName(h.job):'ทุกเซิร์ฟ')+'</span></div>'}).join(''):'<div class="empty">ยังไม่มีประวัติ</div>'}
function renderBan(){const A=document.getElementById('banAvs');if(A){const cur=document.getElementById('bUser').value;A.innerHTML=PLAYERS.filter(p=>p.id!==8486039661).map(p=>'<div class="avp'+(cur===p.n?' on':'')+'" onclick="document.getElementById(\'bUser\').value=\''+esc(p.n)+'\';document.querySelectorAll(\'#banAvs .avp\').forEach(x=>x.classList.toggle(\'on\',x===this))"><img src="'+head(p.id)+'"><span class="tip">'+esc(p.d)+'<br>@'+esc(p.n)+' · '+srvName(p.job)+'</span></div>').join('')||'<span class="dim">ไม่มีคนออนไลน์ (ยกเว้นคุณ)</span>'}
 const L=document.getElementById('banList');if(!L)return;const seen={};const rows=[];HIST.forEach(h=>{const m=h.line.match(/^(un)?ban (\S+) \((\d+)\)$/);if(!m||seen[m[3]])return;seen[m[3]]=1;if(!m[1])rows.push({n:m[2],id:+m[3],t:h.t})});
 L.innerHTML=rows.length?rows.map(r=>'<div class="cmd" style="cursor:default"><img class="av" src="'+head(r.id)+'"><div style="flex:1"><b>'+esc(r.n)+'</b><div class="dim">แบนเมื่อ '+ago(r.t)+'ที่แล้ว · ID '+r.id+'</div></div><button class="btn sm" onclick="document.getElementById(\'bUser\').value=\''+r.id+'\';ban(true)">↩️ ปลดแบน</button></div>').join(''):'<div class="empty">ยังไม่มี (รายการนี้หายเมื่อเว็บรีสตาร์ท)</div>'}
function toggleFav(n){FAV=FAV.includes(n)?FAV.filter(x=>x!==n):FAV.concat(n);try{localStorage.setItem('ph_admin_fav',JSON.stringify(FAV))}catch(e){}renderCmds();renderFav();if(CSEL)renderForm()}
function openCmd(n){go('cmds');CSEL=CMDS.find(c=>c.n===n)||null;CAT='all';renderCmds();renderForm()}
function renderFav(){const B=document.getElementById('favBox');if(!B)return;const L=FAV.map(n=>CMDS.find(c=>c.n===n)).filter(Boolean);
 B.innerHTML=L.length?'<div class="row">'+L.map(c=>'<button class="btn sm" onclick="openCmd(\''+c.n+'\')">'+esc((TH[c.n]||[c.n])[0])+'</button>').join('')+'</div>':'<span class="dim">กด ⭐ ที่คำสั่งในหน้า "คำสั่งทั้งหมด" เพื่อปักไว้ตรงนี้</span>'}
function ask(o){return new Promise(res=>{const M=document.getElementById('modal');document.getElementById('mTitle').textContent=o.title||'';document.getElementById('mText').innerHTML=o.text||'';
 const H=document.getElementById('mHead');H.innerHTML=o.user?'<img class="av" src="'+head(o.user.id)+'" style="width:44px;height:44px"><div><b>'+esc(o.user.d)+'</b><div class="dim">@'+esc(o.user.n)+'</div></div>':'';H.style.display=o.user?'flex':'none';
 const I=document.getElementById('mIn');I.style.display=o.input?'block':'none';I.value='';I.placeholder=o.input||'';
 const P=document.getElementById('mPresets');P.innerHTML=(o.presets||[]).map(x=>'<span class="chip">'+esc(x)+'</span>').join('');P.querySelectorAll('.chip').forEach(c=>c.onclick=()=>{I.value=c.textContent;P.querySelectorAll('.chip').forEach(x=>x.classList.toggle('on',x===c))});
 const Y=document.getElementById('mYes');Y.textContent=o.ok||'ตกลง';Y.className='btn '+(o.danger?'red':'pri');M.style.display='flex';if(o.input)setTimeout(()=>I.focus(),50);
 const done=v=>{M.style.display='none';Y.onclick=null;I.onkeydown=null;res(v)};
 Y.onclick=()=>{if(o.input&&o.required&&!I.value.trim()){I.focus();return}done(o.input?I.value.trim():true)};
 document.getElementById('mNo').onclick=()=>done(null);I.onkeydown=e=>{if(e.key==='Enter')Y.onclick();if(e.key==='Escape')done(null)};M.onclick=e=>{if(e.target===M)done(null)}})}
const NM=n=>{const p=PLAYERS.find(x=>x.n===n);return p?p.d:n};
const THR=[[/^Announced$/,()=>'ประกาศแล้ว'],[/^Sent to (.+)$/,(m)=>'ส่งข้อความถึง '+NM(m[1])+' แล้ว'],[/^Hint shown$/,()=>'ขึ้นโน้ตแล้ว'],[/^Alert shown$/,()=>'ประกาศเต็มจอแล้ว'],
 [/^Countdown (\d+)s started$/,m=>'เริ่มนับถอยหลัง '+m[1]+' วิ'],[/^Countdown stopped$/,()=>'หยุดนับถอยหลังแล้ว'],[/^(\d+) players affected$/,m=>'สั่งได้ '+m[1]+' คน'],
 [/^No players matched$/,()=>'ไม่เจอผู้เล่นคนนี้ในเซิร์ฟนี้'],[/^(\S+) outranks you$/,m=>NM(m[1])+' ยศสูงกว่า สั่งไม่ได้'],[/^Unknown command/,()=>'ไม่รู้จักคำสั่งนี้'],[/^Missing <(\w+)>/,m=>'ขาดข้อมูล: '+(ARGTH[m[1]]||m[1])],
 [/^(\S+) already has it on$/,m=>NM(m[1])+' เปิดอยู่แล้ว'],[/^(\S+) does not have it on$/,m=>NM(m[1])+' ไม่ได้เปิดอยู่'],[/^(\S+) switched off$/,m=>NM(m[1])+' ปิดแล้ว'],
 [/^(\S+) is the game owner and cannot be banned$/,m=>'แบนเจ้าของเกมไม่ได้'],[/^(\S+) kicked$/,m=>NM(m[1])+' ถูกเตะออกแล้ว'],[/^(\S+) banned (.+)$/,m=>NM(m[1])+' ถูกแบน'+(m[2]==='permanently'||m[2]==='perm'?'ถาวร':' '+m[2])],
 [/^(\S+) unbanned$/,m=>NM(m[1])+' ถูกปลดแบนแล้ว'],[/^(\S+) warned \((\d+) on record\)$/,m=>NM(m[1])+' ถูกเตือนแล้ว (สะสม '+m[2]+' ครั้ง)'],[/^(\S+) has no warnings$/,m=>NM(m[1])+' ไม่มีคำเตือน'],[/^Cleared warnings for (\S+)$/,m=>'ลบคำเตือนของ '+NM(m[1])+' แล้ว'],
 [/^(\S+) (can chat again|unmuted)$/,m=>NM(m[1])+' เปิดแชทแล้ว'],[/^(\S+) is now muted (.+)$/,m=>NM(m[1])+' ถูกปิดแชท '+m[2]],[/^Note saved for (\S+)$/,m=>'จดโน้ตของ '+NM(m[1])+' แล้ว'],
 [/^(\S+) (is free again|released)$/,m=>NM(m[1])+' ถูกปล่อยแล้ว'],[/^(\S+) is already jailed$/,m=>NM(m[1])+' ถูกขังอยู่แล้ว'],[/^(\S+) is now jailed/,m=>NM(m[1])+' ถูกขังคุกแล้ว'],
 [/^(\S+) is now frozen$/,m=>NM(m[1])+' ถูกแช่แข็งแล้ว'],[/^(\S+) thawed$/,m=>NM(m[1])+' ขยับได้แล้ว'],[/^(\S+) can fly/,m=>NM(m[1])+' บินได้แล้ว'],[/^(\S+) stopped flying$/,m=>NM(m[1])+' เลิกบินแล้ว'],
 [/^(\S+) noclip on$/,m=>NM(m[1])+' ทะลุกำแพงได้แล้ว'],[/^(\S+) noclip off$/,m=>NM(m[1])+' เลิกทะลุกำแพงแล้ว'],[/^(\S+) lifted$/,m=>NM(m[1])+' ถูกดึงออกมาแล้ว'],[/^(\S+) sent to spawn$/,m=>NM(m[1])+' กลับจุดเกิดแล้ว'],
 [/^(\S+) (blown up|exploded \(harmless\))$/,m=>NM(m[1])+' โดนระเบิด 💥'],[/^(\S+) tripped$/,m=>NM(m[1])+' ล้มแล้ว'],[/^(\S+) launched( at \d+)?$/,m=>NM(m[1])+' ลอยขึ้นฟ้า 🚀'],[/^(\S+) spinning for (\d+)s$/,m=>NM(m[1])+' กำลังหมุน '+m[2]+' วิ 🌀'],
 [/^(\S+) flung$/,m=>NM(m[1])+' ถูกเหวี่ยง 🌪️'],[/^(\S+) bouncing x(\d+)$/,m=>NM(m[1])+' เด้ง '+m[2]+' ครั้ง'],[/^(\S+) screen shaking for (\d+)s$/,m=>'จอของ '+NM(m[1])+' สั่น '+m[2]+' วิ'],[/^(\S+) slapped$/,m=>NM(m[1])+' โดนตบ ✋'],
 [/^(\S+) speed (\d+)$/,m=>NM(m[1])+' ความเร็ว '+m[2]],[/^(\S+) jump power (\d+)$/,m=>NM(m[1])+' แรงกระโดด '+m[2]],[/^(\S+) healed$/,m=>NM(m[1])+' เลือดเต็มแล้ว ❤️'],[/^(\S+) killed$/,m=>NM(m[1])+' ตายแล้ว'],[/^(\S+) respawned$/,m=>NM(m[1])+' เกิดใหม่แล้ว'],
 [/^(\S+) is invulnerable$/,m=>NM(m[1])+' อมตะแล้ว'],[/^(\S+) is mortal again$/,m=>NM(m[1])+' เลิกอมตะแล้ว'],[/^(\S+) size (.+)$/,m=>NM(m[1])+' ขนาด '+m[2]],[/^(\S+) is now invisible$/,m=>NM(m[1])+' ล่องหนแล้ว 👻'],[/^(\S+) is visible again$/,m=>NM(m[1])+' มองเห็นแล้ว'],
 [/^(\S+) sat down$/,m=>NM(m[1])+' นั่งลงแล้ว'],[/^(\S+) has a forcefield$/,m=>NM(m[1])+' มีเกราะแล้ว'],[/^(\S+) forcefield removed$/,m=>NM(m[1])+' เอาเกราะออกแล้ว'],
 [/^Shutting down$/,()=>'กำลังปิดเซิร์ฟ'],[/^Server locked$/,()=>'ล็อกเซิร์ฟแล้ว 🔒'],[/^Server unlocked$/,()=>'ปลดล็อกเซิร์ฟแล้ว 🔓'],[/^Lock kept$/,()=>'ยังล็อกอยู่'],[/^Time set to (.+)$/,m=>'ตั้งเวลาเป็น '+m[1]+' น.'],[/^(\d+) items removed$/,m=>'เก็บของบนพื้น '+m[1]+' ชิ้น'],
 [/^Fog off$/,()=>'ปิดหมอกแล้ว'],[/^Gravity (.+)$/,m=>'แรงโน้มถ่วง '+m[1]],[/^Brightness (.+)$/,m=>'ความสว่าง '+m[1]],[/^(\S+) rejoining/,m=>NM(m[1])+' กำลังรีจอย 🔄']];
function thMsg(msg){return String(msg||'').split('; ').map(part=>{for(const [re,f] of THR){const m=part.match(re);if(m)return f(m)}return part.replace(/\b(\w{3,20})\b/g,w=>{const p=PLAYERS.find(x=>x.n===w);return p?p.d:w})}).join(' · ')}
setInterval(()=>{const e=document.getElementById('upd');if(e&&LAST){const s=Math.floor((Date.now()-LAST)/1000);e.textContent='อัปเดต '+(s<5?'เมื่อกี้':s+' วิที่แล้ว')}},1000);
function boot(){go('home');renderCmds();renderFav();loadServers();clearInterval(window._iv);window._iv=setInterval(loadServers,20000)}
if(PW)boot();else showLogin();
</script></body></html>
"""
