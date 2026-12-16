# members.py (2026-12-16) — หน้า "สมาชิกกลุ่ม" (/members/<VIEW_TOKEN> + รหัสเว็บ)
# รายชื่อทุกคนในกลุ่ม TangsanSoulland + วันที่เข้ากลุ่มจริงจาก Roblox (Open Cloud: GET /cloud/v2/groups/{id}/memberships → createTime)
# ไม่ต้องรอให้ซื้อของ / เข้าแมพก่อน · อ่านอย่างเดียว ไม่แก้อะไรในกลุ่ม
# ต้องใช้ API key ที่มีสิทธิ์ Groups → read (group:read) ของกลุ่มนี้ — ไม่มีสิทธิ์ หน้าเว็บจะบอกวิธีเพิ่ม
import json, time, threading, datetime, urllib.request, urllib.parse, urllib.error

_cfg = {"keys": [], "group": 0}
_lock = threading.Lock()
_cache = {"t": 0, "data": None}
TTL = 10 * 60


def setup(keys, group_id):
    seen = []
    for k in keys:
        k = (k or "").strip()
        if k and k not in seen:
            seen.append(k)
    _cfg["keys"] = seen
    _cfg["group"] = int(group_id)


class NoPermission(Exception):
    pass


def _get(url, key):
    req = urllib.request.Request(url, headers={"x-api-key": key})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def _parse_time(s):
    # "2023-01-30T18:59:55.563Z" → epoch
    if not s:
        return 0
    try:
        s = s.rstrip("Z")
        if "." in s:
            base, frac = s.split(".", 1)
            s = base + "." + frac[:6]
            fmt = "%Y-%m-%dT%H:%M:%S.%f"
        else:
            fmt = "%Y-%m-%dT%H:%M:%S"
        return int(datetime.datetime.strptime(s, fmt).replace(tzinfo=datetime.timezone.utc).timestamp())
    except Exception:
        return 0


def _fetch_with(key):
    gid = _cfg["group"]
    base = f"https://apis.roblox.com/cloud/v2/groups/{gid}"
    # ชื่อตำแหน่ง (role)
    roles = {}
    tok = ""
    for _ in range(20):
        d = _get(base + "/roles?maxPageSize=20" + (("&pageToken=" + urllib.parse.quote(tok)) if tok else ""), key)
        for r in d.get("groupRoles", []):
            roles[r.get("path", "")] = {"name": r.get("displayName", ""), "rank": r.get("rank", 0)}
        tok = d.get("nextPageToken") or ""
        if not tok:
            break
    members = []
    tok = ""
    for _ in range(2000):  # สูงสุด ~200,000 คน
        d = _get(base + "/memberships?maxPageSize=100" + (("&pageToken=" + urllib.parse.quote(tok)) if tok else ""), key)
        for m in d.get("groupMemberships", []):
            uid = str(m.get("user", "")).split("/")[-1]
            if not uid.isdigit():
                continue
            role = roles.get(m.get("role", ""), {})
            members.append({"uid": int(uid), "joinAt": _parse_time(m.get("createTime")),
                            "role": role.get("name", ""), "rank": role.get("rank", 0)})
        tok = d.get("nextPageToken") or ""
        if not tok:
            break
    return members


def list_members(force=False):
    with _lock:
        if not force and _cache["data"] is not None and time.time() - _cache["t"] < TTL:
            return _cache["data"]
    if not _cfg["keys"]:
        raise NoPermission("ยังไม่มี API key บน Render")
    last = None
    for key in _cfg["keys"]:
        try:
            members = _fetch_with(key)
            data = {"members": members, "updated": int(time.time())}
            with _lock:
                _cache["t"], _cache["data"] = time.time(), data
            return data
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (401, 403):
                continue  # key นี้ไม่มีสิทธิ์กลุ่ม → ลองอีกอัน
            raise
    if isinstance(last, urllib.error.HTTPError) and last.code in (401, 403):
        raise NoPermission("API key ไม่มีสิทธิ์อ่านกลุ่ม")
    raise last or Exception("โหลดไม่สำเร็จ")


