# joins.py (2026-12-09) — หน้าเว็บ "คนในเซิร์ฟตอนนี้ + ประวัติคนเข้า" ของแมพ รวมมิจของtangsan
# อ่านข้อมูลชุดเดียวกับหน้าต่างประวัติคนเข้าในแมพ (ServerScriptService.JoinLogServer) — ไม่ต้องแก้อะไรในเกม
#   • ประวัติ 7 วัน  : DataStore  JoinLog_v1      คีย์ d_YYYYMMDD (เวลาไทย) → { sid: {u,n,d,t,l,j,k,po,pn,c,f} }
#   • คนในเซิร์ฟตอนนี้: MemoryStore JoinLogLive_v1  คีย์ JobId → {j,k,po,pn,st,up,p=[{u,n,d,t}]} (เซิร์ฟส่งทุก 15 วิ หมดอายุ 2 นาที)
# เข้าได้ 2 ทาง: /joins/<VIEW_TOKEN> (ลิงก์ลับเดียวกับหน้าค่าคอม ไม่ต้องใส่รหัส) หรือ /joins + รหัสเว็บ
import json, time, threading, urllib.request, urllib.parse, urllib.error
from concurrent.futures import ThreadPoolExecutor

LOG_DS    = "JoinLog_v1"
LIVE_MAP  = "JoinLogLive_v1"
KEEP_DAYS = 7
TZ        = 7 * 3600
HIST_TTL  = 20   # วิ
LIVE_TTL  = 8

_cfg = {"key": "", "universe": "", "owner": 0}
_cache = {}
_lock = threading.Lock()


def setup(api_key, universe_id, owner_id):
    _cfg["key"] = api_key or ""
    _cfg["universe"] = str(universe_id or "")
    _cfg["owner"] = int(owner_id or 0)


class OCError(Exception):
    def __init__(self, code, what):
        super().__init__(f"HTTP {code} ({what})")
        self.code = code
        self.what = what


def _cget(k, ttl):
    with _lock:
        e = _cache.get(k)
        if e and time.time() - e[0] < ttl:
            return e[1]
    return None


def _cset(k, v):
    with _lock:
        _cache[k] = (time.time(), v)


def _get(url, what, allow404=True):
    last = None
    for attempt in range(3):
        if attempt:
            time.sleep(0.6 * attempt)
        req = urllib.request.Request(url, headers={"x-api-key": _cfg["key"]})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read().decode() or "null")
        except urllib.error.HTTPError as e:
            if e.code == 404 and allow404:
                return None
            if e.code in (429, 500, 502, 503, 504):
                last = OCError(e.code, what)
                continue
            try:
                body = e.read().decode()[:300]
            except Exception:
                body = ""
            print(f"[joins] {what} HTTP {e.code} {body}")
            raise OCError(e.code, what)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = OCError(0, what)
            print(f"[joins] {what} {e}")
            continue
    raise last


def _day_key(t):
    return "d_" + time.strftime("%Y%m%d", time.gmtime(t + TZ))


def _read_day(key):
    url = (f"https://apis.roblox.com/datastores/v1/universes/{_cfg['universe']}/standard-datastores/datastore/entries/entry?"
           + urllib.parse.urlencode({"datastoreName": LOG_DS, "entryKey": key}))
    return _get(url, "datastore")


def history():
    hit = _cget("hist", HIST_TTL)
    if hit is not None:
        return hit
    now = int(time.time())
    keys = [_day_key(now - i * 86400) for i in range(KEEP_DAYS)]
    errs = []
    days = {}
    with ThreadPoolExecutor(max_workers=KEEP_DAYS) as ex:
        futs = {k: ex.submit(_read_day, k) for k in keys}
        for k, f in futs.items():
            try:
                days[k] = f.result()
            except OCError as e:
                errs.append(e)
    if errs and len(errs) == len(keys):
        raise errs[0]
    cutoff = now - KEEP_DAYS * 86400
    out = []
    for data in days.values():
        if not isinstance(data, dict):
            continue
        for sid, e in data.items():
            if not isinstance(e, dict):
                continue
            t = e.get("t")
            if not isinstance(t, (int, float)) or t < cutoff:
                continue
            if e.get("k") == "studio" or e.get("u") == _cfg["owner"]:
                continue
            out.append({"sid": sid, "u": e.get("u"), "n": e.get("n"), "d": e.get("d"), "t": t, "l": e.get("l"),
                        "j": e.get("j"), "k": e.get("k"), "po": e.get("po"), "pn": e.get("pn"),
                        "c": e.get("c"), "f": e.get("f")})
    out.sort(key=lambda x: x["t"], reverse=True)
    out = out[:5000]
    _cset("hist", out)
    return out


