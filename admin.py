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


def publish(line, job=""):
    line = (line or "").strip()[:400]
    if not line:
        raise ValueError("พิมพ์คำสั่งก่อน")
    mid = uuid.uuid4().hex[:16]
    msg = json.dumps({"v": 1, "id": mid, "t": int(time.time()), "kind": "cmd", "line": line, "job": job or ""}, ensure_ascii=False)
    if len(msg.encode()) > 1000:
        raise ValueError("คำสั่งยาวเกินไป")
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
<title>แผงจัดการ · รวมมิจของtangsan</title>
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
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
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
.act:hover{border-color:var(--ac)}.act .e{font-size:20px;display:block;margin-bottom:3px}.act.red{color:var(--bad)}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin:10px 0}
.chip{border:1.5px solid var(--bg3);background:#fff;border-radius:999px;padding:6px 12px;cursor:pointer;font-weight:700;font-size:12px;color:var(--dim)}
.chip.on{background:var(--ac);border-color:var(--ac);color:#fff}
.cmd{display:flex;gap:10px;align-items:center;padding:9px 10px;border-radius:11px;cursor:pointer;background:#fff;border:1.5px solid transparent}
.cmd:hover{border-color:var(--line)}.cmd.on{border-color:var(--ac);background:var(--bg2)}
.cmd b{font-size:13px}.cmd code{font-size:11px;color:var(--dim)}
.f{margin-bottom:12px}.f label{display:block;font-weight:700;font-size:12px;margin-bottom:5px}.f .in{width:100%}
.empty{text-align:center;color:var(--dim);padding:40px 10px}
.feed{position:fixed;right:16px;bottom:16px;width:340px;max-height:46vh;overflow:auto;display:flex;flex-direction:column;gap:8px;z-index:5}
.res{background:#fff;border:1.5px solid var(--line);border-radius:12px;padding:10px 12px;font-size:12px;box-shadow:0 4px 14px rgba(155,93,229,.12)}
.res b{font-size:13px}.ok{color:var(--ok)}.bad{color:var(--bad)}
.res .x{float:right;cursor:pointer;color:var(--dim)}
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
<button class="nav" data-p="ban"><i>🚫</i>แบน / ปลดแบน</button>
<button class="nav" data-p="hist"><i>🕘</i>ประวัติ</button>
<div class="me"><b>TungsanSL</b><br>Owner · สั่งจากเว็บ<br><a href="#" onclick="logout();return false" style="color:var(--ac)">ออกจากระบบ</a></div></aside>
<main>
<div class="mnav" id="mnav"></div>
<div class="head"><div><h1 id="title">หน้าแรก</h1><div class="sub" id="subt"></div></div><button class="btn sm" onclick="loadServers(true)">🔄 รีเฟรช</button></div>

<section class="page on" id="p-home">
<div class="stats"><div class="card stat"><div class="l">🌐 เซิร์ฟที่เปิดอยู่</div><div class="v" id="sSrv">-</div></div>
<div class="card stat"><div class="l">👥 คนออนไลน์</div><div class="v" id="sPl">-</div></div>
<div class="card stat"><div class="l">⌨️ สั่งจากเว็บแล้ว</div><div class="v" id="sCmd">0</div></div></div>
<h3>ทางลัด · ส่งทุกเซิร์ฟ</h3>
<div class="card"><div class="row"><input id="qMsg" class="in" style="flex:1;min-width:200px" placeholder="พิมพ์ข้อความประกาศ..." onkeydown="if(event.key==='Enter')quick('announce')">
<button class="btn pri" onclick="quick('announce')">📢 ประกาศ</button><button class="btn" onclick="quick('alert')">🖥️ เต็มจอ</button></div>
<div class="row" style="margin-top:10px"><button class="btn sm" onclick="send('countdown 10','','นับถอยหลัง 10 วิ')">⏱️ นับถอยหลัง 10</button><button class="btn sm" onclick="send('stopcountdown','','หยุดนับถอยหลัง')">⏹️ หยุดนับ</button>
<button class="btn sm" onclick="send('day','','กลางวัน')">☀️ กลางวัน</button><button class="btn sm" onclick="send('night','','กลางคืน')">🌙 กลางคืน</button>
<button class="btn sm" onclick="send('serverlock','','ล็อกเซิร์ฟ')">🔒 ล็อกเซิร์ฟ</button><button class="btn sm" onclick="send('serverunlock','','ปลดล็อกเซิร์ฟ')">🔓 ปลดล็อก</button>
<button class="btn sm" onclick="send('clean','','เก็บของบนพื้น')">🧹 เก็บของบนพื้น</button></div></div>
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

<section class="page" id="p-ban"><div class="card" style="max-width:560px">
<p class="sub" style="margin-bottom:12px">แบนจริงของ Roblox ใช้ได้แม้คนนั้นไม่อยู่ในเกม · แบนเจ้าของแมพไม่ได้</p>
<div class="f"><label>ชื่อผู้ใช้ หรือ UserId</label><input id="bUser" class="in" placeholder="เช่น Builderman"></div>
<div class="f"><label>ระยะเวลา</label><select id="bDur" class="in"><option value="0">ถาวร</option><option value="3600">1 ชั่วโมง</option><option value="86400">1 วัน</option><option value="604800">7 วัน</option><option value="2592000">30 วัน</option></select></div>
<div class="f"><label>เหตุผล (ผู้เล่นจะเห็น)</label><input id="bReason" class="in" placeholder="เช่น ใช้โปร"></div>
<div class="row"><button class="btn red" onclick="ban(false)">🚫 แบน</button><button class="btn" onclick="ban(true)">↩️ ปลดแบน</button></div>
<p id="bMsg" class="dim" style="margin-top:10px"></p></div></section>

<section class="page" id="p-hist"><div class="card" id="histBox"><div class="empty">-</div></div></section>
</main></div>
<div class="feed" id="feed"></div>
<script>
const CMDS=[{"i":"flame","c":"player","a":[{"t":"player","n":"player"},{"t":"color","o":true,"n":"color"}],"tg":true,"n":"fire"},{"i":"cloud","c":"player","a":[{"t":"player","n":"player"},{"t":"color","o":true,"n":"color"}],"tg":true,"n":"smoke"},{"i":"sparkles","c":"player","a":[{"t":"player","n":"player"},{"t":"color","o":true,"n":"color"}],"tg":true,"n":"sparkles"},{"i":"shield","c":"player","a":[{"t":"player","n":"player"}],"al":["ff"],"tg":true,"n":"forcefield"},{"i":"person-standing","h":true,"c":"player","a":[{"t":"player","n":"player"}],"n":"sit"},{"i":"flag","c":"player","a":[{"t":"player","n":"player"},{"t":"team","n":"team"}],"n":"team"},{"i":"heart","c":"player","a":[{"t":"player","n":"player"},{"min":1,"d":100,"max":100000,"t":"number","n":"amount"}],"al":["hp"],"n":"health"},{"i":"scissors","h":true,"c":"player","a":[{"t":"player","n":"player"}],"al":["unhat"],"n":"removehats"},{"i":"eraser","h":true,"c":"player","a":[{"t":"player","n":"player"}],"al":["cleartools"],"n":"strip"},{"i":"gift","c":"player","a":[{"t":"player","n":"player"},{"t":"tool","n":"tool"}],"n":"give"},{"i":"list","c":"player","a":[{"t":"player","n":"player"}],"n":"tools"},{"i":"megaphone","c":"comms","a":[{"t":"text","n":"message"}],"al":["m"],"n":"announce"},{"i":"mail","c":"comms","a":[{"t":"player","n":"player"},{"t":"text","n":"message"}],"al":["pm"],"n":"message"},{"i":"bell","c":"comms","a":[{"t":"text","n":"message"}],"n":"hint"},{"i":"siren","c":"comms","a":[{"t":"text","n":"message"}],"n":"alert"},{"i":"alarm-clock","c":"comms","a":[{"min":1,"d":10,"max":3600,"t":"integer","n":"seconds"},{"d":"Countdown","t":"text","o":true,"n":"label"}],"n":"countdown"},{"i":"circle-x","c":"comms","a":[],"n":"stopcountdown"},{"i":"bell-ring","c":"comms","a":[{"t":"player","n":"player"},{"t":"enum","n":"kind"},{"t":"text","n":"message"}],"n":"notify"},{"i":"bomb","h":true,"c":"fun","a":[{"t":"player","n":"player"},{"t":"boolean","o":true,"n":"deadly"}],"al":["boom"],"n":"explode"},{"i":"footprints","h":true,"c":"fun","a":[{"t":"player","n":"player"}],"n":"trip"},{"i":"rocket","h":true,"c":"fun","a":[{"t":"player","n":"player"},{"min":20,"d":150,"max":400,"t":"number","n":"power"}],"n":"rocket"},{"i":"rotate-cw","h":true,"c":"fun","a":[{"t":"player","n":"player"},{"min":1,"d":4,"max":15,"t":"number","n":"seconds"},{"min":1,"d":12,"max":30,"t":"number","n":"speed"}],"n":"spin"},{"i":"wind","h":true,"c":"fun","a":[{"t":"player","n":"player"},{"min":20,"d":150,"max":400,"t":"number","n":"power"}],"n":"fling"},{"i":"arrow-up-down","h":true,"c":"fun","a":[{"t":"player","n":"player"},{"min":1,"d":5,"max":10,"t":"integer","n":"bounces"},{"min":20,"d":90,"max":200,"t":"number","n":"power"}],"n":"bounce"},{"i":"activity","h":true,"c":"fun","a":[{"t":"player","n":"player"},{"min":1,"d":4,"max":30,"t":"number","n":"seconds"},{"min":0.1,"d":1,"max":3,"t":"number","n":"strength"}],"n":"shake"},{"i":"hand","h":true,"c":"fun","a":[{"t":"player","n":"player"},{"min":0,"d":10,"max":100,"t":"number","n":"damage"}],"n":"slap"},{"i":"activity","c":"info","a":[{"s":true,"t":"player","n":"player"}],"n":"ping"},{"i":"calendar","c":"info","a":[{"s":true,"t":"player","n":"player"}],"n":"age"},{"i":"hash","c":"info","a":[{"t":"string","n":"username"}],"n":"userid"},{"i":"at-sign","c":"info","a":[{"min":1,"t":"integer","n":"userid"}],"n":"username"},{"i":"clock","c":"info","a":[],"n":"servertime"},{"i":"chart-bar","c":"info","a":[{"s":true,"t":"player","n":"player"}],"n":"stats"},{"i":"locate","c":"info","a":[{"s":true,"t":"player","n":"player"}],"al":["pos"],"n":"position"},{"i":"calendar-clock","c":"info","a":[{"s":true,"t":"player","n":"player"}],"n":"joined"},{"i":"log-out","h":true,"c":"moderation","a":[{"t":"player","n":"player"},{"d":"Removed by staff","t":"text","o":true,"n":"reason"}],"n":"kick"},{"i":"ban","h":true,"c":"moderation","a":[{"t":"player","n":"player"},{"d":0,"t":"duration","o":true,"n":"duration"},{"d":"Banned by staff","t":"text","o":true,"n":"reason"}],"n":"ban"},{"i":"triangle-alert","h":true,"c":"moderation","a":[{"t":"player","n":"player"},{"t":"text","n":"reason"}],"n":"warn"},{"i":"file-warning","c":"moderation","a":[{"s":true,"t":"player","n":"player"}],"n":"warnings"},{"i":"eraser","h":true,"c":"moderation","a":[{"t":"player","n":"player"}],"n":"clearwarns"},{"i":"volume-x","h":true,"c":"moderation","a":[{"t":"player","n":"player"},{"d":0,"t":"duration","o":true,"n":"duration"}],"tg":true,"n":"mute"},{"i":"sticky-note","c":"moderation","a":[{"s":true,"t":"player","n":"player"},{"t":"text","n":"note"}],"n":"note"},{"i":"lock","h":true,"c":"moderation","a":[{"t":"player","n":"player"},{"d":0,"t":"duration","o":true,"n":"duration"}],"tg":true,"n":"jail"},{"i":"eraser","h":true,"c":"moderation","a":[{"s":true,"t":"player","n":"player"}],"n":"unwarn"},{"i":"volume-x","c":"moderation","a":[],"n":"muted"},{"i":"clipboard-list","c":"moderation","a":[{"s":true,"t":"player","n":"player"}],"n":"notes"},{"i":"map-pin","h":true,"c":"movement","a":[{"t":"player","n":"player"},{"t":"string","n":"to"}],"n":"tp"},{"i":"snowflake","h":true,"c":"movement","a":[{"t":"player","n":"player"}],"tg":true,"n":"freeze"},{"i":"feather","c":"movement","a":[{"t":"player","n":"player"},{"min":1,"d":60,"max":500,"t":"number","o":true,"n":"speed"}],"tg":true,"n":"fly"},{"i":"ghost","c":"movement","a":[{"t":"player","n":"player"}],"tg":true,"n":"noclip"},{"i":"arrow-up","c":"movement","a":[{"t":"player","n":"player"}],"n":"unstuck"},{"i":"flag","h":true,"c":"movement","a":[{"t":"player","n":"player"}],"n":"spawn"},{"i":"arrow-left-right","h":true,"c":"movement","a":[{"t":"player","n":"player"},{"t":"string","n":"other"}],"n":"swap"},{"i":"rocket","h":true,"c":"movement","a":[{"t":"player","n":"player"},{"min":10,"d":100,"max":500,"t":"number","o":true,"n":"power"}],"n":"launch"},{"i":"gauge","c":"player","a":[{"t":"player","n":"player"},{"min":0,"d":50,"max":500,"t":"number","n":"speed"}],"n":"speed"},{"i":"arrow-up","c":"player","a":[{"t":"player","n":"player"},{"min":0,"d":100,"max":500,"t":"number","n":"power"}],"n":"jump"},{"i":"heart-pulse","c":"player","a":[{"t":"player","n":"player"}],"n":"heal"},{"i":"skull","h":true,"c":"player","a":[{"t":"player","n":"player"}],"n":"kill"},{"i":"refresh-cw","c":"player","a":[{"t":"player","n":"player"}],"n":"respawn"},{"i":"shield-check","c":"player","a":[{"t":"player","n":"player"}],"tg":true,"n":"god"},{"i":"scaling","c":"player","a":[{"t":"player","n":"player"},{"min":0.25,"d":2,"max":6,"t":"number","n":"scale"}],"n":"size"},{"i":"eye-off","c":"player","a":[{"t":"player","n":"player"}],"tg":true,"n":"invisible"},{"i":"refresh-cw","h":true,"c":"server","a":[{"t":"player","n":"player"}],"n":"rejoin"},{"i":"users","c":"server","a":[],"n":"players"},{"i":"power","c":"server","a":[{"d":"This server is shutting down","t":"text","o":true,"n":"reason"}],"n":"shutdown"},{"i":"server","c":"server","a":[],"n":"serverinfo"},{"i":"timer","c":"server","a":[],"n":"uptime"},{"i":"activity","c":"server","a":[],"n":"fps"},{"i":"lock","c":"server","a":[],"n":"serverlock"},{"i":"lock-open","c":"server","a":[],"n":"serverunlock"},{"i":"hash","c":"server","a":[],"n":"version"},{"i":"clock","c":"world","a":[{"min":0,"d":14,"max":24,"t":"number","n":"hour"}],"n":"time"},{"i":"sun","c":"world","a":[],"n":"day"},{"i":"moon","c":"world","a":[],"n":"night"},{"i":"arrow-down","c":"world","a":[{"min":0,"d":196.2,"max":400,"t":"number","n":"gravity"}],"n":"gravity"},{"i":"cloud-fog","c":"world","a":[{"min":0,"d":300,"max":100000,"t":"number","n":"distance"}],"n":"fog"},{"i":"lightbulb","c":"world","a":[{"min":0,"d":2,"max":10,"t":"number","n":"level"}],"n":"brightness"},{"i":"trash-2","c":"world","a":[],"n":"clean"},{"i":"scan-eye","h":true,"c":"world","a":[{"t":"player","n":"player"},{"min":1,"d":90,"max":120,"t":"number","n":"fov"}],"n":"fov"}];const TH={"fire":["ไฟลุก","ใส่ไฟรอบตัว (กดซ้ำ = ปิด)"],"smoke":["ควัน","ใส่ควันรอบตัว (กดซ้ำ = ปิด)"],"sparkles":["ประกายวิบวับ","ใส่ประกายรอบตัว (กดซ้ำ = ปิด)"],"forcefield":["เกราะ","เกราะกันดาเมจ (กดซ้ำ = ปิด)"],"sit":["นั่งลง","สั่งให้นั่ง"],"team":["ย้ายทีม","ย้ายไปทีมอื่น"],"health":["ตั้งเลือด","ตั้งเลือดสูงสุด"],"removehats":["ถอดของแต่ง","ถอดไอเทมแต่งตัวออกหมด"],"strip":["เก็บของถือ","เอาไอเทมถือออกหมด"],"give":["แจกของถือ","แจกไอเทมถือจากคลัง"],"tools":["ดูของถือ","ดูว่าถือไอเทมอะไรบ้าง"],"announce":["ประกาศ","แถบข้อความให้ทุกคน"],"message":["ส่งข้อความส่วนตัว","ข้อความถึงผู้เล่นคนเดียว"],"hint":["โน้ตสั้น","โน้ตเด้งสั้นๆ ให้ทุกคน"],"alert":["ประกาศเต็มจอ","ข้อความเต็มจอให้ทุกคน"],"countdown":["นับถอยหลัง","ตัวนับถอยหลังให้ทุกคนเห็น"],"stopcountdown":["หยุดนับถอยหลัง","เอาตัวนับถอยหลังออก"],"notify":["แจ้งเตือน","โน้ตเด้งถึงคนเดียว"],"explode":["ระเบิด","ระเบิดใส่ (ไม่ตายถ้าไม่เปิด deadly)"],"trip":["ทำให้ล้ม","ล้มลงพื้น"],"rocket":["จรวด","ยิงขึ้นฟ้า"],"spin":["หมุนติ้ว","หมุนสักพัก"],"fling":["เหวี่ยง","เหวี่ยงออกไปไกลๆ"],"bounce":["เด้งดึ๋ง","เด้งสูงทุกครั้งที่ตกพื้น"],"shake":["สั่นจอ","จอสั่นสักพัก"],"slap":["ตบ","ตบกระเด็น เลือดลดนิดหน่อย"],"ping":["ดูปิง","ความหน่วงเน็ต"],"age":["อายุบัญชี","บัญชีสร้างมานานแค่ไหน"],"userid":["หา UserId","จากชื่อผู้ใช้"],"username":["หาชื่อผู้ใช้","จาก UserId"],"servertime":["เวลาเซิร์ฟ","วันเวลาเซิร์ฟ (UTC)"],"stats":["ข้อมูลตัวละคร","เลือด ความเร็ว ทีม ตำแหน่ง"],"position":["ตำแหน่ง","ยืนอยู่ตรงไหน"],"joined":["เข้ามานานเท่าไร","อยู่ในเซิร์ฟมานานแค่ไหน"],"kick":["เตะออก","เตะออกจากเซิร์ฟ"],"ban":["แบน","แบนออกจากเกม (ถาวร/ตั้งเวลา)"],"warn":["เตือน","เตือนและจดไว้"],"warnings":["ดูคำเตือน","คำเตือนของผู้เล่น"],"clearwarns":["ลบคำเตือนทั้งหมด","ล้างคำเตือน"],"mute":["ปิดแชท","ปิดแชท (กดซ้ำ = เปิด)"],"note":["จดโน้ตลับ","โน้ตที่เห็นแค่ทีมงาน"],"jail":["ขังคุก","ขังลอยฟ้า (กดซ้ำ = ปล่อย)"],"unwarn":["ลบคำเตือนล่าสุด","ลบคำเตือนอันล่าสุด"],"muted":["ใครถูกปิดแชท","รายชื่อคนที่ถูกปิดแชท"],"notes":["ดูโน้ตลับ","โน้ตของผู้เล่น"],"tp":["วาร์ปไปหาคนอื่น","วาร์ปคนหนึ่งไปหาอีกคน"],"freeze":["แช่แข็ง","ขยับไม่ได้ (กดซ้ำ = ปล่อย)"],"fly":["ให้บินได้","บินได้ (กดซ้ำ = ปิด)"],"noclip":["ทะลุกำแพง","เดินทะลุกำแพง (กดซ้ำ = ปิด)"],"unstuck":["ช่วยตัวติด","ดึงออกจากพื้น/กำแพง"],"spawn":["ส่งกลับจุดเกิด","วาร์ปไปจุดเกิด"],"swap":["สลับตำแหน่ง","สลับที่ 2 คน"],"launch":["โยนขึ้นฟ้า","โยนขึ้นตรงๆ"],"speed":["ความเร็วเดิน","ตั้งความเร็ว (ปกติ 16)"],"jump":["แรงกระโดด","ตั้งแรงกระโดด (ปกติ 50)"],"heal":["เติมเลือด","เลือดเต็ม"],"kill":["ฆ่า","เลือดหมด"],"respawn":["เกิดใหม่","โหลดตัวละครใหม่"],"god":["อมตะ","ไม่ตาย (กดซ้ำ = ปิด)"],"size":["ย่อ/ขยายตัว","เปลี่ยนขนาดตัว (ปกติ 1)"],"invisible":["ล่องหน","มองไม่เห็นตัว (กดซ้ำ = ปิด)"],"rejoin":["รีจอย","ออกแล้วเข้าเซิร์ฟเดิมใหม่"],"players":["รายชื่อคนในเซิร์ฟ","ใครอยู่ในเซิร์ฟบ้าง"],"shutdown":["ปิดเซิร์ฟ","ปิดเซิร์ฟ เตะทุกคน"],"serverinfo":["ข้อมูลเซิร์ฟ","จำนวนคน เวลาเปิด รหัส"],"uptime":["เซิร์ฟเปิดมานาน","เปิดมานานเท่าไร"],"fps":["FPS เซิร์ฟ","ความลื่นของเซิร์ฟ"],"serverlock":["ล็อกเซิร์ฟ","ไม่ให้คนนอกเข้า"],"serverunlock":["ปลดล็อกเซิร์ฟ","ให้ทุกคนเข้าได้"],"version":["เวอร์ชันแมพ","เวอร์ชันที่เซิร์ฟใช้"],"time":["ตั้งเวลา","เวลาในแมพ 0-24"],"day":["กลางวัน","ตั้งเป็นเที่ยงวัน"],"night":["กลางคืน","ตั้งเป็นเที่ยงคืน"],"gravity":["แรงโน้มถ่วง","ปกติ 196.2"],"fog":["หมอก","ระยะมองเห็น (0 = ไม่มีหมอก)"],"brightness":["ความสว่าง","0-10"],"clean":["เก็บของบนพื้น","ของที่ตกบนพื้นออก"],"fov":["มุมกล้อง","FOV ของผู้เล่น"]};
const CATS=[['all','ทั้งหมด'],['moderation','ดูแลเซิร์ฟ'],['fun','สนุก'],['player','ผู้เล่น'],['movement','เคลื่อนที่'],['comms','สื่อสาร'],['world','โลก'],['server','เซิร์ฟ'],['info','ข้อมูล']];
const ARGTH={player:'ผู้เล่น',reason:'เหตุผล',duration:'ระยะเวลา',message:'ข้อความ',seconds:'วินาที',label:'ชื่อตัวนับ',power:'แรง',speed:'ความเร็ว',strength:'ความแรง',damage:'ดาเมจ',bounces:'จำนวนเด้ง',amount:'จำนวน',color:'สี',team:'ชื่อทีม',tool:'ชื่อของถือ',kind:'ประเภท (info/ok/warn/error)',deadly:'ตายจริงไหม',username:'ชื่อผู้ใช้',userid:'UserId',note:'โน้ต',to:'ไปหาใคร (ชื่อ)',other:'สลับกับใคร (ชื่อ)',scale:'ขนาด',hour:'ชั่วโมง',gravity:'แรงโน้มถ่วง',distance:'ระยะ',level:'ระดับ',fov:'องศา'};
let PW=localStorage.getItem('ph_admin_pw')||'';let SERVERS=[];let PLAYERS=[];let SEL=null;let CAT='all';let CSEL=null;let SENT=0;
const PAGES={home:['หน้าแรก','ภาพรวมเซิร์ฟและทางลัด'],players:['ผู้เล่น','ทุกคนที่ออนไลน์ในทุกเซิร์ฟ · กดชื่อเพื่อสั่งการ'],cmds:['คำสั่งทั้งหมด','เลือกคำสั่ง กรอกตัวเลือก แล้วกดใช้'],ban:['แบน / ปลดแบน','สำหรับคนที่ไม่อยู่ในเกม'],hist:['ประวัติ','คำสั่งที่สั่งจากเว็บ (หายเมื่อเว็บรีสตาร์ท)']};
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function go(p){document.querySelectorAll('.nav').forEach(b=>b.classList.toggle('on',b.dataset.p===p));document.querySelectorAll('.page').forEach(s=>s.classList.toggle('on',s.id==='p-'+p));
 document.getElementById('title').textContent=PAGES[p][0];document.getElementById('subt').textContent=PAGES[p][1];if(p==='hist')loadHist()}
document.querySelectorAll('.nav').forEach(b=>b.onclick=()=>go(b.dataset.p));
document.getElementById('mnav').innerHTML=Object.keys(PAGES).map(p=>'<button class="chip" onclick="go(\''+p+'\')">'+PAGES[p][0]+'</button>').join('');
function showLogin(){document.getElementById('login').style.display='flex'}
async function api(path,opt){opt=opt||{};opt.headers=Object.assign({'X-Password':PW},opt.headers||{});const r=await fetch(path,opt);
 const d=await r.json().catch(()=>({}));if(r.status===401||r.status===423){showLogin();document.getElementById('lerr').textContent=d.message||'';throw new Error('auth')}
 if(!r.ok)throw new Error(d.message||('HTTP '+r.status));return d}
async function login(){PW=document.getElementById('pw').value;try{await api('/api/admin/servers');localStorage.setItem('ph_admin_pw',PW);document.getElementById('login').style.display='none';boot()}catch(e){if(e.message!=='auth')document.getElementById('lerr').textContent=e.message}}
function logout(){localStorage.removeItem('ph_admin_pw');PW='';showLogin()}
function ago(t){const s=Math.max(0,Math.floor(Date.now()/1000-t));if(s<60)return s+' วิ';if(s<3600)return Math.floor(s/60)+' นาที';return Math.floor(s/3600)+' ชม. '+Math.floor(s%3600/60)+' นาที'}
function srvName(job){const i=SERVERS.findIndex(s=>s.job===job);return i>=0?'เซิร์ฟ '+(i+1):'เซิร์ฟ ?'}
const AV={};function head(id){return AV[id]||'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22/%3E'}
async function loadAv(){const ids=PLAYERS.map(p=>p.id).filter(id=>!AV[id]);if(!ids.length)return;try{const r=await fetch('/api/joins/avatars?ids='+ids.slice(0,100).join(','),{headers:{'X-Password':PW}});const d=await r.json();let n=0;for(const k in d){if(d[k]){AV[k]=d[k];n++}}if(n){renderHome();renderPlayers()}}catch(e){}}
async function loadServers(manual){try{const d=await api('/api/admin/servers');SERVERS=d.servers||[];PLAYERS=[];SERVERS.forEach(s=>(s.players||[]).forEach(p=>PLAYERS.push(Object.assign({job:s.job},p))));
 if(SEL&&!PLAYERS.find(p=>p.id===SEL.id))SEL=Object.assign({},SEL,{off:true});else if(SEL)SEL=PLAYERS.find(p=>p.id===SEL.id);
 renderHome();renderPlayers();if(CSEL)renderForm();loadAv();if(manual)toast('รีเฟรชแล้ว')}catch(e){if(e.message!=='auth')toast('⚠️ '+e.message,true)}}
function renderHome(){document.getElementById('sSrv').textContent=SERVERS.length;document.getElementById('sPl').textContent=PLAYERS.length;
 const b=document.getElementById('srvList');if(!SERVERS.length){b.innerHTML='<div class="card empty">ตอนนี้ไม่มีเซิร์ฟที่เปิดอยู่</div>';return}
 b.innerHTML=SERVERS.map((s,i)=>'<div class="card" style="margin-bottom:10px"><div class="row" style="justify-content:space-between"><div class="row"><b>เซิร์ฟ '+(i+1)+'</b><span class="tag g">'+(s.count||0)+'/'+(s.max||'?')+' คน</span>'+(s.studio?'<span class="tag y">Studio</span>':'')+(s.private?'<span class="tag">ส่วนตัว</span>':'')+'<span class="dim">v'+esc(s.ver)+' · เปิดมา '+ago(s.started||0)+'</span></div>'+
 '<div class="row"><button class="btn sm" onclick="askSend(\'announce\',\''+s.job+'\')">📢 ประกาศเซิร์ฟนี้</button><button class="btn sm" onclick="send(\'serverlock\',\''+s.job+'\',\'ล็อกเซิร์ฟ\')">🔒</button><button class="btn sm" onclick="send(\'serverunlock\',\''+s.job+'\',\'ปลดล็อก\')">🔓</button><button class="btn sm red" onclick="if(confirm(\'ปิดเซิร์ฟ '+(i+1)+'? ทุกคนจะโดนเตะ\'))send(\'shutdown\',\''+s.job+'\',\'ปิดเซิร์ฟ\')">⏻</button></div></div>'+
 '<div class="row" style="margin-top:10px">'+((s.players||[]).map(p=>'<span class="pl" style="padding:4px 10px 4px 4px" onclick="pick('+p.id+')"><img src="'+head(p.id)+'" style="width:26px;height:26px" loading="lazy"><span>'+esc(p.d)+'</span></span>').join('')||'<span class="dim">ไม่มีคน</span>')+'</div></div>').join('')}
function pick(id){SEL=PLAYERS.find(p=>p.id===id)||null;go('players');renderPlayers()}
function renderPlayers(){const q=document.getElementById('pSearch').value.toLowerCase();const L=document.getElementById('pList');
 const list=PLAYERS.filter(p=>!q||p.n.toLowerCase().includes(q)||p.d.toLowerCase().includes(q));
 L.innerHTML=list.map(p=>'<div class="pl'+(SEL&&SEL.id===p.id?' on':'')+'" onclick="pick('+p.id+')"><img src="'+head(p.id)+'" loading="lazy"><div style="min-width:0"><div class="n">'+esc(p.d)+'</div><div class="dim">@'+esc(p.n)+' · '+srvName(p.job)+'</div></div></div>').join('')||'<div class="empty">ไม่มีผู้เล่นออนไลน์</div>';
 const D=document.getElementById('pDetail');if(!SEL){D.innerHTML='<div class="empty">👈 เลือกผู้เล่นจากรายชื่อ<br>เพื่อดูข้อมูลและสั่งการ</div>';return}
 const p=SEL;const isOwner=p.id===8486039661;
 const G=(t,arr)=>'<h3>'+t+'</h3><div class="acts">'+arr.map(a=>'<div class="act'+(a[3]?' red':'')+'" onclick="pAct(\''+a[2].replace(/'/g,"\\'")+'\','+(a[3]?1:0)+',\''+a[1]+'\')"><span class="e">'+a[0]+'</span>'+a[1]+'</div>').join('')+'</div>';
 D.innerHTML='<div class="row"><img class="av" src="'+head(p.id)+'" style="width:56px;height:56px"><div><div style="font-size:18px;font-weight:800">'+esc(p.d)+'</div><div class="dim">@'+esc(p.n)+' · '+(p.off?'<span class="bad">ออกจากเกมแล้ว</span>':srvName(p.job))+(isOwner?' · <span class="tag">เจ้าของแมพ (ป้องกันไว้)</span>':'')+'</div></div></div>'+
 G('ดูแลเซิร์ฟ',[['👢','เตะออก','kick {n} ?เหตุผลที่เตะ',1],['🚫','แบน 1 วัน','ban {n} 1d ?เหตุผลที่แบน',1],['⛔','แบนถาวร','ban {n} perm ?เหตุผลที่แบน',1],['🔇','ปิดแชท 10 นาที','mute {n} 10m on'],['🔊','เปิดแชท','mute {n} off'],['⚠️','เตือน','warn {n} ?ข้อความเตือน'],['🧊','แช่แข็ง','freeze {n} on'],['🔥','ปล่อยแช่แข็ง','freeze {n} off'],['🔒','ขังคุก','jail {n} on'],['🔓','ปล่อยจากคุก','jail {n} off']])+
 G('แกล้งเล่น',[['🌀','หมุนติ้ว','spin {n}'],['🚀','จรวด','rocket {n}'],['🌪️','เหวี่ยง','fling {n}'],['💣','ระเบิด','explode {n}'],['🏀','เด้งดึ๋ง','bounce {n}'],['✋','ตบ','slap {n}'],['📳','สั่นจอ','shake {n}'],['🍌','ทำให้ล้ม','trip {n}'],['⬆️','โยนขึ้นฟ้า','launch {n}'],['🪑','นั่งลง','sit {n}']])+
 G('ตัวละคร',[['❤️','เติมเลือด','heal {n}'],['💀','ฆ่า','kill {n}',1],['🔁','เกิดใหม่','respawn {n}'],['🏁','กลับจุดเกิด','spawn {n}'],['🧗','ช่วยตัวติด','unstuck {n}'],['🔄','รีจอย','rejoin {n}'],['🛡️','อมตะ เปิด/ปิด','god {n}'],['👻','ล่องหน เปิด/ปิด','invisible {n}'],['🕊️','บินได้ เปิด/ปิด','fly {n}'],['📏','ย่อ/ขยายตัว','size {n} ?ขนาด (เช่น 0.5 หรือ 2)'],['🏃','ความเร็ว','speed {n} ?ความเร็ว (ปกติ 16)']])+
 G('ดูข้อมูล',[['📊','ข้อมูลตัวละคร','stats {n}'],['📶','ปิง','ping {n}'],['🎂','อายุบัญชี','age {n}'],['⏱️','อยู่มานาน','joined {n}'],['📋','คำเตือน','warnings {n}'],['🗒️','โน้ตลับ','notes {n}']])+
 '<h3>ส่งข้อความส่วนตัว</h3><div class="row"><input id="pmTxt" class="in" style="flex:1" placeholder="ข้อความถึง '+esc(p.d)+'"><button class="btn pri" onclick="const v=document.getElementById(\'pmTxt\').value.trim();if(v){pRun(\'message '+esc(p.n)+' \'+v,\'ส่งข้อความ\');document.getElementById(\'pmTxt\').value=\'\'}">✉️ ส่ง</button></div>'}
function pAct(tpl,danger,label){if(!SEL)return;let line=tpl.replace('{n}',SEL.n);const m=line.match(/\?(.+)$/);
 if(m){const v=prompt(m[1]+(danger?' (เว้นว่างได้)':''),'');if(v===null)return;if(!v.trim()&&!danger){return}line=line.replace(/\s*\?.+$/,v.trim()?' '+v.trim():'')}
 if(danger&&!confirm(label+' '+SEL.d+' (@'+SEL.n+') จริงไหม?'))return;pRun(line,label)}
function pRun(line,label){if(SEL.off){toast('คนนี้ออกจากเกมแล้ว',true);return}send(line,SEL.job,label+' · '+SEL.d)}
function renderCmds(){const q=document.getElementById('cSearch').value.toLowerCase();
 document.getElementById('cCats').innerHTML=CATS.map(c=>'<span class="chip'+(CAT===c[0]?' on':'')+'" onclick="CAT=\''+c[0]+'\';renderCmds()">'+c[1]+'</span>').join('');
 const list=CMDS.filter(c=>(CAT==='all'||c.c===CAT)&&(!q||c.n.includes(q)||(TH[c.n]||[''])[0].includes(q)||(TH[c.n]||['',''])[1].includes(q)));
 document.getElementById('cList').innerHTML=list.map(c=>'<div class="cmd'+(CSEL===c?' on':'')+'" onclick="CSEL=CMDS['+CMDS.indexOf(c)+'];renderCmds();renderForm()"><div style="flex:1;min-width:0"><b>'+esc((TH[c.n]||[c.n])[0])+'</b> <code>'+c.n+'</code><div class="dim">'+esc((TH[c.n]||['',''])[1])+'</div></div>'+(c.h?'<span class="tag y">ระวัง</span>':'')+'</div>').join('')||'<div class="empty">ไม่เจอคำสั่ง</div>'}
function plOptions(){return '<option value="">-- เลือกผู้เล่น --</option>'+PLAYERS.map(p=>'<option value="'+esc(p.n)+'" data-job="'+p.job+'">'+esc(p.d)+' (@'+esc(p.n)+') · '+srvName(p.job)+'</option>').join('')+'<option value="all">👥 ทุกคน (all)</option><option value="others">👥 ทุกคนยกเว้นเจ้าของ (others)</option><option value="random">🎲 สุ่ม 1 คน</option>'}
function renderForm(){const c=CSEL;const F=document.getElementById('cForm');if(!c)return;const keep={};F.querySelectorAll('[data-k]').forEach(e=>keep[e.dataset.k]=e.value);
 let h='<div style="font-size:18px;font-weight:800">'+esc((TH[c.n]||[c.n])[0])+' <code class="dim">'+c.n+'</code></div><div class="dim" style="margin-bottom:14px">'+esc((TH[c.n]||['',''])[1])+'</div>';
 c.a.forEach((a,i)=>{const lab=(ARGTH[a.n]||a.n)+(a.o?' <span class="dim">(ไม่ใส่ก็ได้)</span>':'');let inp='';
  if(a.t==='player'){inp='<select class="in" data-k="'+i+'" onchange="autoSrv(this)">'+plOptions()+'</select>'}
  else if(a.t==='duration'){inp='<select class="in" data-k="'+i+'"><option value="">ถาวร</option><option>10m</option><option>30m</option><option>1h</option><option>1d</option><option>7d</option></select>'}
  else if(a.t==='boolean'){inp='<select class="in" data-k="'+i+'"><option value="">ไม่</option><option value="true">ใช่</option></select>'}
  else if(a.t==='color'){inp='<select class="in" data-k="'+i+'"><option value="">ค่าเริ่มต้น</option>'+['red','orange','yellow','green','blue','purple','pink','white','black'].map(x=>'<option>'+x+'</option>').join('')+'</select>'}
  else if(a.t==='number'||a.t==='integer'){inp='<input class="in" type="number" data-k="'+i+'" '+(a.min!=null?'min="'+a.min+'"':'')+(a.max!=null?' max="'+a.max+'"':'')+' step="'+(a.t==='integer'?1:'any')+'" placeholder="'+(a.d!=null?'ค่าเริ่มต้น '+a.d:'')+'">'}
  else inp='<input class="in" data-k="'+i+'" placeholder="'+(a.d!=null?esc(a.d):'')+'">';
  h+='<div class="f"><label>'+lab+'</label>'+inp+'</div>'});
 if(c.tg)h+='<div class="f"><label>เปิด / ปิด</label><select class="in" data-k="state"><option value="toggle">สลับ (เปิดอยู่ = ปิด)</option><option value="on">เปิด</option><option value="off">ปิด</option></select></div>';
 h+='<div class="f"><label>ส่งไปที่เซิร์ฟ</label><select class="in" data-k="srv" id="fSrv"><option value="">ทุกเซิร์ฟ ('+SERVERS.length+')</option>'+SERVERS.map((s,i)=>'<option value="'+s.job+'">เซิร์ฟ '+(i+1)+' · '+(s.count||0)+' คน'+(s.studio?' (Studio)':'')+'</option>').join('')+'</select></div>';
 h+='<div class="row"><button class="btn pri" onclick="runForm()">▶️ ใช้คำสั่ง</button><code class="dim" id="preview"></code></div>';
 F.innerHTML=h;F.querySelectorAll('[data-k]').forEach(e=>{if(keep[e.dataset.k]!=null&&[...(e.options||[{value:keep[e.dataset.k]}])].some(o=>o.value===keep[e.dataset.k]))e.value=keep[e.dataset.k];e.addEventListener('input',prev);e.addEventListener('change',prev)});
 if(SEL&&!SEL.off){const s=F.querySelector('select[data-k="0"]');if(s&&!keep['0']&&c.a[0]&&c.a[0].t==='player'){s.value=SEL.n;autoSrv(s)}}prev()}
function autoSrv(sel){const o=sel.selectedOptions[0];const j=o&&o.dataset.job;if(j)document.getElementById('fSrv').value=j;prev()}
function buildLine(){const c=CSEL;const F=document.getElementById('cForm');const vals=c.a.map((a,i)=>{const e=F.querySelector('[data-k="'+i+'"]');return e?e.value.trim():''});
 for(let i=0;i<c.a.length;i++){if(!c.a[i].o&&!vals[i]&&c.a[i].d==null)return {err:'ใส่ '+(ARGTH[c.a[i].n]||c.a[i].n)+' ก่อน'}}
 let last=-1;vals.forEach((v,i)=>{if(v)last=i});const parts=[c.n];
 for(let i=0;i<c.a.length;i++){let v=vals[i];if(!v){if(i>last&&c.a[i].o)break;v=c.a[i].t==='duration'?'perm':(c.a[i].d!=null?String(c.a[i].d):'')}if(v)parts.push(v)}
 const st=F.querySelector('[data-k="state"]');if(st&&st.value!=='toggle')parts.push(st.value);return {line:parts.join(' ')}}
function prev(){const r=buildLine();document.getElementById('preview').textContent=r.line?'→ '+r.line:''}
function runForm(){const r=buildLine();if(r.err){toast(r.err,true);return}const c=CSEL;if(c.h&&!confirm('ใช้คำสั่ง "'+(TH[c.n]||[c.n])[0]+'" จริงไหม?\n'+r.line))return;
 send(r.line,document.getElementById('fSrv').value,(TH[c.n]||[c.n])[0])}
function askSend(cmd,job){const v=prompt('ข้อความประกาศ'+(job?' ('+srvName(job)+')':''));if(v&&v.trim())send(cmd+' '+v.trim(),job,'ประกาศ')}
function quick(cmd){const i=document.getElementById('qMsg');const v=i.value.trim();if(!v){toast('พิมพ์ข้อความก่อน',true);i.focus();return}send(cmd+' '+v,'',cmd==='alert'?'ประกาศเต็มจอ':'ประกาศ');i.value=''}
function toast(t,bad){const f=document.getElementById('feed');const e=document.createElement('div');e.className='res';e.innerHTML='<span class="'+(bad?'bad':'')+'">'+esc(t)+'</span>';f.prepend(e);setTimeout(()=>e.remove(),3000)}
async function send(line,job,label){const jobs=job?[job]:SERVERS.map(s=>s.job);if(!jobs.length){toast('ไม่มีเซิร์ฟที่เปิดอยู่',true);return}
 const f=document.getElementById('feed');const e=document.createElement('div');e.className='res';e.innerHTML='<span class="x" onclick="this.parentNode.remove()">✕</span><b>'+esc(label||line)+'</b><div class="dim">'+esc(line)+' → '+(job?srvName(job):'ทุกเซิร์ฟ')+'</div><div class="out dim">⏳ กำลังส่ง...</div>';f.prepend(e);
 try{const d=await api('/api/admin/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({line,job})});SENT++;document.getElementById('sCmd').textContent=SENT;poll(d.id,jobs,e,0)}
 catch(err){if(err.message!=='auth')e.querySelector('.out').innerHTML='<span class="bad">⚠️ '+esc(err.message)+'</span>'}}
async function poll(id,jobs,e,n){try{const d=await api('/api/admin/result?id='+encodeURIComponent(id)+'&jobs='+encodeURIComponent(jobs.join(',')));const R=d.results||{};const got=Object.keys(R).length;
 e.querySelector('.out').innerHTML=jobs.map(j=>{const r=R[j];return r?'<div class="'+(r.ok?'ok':'bad')+'">'+(r.ok?'✅ ':'⚠️ ')+srvName(j)+': '+esc(r.msg)+'</div>':'<div>⏳ '+srvName(j)+': รอผล...</div>'}).join('');
 if(got<jobs.length&&n<8)setTimeout(()=>poll(id,jobs,e,n+1),1500);else{if(got<jobs.length)e.querySelector('.out').insertAdjacentHTML('beforeend','<div class="dim">บางเซิร์ฟไม่ตอบ (อาจยังเป็นเวอร์ชันเก่า)</div>');setTimeout(()=>e.remove(),20000)}}catch(err){}}
async function ban(unban){const user=document.getElementById('bUser').value.trim();if(!user){toast('ใส่ชื่อผู้ใช้ก่อน',true);return}
 if(!unban&&!confirm('แบน '+user+' จริงไหม? (แบนจริงของ Roblox)'))return;const m=document.getElementById('bMsg');m.textContent='กำลังส่ง...';
 try{const d=await api('/api/admin/ban',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({user,seconds:+document.getElementById('bDur').value,reason:document.getElementById('bReason').value,unban})});
  m.innerHTML='<span class="ok">✅ '+(unban?'ปลดแบน ':'แบน ')+esc(d.name)+' ('+d.userId+') แล้ว</span>'}catch(e){if(e.message!=='auth')m.innerHTML='<span class="bad">⚠️ '+esc(e.message)+'</span>'}}
async function loadHist(){try{const d=await api('/api/admin/history');const H=d.history||[];document.getElementById('histBox').innerHTML=H.length?H.map(h=>'<div class="cmd" style="cursor:default"><code style="color:var(--tx);font-size:13px">'+esc(h.line)+'</code><span class="dim" style="margin-left:auto">'+ago(h.t)+'ที่แล้ว'+(h.job?' · '+srvName(h.job):' · ทุกเซิร์ฟ')+'</span></div>').join(''):'<div class="empty">ยังไม่มีประวัติ</div>'}catch(e){}}
function boot(){go('home');renderCmds();loadServers();clearInterval(window._iv);window._iv=setInterval(loadServers,20000)}
if(PW)boot();else showLogin();
</script></body></html>
"""