MEMBERS_HTML = r"""<!DOCTYPE html>
<html lang="th"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>สมาชิกกลุ่ม</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#f0f2f7;color:#1a1a2e;font-family:'Segoe UI',sans-serif;padding:24px 14px}
.wrap{max-width:1000px;margin:0 auto}
h1{font-size:22px;font-weight:800}
.sub{color:#888;font-size:12px;margin:4px 0 18px}
a.back{float:right;padding:8px 14px;background:#fff;border:1.5px solid #e4e6ef;border-radius:9px;color:#4f8ef7;font-size:13px;font-weight:700;text-decoration:none}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;margin-bottom:14px}
.card{background:#fff;border-radius:14px;padding:14px 16px;border:2px solid transparent;cursor:pointer}
.card.on{border-color:#4f8ef7}
.card .v{font-size:24px;font-weight:800}.card .l{font-size:12px;color:#777;margin-top:2px}
.card.g .v{color:#1e9e5a}.card.o .v{color:#c77700}.card.b .v{color:#4f8ef7}
.bar{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}
.bar input,.bar select{padding:9px 12px;border:1.5px solid #e4e6ef;border-radius:10px;font-size:14px;background:#fff}
.bar input{flex:1;min-width:200px}
.box{background:#fff;border-radius:14px;padding:6px 10px}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;color:#888;font-weight:600;font-size:12px;padding:8px;border-bottom:1px solid #eee;cursor:pointer;white-space:nowrap}
td{padding:8px;border-bottom:1px solid #f3f3f6;vertical-align:middle}
.who{display:flex;align-items:center;gap:8px}.who img{width:30px;height:30px;border-radius:50%;background:#eee}
.who small{display:block;color:#999;font-size:11px}
.num{font-weight:800;white-space:nowrap}
.chip{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11px;font-weight:700}
.chip.g{background:#e3f6ec;color:#1e9e5a}.chip.o{background:#fff4e0;color:#c77700}
.status{font-size:13px;color:#888;min-height:18px;margin-bottom:10px}.status.err{color:#ef4444}
.help{background:#fff8e6;border:1.5px solid #f6d2a2;border-radius:12px;padding:12px 14px;font-size:13px;line-height:1.7;margin-bottom:14px;display:none}
.more{display:block;margin:12px auto;padding:9px 18px;border:1.5px solid #e4e6ef;background:#fff;border-radius:10px;font-weight:700;color:#4f8ef7;cursor:pointer}
</style></head><body><div class="wrap">
<a class="back" href="#" id="backLink">← หน้าค่าคอม</a>
<h1>👥 สมาชิกกลุ่ม</h1>
<div class="sub">ทุกคนในกลุ่ม TangsanSoulland · วันที่เข้ากลุ่มจาก Roblox โดยตรง (ไม่ต้องซื้อของหรือเข้าแมพก่อน) · ครบ __WAIT__ วัน = ได้รับค่าคอม</div>
<div class="help" id="help"></div>
<div class="status" id="status">กำลังโหลด...</div>
<div class="cards" id="cards"></div>
<div class="bar">
  <input id="q" placeholder="🔍 ค้นหาชื่อ / @username / ID" oninput="render()">
  <select id="sort" onchange="render()">
    <option value="new">เข้าล่าสุดก่อน</option>
    <option value="old">เข้านานสุดก่อน</option>
    <option value="name">ชื่อ A-Z</option>
  </select>
</div>
<div class="box"><table><thead><tr><th>ผู้เล่น</th><th>ตำแหน่ง</th><th>เข้ากลุ่มเมื่อ</th><th>อยู่มาแล้ว</th><th>สถานะ</th></tr></thead><tbody id="rows"></tbody></table>
<button class="more" id="more" onclick="SHOW+=200;render()" style="display:none">ดูเพิ่ม</button></div>
</div>
<script>
const TOKEN='__VIEW_TOKEN__', WAIT=__WAIT__
document.getElementById('backLink').href='/commission/'+encodeURIComponent(TOKEN)
const q=(p)=>p+(p.includes('?')?'&':'?')+'token='+encodeURIComponent(TOKEN)
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
let M=[],FILTER='all',SHOW=200,AV={},NM={},loadingAv=new Set()
const now=()=>Date.now()/1000
const days=m=>m.joinAt?Math.floor((now()-m.joinAt)/86400):null
function fmt(t){if(!t)return '-';const d=new Date(t*1000),p=n=>String(n).padStart(2,'0');return p(d.getDate())+'/'+p(d.getMonth()+1)+'/'+d.getFullYear()+' '+p(d.getHours())+':'+p(d.getMinutes())}
function setStatus(t,c){const s=document.getElementById('status');s.className='status '+(c||'');s.textContent=t}
function cards(){
  const ok=M.filter(m=>days(m)!==null&&days(m)>=WAIT).length, wait=M.filter(m=>days(m)!==null&&days(m)<WAIT).length
  const d7=M.filter(m=>days(m)!==null&&days(m)<7).length
  const c=[['all','b',M.length,'สมาชิกทั้งหมด'],['ok','g',ok,'ครบ '+WAIT+' วันแล้ว'],['wait','o',wait,'ยังไม่ครบ '+WAIT+' วัน'],['new7','b',d7,'เข้ามาใน 7 วันนี้']]
  document.getElementById('cards').innerHTML=c.map(([k,cl,v,l])=>`<div class="card ${cl} ${FILTER===k?'on':''}" onclick="FILTER='${k}';SHOW=200;render()"><div class="v">${v.toLocaleString()}</div><div class="l">${l}</div></div>`).join('')
}
function render(){
  cards()
  const s=document.getElementById('q').value.trim().toLowerCase()
  let L=M.filter(m=>{const d=days(m)
    if(FILTER==='ok'&&!(d!==null&&d>=WAIT))return false
    if(FILTER==='wait'&&!(d!==null&&d<WAIT))return false
    if(FILTER==='new7'&&!(d!==null&&d<7))return false
    if(!s)return true
    const n=NM[m.uid]||{}
    return String(m.uid).includes(s)||(n.name||'').toLowerCase().includes(s)||(n.dn||'').toLowerCase().includes(s)})
  const so=document.getElementById('sort').value
  L.sort((a,b)=>so==='old'?(a.joinAt||9e12)-(b.joinAt||9e12):so==='name'?((NM[a.uid]||{}).dn||'').localeCompare((NM[b.uid]||{}).dn||''):(b.joinAt||0)-(a.joinAt||0))
  const vis=L.slice(0,SHOW)
  document.getElementById('rows').innerHTML=vis.map(m=>{const n=NM[m.uid]||{},d=days(m)
    const st=d===null?'<span class="chip o">ไม่ทราบวันที่</span>':d>=WAIT?'<span class="chip g">ครบแล้ว</span>':`<span class="chip o">อีก ${WAIT-d} วัน</span>`
    return `<tr><td><div class="who"><img src="${esc(AV[m.uid]||'')}" alt="" onerror="this.style.visibility='hidden'"><div>${esc(n.dn||('ID '+m.uid))}<small>${n.name?'@'+esc(n.name)+' · ':''}ID ${m.uid}</small></div></div></td><td>${esc(m.role)}</td><td>${fmt(m.joinAt)}</td><td class="num">${d===null?'-':d+' วัน'}</td><td>${st}</td></tr>`}).join('')||'<tr><td colspan="5" style="color:#999;padding:14px">ไม่มีรายชื่อ</td></tr>'
  document.getElementById('more').style.display=L.length>SHOW?'block':'none'
  fill(vis.map(m=>m.uid))
}
async function fill(uids){
  const need=uids.filter(u=>!(u in NM)&&!loadingAv.has(u)).slice(0,100)
  if(!need.length)return
  need.forEach(u=>loadingAv.add(u))
  try{
    const r=await fetch(q('/api/members/users?ids='+need.join(',')));if(r.ok){const j=await r.json()
      for(const u of need){const x=j[u]||{};NM[u]={name:x.name||'',dn:x.dn||''};if(x.avatar)AV[u]=x.avatar}}
  }catch(_){}
  render()
}
async function load(){
  try{
    const r=await fetch(q('/api/members'));const j=await r.json()
    if(!r.ok){
      if(j.code==='perm'){const h=document.getElementById('help');h.style.display='block'
        h.innerHTML='🔑 <b>API key ยังไม่มีสิทธิ์อ่านรายชื่อกลุ่ม</b><br>1) เข้า <a href="https://create.roblox.com/dashboard/credentials" target="_blank" rel="noopener">Creator Hub → Open Cloud → API Keys</a> แล้วแก้ key ที่ใช้กับเว็บนี้<br>2) Add API System → <b>groups</b> → เลือกกลุ่ม <b>TangsanSoulland</b> → ติ๊ก <b>read</b> → Save<br>3) กลับมากดรีเฟรชหน้านี้ (ไม่ต้องแก้อะไรบน Render เพราะใช้ key เดิม)'}
      throw new Error(j.message||r.status)}
    M=j.members||[]
    setStatus('อัปเดต '+fmt(j.updated)+' · ข้อมูลจำไว้ 10 นาที','')
    render()
  }catch(e){setStatus('โหลดไม่สำเร็จ: '+e.message,'err')}
}
load()
</script></body></html>"""