def live():
    hit = _cget("live", LIVE_TTL)
    if hit is not None:
        return hit
    base = (f"https://apis.roblox.com/cloud/v2/universes/{_cfg['universe']}"
            f"/memory-store/sorted-maps/{LIVE_MAP}/items")
    servers, token = [], ""
    for _ in range(5):
        q = {"maxPageSize": 100}
        if token:
            q["pageToken"] = token
        d = _get(base + "?" + urllib.parse.urlencode(q), "memorystore", allow404=False) or {}
        # (2026-12-09) Roblox ตอบเป็น "items" (เอกสารเขียนว่า memoryStoreSortedMapItems) — รับได้ทั้งสองแบบ
        for it in (d.get("items") or d.get("memoryStoreSortedMapItems") or []):
            v = it.get("value")
            if isinstance(v, str):
                try:
                    v = json.loads(v)
                except Exception:
                    v = None
            if not isinstance(v, dict):
                continue
            ps = v.get("p")
            if isinstance(ps, dict):
                ps = list(ps.values())
            if not isinstance(ps, list) or not ps or v.get("k") == "studio":
                continue
            ps = [p for p in ps if isinstance(p, dict)]  # (2026-12-09) คนในเซิร์ฟตอนนี้นับเจ้าของด้วย (ประวัติยังไม่นับ)
            if not ps:
                continue
            servers.append({"j": v.get("j"), "k": v.get("k"), "po": v.get("po"), "pn": v.get("pn"),
                            "st": v.get("st"), "up": v.get("up"), "p": ps})
        token = d.get("nextPageToken") or ""
        if not token:
            break
    servers.sort(key=lambda s: len(s["p"]), reverse=True)
    _cset("live", servers)
    return servers


def diag():
    """(2026-12-09) ดูคำตอบดิบจาก Roblox ไว้หาสาเหตุ (ไม่มีข้อมูลลับ)"""
    out = {}
    url = (f"https://apis.roblox.com/cloud/v2/universes/{_cfg['universe']}"
           f"/memory-store/sorted-maps/{LIVE_MAP}/items?maxPageSize=100")
    req = urllib.request.Request(url, headers={"x-api-key": _cfg["key"]})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            out["live"] = {"status": r.status, "body": r.read().decode()[:3000]}
    except urllib.error.HTTPError as e:
        out["live"] = {"status": e.code, "body": e.read().decode()[:600]}
    except Exception as e:
        out["live"] = {"status": None, "error": str(e)}
    try:
        k = _day_key(int(time.time()))
        d = _read_day(k)
        out["history"] = {"key": k, "rows": len(d) if isinstance(d, dict) else None}
    except Exception as e:
        out["history"] = {"error": str(e)}
    return out


_PERM_HELP = {
    "datastore": "API Key ยังไม่มีสิทธิ์อ่าน DataStore ประวัติคนเข้า (JoinLog_v1)",
    "memorystore": "API Key ยังไม่มีสิทธิ์อ่าน MemoryStore คนในเซิร์ฟ (JoinLogLive_v1)",
}


