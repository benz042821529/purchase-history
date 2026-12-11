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
<title>แผงแอดมิน · รวมมิจของtangsan</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#fbeff7;color:#4a3a63;font-family:'Segoe UI',system-ui,sans-serif;padding:22px 14px}
.wrap{max-width:1100px;margin:0 auto}
h1{font-size:22px;font-weight:800}
h2{font-size:15px;font-weight:800;margin-bottom:10px}
.sub{color:#7a6890;font-size:12px;margin:4px 0 16px}
.grid{display:grid;grid-template-columns:1.2fr 1fr;gap:14px}
@media(max-width:860px){.grid{grid-template-columns:1fr}}
.card{background:#fff7fb;border:1.5px solid #f2c9e2;border-radius:16px;padding:14px;margin-bottom:14px}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
input,select,textarea{font:inherit;color:#4a3a63;background:#fff;border:1.5px solid #eedcf2;border-radius:10px;padding:9px 11px}
input:focus,select:focus{outline:none;border-color:#9b5de5}
.cmd{flex:1;min-width:220px;font-size:15px}
.btn{font:inherit;font-weight:700;border:none;border-radius:10px;padding:9px 14px;cursor:pointer;background:#9b5de5;color:#fff}
.btn:disabled{opacity:.5;cursor:default}
.btn.soft{background:#efe2fb;color:#6b3fb0}
.btn.red{background:#ffd6de;color:#b3264a}
.chip{font:inherit;font-size:12px;font-weight:700;border:1.5px solid #eedcf2;background:#fff;color:#6b3fb0;border-radius:999px;padding:6px 11px;cursor:pointer}
.chip:hover{border-color:#9b5de5}
.srv{border:1.5px solid #f2c9e2;border-radius:12px;padding:10px;margin-bottom:10px;background:#fff}
.srvh{display:flex;gap:8px;align-items:center;flex-wrap:wrap;font-size:13px;margin-bottom:8px}
.tag{font-size:11px;font-weight:800;border-radius:999px;padding:2px 8px;background:#efe2fb;color:#6b3fb0}
.tag.g{background:#dff5ea;color:#1f7a4d}.tag.y{background:#fff1d1;color:#8a5a00}
.pl{display:inline-flex;align-items:center;gap:6px;border:1.5px solid #f6e3ef;border-radius:999px;padding:3px 10px 3px 3px;margin:0 6px 6px 0;font-size:13px;cursor:pointer;background:#fffafd}
.pl:hover{border-color:#9b5de5}
.pl img{width:24px;height:24px;border-radius:50%;background:#f6e9f8}
.res{font-size:13px;border-top:1px dashed #f2c9e2;padding:8px 0}
.res:first-child{border-top:none}
.ok{color:#1f7a4d}.bad{color:#b3264a}.dim{color:#9a8aad;font-size:12px}
.help td{padding:4px 8px 4px 0;font-size:13px;vertical-align:top}.help code{background:#efe2fb;border-radius:6px;padding:1px 6px;color:#6b3fb0;white-space:nowrap}
#login{position:fixed;inset:0;background:rgba(251,239,247,.97);display:none;align-items:center;justify-content:center;z-index:9}
#login .card{width:320px;text-align:center}
#toast{position:fixed;left:50%;bottom:20px;transform:translateX(-50%);background:#4a3a63;color:#fff;border-radius:10px;padding:10px 16px;font-size:13px;display:none;z-index:10}
</style></head><body>
<div id="login"><div class="card"><h2>🛡️ แผงแอดมิน</h2><p class="sub">ใส่รหัสผ่านเว็บ (เจ้าของเท่านั้น)</p>
<div class="row" style="justify-content:center"><input id="pw" type="password" placeholder="รหัสผ่าน" onkeydown="if(event.key==='Enter')login()"><button class="btn" onclick="login()">เข้า</button></div>
<p id="lerr" class="bad" style="margin-top:8px;font-size:13px"></p></div></div>
<div id="toast"></div>
<div class="wrap">
<div class="row" style="justify-content:space-between"><div><h1>🛡️ แผงแอดมิน · รวมมิจของtangsan</h1>
<p class="sub">สั่งคำสั่งเข้าแมพได้โดยไม่ต้องเข้าเกม · คำสั่งถึงเซิร์ฟภายใน 1-3 วินาที · ตัวคุณถูกกันไว้ แบน/เตะตัวเองไม่ได้</p></div>
<button class="btn soft" onclick="logout()">ออกจากระบบ</button></div>
<div class="grid"><div>
<div class="card"><h2>⌨️ สั่งคำสั่ง</h2>
<div class="row" style="margin-bottom:8px"><input id="line" class="cmd" placeholder="เช่น announce สวัสดีทุกคน · kick ชื่อคน · spin ชื่อคน" onkeydown="if(event.key==='Enter')run()">
<select id="target"><option value="">ทุกเซิร์ฟ</option></select><button id="runBtn" class="btn" onclick="run()">ส่งคำสั่ง</button></div>
<div class="row" id="quick"></div>
<p class="dim" style="margin-top:8px">กดชื่อคนในรายชื่อเซิร์ฟเพื่อใส่ชื่อในช่องคำสั่ง · คำสั่งที่ต้องใช้ตัวคุณในเกม (bring, goto, fly me) ใช้จากเว็บไม่ได้</p></div>
<div class="card"><h2>📋 ผลลัพธ์</h2><div id="results"><p class="dim">ยังไม่ได้สั่งอะไร</p></div></div>
<div class="card"><h2>🚫 แบนคนที่ไม่อยู่ในเกม (แบนจริงของ Roblox)</h2>
<div class="row"><input id="bUser" placeholder="ชื่อผู้ใช้ หรือ UserId" style="flex:1;min-width:160px">
<select id="bDur"><option value="0">ถาวร</option><option value="3600">1 ชั่วโมง</option><option value="86400">1 วัน</option><option value="604800">7 วัน</option><option value="2592000">30 วัน</option></select></div>
<div class="row" style="margin-top:8px"><input id="bReason" placeholder="เหตุผล (ผู้เล่นจะเห็น)" style="flex:1;min-width:160px">
<button class="btn red" onclick="ban(false)">แบน</button><button class="btn soft" onclick="ban(true)">ปลดแบน</button></div>
<p id="bMsg" class="dim" style="margin-top:8px"></p></div>
</div><div>
<div class="card"><div class="row" style="justify-content:space-between"><h2>🌐 เซิร์ฟที่เปิดอยู่ <span id="sCount" class="dim"></span></h2><button class="chip" onclick="loadServers()">รีเฟรช</button></div>
<div id="servers"><p class="dim">กำลังโหลด...</p></div></div>
<div class="card"><h2>🕘 ประวัติจากเว็บ</h2><div id="hist" class="dim">-</div></div>
<div class="card help"><h2>📖 คำสั่งที่ใช้บ่อย</h2><table>
<tr><td><code>announce ข้อความ</code></td><td>ประกาศแถบข้อความให้ทุกคน</td></tr>
<tr><td><code>alert ข้อความ</code></td><td>ประกาศเต็มจอ</td></tr>
<tr><td><code>countdown 10</code></td><td>นับถอยหลังให้ทุกคนเห็น</td></tr>
<tr><td><code>kick ชื่อ เหตุผล</code></td><td>เตะออกจากเซิร์ฟ</td></tr>
<tr><td><code>mute ชื่อ 10m</code></td><td>ปิดแชท (unmute = เปิด)</td></tr>
<tr><td><code>freeze ชื่อ</code></td><td>แช่แข็ง (thaw = ปล่อย)</td></tr>
<tr><td><code>rejoin ชื่อ</code></td><td>ให้ออกแล้วเข้าเซิร์ฟเดิม</td></tr>
<tr><td><code>spin / fling / rocket / explode ชื่อ</code></td><td>แกล้งเล่น</td></tr>
<tr><td><code>serverlock</code> / <code>serverunlock</code></td><td>ล็อก/ปลดล็อกเซิร์ฟ</td></tr>
<tr><td><code>time 18</code> · <code>day</code> · <code>night</code></td><td>เปลี่ยนเวลาในแมพ</td></tr>
<tr><td><code>shutdown</code></td><td>ปิดเซิร์ฟ (เตะทุกคน)</td></tr>
</table><p class="dim" style="margin-top:6px">ชื่อคนพิมพ์แค่บางส่วนก็ได้ · all = ทุกคน · others = ทุกคนยกเว้นผู้สั่ง</p></div>
</div></div></div>
<script>
let PW=localStorage.getItem('ph_admin_pw')||'';let SERVERS=[];
const QUICK=[['📢 ประกาศ','announce '],['🖥️ เต็มจอ','alert '],['⏱️ นับถอยหลัง','countdown 10'],['👢 เตะ','kick '],['🔇 ปิดแชท','mute '],['🧊 แช่แข็ง','freeze '],['🔄 รีจอย','rejoin '],['🌀 หมุน','spin '],['🚀 จรวด','rocket '],['🔒 ล็อกเซิร์ฟ','serverlock'],['🔓 ปลดล็อก','serverunlock']];
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function toast(t){const e=document.getElementById('toast');e.textContent=t;e.style.display='block';clearTimeout(e._t);e._t=setTimeout(()=>e.style.display='none',2500)}
function showLogin(){document.getElementById('login').style.display='flex'}
async function api(path,opt){opt=opt||{};opt.headers=Object.assign({'X-Password':PW},opt.headers||{});const r=await fetch(path,opt);
 if(r.status===401||r.status===423){showLogin();const d=await r.json().catch(()=>({}));document.getElementById('lerr').textContent=d.message||'';throw new Error('auth')}
 const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.message||('HTTP '+r.status));return d}
async function login(){PW=document.getElementById('pw').value;try{await api('/api/admin/servers');localStorage.setItem('ph_admin_pw',PW);document.getElementById('login').style.display='none';boot()}catch(e){if(e.message!=='auth')document.getElementById('lerr').textContent=e.message}}
function logout(){localStorage.removeItem('ph_admin_pw');PW='';showLogin()}
function ago(t){const s=Math.max(0,Math.floor(Date.now()/1000-t));if(s<60)return s+' วิที่แล้ว';if(s<3600)return Math.floor(s/60)+' นาทีที่แล้ว';return Math.floor(s/3600)+' ชม.ที่แล้ว'}
function insertName(n){const i=document.getElementById('line');let v=i.value;if(!v.trim()){v='kick '} if(!v.endsWith(' '))v+=' ';i.value=v+n+' ';i.focus()}
async function loadServers(){try{const d=await api('/api/admin/servers');SERVERS=d.servers||[];render()}catch(e){if(e.message!=='auth')document.getElementById('servers').innerHTML='<p class="bad">'+esc(e.message)+'</p>'}}
function render(){const box=document.getElementById('servers');const sel=document.getElementById('target');const cur=sel.value;
 let total=0;SERVERS.forEach(s=>total+=s.count||0);document.getElementById('sCount').textContent='· '+SERVERS.length+' เซิร์ฟ · '+total+' คน';
 sel.innerHTML='<option value="">ทุกเซิร์ฟ ('+SERVERS.length+')</option>'+SERVERS.map((s,i)=>'<option value="'+esc(s.job)+'">เซิร์ฟ '+(i+1)+' · '+(s.count||0)+' คน'+(s.studio?' (Studio)':'')+'</option>').join('');
 if([...sel.options].some(o=>o.value===cur))sel.value=cur;
 if(!SERVERS.length){box.innerHTML='<p class="dim">ตอนนี้ไม่มีเซิร์ฟที่เปิดอยู่ (หรือเกมยังไม่ได้ Publish ตัวรับคำสั่ง)</p>';return}
 box.innerHTML=SERVERS.map((s,i)=>'<div class="srv"><div class="srvh"><b>เซิร์ฟ '+(i+1)+'</b><span class="tag g">'+(s.count||0)+'/'+(s.max||'?')+' คน</span>'+(s.studio?'<span class="tag y">Studio</span>':'')+(s.private?'<span class="tag">ส่วนตัว</span>':'')+'<span class="dim">v'+esc(s.ver)+' · เปิดมา '+ago(s.started||0).replace('ที่แล้ว','')+'</span></div>'+
  ((s.players||[]).map(p=>'<span class="pl" onclick="insertName(\''+esc(p.n)+'\')" title="@'+esc(p.n)+'"><img src="https://www.roblox.com/headshot-thumbnail/image?userId='+p.id+'&width=48&height=48&format=png" loading="lazy">'+esc(p.d)+' <span class="dim">@'+esc(p.n)+'</span></span>').join('')||'<span class="dim">ไม่มีคน</span>')+'</div>').join('')}
async function run(){const line=document.getElementById('line').value.trim();if(!line){toast('พิมพ์คำสั่งก่อน');return}
 const job=document.getElementById('target').value;const btn=document.getElementById('runBtn');btn.disabled=true;
 try{const d=await api('/api/admin/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({line,job})});
  document.getElementById('line').value='';const jobs=job?[job]:SERVERS.map(s=>s.job);
  const el=document.createElement('div');el.className='res';el.innerHTML='<b>'+esc(line)+'</b> <span class="dim">→ '+(job?'1 เซิร์ฟ':'ทุกเซิร์ฟ')+' · รอผล...</span><div class="out"></div>';
  const rb=document.getElementById('results');if(rb.querySelector('p.dim'))rb.innerHTML='';rb.prepend(el);poll(d.id,jobs,el,0);loadHist()}
 catch(e){if(e.message!=='auth')toast('ส่งไม่สำเร็จ: '+e.message)}finally{btn.disabled=false}}
async function poll(id,jobs,el,n){if(!jobs.length){el.querySelector('.dim').textContent='→ ไม่มีเซิร์ฟเปิดอยู่';return}
 try{const d=await api('/api/admin/result?id='+encodeURIComponent(id)+'&jobs='+encodeURIComponent(jobs.join(',')));
  const got=Object.keys(d.results||{}).length;const out=el.querySelector('.out');
  out.innerHTML=jobs.map(j=>{const r=(d.results||{})[j];const idx=SERVERS.findIndex(s=>s.job===j);const name='เซิร์ฟ '+(idx>=0?idx+1:'?');
   return r?'<div class="'+(r.ok?'ok':'bad')+'">'+(r.ok?'✅ ':'⚠️ ')+name+': '+esc(r.msg)+'</div>':'<div class="dim">⏳ '+name+': ยังไม่ตอบ</div>'}).join('');
  el.querySelector('.dim').textContent='→ ตอบแล้ว '+got+'/'+jobs.length+' เซิร์ฟ';
  if(got<jobs.length&&n<8)setTimeout(()=>poll(id,jobs,el,n+1),1500)}catch(e){}}
async function ban(unban){const user=document.getElementById('bUser').value.trim();if(!user){toast('ใส่ชื่อผู้ใช้ก่อน');return}
 if(!unban&&!confirm('แบน '+user+' จริงไหม? (แบนจริงของ Roblox)'))return;const m=document.getElementById('bMsg');m.textContent='กำลังส่ง...';
 try{const d=await api('/api/admin/ban',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({user,seconds:+document.getElementById('bDur').value,reason:document.getElementById('bReason').value,unban})});
  m.innerHTML='<span class="ok">✅ '+(unban?'ปลดแบน ':'แบน ')+esc(d.name)+' ('+d.userId+') แล้ว</span>';loadHist()}catch(e){if(e.message!=='auth')m.innerHTML='<span class="bad">⚠️ '+esc(e.message)+'</span>'}}
async function loadHist(){try{const d=await api('/api/admin/history');document.getElementById('hist').innerHTML=(d.history||[]).slice(0,15).map(h=>'<div class="res"><code style="background:#efe2fb;border-radius:6px;padding:1px 6px">'+esc(h.line)+'</code> <span class="dim">'+ago(h.t)+(h.job?' · 1 เซิร์ฟ':'')+'</span></div>').join('')||'-'}catch(e){}}
function boot(){document.getElementById('quick').innerHTML=QUICK.map(q=>'<button class="chip" onclick="document.getElementById(\'line\').value=\''+q[1]+'\';document.getElementById(\'line\').focus()">'+q[0]+'</button>').join('');loadServers();loadHist();clearInterval(window._iv);window._iv=setInterval(loadServers,20000)}
if(PW){boot()}else{showLogin()}
</script></body></html>"""