def payload(mode):
    """→ dict สำหรับ /api/joins ; error แต่ละส่วนแยกกัน (ส่วนไหนอ่านได้ก็แสดงไปก่อน)"""
    out = {"now": int(time.time())}
    if mode in ("both", "live"):
        try:
            out["servers"] = live()
        except OCError as e:
            out["liveError"] = _PERM_HELP[e.what] if e.code in (401, 403) else f"อ่านคนในเซิร์ฟไม่สำเร็จ ({e})"
    if mode in ("both", "history"):
        try:
            out["list"] = history()
        except OCError as e:
            out["histError"] = _PERM_HELP[e.what] if e.code in (401, 403) else f"อ่านประวัติไม่สำเร็จ ({e})"
    return out


JOINS_HTML = r"""<!DOCTYPE html>
<html lang="th"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>คนในเซิร์ฟ & ประวัติคนเข้า</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#f0f2f7;color:#1a1a2e;font-family:'Segoe UI',sans-serif;padding:24px 14px}
.wrap{max-width:1100px;margin:0 auto}
h1{font-size:22px;font-weight:700;margin-bottom:4px}
.sub{color:#888;font-size:12px;margin-bottom:18px}
.top{display:flex;align-items:flex-start;justify-content:space-between;gap:10px;flex-wrap:wrap}
.qbtn{padding:8px 14px;background:#f7f8fc;border:1.5px solid #e4e6ef;border-radius:9px;color:#888;font-size:12px;cursor:pointer;font-weight:600}
.qbtn.active{background:#4f8ef7;border-color:#4f8ef7;color:#fff}
.stats{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:16px}
.stat{flex:1;min-width:130px;background:#fff;border:1px solid #e4e6ef;border-radius:12px;padding:12px;text-align:center;box-shadow:0 1px 3px rgba(0,0,0,.04)}
.stat .val{font-size:22px;font-weight:700;color:#4f8ef7}
.stat .lbl{font-size:11px;color:#aaa;margin-top:3px;font-weight:600}
.tabs{display:flex;gap:8px;margin-bottom:14px}
.tab{padding:10px 18px;border-radius:10px;border:1.5px solid #e4e6ef;background:#fff;font-weight:700;font-size:14px;cursor:pointer;color:#666}
.tab.active{background:#1a1a2e;color:#fff;border-color:#1a1a2e}
.card{background:#fff;border:1px solid #e4e6ef;border-radius:14px;padding:14px;margin-bottom:12px;box-shadow:0 1px 4px rgba(0,0,0,.05)}
.srvHead{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px;font-size:13px}
.badge{padding:2px 9px;border-radius:20px;font-size:11px;font-weight:700}
.b-public{background:#e8f1ff;color:#2f6fd6}
.b-private{background:#fdeaf3;color:#c2185b}
.b-reserved{background:#f1ecfb;color:#6b4fa3}
.b-first{background:#fff4d6;color:#b7791f}
.b-live{background:#e3f8ec;color:#1f9d55}
.grp{display:inline-block;margin-left:6px;padding:1px 7px;border-radius:999px;font-size:10px;font-weight:700;vertical-align:middle}
.grp.in{background:#e3f6ec;color:#1e9e5a}
.grp.out{background:#fdeaea;color:#d04545}
.muted{color:#aaa;font-size:12px}
.prow{display:flex;align-items:center;gap:12px;padding:8px 6px;border-top:1px solid #f0f2f7}
.prow:first-of-type{border-top:none}
.av{width:40px;height:40px;border-radius:50%;background:#eef0f6;flex:none;object-fit:cover}
.pinfo{flex:1;min-width:0}
.pname{font-weight:700;font-size:14px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.puser{color:#aaa;font-size:11px;margin-top:2px}
.pmeta{font-size:12px;color:#555;text-align:right;white-space:nowrap}
.acts{display:flex;gap:6px;flex:none}
.rbtn2{padding:4px 10px;border-radius:7px;font-size:11px;font-weight:700;cursor:pointer;border:1.5px solid #e4e6ef;background:#f7f8fc;color:#555;white-space:nowrap;text-decoration:none}
.rbtn2:hover{border-color:#4f8ef7;color:#4f8ef7}
.rbtn2.ok{border-color:#22a06b;color:#22a06b;background:#eafaf1}
.filters{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:12px}
.filters input{flex:1;min-width:200px;padding:9px 13px;background:#fff;border:1.5px solid #e4e6ef;border-radius:9px;font-size:14px;outline:none}
.filters input:focus{border-color:#4f8ef7}
.dayHead{font-weight:700;font-size:13px;color:#6b4fa3;margin:14px 4px 6px}
.empty{text-align:center;color:#aaa;padding:30px;font-size:14px}
.err{background:#fff2f2;border:1px solid #f5c2c2;color:#c0392b;border-radius:10px;padding:12px;font-size:13px;margin-bottom:12px;line-height:1.6}
#login{position:fixed;inset:0;background:rgba(240,242,247,.97);display:none;align-items:center;justify-content:center;z-index:9}
.lbox{background:#fff;border-radius:14px;padding:26px;width:320px;box-shadow:0 4px 20px rgba(0,0,0,.1)}
.lbox input{width:100%;padding:10px 13px;border:1.5px solid #e4e6ef;border-radius:9px;margin:12px 0;font-size:14px}
.lbox button{width:100%;padding:10px;background:#4f8ef7;color:#fff;border:none;border-radius:9px;font-weight:700;cursor:pointer}
@media(max-width:640px){.prow{flex-wrap:wrap}.pmeta{text-align:left;width:100%;padding-left:52px}.acts{padding-left:52px}}
</style></head><body>
<div id="login"><div class="lbox"><b>🔒 เฉพาะเจ้าของแมพ</b><div class="muted" style="margin-top:4px">ใส่รหัสเว็บ (รหัสเดียวกับหน้าค้นหาประวัติการซื้อ)</div>
<input type="password" id="pw" placeholder="รหัสผ่าน" onkeydown="if(event.key==='Enter')login()"><button onclick="login()">เข้าสู่ระบบ</button>
<div id="lerr" style="color:#c0392b;font-size:12px;margin-top:8px"></div></div></div>
<div class="wrap">
<div class="top"><div><h1>👥 คนในเซิร์ฟ & ประวัติคนเข้า</h1>
<div class="sub">แมพ รวมมิจของtangsan · รวมเซิร์ฟส่วนตัว · ประวัติไม่นับตัวคุณเอง · เก็บย้อนหลัง 7 วัน · อัปเดตเองทุก 15 วิ <span id="upd"></span></div></div>
<div style="display:flex;gap:8px"><button class="qbtn" onclick="load(true)">🔄 โหลดใหม่</button></div></div>
<div class="stats">
<div class="stat"><div class="val" id="sOnline">-</div><div class="lbl">ออนไลน์ตอนนี้</div></div>
<div class="stat"><div class="val" id="sServers">-</div><div class="lbl">เซิร์ฟที่มีคน</div></div>
<div class="stat"><div class="val" id="sToday">-</div><div class="lbl">คนเข้าวันนี้ (ไม่ซ้ำ)</div></div>
<div class="stat"><div class="val" id="sNew" style="color:#b7791f">-</div><div class="lbl">มาครั้งแรกวันนี้</div></div>
<div class="stat"><div class="val" id="sWeek" style="color:#6b4fa3">-</div><div class="lbl">คนเข้า 7 วัน (ไม่ซ้ำ)</div></div>
</div>
<div class="tabs"><button class="tab active" id="tLive" onclick="setTab('live')">🟢 อยู่ในเซิร์ฟตอนนี้</button><button class="tab" id="tHist" onclick="setTab('hist')">🕘 ประวัติคนเข้า</button></div>
<div id="vLive"><div class="card empty">⏳ กำลังโหลด...</div></div>
<div id="vHist" style="display:none">
<div class="filters"><input id="q" placeholder="ค้นหาชื่อ / username / User ID..." oninput="renderHist()">
<button class="qbtn rng active" onclick="setRange(0,this)">ทั้งหมด</button><button class="qbtn rng" onclick="setRange(1,this)">วันนี้</button><button class="qbtn rng" onclick="setRange(2,this)">เมื่อวาน</button>
<button class="qbtn kf active" onclick="setKind('',this)">ทุกเซิร์ฟ</button><button class="qbtn kf" onclick="setKind('private',this)">เซิร์ฟส่วนตัว</button><button class="qbtn kf" onclick="setKind('first',this)">มาครั้งแรก</button></div>
<div id="histBody"><div class="card empty">⏳ กำลังโหลด...</div></div></div>
</div>
<script>
const BLANK='data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw=='
const TOKEN='__VIEW_TOKEN__'.startsWith('__')?'':'__VIEW_TOKEN__' // (2026-12-09) เปิดจากลิงก์ลับ /joins/<token> = ไม่ต้องใส่รหัส
let PW=localStorage.getItem('ph_joins_pw')||''
let D={servers:[],list:[],now:0},TAB='live',RANGE=0,KIND='',AV={},avPending=new Set(),GRP={},grpPending=new Set()
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
const pad=n=>String(n).padStart(2,'0')
function thDay(ts){const d=new Date(ts*1000);return d.toLocaleDateString('th-TH',{weekday:'short',day:'numeric',month:'short',year:'numeric'})}
function hm(ts){const d=new Date(ts*1000);return pad(d.getHours())+':'+pad(d.getMinutes())}
function dur(s){if(s<0)s=0;s=Math.floor(s);if(s<60)return s+' วิ';const m=Math.floor(s/60);if(m<60)return m+' นาที';const h=Math.floor(m/60);return h+' ชม. '+(m%60)+' นาที'}
function dayStart(off){const d=new Date();d.setHours(0,0,0,0);d.setDate(d.getDate()-off);return d.getTime()/1000}
function kindBadge(k,pn){if(k==='private')return '<span class="badge b-private">เซิร์ฟส่วนตัว'+(pn?' · ของ @'+esc(pn):'')+'</span>';if(k==='reserved')return '<span class="badge b-reserved">เซิร์ฟพิเศษ</span>';return '<span class="badge b-public">เซิร์ฟปกติ</span>'}
function copyName(txt,btn){const done=()=>{const o=btn.textContent;btn.textContent='✓ คัดลอกแล้ว';btn.classList.add('ok');setTimeout(()=>{btn.textContent=o;btn.classList.remove('ok')},1500)}
 const fb=()=>{const t=document.createElement('textarea');t.value=txt;t.style.position='fixed';t.style.opacity='0';document.body.appendChild(t);t.select();try{document.execCommand('copy')}catch(e){}t.remove();done()}
 if(navigator.clipboard&&window.isSecureContext)navigator.clipboard.writeText(txt).then(done,fb);else fb()}
function acts(u,n){return `<div class="acts"><button class="rbtn2" onclick="copyName('${esc(n||u)}',this)">📋 คัดลอก username</button><a class="rbtn2" href="https://www.roblox.com/users/${u}/profile" target="_blank" rel="noopener">👤 โปรไฟล์</a></div>`}
// (2026-12-09) ป้ายเข้ากลุ่ม TangsanSoulland แล้วหรือยัง (เหมือนหน้าค่าคอม)
function grpTag(u){const g=GRP[u];return `<span class="grpTag" data-u="${u}">${g===true?'<span class="grp in" title="อยู่ในกลุ่ม TangsanSoulland แล้ว">เข้ากลุ่มแล้ว</span>':(g===false?'<span class="grp out" title="ยังไม่ได้เข้ากลุ่ม TangsanSoulland">ยังไม่เข้ากลุ่ม</span>':'')}</span>`}
function avImg(u){return `<img class="av" data-u="${u}" src="${AV[u]||BLANK}">`}
function onlineSet(){const s=new Map();(D.servers||[]).forEach(v=>(v.p||[]).forEach(p=>s.set(p.u+'|'+v.j,1)));return s}

async function api(path){const r=await fetch(path,{headers:TOKEN?{'X-View-Token':TOKEN}:{'X-Password':PW}});if(r.status===401){showLogin();throw new Error('401')}return r.json()}
function showLogin(){document.getElementById('login').style.display='flex';setTimeout(()=>document.getElementById('pw').focus(),50)}
async function login(){PW=document.getElementById('pw').value;const r=await fetch('/api/auth',{headers:{'X-Password':PW}});
 if(r.ok){localStorage.setItem('ph_joins_pw',PW);document.getElementById('login').style.display='none';load(true)}else document.getElementById('lerr').textContent='รหัสผ่านไม่ถูกต้อง'}
function logout(){localStorage.removeItem('ph_joins_pw');PW='';if(!TOKEN)showLogin()}
function setTab(t){TAB=t;document.getElementById('tLive').classList.toggle('active',t==='live');document.getElementById('tHist').classList.toggle('active',t==='hist');
 document.getElementById('vLive').style.display=t==='live'?'':'none';document.getElementById('vHist').style.display=t==='hist'?'':'none'}
function setRange(r,b){RANGE=r;document.querySelectorAll('.rng').forEach(x=>x.classList.remove('active'));b.classList.add('active');renderHist()}
function setKind(k,b){KIND=k;document.querySelectorAll('.kf').forEach(x=>x.classList.remove('active'));b.classList.add('active');renderHist()}

let loading=false
async function load(){if(!PW&&!TOKEN){showLogin();return}if(loading)return;loading=true
 try{const d=await api('/api/joins?mode=both');D=d;render()}catch(e){if(e.message!=='401')document.getElementById('vLive').innerHTML='<div class="err">โหลดไม่สำเร็จ: '+esc(e.message)+'</div>'}
 finally{loading=false}}
function render(){
 const sv=D.servers||[],list=D.list||[]
 const online=sv.reduce((a,s)=>a+(s.p||[]).length,0)
 document.getElementById('sOnline').textContent=D.liveError?'-':online
 document.getElementById('sServers').textContent=D.liveError?'-':sv.length
 const t0=dayStart(0),today=list.filter(e=>e.t>=t0)
 document.getElementById('sToday').textContent=D.histError?'-':new Set(today.map(e=>e.u)).size
 document.getElementById('sNew').textContent=D.histError?'-':new Set(today.filter(e=>e.f).map(e=>e.u)).size
 document.getElementById('sWeek').textContent=D.histError?'-':new Set(list.map(e=>e.u)).size
 document.getElementById('upd').textContent='· ล่าสุด '+hm(D.now||Date.now()/1000)
 renderLive();renderHist()}
function renderLive(){
 const el=document.getElementById('vLive')
 if(D.liveError){el.innerHTML='<div class="err">⚠️ '+esc(D.liveError)+'</div>';return}
 const sv=D.servers||[],now=D.now
 if(!sv.length){el.innerHTML='<div class="card empty">ตอนนี้ยังไม่มีใครอยู่ในเซิร์ฟ</div>';return}
 el.innerHTML=sv.map((s,i)=>`<div class="card"><div class="srvHead"><b>เซิร์ฟ ${i+1}</b>${kindBadge(s.k,s.pn)}<span class="badge b-live">${s.p.length} คน</span>
  <span class="muted">${s.st?'เปิดมา '+dur(now-s.st):''}${s.up?' · อัปเดต '+dur(now-s.up)+'ที่แล้ว':''}</span></div>
  ${s.p.slice().sort((a,b)=>a.t-b.t).map(p=>`<div class="prow">${avImg(p.u)}<div class="pinfo"><div class="pname">${esc(p.d||p.n)}${grpTag(p.u)}</div><div class="puser">@${esc(p.n)} · ID ${p.u}</div></div>
   <div class="pmeta">เข้ามา ${hm(p.t)}<div class="muted">อยู่มา ${dur(now-p.t)}</div></div>${acts(p.u,p.n)}</div>`).join('')}</div>`).join('')
 fetchAv(sv.flatMap(s=>s.p.map(p=>p.u)));fetchGrp(sv.flatMap(s=>s.p.map(p=>p.u)))}
function renderHist(){
 const el=document.getElementById('histBody')
 if(D.histError){el.innerHTML='<div class="err">⚠️ '+esc(D.histError)+'</div>';return}
 const q=document.getElementById('q').value.trim().toLowerCase(),on=onlineSet()
 let list=(D.list||[]).slice()
 if(RANGE===1)list=list.filter(e=>e.t>=dayStart(0))
 if(RANGE===2)list=list.filter(e=>e.t>=dayStart(1)&&e.t<dayStart(0))
 if(KIND==='private')list=list.filter(e=>e.k==='private')
 if(KIND==='first')list=list.filter(e=>e.f)
 if(q)list=list.filter(e=>(String(e.n||'')+' '+String(e.d||'')+' '+e.u).toLowerCase().includes(q))
 if(!list.length){el.innerHTML='<div class="card empty">ไม่พบรายการ</div>';return}
 const shown=list.slice(0,600);let html='',lastDay='',open=false
 for(const e of shown){const day=thDay(e.t)
  if(day!==lastDay){if(open)html+='</div>';html+=`<div class="dayHead">📅 ${day}</div><div class="card">`;open=true;lastDay=day}
  const still=!e.l&&on.has(e.u+'|'+e.j)
  const out=e.l?'ออก '+hm(e.l)+' · อยู่ '+dur(e.l-e.t):(still?'<span class="badge b-live">ยังอยู่ในเซิร์ฟ</span>':'<span class="muted">ไม่ทราบเวลาออก</span>')
  html+=`<div class="prow">${avImg(e.u)}<div class="pinfo"><div class="pname">${esc(e.d||e.n)}${grpTag(e.u)} ${e.f?'<span class="badge b-first">✨ ครั้งแรก</span>':''}</div>
   <div class="puser">@${esc(e.n)} · ID ${e.u}${e.c?' · เข้ามาแล้ว '+e.c+' ครั้ง':''} · ${kindBadge(e.k,e.pn)}</div></div>
   <div class="pmeta">เข้า ${hm(e.t)}<div class="muted">${out}</div></div>${acts(e.u,e.n)}</div>`}
 if(open)html+='</div>'
 if(list.length>shown.length)html+=`<div class="muted" style="text-align:center;margin:10px">แสดง ${shown.length} จาก ${list.length} รายการ — พิมพ์ค้นหาเพื่อหาคนที่ต้องการ</div>`
 el.innerHTML=html
 fetchAv(shown.map(e=>e.u));fetchGrp(shown.map(e=>e.u))}
async function fetchAv(ids){
 const need=[...new Set(ids)].filter(u=>!AV[u]&&!avPending.has(u))
 for(let i=0;i<need.length;i+=100){const c=need.slice(i,i+100);c.forEach(u=>avPending.add(u))
  try{const d=await api('/api/joins/avatars?ids='+c.join(','));Object.assign(AV,d||{})
   document.querySelectorAll('img.av').forEach(im=>{const u=im.dataset.u;if(AV[u]&&im.src!==AV[u])im.src=AV[u]})}catch(e){}
  c.forEach(u=>avPending.delete(u))}}
async function fetchGrp(ids){
 const need=[...new Set(ids)].filter(u=>GRP[u]===undefined&&!grpPending.has(u))
 for(let i=0;i<need.length;i+=50){const c=need.slice(i,i+50);c.forEach(u=>grpPending.add(u))
  try{const d=await api('/api/joins/groups?ids='+c.join(','));Object.assign(GRP,d||{})
   document.querySelectorAll('.grpTag').forEach(el=>{const u=el.dataset.u;if(GRP[u]!==undefined)el.outerHTML=grpTag(u)})}catch(e){}
  c.forEach(u=>grpPending.delete(u))}}
load()
setInterval(()=>{if(!document.hidden)load()},15000) // โหลดเองทุก 15 วิ (เซิร์ฟในเกมส่งข้อมูลทุก 15 วิ)
document.addEventListener('visibilitychange',()=>{if(!document.hidden)load()})
</script></body></html>
"""
