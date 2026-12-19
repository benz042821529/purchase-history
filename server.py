#!/usr/bin/env python3
import os, json, time, threading, hmac, datetime, math
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import urllib.request, urllib.parse, urllib.error
from concurrent.futures import ThreadPoolExecutor

API_KEY     = os.environ.get("API_KEY", "")
UNIVERSE_ID = os.environ.get("UNIVERSE_ID", "")
PASSWORD    = os.environ.get("PASSWORD", "admin")
PORT        = int(os.environ.get("PORT", 8080))

# หน้า "รายการซื้อทั้งหมด" แยกออกมาเป็น URL ลับ /all/<VIEW_TOKEN> — ใครมีลิงก์ก็ดูได้ ไม่ต้องใส่รหัสผ่าน
# ตั้ง env var VIEW_TOKEN บน Render เพื่อเปลี่ยน token ได้ (ตั้งว่างเพื่อปิดหน้านี้ทั้งหมด)
VIEW_TOKEN  = os.environ.get("VIEW_TOKEN", "_GOjnm1-spvz_Gvdarkl67epN_KmfjCE")

def token_ok(given):
    """เทียบ token แบบ constant-time โดยไม่ให้ non-ASCII ทำ compare_digest พัง"""
    if not VIEW_TOKEN or not isinstance(given, str) or not given.isascii():
        return False
    return hmac.compare_digest(given, VIEW_TOKEN)

BASE    = f"https://apis.roblox.com/datastores/v1/universes/{UNIVERSE_ID}"
DS_NAME = "PurchaseLog_v1"

# สรุปยอดค่าคอมต่อคน (เขียนโดย ServerScriptService.Admin.PurchaseHistoryServer ฝั่งเกม)
COMMISSION_DS_NAME = "PurchaseBuyersIndex_v1"
COMMISSION_KEY     = "AllBuyers"

# วันที่ตัดยอดล่าสุดต่อคน (userId -> "YYYY-MM-DD") -- เก็บถาวรใน GitHub Gist แยกจาก Roblox ทั้งหมด
# ข้อมูล Roblox แค่ดึงมาแสดง ไม่เขียนกลับ; เดิมเก็บใน cutoffs.json แต่ดิสก์ Render free tier โดนล้างทุกครั้งที่ deploy/หลับ
# ตั้ง env var บน Render: GIST_TOKEN (GitHub token สิทธิ์ gist) และ GIST_ID (id ของ gist ที่มีไฟล์ cutoffs.json)
GIST_TOKEN = os.environ.get("GIST_TOKEN", "").strip()
# รับได้ทั้ง id เปล่าๆ หรือวางลิงก์เต็ม https://gist.github.com/<user>/<id>
GIST_ID    = os.environ.get("GIST_ID", "").strip().rstrip("/").split("/")[-1].split("#")[0].split("?")[0]
GIST_FILE  = "cutoffs.json"
# ใช้ seed ครั้งแรกเท่านั้น (ตอนที่ไฟล์ใน gist ยังว่าง)
DEFAULT_CUTOFFS = {
    "9240613140":  "2026-08-16",
    "7618177365":  "2026-09-18",
    "9220235901":  "2026-09-12",
    "9750743916":  "2026-09-21",
    "8988744930":  "2026-08-16",
    "9675242101":  "2026-07-24",
    "10154004825": "2026-09-21",
    "10268037883": "2026-09-16",
    "9435680691":  "2026-09-18",
    "927899604":   "2026-09-14",
    "8792410182":  "2026-09-14",
    "8619451331":  "2026-09-14",
    "3982309897":  "2026-09-14",
    "9061633806":  "2026-09-14",
    "8793030389":  "2026-09-22",
    "9876746009":  "2026-09-14",
    "9404303714":  "2026-09-20",
    "9110827190":  "2026-09-20",
    "8984915796":  "2026-09-21",
    "10914473375": "2026-09-20",
    "3865531926":  "2026-09-21",
    "9148725166":  "2026-09-21",
}
_cutoff_lock  = threading.Lock()
_cutoff_cache = None  # dict ที่โหลดจาก gist สำเร็จแล้ว

def _gist_request(method, body=None):
    if not (GIST_TOKEN and GIST_ID):
        raise RuntimeError("GIST_TOKEN / GIST_ID ยังไม่ได้ตั้ง")
    req = urllib.request.Request(
        f"https://api.github.com/gists/{GIST_ID}",
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={
            "Authorization": f"Bearer {GIST_TOKEN}",
            "Accept":        "application/vnd.github+json",
            "Content-Type":  "application/json",
            "User-Agent":    "purchase-history-dashboard",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        hint = {401: "GIST_TOKEN ไม่ถูกต้อง/หมดอายุ",
                403: "GIST_TOKEN ไม่มีสิทธิ์เขียน gist",
                404: "ไม่เจอ gist -- เช็ก GIST_ID หรือ token ไม่มีสิทธิ์ gist"}.get(e.code, "")
        raise RuntimeError(f"gist {method} HTTP {e.code} {hint} (GIST_ID={GIST_ID[:6]}..., len={len(GIST_ID)})") from None

def _write_cutoffs(cutoffs):
    content = json.dumps(cutoffs, ensure_ascii=False, indent=2, sort_keys=True)
    _gist_request("PATCH", {"files": {GIST_FILE: {"content": content}}})

def _read_cutoffs():
    """คืน dict จาก gist; ถ้าไฟล์ยังไม่มี/ว่าง ให้ seed ด้วย DEFAULT_CUTOFFS; error อื่นให้ throw"""
    f = (_gist_request("GET").get("files") or {}).get(GIST_FILE)
    content = (f or {}).get("content", "").strip()
    if content and content != "{}":
        data = json.loads(content)
        return data if isinstance(data, dict) else {}
    seed = dict(DEFAULT_CUTOFFS)
    _write_cutoffs(seed)
    return seed

# ==================== (2026-11-18) ชุดสำเร็จ (Roblox "Looks") สำหรับร้านในเกม ====================
# รายการเลขชุดต้องใช้การล็อกอิน Roblox ถึงจะดึงได้ → สคริปต์ Tampermonkey ในเบราว์เซอร์เจ้าของเกม
# ดึงตอนเปิดหน้า /commission/... แล้วส่งมาที่ POST /api/looks?token=VIEW_TOKEN (เก็บใน gist ไฟล์ looks.json)
# เกมอ่านที่ GET /api/looks (ข้อมูลสาธารณะ: แค่เลขชุด) แล้วไปถามรายละเอียดแต่ละชุดจาก Roblox เอง
LOOKS_FILE = "looks.json"
LOOKS_MAX  = 800
_looks_lock  = threading.Lock()
_looks_cache = None  # {"updated": ts, "ids": [...], "groups": {...}}

def load_looks():
    global _looks_cache
    with _looks_lock:
        if _looks_cache is None:
            try:
                f = (_gist_request("GET").get("files") or {}).get(LOOKS_FILE)
                content = (f or {}).get("content", "").strip()
                data = json.loads(content) if content else {}
                _looks_cache = data if isinstance(data, dict) else {}
            except Exception as e:
                print(f"[load_looks] {e}")
                return {"updated": 0, "ids": []}
        return dict(_looks_cache)

def save_looks(ids, groups, order=None):
    global _looks_cache
    data = {"updated": int(time.time()), "ids": ids, "groups": groups,
            "order": [k for k in (order or []) if k in groups]}
    content = json.dumps(data, ensure_ascii=False)
    with _looks_lock:
        _gist_request("PATCH", {"files": {LOOKS_FILE: {"content": content}}})
        _looks_cache = data
    return data

def clean_look_ids(raw):
    out, seen = [], set()
    for x in raw if isinstance(raw, list) else []:
        x = str(x).strip()
        if x.isdigit() and 5 <= len(x) <= 25 and x not in seen:
            seen.add(x); out.append(x)
        if len(out) >= LOOKS_MAX:
            break
    return out

def load_cutoffs():
    global _cutoff_cache
    with _cutoff_lock:
        if _cutoff_cache is None:
            try:
                _cutoff_cache = _read_cutoffs()
            except Exception as e:
                print(f"[load_cutoffs] {e}")
                return {}
        return dict(_cutoff_cache)

def save_cutoff(uid, date_str):
    global _cutoff_cache
    with _cutoff_lock:
        # อ่านค่าล่าสุดจาก gist ก่อนเขียนเสมอ -- ถ้าอ่านไม่ได้ให้ล้มเหลว ห้ามเขียนทับด้วยข้อมูลเก่า
        cutoffs = _read_cutoffs()
        if date_str:
            cutoffs[str(uid)] = date_str
        else:
            cutoffs.pop(str(uid), None)
        _write_cutoffs(cutoffs)
        _cutoff_cache = cutoffs
        return dict(cutoffs)

# --- simple in-memory TTL cache ---
_cache = {}
_cache_lock = threading.Lock()

def cache_get(key, ttl):
    with _cache_lock:
        entry = _cache.get(key)
        if entry and time.time() - entry[0] < ttl:
            return entry[1]
    return None

def cache_set(key, value):
    with _cache_lock:
        _cache[key] = (time.time(), value)

def roblox_get(path, params=None):
    """เรียก Open Cloud -- 2026-11-14: Roblox ตอบ 503/502/500/429 หรือ timeout ชั่วคราวบ่อย เลยลองใหม่ให้ (สูงสุด 4 ครั้ง รอ 0.5/1/2 วิ)
    404 และ error อื่น (401/403) ส่งต่อทันที ไม่ลองซ้ำ"""
    url = path + ("?" + urllib.parse.urlencode(params) if params else "")
    last_err = None
    for attempt in range(4):
        if attempt:
            time.sleep(0.5 * (2 ** (attempt - 1)))
        req = urllib.request.Request(url, headers={"x-api-key": API_KEY})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504):
                last_err = e
                print(f"[roblox_get] HTTP {e.code} (attempt {attempt + 1}) {path.rsplit('/', 1)[-1]}")
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last_err = e
            print(f"[roblox_get] {e} (attempt {attempt + 1})")
            continue
    raise last_err

def resolve_username(username):
    try:
        body = json.dumps({"usernames": [username], "excludeBannedUsers": False}).encode()
        req  = urllib.request.Request(
            "https://users.roblox.com/v1/usernames/users",
            data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read().decode())
            if data.get("data"):
                return data["data"][0]["id"], data["data"][0]["name"]
    except Exception as e:
        print(f"[resolve_username {username}] {e}")
    return None, None

def get_display_name(uid):
    try:
        req = urllib.request.Request(f"https://users.roblox.com/v1/users/{uid}")
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode()).get("name", str(uid))
    except Exception as e:
        print(f"[get_display_name {uid}] {e}")
        return str(uid)

def fetch_history(uid, from_ts=None, to_ts=None):
    try:
        data = roblox_get(
            f"{BASE}/standard-datastores/datastore/entries/entry",
            {"datastoreName": DS_NAME, "entryKey": f"P_{uid}"}
        )
    except urllib.error.HTTPError as e:
        if e.code != 404:
            print(f"[fetch_history {uid}] HTTP {e.code}")
        return [] if e.code == 404 else None
    except Exception as e:
        print(f"[fetch_history {uid}] {e}")
        return None
    if not isinstance(data, list): return []
    result = []
    for e in data:
        ts = e.get("ts", 0)
        if from_ts and ts < from_ts: continue
        if to_ts   and ts > to_ts:   continue
        result.append(e)
    result.sort(key=lambda x: x["ts"], reverse=True)
    return result

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"

class RateLimited(Exception):
    """โดน 429 — พลาดชั่วคราว ควรลองใหม่ (ไม่ใช่ข้อมูลไม่มีจริง)"""
    pass

_catalog_csrf = ""
_catalog_csrf_lock = threading.Lock()

def catalog_item_detail(iid, tp):
    global _catalog_csrf
    item_type = "Bundle" if tp == "B" else "Asset"
    body = json.dumps({"items": [{"itemType": item_type, "id": iid}]}).encode()
    url  = "https://catalog.roblox.com/v1/catalog/items/details"
    rate_limited = False
    for attempt in range(2):
        headers = {"Content-Type": "application/json", "User-Agent": UA}
        with _catalog_csrf_lock:
            if _catalog_csrf:
                headers["X-CSRF-Token"] = _catalog_csrf
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                items = json.loads(r.read().decode()).get("data", [])
                return items[0] if items else None
        except urllib.error.HTTPError as e:
            if e.code == 429:
                rate_limited = True
            token = e.headers.get("x-csrf-token")
            if token:
                with _catalog_csrf_lock:
                    _catalog_csrf = token
            if attempt == 0 and (token or e.code == 429):
                continue
        except Exception as e:
            print(f"[catalog {tp}_{iid}] {e}")
            break
    if rate_limited:
        raise RateLimited()
    return None

def roblox_public(url, data=None, method="GET"):
    headers = {"User-Agent": UA}
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise RateLimited()
        raise

def _thumb_batch(ids, kind):
    """ดึง thumbnail เป็นชุด → {id: url} เฉพาะที่ state=Completed. kind = 'asset' | 'bundle'"""
    out = {}
    if kind == "asset":
        base = "https://thumbnails.roblox.com/v1/assets?assetIds={}&size=150x150&format=Png"
    else:
        base = "https://thumbnails.roblox.com/v1/bundles/thumbnails?bundleIds={}&size=150x150&format=Png"
    for i in range(0, len(ids), 100):
        chunk = ",".join(str(x) for x in ids[i:i+100])
        try:
            d = roblox_public(base.format(chunk))
            for x in d.get("data", []):
                if x.get("state") == "Completed" and x.get("imageUrl"):
                    out[x["targetId"]] = x["imageUrl"]
        except Exception as e:
            print(f"[thumb {kind}] {e}")
    return out


AVATAR_TTL      = 6 * 3600   # จำรูปโปรไฟล์ผู้เล่นที่ได้แล้ว
AVATAR_MISS_TTL = 60         # ดึงไม่ได้ (429/503/Pending) จำไว้แค่ 1 นาที แล้วค่อยลองใหม่


def fetch_avatars(uids):
    """ดึง avatar headshot ของผู้เล่น -> {userId: imageUrl}
    2026-11-14: เดิมไม่จำรูปเลย + โดน 429/503 ครั้งเดียวก็ได้ "" ทั้งชุด (แล้วถูก cache ทั้งตาราง 2 นาที) → รูปหายเกือบหมด
    ตอนนี้: จำรายคน 6 ชม., ถามเฉพาะคนที่ยังไม่มี, โดน 429/5xx หรือรูปยัง Pending จะรอแล้วลองใหม่ (สูงสุด 3 รอบ)"""
    out, need = {}, []
    for u in dict.fromkeys(uids):
        if not u:
            continue
        url = cache_get(("avatar", u), AVATAR_TTL)
        if url:
            out[u] = url
        elif cache_get(("avatarmiss", u), AVATAR_MISS_TTL) is None:
            need.append(u)
    base = "https://thumbnails.roblox.com/v1/users/avatar-headshot?userIds={}&size=150x150&format=Png&isCircular=true"
    for attempt in range(3):
        if not need:
            break
        if attempt:
            time.sleep(1.5 * attempt)
        retry = []
        for i in range(0, len(need), 100):
            chunk = need[i:i + 100]
            try:
                d = roblox_public(base.format(",".join(str(x) for x in chunk)))
            except Exception as e:  # 429 / 5xx / timeout -> ลองชุดนี้ใหม่รอบหน้า
                print(f"[avatars] attempt {attempt + 1}: {e}")
                retry.extend(chunk)
                continue
            for x in d.get("data", []):
                uid, img = x.get("targetId"), x.get("imageUrl")
                if x.get("state") == "Completed" and img:
                    out[uid] = img
                    cache_set(("avatar", uid), img)
                elif x.get("state") == "Pending":
                    retry.append(uid)
                else:
                    # Blocked/Error -> ไม่มีรูปจริง ไม่ต้องลองซ้ำ
                    cache_set(("avatarmiss", uid), True)
        need = retry
    for u in need:
        cache_set(("avatarmiss", u), True)
    return out


MEMBER_USER_TTL = 6 * 3600
def member_users(uids):
    """(2026-12-16) หน้าสมาชิกกลุ่ม: {userId: {name, dn, avatar}} · จำรายคน 6 ชม."""
    out, need = {}, []
    for u in dict.fromkeys(uids):
        v = cache_get(("muser", u), MEMBER_USER_TTL)
        if v is not None:
            out[u] = dict(v)
        else:
            need.append(u)
    for i in range(0, len(need), 100):
        batch = need[i:i + 100]
        try:
            body = json.dumps({"userIds": batch, "excludeBannedUsers": False}).encode()
            req = urllib.request.Request("https://users.roblox.com/v1/users", data=body,
                                         headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=10) as r:
                for x in json.loads(r.read().decode()).get("data", []):
                    v = {"name": x.get("name", ""), "dn": x.get("displayName", "")}
                    cache_set(("muser", x["id"]), v)
                    out[x["id"]] = dict(v)
        except Exception as e:
            print(f"[member_users] {e}")
    av = fetch_avatars(list(uids))
    for u in uids:
        if u in av:
            out.setdefault(u, {"name": "", "dn": ""})["avatar"] = av[u]
    return out


GROUP_ID        = 1058733592   # TangsanSoulland
GROUP_TTL       = 10 * 60      # จำสถานะสมาชิกกลุ่มรายคน 10 นาที
GROUP_MISS_TTL  = 60
GROUP_IN_TTL    = 30 * 60


def _group_status_one(uid):
    """True = อยู่กลุ่ม TangsanSoulland / False = ไม่อยู่ / None = ถามไม่ได้ (429/เน็ต)"""
    try:
        d = roblox_public(f"https://groups.roblox.com/v2/users/{uid}/groups/roles")
    except Exception as e:
        print(f"[group {uid}] {e}")
        return None
    for g in d.get("data", []):
        if (g.get("group") or {}).get("id") == GROUP_ID:
            return True
    return False


def fetch_group_status(uids):
    """(2026-12-01) สถานะเข้ากลุ่มของผู้เล่นแต่ละคน -> {userId: True/False} (คนที่ถามไม่ได้จะไม่อยู่ในผล)"""
    out, need = {}, []
    for u in dict.fromkeys(uids):
        if not u:
            continue
        # (2026-12-17) อยู่กลุ่มแล้ว (True) แทบไม่เปลี่ยน → จำ 30 นาที · ยังไม่เข้า (False) จำ 10 นาทีเหมือนเดิม (เข้ากลุ่มแล้วจะขึ้นเร็ว)
        v = cache_get(("group", u), GROUP_IN_TTL)
        if v is not None and (v is True or cache_get(("group", u), GROUP_TTL) is not None):
            out[u] = v
        elif cache_get(("groupmiss", u), GROUP_MISS_TTL) is None:
            need.append(u)
    if need:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for u, v in zip(need, ex.map(_group_status_one, need)):
                if v is None:
                    cache_set(("groupmiss", u), True)
                else:
                    out[u] = v
                    cache_set(("group", u), v)
    return out


GROUP_JOIN_DS  = "GroupJoin_v1"  # (2026-12-15) ในแมพจำวันที่เข้ากลุ่ม (ServerScriptService.GroupJoinTracker) → นับ 15 วันคืนโร
GROUP_JOIN_TTL = 10 * 60
GROUP_WAIT_DAYS = 15


GROUP_JOIN_KNOWN_TTL = 6 * 3600  # (2026-12-17) วันที่เข้ากลุ่มที่รู้แล้วไม่เปลี่ยน → จำนานขึ้น (เดิมถามใหม่ทุกคนทุก 10 นาที = อีกต้นเหตุ 429)


def _group_join_one(uid):
    try:
        _ulog_pace()
        d = JN._read_entry(GROUP_JOIN_DS, str(uid))
    except Exception as e:
        print(f"[groupjoin {uid}] {e}")
        return None
    if isinstance(d, dict) and d.get("s") is True and isinstance(d.get("at"), (int, float)):
        return int(d["at"])
    return 0  # อยู่กลุ่มมาก่อนเปิดระบบ / เข้าผ่านเว็บตอนไม่ได้อยู่ในแมพ = ไม่รู้วันที่


def fetch_group_join_at(uids):
    """{userId: เวลาเข้ากลุ่ม (os.time) หรือ 0 = ไม่รู้วันที่} · คนที่ถามไม่ได้จะไม่อยู่ในผล"""
    out, need = {}, []
    for u in dict.fromkeys(uids):
        if not u:
            continue
        v = cache_get(("gjoin", u), GROUP_JOIN_KNOWN_TTL)
        if v is not None and (v > 0 or cache_get(("gjoin", u), GROUP_JOIN_TTL) is not None):
            out[u] = v
        else:
            need.append(u)
    if need:
        with ThreadPoolExecutor(max_workers=4) as ex:
            for u, v in zip(need, ex.map(_group_join_one, need)):
                if v is not None:
                    out[u] = v
                    cache_set(("gjoin", u), v)
    return out


def attach_avatars(rows):
    """ใส่ b["avatar"] ให้ทุกแถว (ใช้ cache รายคน) -- เรียกทุกครั้งที่ส่งข้อมูล แม้ตารางจะมาจาก cache ก็ตาม คนที่รูปหายรอบก่อนจะถูกเติมให้
    (2026-12-01) + b["inGroup"] = อยู่กลุ่ม TangsanSoulland ไหม (True/False/None = ยังไม่รู้)"""
    uids = [b.get("userId") for b in rows if b.get("userId")]
    avatars = fetch_avatars(uids)
    try:
        groups = fetch_group_status(uids)
    except Exception as e:
        print(f"[group status] {e}")
        groups = {}
    try:
        joins = fetch_group_join_at([u for u in uids if groups.get(u) is True])
    except Exception as e:
        print(f"[group join] {e}")
        joins = {}
    # (2026-12-19) วันที่เข้ากลุ่มจาก Roblox โดยตรง (หน้าสมาชิกกลุ่ม · ออกแล้วเข้าใหม่ = นับจากวันเข้าล่าสุด ตรงกับกฎ payout ของ Roblox)
    #   ใช้แทนวันที่ที่แมพจดไว้ (รู้เฉพาะคนที่กดเข้ากลุ่มตอนอยู่ในแมพ) · ดึงรายชื่อไม่ได้ = ใช้ข้อมูลเดิม
    rb = None
    try:
        rb = {m["uid"]: (m.get("joinAt") or 0) for m in (MB.list_members().get("members") or [])}
    except Exception as e:
        print(f"[group members roblox] {e}")
    for b in rows:
        uid = b.get("userId")
        b["avatar"] = avatars.get(uid, "")
        b["inGroup"] = groups.get(uid)
        b["groupJoinAt"] = joins.get(uid) if b["inGroup"] is True else None
        if rb:
            if uid in rb:
                b["inGroup"] = True
                b["groupJoinAt"] = rb[uid] or b["groupJoinAt"]
            elif b["inGroup"] is True:
                b["inGroup"] = False  # Roblox บอกว่าไม่อยู่กลุ่มแล้ว (ออกไปแล้ว)
                b["groupJoinAt"] = None
    return rows


# --- ดึงชื่อ/ผู้สร้าง/รูปไอเทม (2026-11-03: ปรับให้เร็วขึ้น) ---
# เดิมถาม catalog ทีละชิ้น (หลายร้อยครั้งต่อคน) → โดน 429 แล้ว backoff รวม ~23 วิ, ชิ้นที่ถูกลบไม่ถูกจำ เลยวนลองใหม่ทุกครั้ง, รูปดึงใหม่ทุกครั้ง
# ตอนนี้: ถาม catalog เป็นชุดละ 100 ชิ้น, ชิ้นที่หาไม่เจอจำไว้ด้วย, จำรูปไว้ด้วย
# ราคาในนี้ไม่ได้ใช้แสดงผล (คอลัมน์ราคาใช้ราคาที่จ่ายจริง e.p จาก log เสมอ) จึงไม่ต้องไล่ถามต่อเพราะ "ไม่มีราคา"
# ไม่เกี่ยวกับการคิดค่าคอม/วันตัดยอด (ใช้ e.p / e.lim จาก log และ cutoffs จาก gist เท่านั้น)
ITEM_TTL      = 6 * 3600   # จำชื่อ/ผู้สร้างของไอเทม
MISS_TTL      = 6 * 3600   # จำว่าชิ้นนี้หาไม่เจอ (ถูกลบ/ปิด) จะได้ไม่วนถามซ้ำทุกครั้ง
THUMB_TTL     = 6 * 3600
CATALOG_BATCH = 100        # catalog รับได้ ~120 ชิ้นต่อครั้ง


def catalog_items_batch(pairs):
    """ถาม catalog ทีละชุด: pairs = [(id, "A"|"B"), ...] -> {(tp, id): item}. ชิ้นที่ไม่เจอจะไม่อยู่ในผล. โดน 429 ซ้ำจน retry หมด -> raise RateLimited"""
    global _catalog_csrf
    url  = "https://catalog.roblox.com/v1/catalog/items/details"
    body = json.dumps({"items": [{"itemType": "Bundle" if tp == "B" else "Asset", "id": iid} for iid, tp in pairs]}).encode()
    rate_limited = False
    for attempt in range(4):
        headers = {"Content-Type": "application/json", "User-Agent": UA}
        with _catalog_csrf_lock:
            if _catalog_csrf:
                headers["X-CSRF-Token"] = _catalog_csrf
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                out = {}
                for d in json.loads(r.read().decode()).get("data", []):
                    tp = "B" if d.get("itemType") == "Bundle" else "A"
                    out[(tp, d.get("id"))] = d
                return out
        except urllib.error.HTTPError as e:
            token = e.headers.get("x-csrf-token")
            if token:  # ครั้งแรกได้ 403 พร้อม token ใหม่ → ส่งซ้ำทันที
                with _catalog_csrf_lock:
                    _catalog_csrf = token
                continue
            if e.code == 429:
                rate_limited = True
                time.sleep(1 + attempt)
                continue
            print(f"[catalog batch] HTTP {e.code}")
            break
        except Exception as e:
            print(f"[catalog batch] {e}")
            break
    if rate_limited:
        raise RateLimited()
    return {}


def _economy_details(iid):
    """สำรองสำหรับ Asset ที่ catalog ไม่ให้ข้อมูล (เช่น Collectible บางชิ้น) -> (name, creator, price) หรือ None ถ้าไม่มีจริง. อาจ raise RateLimited"""
    for attempt in range(3):
        try:
            d = roblox_public(f"https://economy.roblox.com/v2/assets/{iid}/details")
        except RateLimited:
            if attempt == 2:
                raise
            time.sleep(1 + attempt)
            continue
        except urllib.error.HTTPError as e:
            if e.code in (400, 404):
                return None
            raise
        if "errors" in d or not d.get("Name"):
            return None
        return d.get("Name", ""), (d.get("Creator") or {}).get("Name", ""), d.get("PriceInRobux") or 0
    return None


def _cached_thumbs(ids, kind):
    """เหมือน _thumb_batch แต่จำรูปที่ได้ไว้ / ชิ้นที่ไม่มีรูปจำไว้แค่ 10 นาที (เผื่อรูปยัง Pending อยู่ จะได้ถามใหม่ไม่นาน)"""
    out, need = {}, []
    for i in ids:
        t = cache_get(("thumb", kind, i), THUMB_TTL)
        if t:
            out[i] = t
        elif cache_get(("thumbmiss", kind, i), 600) is None:
            need.append(i)
    if need:
        got = _thumb_batch(need, kind)
        for i in need:
            if i in got:
                cache_set(("thumb", kind, i), got[i])
            else:
                cache_set(("thumbmiss", kind, i), True)
        out.update(got)
    return out


def fetch_item_details(items):
    result = {}
    unique = list({f"{e['tp']}_{e['id']}": e for e in items}.values())
    assets  = [e["id"] for e in unique if e["tp"] != "B"]
    bundles = [e["id"] for e in unique if e["tp"] == "B"]
    all_ids = [e["id"] for e in unique]

    # Thumbnails — ลองตามชนิดที่ log ไว้ก่อน แล้ว cross-type สำหรับตัวที่ยังไม่ได้ (log ผิดชนิด)
    thumb_map = {}
    thumb_map.update(_cached_thumbs(assets, "asset"))
    thumb_map.update(_cached_thumbs(bundles, "bundle"))
    missing = [i for i in all_ids if i not in thumb_map]
    if missing:
        thumb_map.update(_cached_thumbs(missing, "bundle"))
        missing = [i for i in all_ids if i not in thumb_map]
    if missing:
        thumb_map.update(_cached_thumbs(missing, "asset"))

    # ให้ทุก key มีที่อยู่ก่อน + ใส่ thumbnail + ดึงจาก cache รายชิ้น
    pending = {}
    for it in unique:
        key = f"{it['tp']}_{it['id']}"
        result[key] = {"thumb": thumb_map.get(it["id"], ""), "name": "", "creator": "", "price": 0}
        cached = cache_get(("item", key), ITEM_TTL)
        if cached is not None:
            if cached["name"]:  result[key]["name"] = cached["name"]
            result[key]["creator"] = cached["creator"]
            if cached["price"]: result[key]["price"] = cached["price"]
        else:
            pending[key] = it
    if not pending:
        return result

    def apply(key, name, creator, price):
        if name:  result[key]["name"] = name
        result[key]["creator"] = creator or ""
        if price: result[key]["price"] = price
        cache_set(("item", key), {"name": name or "", "creator": creator or "", "price": price or 0})

    transient = set()  # โดน rate limit จนดึงไม่ได้ — ไม่จำว่า "ไม่มี" ครั้งหน้าลองใหม่

    def catalog_pass(keys, swap):
        """ถาม catalog เป็นชุด ด้วยชนิดตาม log (swap=False) หรือชนิดตรงข้าม (swap=True — กัน log ผิดชนิด) -> คืน key ที่ยังไม่ได้ชื่อ"""
        left = []
        pairs = []
        for k in keys:
            it = pending[k]
            tp = it["tp"] if it["tp"] == "B" else "A"
            if swap:
                tp = "A" if tp == "B" else "B"
            pairs.append((k, it["id"], tp))
        for i in range(0, len(pairs), CATALOG_BATCH):
            chunk = pairs[i:i + CATALOG_BATCH]
            try:
                found = catalog_items_batch([(iid, tp) for _, iid, tp in chunk])
            except RateLimited:
                for k, _, _ in chunk:
                    transient.add(k)
                    left.append(k)
                continue
            for k, iid, tp in chunk:
                ci = found.get((tp, iid))
                if ci and ci.get("name"):
                    apply(k, ci.get("name", ""), ci.get("creatorName", ""), ci.get("price") or ci.get("lowestPrice") or 0)
                else:
                    left.append(k)
        return left

    left = catalog_pass(list(pending), swap=False)
    if left:
        left = catalog_pass(left, swap=True)

    # สำรองสุดท้าย: Asset ที่ catalog ไม่ให้ข้อมูล → economy v2 (รายชิ้น แต่เหลือน้อยมากแล้ว)
    def econ(k):
        try:
            return k, _economy_details(pending[k]["id"]), False
        except RateLimited:
            return k, None, True
        except Exception as e:
            print(f"[details econ {k}] {e}")
            return k, None, True
    if left:
        with ThreadPoolExecutor(max_workers=4) as ex:
            for k, data, is_transient in ex.map(econ, left):
                if data:
                    apply(k, *data)
                    transient.discard(k)
                elif is_transient:
                    transient.add(k)
                elif k not in transient:
                    # ไม่มีข้อมูลจริง (ถูกลบ/ปิด) → จำไว้ ครั้งหน้าไม่ต้องวนถามอีก
                    cache_set(("item", k), {"name": "", "creator": "", "price": 0})

    if transient:
        print(f"[item-details] {len(transient)} ชิ้นโดน rate limit ดึงไม่ครบ จะลองใหม่ครั้งหน้า")
    return result


def list_all_keys(ds_name=DS_NAME, prefix="P_", strict=False):
    """strict=True (2026-12-16): ไล่รายชื่อ key ไม่สำเร็จ = raise แทนการคืนรายชื่อว่าง/ไม่ครบ
    (เคส: Roblox ตอบ error ตอนไล่ key → ได้ [] → หน้าค่าคอม "ฐานค่าคอม/ค้างจ่าย" เป็น 0 ทุกคน และจำผิดไว้ 5 นาที)"""
    keys = []
    cursor = None
    while True:
        params = {"datastoreName": ds_name, "limit": 100, "prefix": prefix}
        if cursor:
            params["cursor"] = cursor
        try:
            data = roblox_get(f"{BASE}/standard-datastores/datastore/entries", params)
            keys.extend([k["key"] for k in data.get("keys", [])])
            cursor = data.get("nextPageCursor")
            if not cursor:
                break
        except Exception as e:
            print(f"[list_keys] {e}")
            if strict:
                raise
            break
    return keys


def batch_usernames(uids):
    result = {}
    for i in range(0, len(uids), 100):
        batch = uids[i:i+100]
        try:
            body = json.dumps({"userIds": batch, "excludeBannedUsers": False}).encode()
            req  = urllib.request.Request(
                "https://users.roblox.com/v1/users",
                data=body, headers={"Content-Type": "application/json"}, method="POST"
            )
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.loads(r.read().decode())
                for u in data.get("data", []):
                    result[u["id"]] = u["name"]
        except Exception as e:
            print(f"[batch_usernames] {e}")
    return result


class HistoryIncomplete(Exception):
    """ดึง log บางคนไม่สำเร็จ (Roblox ล่มชั่วคราว) -- ข้อมูลไม่ครบ ห้ามเอาไปคิดค่าคอม"""
    pass


def _fetch_all_history_full(from_ts=None, to_ts=None, strict=False):
    """strict=True: ถ้ามีคนไหนดึง log ไม่สำเร็จ ให้ raise HistoryIncomplete แทนการคืนข้อมูลที่ขาดไป (ใช้ตอนคิดค่าคอม)"""
    ck = ("all", from_ts, to_ts)
    cached = cache_get(ck, 300)
    if cached is not None:
        return cached
    failed = []

    try:
        keys = list_all_keys(strict=True)
    except Exception as e:
        # ไล่รายชื่อคนซื้อไม่สำเร็จ = ข้อมูลไม่ครบแน่นอน → ห้ามคืน [] เฉยๆ (เคยทำให้ยอดเป็น 0 ทุกคน) และไม่จำไว้
        if strict:
            raise HistoryIncomplete(f"ไล่รายชื่อ log ไม่สำเร็จ: {e}")
        return []

    def fetch_for_key(key):
        if not key.startswith("P_"):
            return []
        try:
            uid = int(key[2:])
        except:
            return []
        entries = fetch_history(uid, from_ts, to_ts)
        if entries is None:  # ดึงไม่สำเร็จ (ไม่ใช่ว่าไม่มีข้อมูล)
            failed.append(uid)
            return []
        if not entries:
            return []
        for e in entries:
            e["uid"] = uid
        return entries

    all_entries = []
    with ThreadPoolExecutor(max_workers=10) as ex:
        for result in ex.map(fetch_for_key, keys):
            if result:
                all_entries.extend(result)

    # (2026-12-17) คนที่ดึงไม่สำเร็จ (Roblox ตอบ error/จำกัดความถี่ชั่วคราว) → ลองใหม่ทีละคนช้าๆ อีก 2 รอบ ก่อนยอมแพ้
    #   เดิมพลาดคนเดียวก็ขึ้น "โหลด log ไม่ครบ" ทั้งหน้า แล้วเปิดใหม่ก็ยิงพร้อมกันทุกคนซ้ำ = ยิ่งโดนจำกัด
    for rnd in range(2):
        if not failed:
            break
        time.sleep(1.5 * (rnd + 1))
        retry_uids, failed[:] = list(failed), []
        for uid in retry_uids:
            res = fetch_for_key(f"P_{uid}")
            if res:
                all_entries.extend(res)
            time.sleep(0.15)

    uids = list({e["uid"] for e in all_entries})
    uid_names = batch_usernames(uids)
    for e in all_entries:
        e["username"] = uid_names.get(e["uid"], str(e["uid"]))

    all_entries.sort(key=lambda x: x["ts"], reverse=True)
    if failed:
        # ไม่ cache ข้อมูลที่ไม่ครบ -- ครั้งหน้าจะดึงใหม่
        print(f"[fetch_all_history] {len(failed)} player(s) failed to load: {failed[:10]}")
        if strict:
            raise HistoryIncomplete(f"โหลด log ไม่ครบ {len(failed)} คน")
        return all_entries
    cache_set(ck, all_entries)
    return all_entries

# ==================== (2026-12-17) log ทุกคน แบบจำรายคน ====================
# เดิมทุกครั้งที่ cache หมด (5 นาที) จะดึง log ทุกคนใหม่หมด (หลายร้อยครั้งพร้อมกัน) → Roblox ตอบ 429 Too Many Requests
#   → "โหลด log ไม่ครบ" / หน้าค้าง · และรีเฟรชซ้ำยิ่งโดนจำกัดหนักขึ้น
# ตอนนี้: จำ log รายคนไว้ในหน่วยความจำ · ดึงใหม่เฉพาะคนที่ (1) ยังไม่เคยดึง (2) index บอกว่าซื้อใหม่หลังดึงล่าสุด
#   (3) ไม่ได้ดึงมานานเกิน 60 นาที (ทีละไม่เกิน 30 คนต่อรอบ กัน index ค้าง) · ยิงพร้อมกันแค่ 4
# หน้าสร้างไฟล์จ่ายโร/ไฟล์ตัดยอดยังดึงสดรายคนเหมือนเดิม (fresh) — ส่วนนี้ใช้แค่หน้าดูยอด
_ulog: dict = {}            # uid -> {"e": [entries], "last": ts ล่าสุดใน log, "t": เวลาที่ดึง}
_ulog_lock = threading.Lock()
_keys_state = {"t": 0, "keys": None}
KEYS_TTL = 10 * 60
ULOG_MAX_AGE = 60 * 60
ULOG_REFRESH_PER_CALL = 30
ULOG_WORKERS = 4


_refresh_lock = threading.Lock()
_pace_lock = threading.Lock()
_pace_next = [0.0]
ULOG_MIN_GAP = 0.2  # วิ ระหว่างการยิงแต่ละครั้ง (≈5 ครั้ง/วิ) กันโดน 429


def _ulog_pace():
    with _pace_lock:
        now = time.time()
        wait = _pace_next[0] - now
        _pace_next[0] = max(now, _pace_next[0]) + ULOG_MIN_GAP
    if wait > 0:
        time.sleep(wait)


def _index_last_ts():
    """{uid: lastTs} จาก index คนซื้อ (1 request · จำ 60 วิ) · อ่านไม่ได้ = {}"""
    c = cache_get(("idxlast",), 60)
    if c is not None:
        return c
    try:
        data = roblox_get(f"{BASE}/standard-datastores/datastore/entries/entry",
                          {"datastoreName": COMMISSION_DS_NAME, "entryKey": COMMISSION_KEY})
    except Exception as e:
        print(f"[idxlast] {e}")
        return {}
    m = {}
    if isinstance(data, list):
        for b in data:
            try:
                m[int(b.get("userId"))] = b.get("lastTs") or 0
            except Exception:
                pass
    cache_set(("idxlast",), m)
    return m


def _all_log_keys():
    st = _keys_state
    if st["keys"] is not None and time.time() - st["t"] < KEYS_TTL:
        return st["keys"]
    try:
        keys = list_all_keys(strict=True)
    except Exception as e:
        if st["keys"] is not None:
            print(f"[log keys] ใช้รายชื่อชุดเดิม: {e}")
            return st["keys"]
        raise
    st["keys"], st["t"] = keys, time.time()
    return keys


def fetch_all_history(from_ts=None, to_ts=None, strict=False, fresh=False):
    """strict=True: ถ้ามีคนไหนดึง log ไม่สำเร็จ ให้ raise HistoryIncomplete แทนการคืนข้อมูลที่ขาดไป (ใช้ตอนคิดค่าคอม)
    fresh=True: ดึงทุกคนสดแบบเดิม (ไม่ใช้ข้อมูลที่จำไว้)"""
    if fresh:
        return _fetch_all_history_full(from_ts, to_ts, strict)
    ck = ("all2", from_ts, to_ts)
    hit = cache_get(ck, 30)
    if hit is not None:
        return hit
    # หลายคำขอพร้อมกัน (หน้าหลัก + ช่วงวันที่ + หน้าจ่ายโร) → ให้รอกันทีละอัน ไม่ยิง Roblox ซ้ำคนเดิมพร้อมกัน
    with _refresh_lock:
        hit = cache_get(ck, 30)
        if hit is not None:
            return hit
        return _fetch_all_history_cached(from_ts, to_ts, strict, ck)


def _fetch_all_history_cached(from_ts, to_ts, strict, ck):
    try:
        keys = _all_log_keys()
    except Exception as e:
        if strict:
            raise HistoryIncomplete(f"ไล่รายชื่อ log ไม่สำเร็จ: {e}")
        return []
    uids = []
    for k in keys:
        if k.startswith("P_"):
            try:
                uids.append(int(k[2:]))
            except ValueError:
                pass
    idx = _index_last_ts()
    now = time.time()
    must, optional = [], []
    with _ulog_lock:
        for u in uids:
            c = _ulog.get(u)
            if c is None or (idx.get(u) or 0) > c["last"]:
                must.append(u)
            elif now - c["t"] > ULOG_MAX_AGE:
                optional.append((c["t"], u))
    optional.sort()
    optional = [u for _, u in optional[:ULOG_REFRESH_PER_CALL]]

    def get_one(u):
        _ulog_pace()
        ents = fetch_history(u)
        return u, ents

    def run(lst):
        bad = []
        if not lst:
            return bad
        with ThreadPoolExecutor(max_workers=ULOG_WORKERS) as ex:
            for u, ents in ex.map(get_one, lst):
                if ents is None:
                    bad.append(u)
                    continue
                for e in ents:
                    e["uid"] = u
                last = max((e.get("ts") or 0) for e in ents) if ents else 0
                with _ulog_lock:
                    _ulog[u] = {"e": ents, "last": max(last, idx.get(u) or 0) if ents else (idx.get(u) or 0), "t": time.time()}
        return bad

    failed = run(must + optional)
    for rnd in range(2):  # พลาด (429/5xx) → ลองใหม่ทีละคนช้าๆ
        if not failed:
            break
        time.sleep(1.5 * (rnd + 1))
        retry, failed = failed, []
        for u in retry:
            failed += run([u])
            time.sleep(0.2)
    must_set = set(must)
    hard_fail = [u for u in failed if u in must_set or u not in _ulog]
    if failed:
        print(f"[fetch_all_history] ดึงไม่สำเร็จ {len(failed)} คน (ข้อมูลไม่ครบจริง {len(hard_fail)} คน): {failed[:10]}")
    if hard_fail and strict:
        raise HistoryIncomplete(f"โหลด log ไม่ครบ {len(hard_fail)} คน")

    out = []
    with _ulog_lock:
        for u in uids:
            c = _ulog.get(u)
            if not c:
                continue
            for e in c["e"]:
                ts = e.get("ts", 0)
                if from_ts and ts < from_ts:
                    continue
                if to_ts and ts > to_ts:
                    continue
                out.append(dict(e))
    need_names = list({e["uid"] for e in out if not e.get("username")})
    if need_names:
        names = batch_usernames(need_names)
        with _ulog_lock:
            for u in need_names:
                c = _ulog.get(u)
                if c:
                    for e in c["e"]:
                        e["username"] = names.get(u, str(u))
        for e in out:
            if not e.get("username"):
                e["username"] = names.get(e["uid"], str(e["uid"]))
    out.sort(key=lambda x: x.get("ts") or 0, reverse=True)
    if not hard_fail:
        cache_set(ck, out)
    return out



# ต้องตรงกับ COMMISSION_MIN_PRICE ใน ServerScriptService.Admin.PurchaseHistoryServer (ฝั่งเกม)
COMMISSION_MIN_PRICE = 5
# เจ้าของแมพ (AdminConfig.OWNER_ID ฝั่งเกม) -- ของที่เจ้าของซื้อเองไม่นับเข้าค่าคอมเลย (เหมือน COMMISSION_EXCLUDED_IDS ใน PurchaseHistoryPanel.lua)
OWNER_ID = 8486039661
# ค่าคอมจริงที่จ่าย = 40% ของยอดที่เข้าเกณฑ์ (commissionBase คือยอด "ฐาน" ก่อนคูณเปอร์เซ็นต์ ไม่ใช่ยอดจ่ายจริง -- ยังไม่เคยคูณใน Studio เลย ทำตรงนี้ที่เดียว)
# 40% นี้แบ่งเป็น 2 ส่วน: คนซื้อได้ BUYER_RATE (buyerPay) + เจ้าของแมพได้ส่วนที่เหลือ (ownerPay) -- คิดจาก commissionPay ที่ปัดแล้ว ไม่ใช่คำนวณแยก 2 รอบ กันผลรวมคลาดเคลื่อนจากการปัดเศษซ้ำ
# (2026-11-10) คนซื้อ 20% -> 25% / เจ้าของแมพ 20% -> 15% -- ต้องตรงกับ ReplicatedStorage.PurchaseRates ฝั่งเกม
COMMISSION_RATE = 0.40
BUYER_RATE = 0.25
OWNER_RATE = COMMISSION_RATE - BUYER_RATE

def buyer_share(commission_pay):
    """ส่วนของคนซื้อจากค่าคอม 40% ที่ปัดแล้ว (= BUYER_RATE ของยอดฐาน)"""
    return round(commission_pay * BUYER_RATE / COMMISSION_RATE, 2)

def entry_earns_commission(e):
    # ของราคา 5 โรพอดีหรือต่ำกว่าไม่นับ (ตรงกับ entryEarnsCommission ฝั่งเกมที่ใช้ <= COMMISSION_MIN_PRICE)
    if (e.get("p") or 0) <= COMMISSION_MIN_PRICE:
        return False
    if e.get("tp") == "B":
        return True
    return not e.get("lim")


def fetch_commission_data():
    """สรุปยอดค่าคอมของทุกคน (totalSpent/commissionBase/purchaseCount/lastTs) จาก PurchaseBuyersIndex_v1 -- ยอดสะสมทั้งหมด ยังไม่หักส่วนที่จ่ายไปแล้ว"""
    ck = ("commission",)
    cached = cache_get(ck, 120)
    if cached is not None:
        return attach_avatars(cached)
    try:
        return _fetch_commission_data_fresh(ck)
    except Exception as e:
        # Roblox ล่มชั่วคราว -> ใช้ข้อมูลชุดล่าสุดที่โหลดสำเร็จแทน (ถ้ามี) ดีกว่าขึ้น error ทั้งหน้า
        stale = cache_get(ck, 24 * 3600)
        if stale is not None:
            print(f"[commission] fresh fetch failed, serving last good data: {e}")
            return attach_avatars(stale)
        raise


def _fetch_commission_data_fresh(ck):
    try:
        data = roblox_get(
            f"{BASE}/standard-datastores/datastore/entries/entry",
            {"datastoreName": COMMISSION_DS_NAME, "entryKey": COMMISSION_KEY}
        )
    except urllib.error.HTTPError as e:
        if e.code == 404:
            data = []
        else:
            raise
    if not isinstance(data, list):
        data = []
    data.sort(key=lambda x: x.get("lastTs", 0), reverse=True)

    attach_avatars(data)

    # commissionBase ใน index สะสมมาตั้งแต่ก่อนเปลี่ยนเกณฑ์ (เดิมนับของราคา 5 โรด้วย) -- คำนวณฐานใหม่จาก log จริงทุกชิ้นด้วยเกณฑ์ปัจจุบันแทน
    # (อ่านอย่างเดียว ไม่เขียนกลับ Roblox) ถ้าดึง log ไม่สำเร็จค่อยถอยไปใช้ตัวเลขใน index
    recomputed = None
    # (2026-12-15) วันซื้อล่าสุด + รายชื่อคนซื้อ อิงจาก log จริงด้วย (ไม่พึ่ง index อย่างเดียว)
    #   index ฝั่งเกมเป็นคีย์เดียวที่ทุกเซิร์ฟเขียนทับ → ช่วงซื้อพร้อมกันเยอะอาจเขียนไม่ทัน = lastTs ค้าง
    #   → "ยังไม่ได้ตัดยอด" คิดว่าไม่มียอดค้างทั้งที่มี · คนที่มี log แต่หลุดจาก index ก็เพิ่มกลับเข้ามา
    log_last = None
    log_rows = None
    try:
        recomputed = {}
        log_last = {}
        log_rows = {}
        for e in fetch_all_history(strict=True):
            uid = e["uid"]
            if entry_earns_commission(e):
                recomputed[uid] = recomputed.get(uid, 0) + (e.get("p") or 0)
            ts = e.get("ts") or 0
            if ts > log_last.get(uid, 0):
                log_last[uid] = ts
            r = log_rows.setdefault(uid, {"username": e.get("username") or str(uid), "totalSpent": 0, "purchaseCount": 0})
            r["totalSpent"] += (e.get("p") or 0)
            r["purchaseCount"] += 1
    except Exception as err:
        print(f"[commission] recompute from logs failed, using index commissionBase: {err}")
        recomputed = None
        log_last = None
        log_rows = None

    if log_last is not None:
        known = set()
        for b in data:
            uid = b.get("userId")
            known.add(uid)
            if log_last.get(uid, 0) > (b.get("lastTs") or 0):
                b["lastTs"] = log_last[uid]
        missing = [uid for uid in log_rows if uid not in known]
        if missing:
            print(f"[commission] {len(missing)} buyer(s) in logs but not in index -> added")
            extra = []
            for uid in missing:
                r = log_rows[uid]
                extra.append({
                    "userId": uid, "username": r["username"], "displayName": None,
                    "totalSpent": r["totalSpent"], "commissionBase": 0,
                    "purchaseCount": r["purchaseCount"], "lastTs": log_last.get(uid, 0),
                })
            attach_avatars(extra)
            data.extend(extra)
        data.sort(key=lambda x: x.get("lastTs", 0), reverse=True)

    for b in data:
        if recomputed is not None:
            b["commissionBase"] = recomputed.get(b.get("userId"), 0)
        # ของเจ้าของแมพเองไม่นับค่าคอม -- commissionBase ที่เก็บใน index มาจากฝั่งเกม (ยังไม่ได้กันเจ้าของไว้ตรงนั้น) เลยต้องกันตรงนี้แทน totalSpent/purchaseCount ยังโชว์จริงตามปกติ แค่ค่าคอมเป็น 0
        base = 0 if b.get("userId") == OWNER_ID else (b.get("commissionBase") or 0)
        b["commissionPay"] = round(base * COMMISSION_RATE, 2)
        b["buyerPay"] = buyer_share(b["commissionPay"])
        b["ownerPay"] = round(b["commissionPay"] - b["buyerPay"], 2)

    cache_set(ck, data)
    return data


def fetch_commission_data_ranged(from_ts, to_ts):
    """สรุปยอดค่าคอมเฉพาะที่ซื้อในช่วงวันที่ที่กำหนด (ไล่สแกนทุก entry จริงในช่วงนั้น ไม่ใช่ยอดสะสมทั้งหมด)"""
    entries = fetch_all_history(from_ts, to_ts, strict=True)
    byUid = {}
    for e in entries:
        uid = e["uid"]
        row = byUid.setdefault(uid, {
            "userId": uid, "username": e.get("username", str(uid)), "displayName": None,
            "totalSpent": 0, "commissionBase": 0, "purchaseCount": 0, "lastTs": 0,
        })
        row["totalSpent"] += (e.get("p") or 0)
        if uid != OWNER_ID and entry_earns_commission(e):  # ของเจ้าของแมพเองไม่นับค่าคอม
            row["commissionBase"] += (e.get("p") or 0)
        row["purchaseCount"] += 1
        row["lastTs"] = max(row["lastTs"], e.get("ts") or 0)

    data = list(byUid.values())
    data.sort(key=lambda x: x.get("lastTs", 0), reverse=True)

    attach_avatars(data)
    for b in data:
        b["commissionPay"] = round((b.get("commissionBase") or 0) * COMMISSION_RATE, 2)
        b["buyerPay"] = buyer_share(b["commissionPay"])
        b["ownerPay"] = round(b["commissionPay"] - b["buyerPay"], 2)

    return data


# log การซื้อผ่านหน้า Inspect ของ Roblox เอง (ปุ่ม "🛒 ซื้อชุดเต็ม") -- เขียนโดย PurchaseHistoryServer ฝั่งเกม
# แยกขาดจาก PurchaseLog_v1: ไม่นับเข้ายอดซื้อ/ค่าคอมในหน้าอื่นเลย หน้านี้อ่านอย่างเดียว
# แถว ev = open (กดเปิดหน้า Inspect) / buy (ตรวจเจอว่าซื้อ) / done (จบการเฝ้า) / skip
INSPECT_DS_NAME = "InspectPurchaseLog_v1"

def fetch_inspect_log():
    ck = ("inspect",)
    cached = cache_get(ck, 60)
    if cached is not None:
        return cached

    def fetch_key(key):
        try:
            uid = int(key[2:])
        except ValueError:
            return []
        try:
            data = roblox_get(
                f"{BASE}/standard-datastores/datastore/entries/entry",
                {"datastoreName": INSPECT_DS_NAME, "entryKey": key}
            )
        except urllib.error.HTTPError as e:
            if e.code != 404:
                print(f"[fetch_inspect {key}] HTTP {e.code}")
            return []
        except Exception as e:
            print(f"[fetch_inspect {key}] {e}")
            return []
        if not isinstance(data, list):
            return []
        for r in data:
            r["uid"] = uid
        return data

    rows = []
    with ThreadPoolExecutor(max_workers=10) as ex:
        for result in ex.map(fetch_key, list_all_keys(INSPECT_DS_NAME, "I_")):
            rows.extend(result)
    rows.sort(key=lambda r: r.get("ts") or 0, reverse=True)
    cache_set(ck, rows)
    return rows


CUTOFF_RE = __import__("re").compile(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2})?)?$")


def cutoff_from_ts(cut):
    """(2026-12-15) เวลา (epoch) ที่เริ่มนับยอดใหม่หลังตัดยอด (เวลาไทย)
    'YYYY-MM-DD' (แบบเดิม) = ตัดถึงสิ้นวันนั้น → นับใหม่ตั้งแต่เที่ยงคืนถัดไป
    'YYYY-MM-DDTHH:MM[:SS]' = ตัดยอดเป็นครั้ง ณ เวลานั้น → ซื้อหลังจากนั้นนับเป็นยอดใหม่ (วันเดียวกันก็ได้)"""
    if not cut:
        return 0
    tz = datetime.timezone(datetime.timedelta(hours=7))
    try:
        if "T" in cut:
            if len(cut) >= 19:
                d = datetime.datetime.strptime(cut[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=tz) + datetime.timedelta(seconds=1)
            else:
                d = datetime.datetime.strptime(cut[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=tz) + datetime.timedelta(minutes=1)
        else:
            d = datetime.datetime.strptime(cut, "%Y-%m-%d").replace(tzinfo=tz) + datetime.timedelta(days=1)
        return int(d.timestamp())
    except ValueError:
        return 0


def add_outstanding_commission(buyers, cutoffs, entries=None):
    """ค่าคอมส่วนลูกค้า (BUYER_RATE) ที่ยังค้างจ่าย = ส่วนของคนซื้อจากค่าคอม 40% จากยอดที่ซื้อหลังวันตัดยอด (หลังเที่ยงคืนของวันนั้น เวลาไทย) จนถึงตอนนี้
    คนที่ตัดยอดถึงวันซื้อล่าสุดแล้วได้ 0 ไม่ต้องดึง log; ไม่มีวันตัดยอดเลย = ค้างทั้งหมด"""
    tz = datetime.timezone(datetime.timedelta(hours=7))
    todo = {}
    for b in buyers:
        uid = b.get("userId")
        b["outstandingPay"] = 0
        b["outstandingOwner"] = 0
        if uid == OWNER_ID:
            continue
        cut = cutoffs.get(str(uid))
        from_ts = cutoff_from_ts(cut)  # (2026-12-15) รองรับตัดยอดเป็นครั้ง (วัน+เวลา)
        if (b.get("lastTsAll") or 0) < from_ts:
            continue
        todo[uid] = from_ts
    if entries is not None:
        # (2026-12-16) ใช้ log ที่โหลดไว้แล้ว (fetch_all_history) แทนการดึงทีละคน = เร็วขึ้นมาก · ใช้แค่หน้าดูยอด ไม่ใช้ตอนสร้างชุดจ่าย
        results = {uid: [] for uid in todo}
        for e in entries:
            uid = e.get("uid")
            if uid in todo and (e.get("ts") or 0) >= (todo[uid] or 0):
                results[uid].append(e)
    else:
        def work(item):
            uid, from_ts = item
            return uid, fetch_history(uid, from_ts=from_ts or None)
        with ThreadPoolExecutor(max_workers=8) as ex:
            results = dict(ex.map(work, todo.items()))
    for b in buyers:
        uid = b.get("userId")
        if uid not in results:
            continue
        entries = results[uid]
        if entries is None:
            b["outstandingPay"] = None  # ดึง log ไม่สำเร็จ
            b["outstandingOwner"] = None
            continue
        base = sum((e.get("p") or 0) for e in entries if entry_earns_commission(e))
        # คิดจาก 40% ที่ปัดแล้ว แบบเดียวกับ buyerPay กันผลรวมคลาดจากการปัดเศษซ้ำ
        _comm = round(base * COMMISSION_RATE, 2)
        b["outstandingPay"] = buyer_share(_comm)
        b["outstandingOwner"] = round(_comm - b["outstandingPay"], 2)  # (2026-12-15) ส่วนเจ้าของแมพ 15% ที่ยังไม่ตัดยอด


# ชื่อที่ index ในเกมไม่มี displayName (คนซื้อก่อน 17 ส.ค.) / เปลี่ยนชื่อไปแล้ว -- ใช้ค่าเดียวกับในไฟล์ ตัดยอดค่าคอม.numbers เดิม
SHEET_NAME_OVERRIDES = {
    10869734370: "NNEnter", 8950252430: "ONEMEEN", 9675242101: "BOVI", 2528205089: "aungdeknarak",
    7123181899: "SODA", 8925412419: "LOGAN_TADUKExHK999", 8965030687: "SDC_Lukpla", 9240613140: "Mumuu",
}
SHEET_USERNAME_OVERRIDES = {9675242101: "bovi_na"}


def payout_csv_rows():
    """(2026-12-16) ไฟล์ .csv สำหรับปุ่ม Upload .csv ในหน้า Payouts ของกลุ่ม (Creator Hub)
    คอลัมน์ userId,payoutInRobux · เฉพาะคนที่ยังไม่ได้ตัดยอด + อยู่กลุ่มแล้ว + ครบ 15 วัน (หรืออยู่มาก่อนเปิดระบบจดวัน = ไม่รู้วันที่)
    ยอด = ค้างจ่ายลูกค้า 25% ปัดลงเป็นจำนวนเต็ม (โรเป็นทศนิยมไม่ได้) · ไม่จ่ายเอง แค่สร้างไฟล์"""
    buyers = [dict(b) for b in fetch_commission_data()]
    cutoffs = load_cutoffs()
    for b in buyers:
        b["cutoffDate"] = cutoffs.get(str(b.get("userId")))
        b["lastTsAll"] = b.get("lastTs") or 0
    add_outstanding_commission(buyers, cutoffs)
    now = time.time()
    rows, skipped = [], {"notInGroup": 0, "under15": 0, "failed": 0}
    for b in buyers:
        uid = b.get("userId")
        if uid == OWNER_ID:
            continue
        pay = b.get("outstandingPay")
        if pay is None:
            skipped["failed"] += 1
            continue
        amt = int(math.floor(pay or 0))
        if amt <= 0:
            continue
        if b.get("inGroup") is not True:
            skipped["notInGroup"] += 1
            continue
        at = b.get("groupJoinAt") or 0
        if at and now - at < GROUP_WAIT_DAYS * 86400:
            skipped["under15"] += 1
            continue
        rows.append((uid, amt))
    rows.sort(key=lambda r: -r[1])
    return rows, skipped


# ==================== (2026-12-16) หน้า "จ่ายโร" (/payout/<token>) ====================
# ชุดจ่าย = รายชื่อ+ยอดที่ดาวน์โหลดเป็น .csv ไปอัปโหลดในหน้า Payouts ของกลุ่ม · เก็บประวัติใน gist ไฟล์ payouts.json
# ตัดยอด = ตั้งวันตัดยอดของคนในชุดเป็น "เวลาที่สร้างชุด" (ซื้อหลังจากนั้นยกไปรอบหน้า) · ไม่ถอยวันตัดยอดที่ใหม่กว่า
PAYOUTS_FILE = "payouts.json"
PAYOUTS_KEEP = 200
_payout_lock = threading.Lock()
TZ_TH = datetime.timezone(datetime.timedelta(hours=7))


def _read_payouts():
    f = (_gist_request("GET").get("files") or {}).get(PAYOUTS_FILE)
    content = (f or {}).get("content", "").strip()
    data = json.loads(content) if content else []
    return data if isinstance(data, list) else []


def _write_payouts(batches):
    content = json.dumps(batches[-PAYOUTS_KEEP:], ensure_ascii=False)
    _gist_request("PATCH", {"files": {PAYOUTS_FILE: {"content": content}}})


def save_cutoffs_bulk(updates):
    """{uid: date_str} เขียนรวดเดียว (อ่านค่าล่าสุดก่อนเสมอ) · คืน dict หลังเขียน"""
    global _cutoff_cache
    with _cutoff_lock:
        cutoffs = _read_cutoffs()
        for uid, d in updates.items():
            cutoffs[str(uid)] = d
        _write_cutoffs(cutoffs)
        _cutoff_cache = cutoffs
        return dict(cutoffs)


_payouts_cache = {"t": 0, "v": None}


def payouts_cached(ttl=30):
    c = _payouts_cache
    if c["v"] is not None and time.time() - c["t"] < ttl:
        return list(c["v"])
    v = _read_payouts()
    c["t"], c["v"] = time.time(), v
    return list(v)


def _payout_changed():
    _payouts_cache["v"] = None
    _cache.pop(("payoutPreview",), None)


def payout_preview(fresh=False):
    """คนที่ยังไม่ได้ตัดยอด แยก: พร้อมจ่าย / ยังไม่ครบ 15 วัน / ยังไม่เข้ากลุ่ม / อยู่ในชุดที่ยังไม่ตัดยอด
    fresh=False (หน้าดูยอด): ใช้ log ที่โหลดไว้แล้ว + จำผล 60 วิ = เร็ว · fresh=True (ตอนสร้างชุดจ่าย): ดึงยอดสดทีละคน"""
    if not fresh:
        hit = cache_get(("payoutPreview",), 60)
        if hit is not None:
            return hit
    buyers = [dict(b) for b in fetch_commission_data()]
    cutoffs = load_cutoffs()
    for b in buyers:
        b["cutoffDate"] = cutoffs.get(str(b.get("userId")))
        b["lastTsAll"] = b.get("lastTs") or 0
    entries = None
    if not fresh:
        try:
            entries = fetch_all_history(strict=True)
        except Exception as e:
            print(f"[payout_preview logs] {e}")
            entries = None
    add_outstanding_commission(buyers, cutoffs, entries)
    try:
        batches = payouts_cached() if not fresh else _read_payouts()
    except Exception as e:
        print(f"[payout_preview batches] {e}")
        batches = []
    pending_uids = {r["uid"] for bt in batches if bt.get("status") == "pending"
                    for r in bt.get("rows", []) if not r.get("settled")}
    now = time.time()
    ready, waiting, notgroup, inbatch, failed = [], [], [], [], []
    for b in buyers:
        uid = b.get("userId")
        if uid == OWNER_ID:
            continue
        pay = b.get("outstandingPay")
        name = b.get("displayName") or b.get("username") or str(uid)
        base = {"uid": uid, "name": name, "username": b.get("username") or "",
                "avatar": b.get("avatar") or "", "exact": pay}
        if pay is None:
            failed.append(base); continue
        amt = int(math.floor(pay or 0))
        if amt <= 0:
            continue
        base["amount"] = amt
        if uid in pending_uids:
            inbatch.append(base); continue
        if b.get("inGroup") is not True:
            notgroup.append(base); continue
        at = b.get("groupJoinAt") or 0
        if at and now - at < GROUP_WAIT_DAYS * 86400:
            base["daysLeft"] = int(math.ceil((at + GROUP_WAIT_DAYS * 86400 - now) / 86400))
            waiting.append(base); continue
        base["joinKnown"] = bool(at)
        ready.append(base)
    for lst in (ready, waiting, notgroup, inbatch):
        lst.sort(key=lambda r: -(r.get("amount") or 0))
    out = {"ready": ready, "waiting": waiting, "notInGroup": notgroup, "inBatch": inbatch, "failed": failed}
    if not fresh:
        cache_set(("payoutPreview",), out)
    return out


def payout_create_batch(uids=None):
    """สร้างชุดจ่ายจากคนที่พร้อมจ่ายตอนนี้ (หรือเฉพาะ uids ที่ติ๊ก) · คืน batch"""
    pv = payout_preview(fresh=True)  # ยอดสด กันตัดยอดทับของที่เพิ่งซื้อแต่ยังไม่ได้จ่าย
    rows = [r for r in pv["ready"] if (uids is None or r["uid"] in uids)]
    if not rows:
        raise ValueError("ไม่มีใครพร้อมรับโร")
    now = datetime.datetime.now(TZ_TH)
    batch = {
        "id": now.strftime("%Y%m%d-%H%M%S"),
        "created": int(now.timestamp()),
        "cutoff": now.strftime("%Y-%m-%dT%H:%M:%S"),
        "status": "pending",
        "rows": [{"uid": r["uid"], "name": r["name"], "username": r["username"], "amount": r["amount"],
                  "exact": r["exact"], "settled": False} for r in rows],
    }
    batch["total"] = sum(r["amount"] for r in batch["rows"])
    with _payout_lock:
        batches = _read_payouts()
        batches.append(batch)
        _write_payouts(batches)
    _payout_changed()
    return batch


def payout_settle(batch_id, uids=None):
    """จ่ายแล้ว → ตัดยอดคนในชุด (ทั้งชุด หรือเฉพาะ uids) เป็นเวลาที่สร้างชุด"""
    with _payout_lock:
        batches = _read_payouts()
        bt = next((b for b in batches if b.get("id") == batch_id), None)
        if not bt:
            raise ValueError("ไม่เจอชุดนี้")
        if bt.get("status") == "cancelled":
            raise ValueError("ชุดนี้ยกเลิกไปแล้ว")
        cur = load_cutoffs()
        new_ts = cutoff_from_ts(bt["cutoff"])
        updates, done = {}, 0
        for r in bt["rows"]:
            if r.get("settled") or (uids is not None and r["uid"] not in uids):
                continue
            old = cur.get(str(r["uid"]))
            if not old or cutoff_from_ts(old) < new_ts:  # ไม่ถอยวันตัดยอดที่ใหม่กว่า
                updates[r["uid"]] = bt["cutoff"]
            r["settled"] = True
            r["settledAt"] = int(time.time())
            done += 1
        if updates:
            save_cutoffs_bulk(updates)
        if all(r.get("settled") for r in bt["rows"]):
            bt["status"] = "settled"
        _write_payouts(batches)
    _payout_changed()
    _cache.pop(("commission",), None)
    return {"settled": done, "batch": bt}


def payout_cancel(batch_id):
    with _payout_lock:
        batches = _read_payouts()
        bt = next((b for b in batches if b.get("id") == batch_id), None)
        if not bt:
            raise ValueError("ไม่เจอชุดนี้")
        if any(r.get("settled") for r in bt["rows"]):
            raise ValueError("ชุดนี้ตัดยอดไปแล้วบางคน ยกเลิกไม่ได้")
        bt["status"] = "cancelled"
        _write_payouts(batches)
    _payout_changed()
    return bt


def payout_csv_bytes(bt):
    rows = [r for r in bt["rows"] if not r.get("settled")] or bt["rows"]
    return ("userId,payoutInRobux\n" + "".join(f"{r['uid']},{r['amount']}\n" for r in rows)).encode("utf-8")


# ==================== (2026-12-19) ประวัติคืนโรทั้งหมด (/payhistory/<token>) ====================
# ตัดยอดเองทีละคน (ปุ่มวันตัดยอดในหน้าค่าคอม · ใช้ตอนจ่ายผ่าน Roblox Plus) เดิมจำแค่ "วันตัดยอดล่าสุด" → ตอนนี้จดทุกครั้งใน gist ไฟล์ manual_payouts.json
#   ยอด = ส่วนลูกค้า 25% ของยอดที่ซื้อระหว่างวันตัดยอดเดิม → วันตัดยอดใหม่ (คิดแบบเดียวกับยอดค้างจ่าย)
# หน้าประวัติ = จ่ายผ่านกลุ่ม (ชุดใน payouts.json ที่ตัดยอดแล้ว) + ตัดยอดเอง เรียงตามเวลาล่าสุดก่อน
MANUAL_FILE = "manual_payouts.json"
MANUAL_KEEP = 3000


def _read_manual():
    f = (_gist_request("GET").get("files") or {}).get(MANUAL_FILE)
    content = (f or {}).get("content", "").strip()
    data = json.loads(content) if content else []
    return data if isinstance(data, list) else []


def record_manual_cutoff(uid, old_cut, new_cut):
    """จดการตัดยอดเอง 1 ครั้ง (เรียกใน thread หลังบันทึกวันตัดยอดสำเร็จ) · พังก็ไม่กระทบการตัดยอด"""
    try:
        if (old_cut or None) == (new_cut or None):
            return
        name, username = str(uid), ""
        try:
            for b in fetch_commission_data():
                if b.get("userId") == uid:
                    name = b.get("displayName") or b.get("username") or name
                    username = b.get("username") or ""
                    break
        except Exception:
            pass
        old_ts, new_ts = cutoff_from_ts(old_cut), cutoff_from_ts(new_cut)
        rec = {"id": f"m{int(time.time()*1000)}-{uid}", "at": int(time.time()), "uid": uid, "name": name,
               "username": username, "from": old_cut or None, "to": new_cut or None, "method": "plus"}
        if not new_cut:
            rec.update(kind="clear", amount=0, exact=0)
        elif new_ts <= old_ts:
            rec.update(kind="back", amount=0, exact=0)
        else:
            entries = fetch_history(uid, from_ts=old_ts or None, to_ts=new_ts - 1)
            if entries is None:
                rec.update(kind="cut", amount=None, exact=None, note="ดึงรายการซื้อไม่สำเร็จ")
            else:
                base = sum((e.get("p") or 0) for e in entries if entry_earns_commission(e))
                exact = buyer_share(round(base * COMMISSION_RATE, 2))
                rec.update(kind="cut", exact=exact, amount=int(math.floor(exact)), base=base,
                           count=sum(1 for e in entries if entry_earns_commission(e)))
        with _payout_lock:
            data = _read_manual()
            data.append(rec)
            content = json.dumps(data[-MANUAL_KEEP:], ensure_ascii=False)
            _gist_request("PATCH", {"files": {MANUAL_FILE: {"content": content}}})
        _cache.pop(("payHistory",), None)
    except Exception as e:
        print(f"[record_manual_cutoff {uid}] {e}")


# ==================== (2026-12-19) ดักยอดจ่ายโรจากกลุ่มอัตโนมัติ ====================
# สคริปต์ Tampermonkey (payout_sync.user.js) บนหน้า Creator Hub อ่าน "บันทึกกลุ่ม" (audit log: Spend Group Funds) ด้วยการล็อกอินของเจ้าของ
# แล้วส่งมาที่ POST /api/payout/sync (ต้องใช้รหัสเว็บ) → ตรงกับคนในไฟล์จ่ายโร (ชื่อ + ยอดตรง) = กด "จ่ายแล้ว ตัดยอด" ให้เอง
# ไม่ตรงไฟล์ (ส่งเองในหน้า Payouts) = บันทึกเข้าประวัติคืนโรอย่างเดียว ไม่เปลี่ยนวันตัดยอด · กันซ้ำด้วย id ของรายการ
GROUP_SENDS_FILE = "group_sends.json"
OWNER_NAMES = {"tangsan", "tungsansl"}
SYNC_OVER_MAX = 5  # ส่งเกินยอดค้างได้ไม่เกินกี่โรถึงจะนับเป็นการคืนโรแล้วตัดยอดให้
SYNC_RE = __import__("re").compile(r"([^,]+?)\s*\((\d+)\)")


def _read_group_sends():
    f = (_gist_request("GET").get("files") or {}).get(GROUP_SENDS_FILE)
    content = (f or {}).get("content", "").strip()
    data = json.loads(content) if content else {}
    return data if isinstance(data, dict) else {}


def parse_payout_desc(desc):
    """'one-time payout of Robux from group funds to JAA (147), KDST_OVL (92)' → [("JAA",147), ("KDST_OVL",92)]"""
    if not isinstance(desc, str):
        return []
    low = desc.lower()
    k = low.find(" to ")
    if "payout" not in low or k < 0:
        return []
    return [(m.group(1).strip(), int(m.group(2))) for m in SYNC_RE.finditer(desc[k + 4:])]


def payout_sync(entries):
    """entries = [{id, at, desc}] จาก audit log
    (2026-12-19) เจ้าของขอให้ "กดยืนยันก่อน" → เจอการจ่ายที่น่าจะเป็นการคืนโร = เก็บเป็นรายการรอยืนยัน (ยังไม่ตัดยอด)
    ไปกด ✓ ยืนยัน / ✗ ไม่ใช่ ในหน้าจ่ายโร · ไม่ใช่ลูกค้า = ไม่สนใจ · ยอดไม่เข้าเกณฑ์ = บันทึกในประวัติแบบไม่นับ"""
    pending, recorded, skipped = [], [], 0
    by_name, dup_names, by_uid = {}, set(), {}
    try:
        for b in fetch_commission_data():
            by_uid[b.get("userId")] = b
            for nm in {(b.get("displayName") or "").lower(), (b.get("username") or "").lower()} - {""}:
                if nm in by_name and by_name[nm].get("userId") != b.get("userId"):
                    dup_names.add(nm)
                by_name.setdefault(nm, b)
    except Exception as e:
        print(f"[payout_sync names] {e}")
    with _payout_lock:
        seen = _read_group_sends()
        batches = _read_payouts()
    cur_cuts = load_cutoffs()
    new_seen = {}
    for ent in entries[:400]:
        eid = str(ent.get("id") or "")[:120]
        at = int(ent.get("at") or 0)
        plus = ent.get("plus") if isinstance(ent.get("plus"), dict) else None
        if plus:
            # (2026-12-19) ส่งผ่าน Roblox Plus (โอนจากบัญชีส่วนตัว) · รู้ userId คนรับแน่นอน
            try:
                items = [(str(plus.get("name") or "")[:40], int(plus.get("amount")), int(plus.get("uid")))]
            except (TypeError, ValueError):
                continue
        else:
            items = [(n, a, None) for n, a in parse_payout_desc(ent.get("desc"))]
        if not eid or not at or not items:
            continue
        for idx, (name, amt, puid) in enumerate(items):
            key = f"{eid}#{idx}"
            if key in seen or key in new_seen:
                skipped += 1
                continue
            if amt <= 0:
                continue
            if name.lower() in OWNER_NAMES:
                new_seen[key] = {"skip": "owner"}
                continue
            # ตรงกับคนในไฟล์จ่ายโร (ชื่อ + ยอด) · ไฟล์สร้างก่อนจ่าย (เผื่อเวลาคลาด 10 นาที)
            match = None
            for bt in ([] if puid else reversed(batches)):
                if bt.get("status") == "cancelled" or (bt.get("created") or 0) > at + 600:
                    continue
                for r in bt.get("rows", []):
                    if int(r.get("amount") or -1) == amt and name.lower() in {(r.get("name") or "").lower(), (r.get("username") or "").lower()}:
                        match = (bt, r)
                        break
                if match:
                    break
            if match:
                bt, r = match
                if r.get("settled"):
                    new_seen[key] = {"batch": bt["id"], "uid": r.get("uid"), "done": True}
                else:
                    rec = {"at": at, "name": r.get("name") or name, "username": r.get("username") or "", "uid": r.get("uid"),
                           "amount": amt, "desc": str(ent.get("desc"))[:300], "cut": "pending",
                           "plan": {"type": "batch", "batch": bt["id"]}, "why": "ตรงกับไฟล์จ่ายโร " + bt["id"]}
                    new_seen[key] = rec
                    pending.append({"name": rec["name"], "amount": amt})
                continue
            b = (by_uid.get(puid) or {}) if puid else (by_name.get(name.lower()) or {})
            if not b:
                new_seen[key] = {"skip": "not_buyer"}  # ไม่ใช่ลูกค้า (เช่น ส่งให้เพื่อน) = ไม่เกี่ยว
                continue
            rec = {"at": at, "name": b.get("displayName") or name, "username": b.get("username") or "",
                   "uid": b.get("userId"), "amount": amt, "desc": str(ent.get("desc") or "")[:300],
                   "method": "plus" if puid else "group"}
            if not puid and name.lower() in dup_names:
                new_seen[key] = rec
                rec["cut"] = "no"; rec["why"] = "มีลูกค้าชื่อซ้ำกัน ไม่รู้ว่าเป็นใคร"
                recorded.append({"name": name, "amount": amt}); continue
            uid = b["userId"]
            old_cut = cur_cuts.get(str(uid))
            from_ts = cutoff_from_ts(old_cut)
            if from_ts and at < from_ts:
                new_seen[key] = {"skip": "already_cut", "uid": uid}  # ตัดยอดเองไปแล้ว (มีในประวัติแบบตัดยอดรายคนอยู่แล้ว)
                continue
            new_seen[key] = rec
            ents = fetch_history(uid, from_ts=from_ts or None, to_ts=at)
            if ents is None:
                rec["cut"] = "no"; rec["why"] = "ดึงรายการซื้อไม่สำเร็จ"
                recorded.append({"name": name, "amount": amt}); continue
            base = sum((e.get("p") or 0) for e in ents if entry_earns_commission(e))
            owed = buyer_share(round(base * COMMISSION_RATE, 2))
            rec["owed"] = owed
            fo = math.floor(owed)
            if fo > 0 and fo <= amt <= fo + SYNC_OVER_MAX:
                rec["cut"] = "pending"
                rec["plan"] = {"type": "manual", "to": datetime.datetime.fromtimestamp(at, TZ_TH).strftime("%Y-%m-%dT%H:%M:%S")}
                rec["why"] = ("ส่ง Roblox Plus" if puid else "ส่งเอง") + f" · ยอดค้าง {owed}"
                pending.append({"name": rec["name"], "amount": amt})
            else:
                rec["cut"] = "no"
                rec["why"] = ("ไม่มียอดค้าง" if fo <= 0 else f"จ่ายน้อยกว่ายอดค้าง ({owed})" if amt < fo
                              else f"ยอดไม่ตรงยอดค้าง ({owed}) · อาจไม่ใช่การคืนโร")
                recorded.append({"name": name, "amount": amt})
    if new_seen:
        with _payout_lock:
            cur = _read_group_sends()
            cur.update(new_seen)
            cutoff = time.time() - 120 * 86400
            cur = {k: v for k, v in cur.items() if not (isinstance(v, dict) and v.get("at") and v["at"] < cutoff and v.get("cut") != "pending")}
            _gist_request("PATCH", {"files": {GROUP_SENDS_FILE: {"content": json.dumps(cur, ensure_ascii=False)}}})
        _cache.pop(("payHistory",), None)
        _payout_changed()
    total_pending = sum(1 for v in {**seen, **new_seen}.values() if isinstance(v, dict) and v.get("cut") == "pending")
    return {"pending": pending, "recorded": recorded, "skipped": skipped, "waiting": total_pending}


# ---------- ลิมิตส่งโร Roblox Plus (10,000 / 30 วัน · 5,000 / วัน) ----------
PLUS_LIMIT_FILE = "plus_limit.json"
PLUS_MONTH, PLUS_DAY = 10000, 5000
_plus_mem = {}


def plus_limit_save(body):
    sends = []
    for x in (body.get("sends") or [])[:1000]:
        try:
            at, amt = int(x[0]), int(abs(float(x[1])))
        except Exception:
            continue
        if at > 0 and amt > 0:
            sends.append([at, amt])
    now = int(time.time())
    sends = sorted(s for s in sends if s[0] >= now - 31 * 86400)
    list30 = sum(a for t, a in sends if t >= now - 30 * 86400)
    try:
        tot30 = int(abs(float(body.get("sent30") or 0)))
    except Exception:
        tot30 = 0
    rec = {"updatedAt": now, "sends": sends, "extra": max(0, tot30 - list30), "sent30": tot30}
    with _payout_lock:
        _gist_request("PATCH", {"files": {PLUS_LIMIT_FILE: {"content": json.dumps(rec)}}})
    _plus_mem["rec"] = rec
    return plus_limit_view()


def plus_limit_view():
    rec = _plus_mem.get("rec")
    if rec is None:
        f = (_gist_request("GET").get("files") or {}).get(PLUS_LIMIT_FILE)
        c = (f or {}).get("content", "").strip()
        rec = json.loads(c) if c else {}
        _plus_mem["rec"] = rec
    if not rec:
        return {"has": False, "monthLimit": PLUS_MONTH, "dayLimit": PLUS_DAY}
    now = int(time.time())
    sends = rec.get("sends") or []
    win = [(t, a) for t, a in sends if t > now - 30 * 86400]
    used30 = sum(a for _, a in win)
    # ส่วนที่ดึงรายการไม่ครบ (ถ้ามี) นับไว้จนครบ 30 วันนับจากวันที่อัปเดต
    extra = rec.get("extra") or 0
    if extra and now - rec.get("updatedAt", now) < 30 * 86400:
        used30 += extra
    used24 = sum(a for t, a in sends if t > now - 86400)
    releases = [{"at": t + 30 * 86400, "amount": a} for t, a in win][:300]
    left30, left24 = max(0, PLUS_MONTH - used30), max(0, PLUS_DAY - used24)
    return {"has": True, "updatedAt": rec.get("updatedAt"), "monthLimit": PLUS_MONTH, "dayLimit": PLUS_DAY,
            "used30": used30, "left30": left30, "used24": used24, "left24": left24,
            "canSend": min(left30, left24), "releases": releases}


def payout_pending_list():
    gs = _read_group_sends()
    out = [dict(v, key=k) for k, v in gs.items() if isinstance(v, dict) and v.get("cut") == "pending"]
    out.sort(key=lambda x: -(x.get("at") or 0))
    return out


def payout_confirm(key, ok):
    """✓ ยืนยัน = ตัดยอดตามแผน (ชุดจ่าย → กดจ่ายแล้วตัดยอดคนนั้น · ส่งเอง → วันตัดยอด = เวลาที่จ่าย ไม่ถอยหลัง) · ✗ = ไม่ใช่การคืนโร"""
    with _payout_lock:
        gs = _read_group_sends()
    rec = gs.get(key)
    if not isinstance(rec, dict) or rec.get("cut") != "pending":
        raise ValueError("ไม่เจอรายการนี้ หรือจัดการไปแล้ว")
    if ok:
        plan = rec.get("plan") or {}
        if plan.get("type") == "batch":
            payout_settle(plan["batch"], {rec["uid"]})
        elif plan.get("type") == "manual":
            cur = load_cutoffs().get(str(rec["uid"]))
            if not cur or cutoff_from_ts(cur) < cutoff_from_ts(plan["to"]):
                save_cutoffs_bulk({rec["uid"]: plan["to"]})
            _cache.pop(("commission",), None)
        rec["cut"] = "yes"
    else:
        rec["cut"] = "no"; rec["why"] = "เจ้าของกดว่าไม่ใช่การคืนโร"
    rec["decidedAt"] = int(time.time())
    with _payout_lock:
        cur = _read_group_sends()
        cur[key] = rec
        _gist_request("PATCH", {"files": {GROUP_SENDS_FILE: {"content": json.dumps(cur, ensure_ascii=False)}}})
    _cache.pop(("payHistory",), None)
    _payout_changed()
    return rec


def payout_history():
    hit = cache_get(("payHistory",), 30)
    if hit is not None:
        return hit
    rows = []
    for bt in payouts_cached():
        if bt.get("status") == "cancelled":
            continue
        for r in bt.get("rows", []):
            if not r.get("settled"):
                continue
            rows.append({"t": r.get("settledAt") or bt.get("created") or 0, "method": "group", "kind": "cut",
                         "uid": r.get("uid"), "name": r.get("name"), "username": r.get("username") or "",
                         "amount": r.get("amount"), "exact": r.get("exact"), "ref": bt.get("id"), "to": bt.get("cutoff")})
    try:
        manual = _read_manual()
    except Exception as e:
        print(f"[payout_history manual] {e}")
        manual = []
    for m in manual:
        rows.append({"t": m.get("at") or 0, "method": m.get("method") or "plus", "kind": m.get("kind") or "cut",
                     "uid": m.get("uid"), "name": m.get("name"), "username": m.get("username") or "",
                     "amount": m.get("amount"), "exact": m.get("exact"), "from": m.get("from"), "to": m.get("to"),
                     "count": m.get("count"), "note": m.get("note"), "id": m.get("id"), "manual": bool(m.get("manual"))})
    try:
        gs = _read_group_sends()
    except Exception as e:
        print(f"[payout_history group_sends] {e}")
        gs = {}
    for k, g in gs.items():
        if not isinstance(g, dict) or "amount" not in g:
            continue
        if (g.get("plan") or {}).get("type") == "batch" and g.get("cut") == "yes":
            continue  # ยืนยันแล้ว = แสดงเป็นแถวของชุดจ่ายอยู่แล้ว
        rows.append({"t": g.get("at") or 0, "method": "plus" if g.get("method") == "plus" else "group", "kind": "cut" if g.get("cut") == "yes" else ("pending" if g.get("cut") == "pending" else "unmatched"), "uid": g.get("uid") or 0,
                     "name": g.get("name"), "username": g.get("username") or "", "amount": g.get("amount"),
                     "exact": g.get("amount"), "ref": None,
                     "note": (("ส่ง Roblox Plus" if g.get("method") == "plus" else "ส่งเองในหน้า Payouts") + " · ตัดยอดแล้ว" if g.get("cut") == "yes"
                              else "รอกดยืนยันในหน้าจ่ายโร · " + (g.get("why") or "") if g.get("cut") == "pending"
                              else ("ส่ง Roblox Plus" if g.get("method") == "plus" else "ส่งเองในหน้า Payouts") + " · ยังไม่ได้ตัดยอด" + (f" ({g.get('why')})" if g.get("why") else ""))})
    rows.sort(key=lambda x: -(x.get("t") or 0))
    out = {"rows": rows, "since": min((m.get("at") or 0) for m in manual) if manual else None}
    cache_set(("payHistory",), out)
    return out


def commission_sheet_rows():
    """แถวสำหรับไฟล์ดาวน์โหลด: [ชื่อ, username, userId, วันตัดยอด, วันซื้อล่าสุด (เวลาไทย), ค้างจ่าย] เรียงตามวันตัดยอด แล้ววันซื้อล่าสุด ใหม่ → เก่า"""
    tz = datetime.timezone(datetime.timedelta(hours=7))
    buyers = [dict(b) for b in fetch_commission_data()]
    cutoffs = load_cutoffs()
    for b in buyers:
        b["cutoffDate"] = cutoffs.get(str(b.get("userId")))
        b["lastTsAll"] = b.get("lastTs") or 0
    add_outstanding_commission(buyers, cutoffs)
    rows = []
    for b in buyers:
        uid = b.get("userId")
        ts = b.get("lastTsAll")
        rows.append([
            b.get("displayName") or SHEET_NAME_OVERRIDES.get(uid) or b.get("username") or str(uid),
            SHEET_USERNAME_OVERRIDES.get(uid) or b.get("username") or "",
            str(uid),
            (b.get("cutoffDate") or "").replace("T", " "),
            datetime.datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d") if ts else "",
            b.get("outstandingPay"),
        ])
    rows.sort(key=lambda r: (r[3], r[4]), reverse=True)
    return rows


def build_xlsx(headers, rows, sheet_name):
    """สร้างไฟล์ .xlsx ขั้นต่ำด้วย zipfile (ไม่ต้องลง library) -- คอลัมน์ที่เป็น 'YYYY-MM-DD' กลายเป็นวันที่จริง, ตัวเลขเป็นตัวเลข, ที่เหลือเป็นข้อความ"""
    import io, zipfile, re
    from xml.sax.saxutils import escape
    epoch = datetime.date(1899, 12, 30)
    def col(i):
        s = ""
        i += 1
        while i:
            i, r = divmod(i - 1, 26)
            s = chr(65 + r) + s
        return s
    def cell(ref, v, header=False):
        if header:
            return f'<c r="{ref}" t="inlineStr" s="2"><is><t>{escape(str(v))}</t></is></c>'
        if v is None or v == "":
            return ""
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return f'<c r="{ref}"><v>{v}</v></c>'
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            serial = (datetime.date.fromisoformat(v) - epoch).days
            return f'<c r="{ref}" s="1"><v>{serial}</v></c>'
        return f'<c r="{ref}" t="inlineStr"><is><t>{escape(v)}</t></is></c>'
    xml_rows = ['<row r="1">' + "".join(cell(f"{col(i)}1", h, True) for i, h in enumerate(headers)) + "</row>"]
    for n, r in enumerate(rows, 2):
        xml_rows.append(f'<row r="{n}">' + "".join(cell(f"{col(i)}{n}", v) for i, v in enumerate(r)) + "</row>")
    widths = [24, 24, 16, 18, 18, 22]
    cols = "".join(f'<col min="{i+1}" max="{i+1}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths[:len(headers)]))
    sheet = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
             '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
             f'<cols>{cols}</cols><sheetData>{"".join(xml_rows)}</sheetData></worksheet>')
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
              '<numFmts count="1"><numFmt numFmtId="164" formatCode="dd/mm/yyyy"/></numFmts>'
              '<fonts count="2"><font><sz val="12"/><name val="Calibri"/></font><font><b/><sz val="12"/><name val="Calibri"/></font></fonts>'
              '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
              '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
              '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
              '<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
              '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
              '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
              '</styleSheet>')
    files = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            '</Types>',
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>',
        "xl/workbook.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets><sheet name="{escape(sheet_name)}" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '</Relationships>',
        "xl/worksheets/sheet1.xml": sheet,
        "xl/styles.xml": styles,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


SHEET_HEADERS = ["ชื่อ", "ไอดี (username)", "รหัสไอดี", "วันที่ตัดยอดล่าสุด", "วันที่ซื้อล่าสุด", "ค่าคอมค้างจ่าย (Robux)"]


HTML = """<!DOCTYPE html>
<html lang="th">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Purchase History</title><link rel="icon" type="image/png" href="data:image/png;base64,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"><link rel="apple-touch-icon" href="data:image/png;base64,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">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#f0f2f7;color:#1a1a2e;font-family:'Segoe UI',sans-serif;padding:28px 16px}
h1{color:#1a1a2e;font-size:22px;font-weight:700;margin-bottom:4px}
.sub{color:#888;font-size:12px;margin-bottom:22px}
.card{background:#fff;border:1px solid #e4e6ef;border-radius:14px;padding:20px;max-width:780px;margin:0 auto 14px;box-shadow:0 1px 4px rgba(0,0,0,.06)}
.card-title{font-size:11px;color:#aaa;text-transform:uppercase;letter-spacing:.8px;margin-bottom:14px;font-weight:600}
.search-row{display:flex;gap:8px}
.search-row input{flex:1;padding:10px 14px;background:#f7f8fc;border:1.5px solid #e4e6ef;border-radius:9px;color:#1a1a2e;font-size:14px;outline:none}
.search-row input:focus{border-color:#4f8ef7;background:#fff}
.search-row input::placeholder{color:#bbb}
.btn{padding:10px 24px;background:#4f8ef7;border:none;border-radius:9px;color:#fff;font-size:13px;font-weight:700;cursor:pointer}
.btn:hover{background:#3a7de8}.btn:disabled{background:#ccc;cursor:default}
.date-row{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end;margin-top:14px}
.fg{display:flex;flex-direction:column;gap:4px}
.fg label{font-size:11px;color:#aaa;text-transform:uppercase;letter-spacing:.5px;font-weight:600}
input[type=date]{padding:8px 10px;background:#f7f8fc;border:1.5px solid #e4e6ef;border-radius:9px;color:#1a1a2e;font-size:13px;outline:none}
input[type=date]:focus{border-color:#4f8ef7}
.qrow{display:flex;gap:6px;align-items:flex-end}
.qbtn{padding:8px 14px;background:#f7f8fc;border:1.5px solid #e4e6ef;border-radius:9px;color:#888;font-size:12px;cursor:pointer;font-weight:600}
.qbtn:hover{border-color:#4f8ef7;color:#4f8ef7}
.qbtn.active{background:#4f8ef7;color:#fff;border-color:#4f8ef7}
.player-info{max-width:780px;margin:0 auto 8px;font-size:13px;color:#4f8ef7;font-weight:600;min-height:18px}
.status{max-width:780px;margin:0 auto 10px;font-size:13px;color:#aaa;min-height:16px}
.status.err{color:#ef4444}.status.ok{color:#22c55e}
.stats{max-width:780px;margin:0 auto 14px;display:flex;gap:10px}
.stat{flex:1;background:#fff;border:1px solid #e4e6ef;border-radius:12px;padding:14px;text-align:center;box-shadow:0 1px 3px rgba(0,0,0,.04)}
.stat .val{font-size:22px;font-weight:700;color:#4f8ef7}
.stat .lbl{font-size:11px;color:#aaa;margin-top:3px;font-weight:600;text-transform:uppercase;letter-spacing:.5px}
.tbl-wrap{max-width:780px;margin:0 auto;overflow-x:auto}
table{width:100%;border-collapse:separate;border-spacing:0 5px;font-size:13px}
thead th{padding:6px 14px;color:#bbb;font-size:11px;text-transform:uppercase;letter-spacing:.5px;text-align:left;font-weight:600}
tbody tr{background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.05)}
tbody tr:hover{box-shadow:0 2px 8px rgba(79,142,247,.15)}
td{padding:11px 14px;border-top:1px solid #f0f2f7;border-bottom:1px solid #f0f2f7}
td:first-child{border-left:1px solid #f0f2f7;border-radius:10px 0 0 10px}
td:last-child{border-right:1px solid #f0f2f7;border-radius:0 10px 10px 0}
.thumb{width:54px;height:54px;border-radius:8px;object-fit:cover;background:#f0f2f7;display:block}
.item-name{color:#1a1a2e;font-weight:600}
.price{color:#f59e0b;font-weight:700}
.badge{display:inline-block;padding:3px 9px;border-radius:6px;font-size:11px;font-weight:700}
.ba{background:#eff6ff;color:#3b82f6}.bb{background:#f5f3ff;color:#7c3aed}
.date-cell{color:#1a1a2e;font-size:13px;font-weight:500}
.creator{color:#888;font-size:12px}
.time-cell{color:#aaa;font-size:12px;margin-top:2px}
.player-col{color:#4f8ef7;font-size:12px;font-weight:600}

/* Login overlay */
#loginOverlay{position:fixed;inset:0;background:#f0f2f7;display:flex;align-items:center;justify-content:center;z-index:999}
.login-card{background:#fff;border:1px solid #e4e6ef;border-radius:16px;padding:32px;width:320px;box-shadow:0 4px 20px rgba(0,0,0,.08);text-align:center}
.login-card h2{font-size:18px;color:#1a1a2e;margin-bottom:6px}
.login-card p{font-size:12px;color:#aaa;margin-bottom:20px}
.login-card input{width:100%;padding:10px 14px;background:#f7f8fc;border:1.5px solid #e4e6ef;border-radius:9px;color:#1a1a2e;font-size:14px;outline:none;margin-bottom:12px;text-align:center;letter-spacing:2px}
.login-card input:focus{border-color:#4f8ef7}
.login-btn{width:100%;padding:11px;background:#4f8ef7;border:none;border-radius:9px;color:#fff;font-size:14px;font-weight:700;cursor:pointer}
.login-btn:hover{background:#3a7de8}
.login-err{color:#ef4444;font-size:12px;margin-top:8px;min-height:16px}
</style>
</head>
<body>

<!-- Login -->
<div id="loginOverlay">
  <div class="login-card">
    <h2>Purchase History</h2>
    <p>กรอกรหัสผ่านเพื่อเข้าใช้งาน</p>
    <input type="password" id="pwInput" placeholder="Password" onkeydown="if(event.key==='Enter')doLogin()">
    <button class="login-btn" onclick="doLogin()">เข้าสู่ระบบ</button>
    <div class="login-err" id="loginErr"></div>
  </div>
</div>

<div style="max-width:780px;margin:0 auto 18px">
  <h1>Purchase History</h1>
  <div class="sub">ค้นหาประวัติการซื้อรายผู้เล่น</div>
</div>

<div class="card">
  <div class="card-title">ค้นหาผู้เล่น</div>
  <div class="search-row">
    <input id="query" placeholder="ชื่อ Player หรือ User ID..." onkeydown="if(event.key==='Enter')search()">
    <button class="btn" id="searchBtn" onclick="search()">ค้นหา</button>
  </div>
  <div class="date-row">
    <div class="fg"><label>จากวันที่</label><input type="date" id="fromDate"></div>
    <div class="fg"><label>ถึงวันที่</label><input type="date" id="toDate"></div>
    <div class="qrow">
      <button class="qbtn" onclick="quickFilter(1)">วันนี้</button>
      <button class="qbtn" onclick="quickFilter(7)">7 วัน</button>
      <button class="qbtn" onclick="quickFilter(30)">30 วัน</button>
      <button class="qbtn active" onclick="quickFilter(0)">ทั้งหมด</button>
    </div>
    <div class="qrow">
      <button class="qbtn" id="sortHighBtn" onclick="sortByPrice('desc')">ราคา: สูง → ต่ำ</button>
      <button class="qbtn" id="sortLowBtn" onclick="sortByPrice('asc')">ราคา: ต่ำ → สูง</button>
    </div>
  </div>
</div>

<div class="player-info" id="playerInfo"></div>
<div class="status" id="status"></div>
<div class="stats" id="statsRow" style="display:none">
  <div class="stat"><div class="val" id="sTotal">0</div><div class="lbl">รายการ</div></div>
  <div class="stat"><div class="val" id="sRevenue">0</div><div class="lbl">Robux รวม</div></div>
</div>
<div class="tbl-wrap">
  <table id="tbl" style="display:none">
    <thead><tr><th style="width:66px"></th><th>ผู้เล่น</th><th>สินค้า</th><th>ผู้สร้าง</th><th>ราคา</th><th>ประเภท</th><th>วันที่</th><th>เวลา</th></tr></thead>
    <tbody id="tbody"></tbody>
  </table>
</div>

<script>
let _pw = ''
let _items = []
let _itemMap = {}
let _defaultUsername = ''
let _sortMode = null
function pad(n){return String(n).padStart(2,'0')}
function fmtParts(ts){
  const d=new Date(ts*1000)
  return {
    date:`${pad(d.getDate())}/${pad(d.getMonth()+1)}/${d.getFullYear()}`,
    time:`${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
  }
}
function toISO(ts){const d=new Date(ts*1000);return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}`}
function dateToTs(s,end=false){
  if(!s)return ''
  const[y,m,d]=s.split('-').map(Number)
  return Math.floor(new Date(y,m-1,d,end?23:0,end?59:0,end?59:0).getTime()/1000)
}

async function doLogin(){
  const pw=document.getElementById('pwInput').value
  const res=await fetch('/api/auth',{headers:{'X-Password':pw}})
  if(res.ok){_pw=pw;document.getElementById('loginOverlay').style.display='none'}
  else{document.getElementById('loginErr').textContent='รหัสผ่านไม่ถูกต้อง'}
}

function quickFilter(days){
  document.querySelectorAll('.qbtn').forEach(b=>b.classList.remove('active'))
  event.target.classList.add('active')
  if(!days){document.getElementById('fromDate').value='';document.getElementById('toDate').value='';return}
  const now=new Date(),from=new Date(now)
  from.setDate(now.getDate()-days+1);from.setHours(0,0,0,0)
  document.getElementById('fromDate').value=toISO(Math.floor(from.getTime()/1000))
  document.getElementById('toDate').value=toISO(Math.floor(now.getTime()/1000))
}

function resetSortUI(){
  _sortMode=null
  document.getElementById('sortHighBtn').classList.remove('active')
  document.getElementById('sortLowBtn').classList.remove('active')
}

function sortByPrice(mode){
  const btn=document.getElementById(mode==='desc'?'sortHighBtn':'sortLowBtn')
  if(_sortMode===mode){
    resetSortUI()   // กดปุ่มเดิมซ้ำ = ยกเลิกการเรียง กลับไปเรียงตามวันที่เดิม
  }else{
    _sortMode=mode
    document.getElementById('sortHighBtn').classList.remove('active')
    document.getElementById('sortLowBtn').classList.remove('active')
    btn.classList.add('active')
  }
  renderSorted()
}

function renderSorted(){
  let items=_items
  if(_sortMode){
    items=[..._items].sort((a,b)=>_sortMode==='desc' ? (b.p||0)-(a.p||0) : (a.p||0)-(b.p||0))
  }
  document.getElementById('tbody').innerHTML=renderRows(items,_defaultUsername)
  applyDetails(items,_itemMap)
}

function renderRows(items, defaultUsername){
  return items.map(e=>{
    const isB=e.tp==='B',{date,time}=fmtParts(e.ts)
    const player=e.username||defaultUsername||''
    return `<tr><td><img class="thumb" data-id="${e.id}" data-tp="${e.tp}" src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"></td><td class="player-col">${player}</td><td class="item-name" data-id="${e.id}" data-tp="${e.tp}">${e.n||'ID:'+e.id}</td><td><span class="creator" data-id="${e.id}" data-tp="${e.tp}">${e.cr||'...'}</span></td><td class="price" data-id="${e.id}" data-tp="${e.tp}">${e.p?'R$ '+e.p:'ฟรี'}</td><td><span class="badge ${isB?'bb':'ba'}">${isB?'Bundle':'Asset'}</span></td><td><div class="date-cell">${date}</div></td><td><div class="time-cell">${time}</div></td></tr>`
  }).join('')
}

async function search(){
  const q=document.getElementById('query').value.trim()
  const btn=document.getElementById('searchBtn')
  const status=document.getElementById('status')
  if(!q){status.className='status err';status.textContent='กรุณากรอกชื่อ Player หรือ User ID';return}
  btn.disabled=true;status.className='status';status.textContent='กำลังค้นหา...'
  document.getElementById('playerInfo').textContent=''
  document.getElementById('statsRow').style.display='none'
  document.getElementById('tbl').style.display='none'
  document.getElementById('tbody').innerHTML=''

  const from=dateToTs(document.getElementById('fromDate').value,false)
  const to=dateToTs(document.getElementById('toDate').value,true)
  const params=new URLSearchParams({q,from:from||'',to:to||''})

  try{
    const res=await fetch('/api/history?'+params,{headers:{'X-Password':_pw}})
    const data=await res.json()
    if(!res.ok){status.className='status err';status.textContent='Error: '+(data.message||res.status);return}
    document.getElementById('playerInfo').textContent=`ผู้เล่น: ${data.username}  (ID: ${data.userId})`
    const items=data.entries||[]
    if(!items.length){status.className='status';status.textContent='ไม่พบประวัติการซื้อ';return}
    status.className='status ok';status.textContent=`พบ ${items.length} รายการ`
    document.getElementById('sTotal').textContent=items.length.toLocaleString()
    document.getElementById('sRevenue').textContent='R$ '+items.reduce((s,e)=>s+(e.p||0),0).toLocaleString()
    document.getElementById('statsRow').style.display='flex'
    _items=items;_defaultUsername=data.username;resetSortUI()
    document.getElementById('tbody').innerHTML=renderRows(items,data.username)
    document.getElementById('tbl').style.display='table'
    loadThumbnails(items)
  }catch(e){status.className='status err';status.textContent='เกิดข้อผิดพลาด: '+e.message}
  finally{btn.disabled=false}
}

function applyDetails(items, map){
  document.querySelectorAll('img.thumb').forEach(img=>{
    const key=`${img.dataset.tp}_${img.dataset.id}`
    if(map[key]?.thumb) img.src=map[key].thumb
  })
  document.querySelectorAll('td.item-name[data-id]').forEach(el=>{
    const key=`${el.dataset.tp}_${el.dataset.id}`
    const n=map[key]?.name
    if(n) el.textContent=n
  })
  document.querySelectorAll('span.creator').forEach(el=>{
    const key=`${el.dataset.tp}_${el.dataset.id}`
    const c=map[key]?.creator
    if(c) el.textContent=c
    else if(el.textContent==='...') el.textContent='—'
  })
  // ราคาไม่แตะ — คอลัมน์ราคาต้องคงเป็นราคาที่จ่ายจริงตอนซื้อ (e.p จาก DataStore) เสมอ
  // ไม่ใช่ราคาปัจจุบันของไอเทม ซึ่งอาจเปลี่ยนไปแล้วโดยเฉพาะไอเทม Limited
}

async function loadThumbnails(items){
  try{
    const unique=[...new Map(items.map(e=>[`${e.tp}_${e.id}`,{id:e.id,tp:e.tp}])).values()]
    const r=await fetch('/api/item-details',{
      method:'POST',
      headers:{'Content-Type':'application/json','X-Password':_pw},
      body:JSON.stringify(unique)
    })
    _itemMap=await r.json()
    applyDetails(items,_itemMap)
  }catch{}
}
</script>
</body>
</html>"""


# ── หน้า "รายการซื้อทั้งหมด" แบบแยก URL ลับ (ไม่มี login overlay, ยืนยันตัวด้วย token ใน URL) ──
ALL_HTML = """<!DOCTYPE html>
<html lang="th">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>รายการซื้อทั้งหมด</title><link rel="icon" type="image/png" href="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAJmklEQVR4Xu1bW4xVVxn+1mXvcz/DnBlggHYKZigWxEaT2vhgSExjq4kPJZ2J8clopRpNRK3S0oeZicGC9YKJpKmpJr4YwzT2oUlNjU2K1iaGl8ZAAcEIwwADM8yFc92XtZb5154DM8Ng55w5m2GQL1nJzNl7r72+f/23vda/GG6Bw72HRd9Qn6LLe3Yd7HaF+AI4njQa3QZ6izGG3erZ5QBjzDDwU4xjGBqv+0q9eeDXu4dpLLO5zMdNJAwMg4Ht8IdP/3xbwnV3G5idQogC/a6NhlLhcnD8UAghwRkHsVJKTTCwP3q+f/Anr37vuJ0wRpeYmd0Rn/1Pf38/pxuI/Avf/OWA6zrvu477NIwp+L6v/cDXYRjM6eBOAo2NxkhjpTHT2IkDcYk0hBniOHvM1zWALgwODurvfq2/kEms/n3CTTxerZVhDELGIGDluqJgjIFiDDKVzMDzvbfK3tiXf/GbwYk6V2JjSdXV/vlvv1iQJvunpJt6pFwrBQxMrkDi82EMTJhJZp2aXz0astLnX/zV8xN1c7Dq0Nc7xBlj4GH6D8lE+pFytUjknbuAvJ1k4kKciBtxJK7E2V7s39EvB48Mhnue+dlANpXvr0QzT+TvOhiYIJ3MOqXqtcEDr3x/gLiTCbDnvvXTzY5JHldacQNNEltp9r4oGFAo4EZwoQNW27b/0LOnSQ0MC8VzruNKY4y+W8lHDo8x4khcibPl/oOvHljvuImTnPGsMsretChxLgXkb+jt2oBxBuuOze2JrqQFggnKZ0qB732Uy6T7RcdJ5EKtKE7GTp4ckPZDlL0qPKlRCWowQQge/6uvawFxJc7EXTKDpygQcjY3Q4oDRD70A7gbO3D/o1txdbJIGRuGT5zBqotlZNwE9G3QhIiroZzwKQ6NjVoryhrmZEhxwCgN05bEx3bugEq6GCldg8yksOYTD+FyjvJXTYl47CCuxJm4c8Z5D80Co+lpAvThwBlu2RjjYJyDC0EJOkxG4tKVabz93lFMH3kf1RPDaM9kwQp5BGEAKYS9n4ZDI6K2UP/RaJvzG8TVcua8hzx/E7TrYAiMgAqCmxNlUjLKoXUNTIdQTNh7ZMcqTF0rostNIwUX2hEIggDpTArF4DIyZQAqAJcOtHDtx5flOXt66H8u4EoJZoKm8zXizvZ+42BTEqDxhBroEsfQ7oxC6ZlZ49wOmMhzVUMptQ6X138GbqETqXwG6c52awqRP/CRyKTs9xkNwpuYQlCpYfT8CGofvINc8QK61+aRFNF1GrDRGvRA6Atc8DfDT3SDg75Om1JgUK7fBAwUHKTZGB5uPwnOoynSgQdFXp1xCOWhumYLph/9Cj69fSuyKReaBq9s0LO2Tp+uhma4DrERUgqMjU/jvfvWw3/nZdynTyCZTNhnuZCQiUz0vArhXJzEqbADzEnP7acBNCmACMb4MBDwFIMOfeTu+zg6ej5p47uDAEdqGzAdJjF67gICFdnznEhL5jfL9dBznDPUajXk020Y3vYk8oVRdLXnQEG6PHYeYyf+Bs4F6AOVmxp4WIRxsySRprRgSQKwascMJU92AA8+sQurH/zUdfn//d1jUKNXMFIjHV6cpdm7GJB2HaTaOrD28Z3Y3JGzfQaVa/jr/qNQgWeda/T+5lS/jiUKoA7K6CQkFzA2pGr6BVOlaUxWaki6jrXfxYLurfghhsfG4JWmYNrT9lEd+DZCNOv9F0KLBGANInLWVgiA4AKf3boJjP0bjhAzVxcH0qhAKWxeswU967qi2a7HxBajhQK4gXpKsb17vW1LRgPa0yhiEUCkD4i8/hJAfQhKiJbQx4chNgHQoIW11xZgpWkA2ey5S1fwn5FLkFIuOgLMAWN2+b2wqg3beza2QIoLIyYNMMhn0ujqLEBwu83QMMjnKaWRy2YbfrYRxCIACmPt+axtLcG8hKmVaJGRrlzEogHkA85fGcfZkVFIwZszATCESqFzVR4PfaQ7NgnHIgAKginXxepC25IigdYGmVQiNvKEWARAPoBmjlpLcM8HxIdYNIBS4ctXJzFyeRyCfEATcbAeBttyWfTcvy42CcQigNkgZ9bcgvPtWKSP0Qes7Wi3rSW45wPiQywmQD5gbHIao+MTdpl7KT4gl03jgXVrYpNALAIg+GGAUqUaCaCJVIh8h9IaQsabrMYiAMoDNqzutK0luOcD4kMsGkA+YLpUxsR0EdxulDSXCNCKUjqZaF00WQCxCICWq6eKJbsg4jiyoRXhOuzOUajQsSq/8gRAy+IPrFtrW0twzwfEh1hMgNS3WKmiWK4sWPlBRRCu66KzLdrxWU7EIgDyAeOT0zh97gIcSXnADUS7yhpt2Qw627YsJ3eLWARAPmDThi7b7nS0UADR9kV9b3BeUfbSMOME52yltwgtE4DRYVSUOrN1HQekm2oqpP4vLEkAUdVG1D3N/+m3f4f14+ftmmArN7Ro5rlwMHXuGMJa2f7dqh1iSR67ka3rOoi35NxufGhlINwkps78AxMn341j8iMhcwHhpq6bVxP55RwQd2m0PiOk7AnDkA5KLHofUkDD02lMFQ1yKW1rhLhIgstUbAKIfIwG7ZZXSxomVLR72rAyGGOMlJKpMDwjwXGWc9HDmC3eoYMRi4D9WIXPcvjn1c3o5h/AmCDWXdzZIAMzSqGa2ATjFsBNaH9bLBhjmnMhFA/PSsPwGsAe08awRspV6YUOU6hmH8ZJrxsCVC+0+EEsBfQWI1lEntOia2PGQFzJaxF3Gdb8N5jLXpJcULF0Q/XCdv+eSp2TBVsWF3+x7Q3YeisTNvylScXSkgsWBF4x9P03+Eu/3XPRGPNawk2SSOwxuUYQRYKQCngAKlq8na0ZGKaIK3Em7rbUyki13w/8kDHGSUKN92vnYxlaY7AHJhjjxJU428DSv6Nf7D/07L985e1LJdMkkDvzUGBrEBJH4kqcibv1Wr29h8XQUJ/e+8zBP6fT2cfKlWsBY/yuOjdkjA4y6bxTqZT+8uNXdn+ut/cwHxrqU3bJ9fBQryZPqmXlSzWvcjSTyjl0wKhl6dbygiqMA+JE3IgjcSXONKzo6BiYGRgYYPsP7b1a9q4+UfO9t+h0lfUPxppEE35h2UE8bRU1cSFOxI04Etd6zJoTuGefqIyOm/IXEk5Cen6N1uhnat5swnh7An6DoAyvnicLznnCTcILvNAYvW/fy98ZoO5mc4wmfx7+3w5P3/Q1aFWDzRw5f7XvOICv79l18EfM4PrxecbYHXl83mhzSnM1DIXXg3nH5+mQyEIK9V/pBKksU/k1DgAAAABJRU5ErkJggg=="><link rel="apple-touch-icon" href="data:image/png;base64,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">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#f0f2f7;color:#1a1a2e;font-family:'Segoe UI',sans-serif;padding:28px 16px}
h1{color:#1a1a2e;font-size:22px;font-weight:700;margin-bottom:4px}
.sub{color:#888;font-size:12px;margin-bottom:22px}
.card{background:#fff;border:1px solid #e4e6ef;border-radius:14px;padding:20px;max-width:780px;margin:0 auto 14px;box-shadow:0 1px 4px rgba(0,0,0,.06)}
.card-title{font-size:11px;color:#aaa;text-transform:uppercase;letter-spacing:.8px;margin-bottom:14px;font-weight:600}
.btn{padding:10px 24px;background:#4f8ef7;border:none;border-radius:9px;color:#fff;font-size:13px;font-weight:700;cursor:pointer}
.btn:hover{background:#3a7de8}.btn:disabled{background:#ccc;cursor:default}
.date-row{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end}
.fg{display:flex;flex-direction:column;gap:4px}
.fg label{font-size:11px;color:#aaa;text-transform:uppercase;letter-spacing:.5px;font-weight:600}
input[type=date]{padding:8px 10px;background:#f7f8fc;border:1.5px solid #e4e6ef;border-radius:9px;color:#1a1a2e;font-size:13px;outline:none}
input[type=date]:focus{border-color:#4f8ef7}
.qrow{display:flex;gap:6px;align-items:flex-end}
.qbtn{padding:8px 14px;background:#f7f8fc;border:1.5px solid #e4e6ef;border-radius:9px;color:#888;font-size:12px;cursor:pointer;font-weight:600}
.qbtn:hover{border-color:#4f8ef7;color:#4f8ef7}
.qbtn.active{background:#4f8ef7;color:#fff;border-color:#4f8ef7}
.status{max-width:780px;margin:0 auto 10px;font-size:13px;color:#aaa;min-height:16px}
.status.err{color:#ef4444}.status.ok{color:#22c55e}
.stats{max-width:780px;margin:0 auto 14px;display:flex;gap:10px}
.stat{flex:1;background:#fff;border:1px solid #e4e6ef;border-radius:12px;padding:14px;text-align:center;box-shadow:0 1px 3px rgba(0,0,0,.04)}
.stat .val{font-size:22px;font-weight:700;color:#4f8ef7}
.stat .lbl{font-size:11px;color:#aaa;margin-top:3px;font-weight:600;text-transform:uppercase;letter-spacing:.5px}
.tbl-wrap{max-width:780px;margin:0 auto;overflow-x:auto}
table{width:100%;border-collapse:separate;border-spacing:0 5px;font-size:13px}
thead th{padding:6px 14px;color:#bbb;font-size:11px;text-transform:uppercase;letter-spacing:.5px;text-align:left;font-weight:600}
tbody tr{background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.05)}
tbody tr:hover{box-shadow:0 2px 8px rgba(79,142,247,.15)}
td{padding:11px 14px;border-top:1px solid #f0f2f7;border-bottom:1px solid #f0f2f7}
td:first-child{border-left:1px solid #f0f2f7;border-radius:10px 0 0 10px}
td:last-child{border-right:1px solid #f0f2f7;border-radius:0 10px 10px 0}
.thumb{width:54px;height:54px;border-radius:8px;object-fit:cover;background:#f0f2f7;display:block}
.item-name{color:#1a1a2e;font-weight:600}
.price{color:#f59e0b;font-weight:700}
.badge{display:inline-block;padding:3px 9px;border-radius:6px;font-size:11px;font-weight:700}
.ba{background:#eff6ff;color:#3b82f6}.bb{background:#f5f3ff;color:#7c3aed}
.date-cell{color:#1a1a2e;font-size:13px;font-weight:500}
.creator{color:#888;font-size:12px}
.time-cell{color:#aaa;font-size:12px;margin-top:2px}
.player-col{color:#4f8ef7;font-size:12px;font-weight:600}
</style>
</head>
<body>

<div style="max-width:780px;margin:0 auto 18px">
  <h1>รายการซื้อทั้งหมด</h1>
  <div class="sub">ประวัติการซื้อของผู้เล่นทุกคน</div>
</div>

<div class="card">
  <div class="card-title">ตัวกรอง</div>
  <div class="date-row">
    <div class="fg"><label>จากวันที่</label><input type="date" id="fromDate" onchange="loadAll()"></div>
    <div class="fg"><label>ถึงวันที่</label><input type="date" id="toDate" onchange="loadAll()"></div>
    <div class="qrow">
      <button class="qbtn rbtn" onclick="quickFilter(1)">วันนี้</button>
      <button class="qbtn rbtn" onclick="quickFilter(7)">7 วัน</button>
      <button class="qbtn rbtn" onclick="quickFilter(30)">30 วัน</button>
      <button class="qbtn rbtn active" onclick="quickFilter(0)">ทั้งหมด</button>
    </div>
    <div class="qrow">
      <button class="qbtn" id="sortHighBtn" onclick="sortByPrice('desc')">ราคา: สูง → ต่ำ</button>
      <button class="qbtn" id="sortLowBtn" onclick="sortByPrice('asc')">ราคา: ต่ำ → สูง</button>
    </div>
    <div class="qrow"><button class="btn" onclick="loadAll()">โหลดใหม่</button></div>
  </div>
</div>

<div class="status" id="status"></div>
<div class="stats" id="statsRow" style="display:none">
  <div class="stat"><div class="val" id="sTotal">0</div><div class="lbl">รายการ</div></div>
  <div class="stat"><div class="val" id="sRevenue">0</div><div class="lbl">Robux รวม</div></div>
</div>
<div class="tbl-wrap">
  <table id="tbl" style="display:none">
    <thead><tr><th style="width:66px"></th><th>ผู้เล่น</th><th>สินค้า</th><th>ผู้สร้าง</th><th>ราคา</th><th>ประเภท</th><th>วันที่</th><th>เวลา</th></tr></thead>
    <tbody id="tbody"></tbody>
  </table>
</div>

<script>
const TOKEN='__VIEW_TOKEN__'
let _items=[],_itemMap={},_sortMode=null
function pad(n){return String(n).padStart(2,'0')}
function fmtParts(ts){
  const d=new Date(ts*1000)
  return{
    date:`${pad(d.getDate())}/${pad(d.getMonth()+1)}/${d.getFullYear()}`,
    time:`${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
  }
}
function toISO(ts){const d=new Date(ts*1000);return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}`}
function dateToTs(s,end=false){
  if(!s)return ''
  const[y,m,d]=s.split('-').map(Number)
  return Math.floor(new Date(y,m-1,d,end?23:0,end?59:0,end?59:0).getTime()/1000)
}

function quickFilter(days){
  document.querySelectorAll('.rbtn').forEach(b=>b.classList.remove('active'))
  event.target.classList.add('active')
  if(!days){document.getElementById('fromDate').value='';document.getElementById('toDate').value=''}
  else{
    const now=new Date(),from=new Date(now)
    from.setDate(now.getDate()-days+1);from.setHours(0,0,0,0)
    document.getElementById('fromDate').value=toISO(Math.floor(from.getTime()/1000))
    document.getElementById('toDate').value=toISO(Math.floor(now.getTime()/1000))
  }
  loadAll()
}

function resetSortUI(){
  _sortMode=null
  document.getElementById('sortHighBtn').classList.remove('active')
  document.getElementById('sortLowBtn').classList.remove('active')
}

function sortByPrice(mode){
  const btn=document.getElementById(mode==='desc'?'sortHighBtn':'sortLowBtn')
  if(_sortMode===mode){
    resetSortUI()
  }else{
    _sortMode=mode
    document.getElementById('sortHighBtn').classList.remove('active')
    document.getElementById('sortLowBtn').classList.remove('active')
    btn.classList.add('active')
  }
  renderSorted()
}

function renderSorted(){
  let items=_items
  if(_sortMode){
    items=[..._items].sort((a,b)=>_sortMode==='desc' ? (b.p||0)-(a.p||0) : (a.p||0)-(b.p||0))
  }
  document.getElementById('tbody').innerHTML=renderRows(items)
  applyDetails(items,_itemMap)
}

function renderRows(items){
  return items.map(e=>{
    const isB=e.tp==='B',{date,time}=fmtParts(e.ts)
    const player=e.username||''
    return `<tr><td><img class="thumb" data-id="${e.id}" data-tp="${e.tp}" src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"></td><td class="player-col">${player}</td><td class="item-name" data-id="${e.id}" data-tp="${e.tp}">${e.n||'ID:'+e.id}</td><td><span class="creator" data-id="${e.id}" data-tp="${e.tp}">${e.cr||'...'}</span></td><td class="price" data-id="${e.id}" data-tp="${e.tp}">${e.p?'R$ '+e.p:'ฟรี'}</td><td><span class="badge ${isB?'bb':'ba'}">${isB?'Bundle':'Asset'}</span></td><td><div class="date-cell">${date}</div></td><td><div class="time-cell">${time}</div></td></tr>`
  }).join('')
}

function applyDetails(items, map){
  document.querySelectorAll('img.thumb').forEach(img=>{
    const key=`${img.dataset.tp}_${img.dataset.id}`
    if(map[key]?.thumb) img.src=map[key].thumb
  })
  document.querySelectorAll('td.item-name[data-id]').forEach(el=>{
    const key=`${el.dataset.tp}_${el.dataset.id}`
    const n=map[key]?.name
    if(n) el.textContent=n
  })
  document.querySelectorAll('span.creator').forEach(el=>{
    const key=`${el.dataset.tp}_${el.dataset.id}`
    const c=map[key]?.creator
    if(c) el.textContent=c
    else if(el.textContent==='...') el.textContent='—'
  })
}

async function loadThumbnails(items){
  try{
    const unique=[...new Map(items.map(e=>[`${e.tp}_${e.id}`,{id:e.id,tp:e.tp}])).values()]
    const r=await fetch('/api/item-details',{
      method:'POST',
      headers:{'Content-Type':'application/json','X-View-Token':TOKEN},
      body:JSON.stringify(unique)
    })
    _itemMap=await r.json()
    applyDetails(items,_itemMap)
  }catch{}
}

async function loadAll(){
  const status=document.getElementById('status')
  status.className='status';status.textContent='กำลังโหลด...'
  document.getElementById('statsRow').style.display='none'
  document.getElementById('tbl').style.display='none'
  document.getElementById('tbody').innerHTML=''
  const from=dateToTs(document.getElementById('fromDate').value,false)
  const to=dateToTs(document.getElementById('toDate').value,true)
  const params=new URLSearchParams({from:from||'',to:to||''})
  try{
    const res=await fetch('/api/all-history?'+params,{headers:{'X-View-Token':TOKEN}})
    if(res.status===401||res.status===403){status.className='status err';status.textContent='ลิงก์ไม่ถูกต้อง';return}
    const data=await res.json()
    if(!res.ok){status.className='status err';status.textContent='Error: '+(data.message||res.status);return}
    const items=data.entries||[]
    if(!items.length){status.className='status';status.textContent='ไม่มีประวัติการซื้อ';return}
    status.className='status ok';status.textContent=`ทั้งหมด ${items.length} รายการจากทุกผู้เล่น`
    document.getElementById('sTotal').textContent=items.length.toLocaleString()
    document.getElementById('sRevenue').textContent='R$ '+items.reduce((s,e)=>s+(e.p||0),0).toLocaleString()
    document.getElementById('statsRow').style.display='flex'
    _items=items;resetSortUI()
    document.getElementById('tbody').innerHTML=renderRows(items)
    document.getElementById('tbl').style.display='table'
    loadThumbnails(items)
  }catch(e){status.className='status err';status.textContent='เกิดข้อผิดพลาด: '+e.message}
}

window.addEventListener('DOMContentLoaded',loadAll)
</script>
</body>
</html>"""

# ── หน้า "ค่าคอมมิชชั่น" แบบแยก URL ลับ (เหมือน /all/ ใครมีลิงก์ก็ดูได้ ไม่ต้อง login) ──
PAYOUT_HTML = r"""<!DOCTYPE html>
<html lang="th"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>จ่ายโรค่าคอม</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#f0f2f7;color:#1a1a2e;font-family:'Segoe UI',sans-serif;padding:24px 14px}
.wrap{max-width:1100px;margin:0 auto}
h1{font-size:22px;font-weight:800}
.sub{color:#888;font-size:12px;margin:4px 0 18px}
a.back{float:right;padding:8px 14px;background:#fff;border:1.5px solid #e4e6ef;border-radius:9px;color:#4f8ef7;font-size:13px;font-weight:700;text-decoration:none}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px;margin-bottom:16px}
.card{background:#fff;border-radius:14px;padding:14px 16px;border:2px solid transparent}
.card .v{font-size:24px;font-weight:800}.card .l{font-size:12px;color:#777;margin-top:2px}
.card.g{border-color:#9fe0bd}.card.g .v{color:#1e9e5a}
.card.o{border-color:#f6d2a2}.card.o .v{color:#c77700}
.card.r{border-color:#f3c0cf}.card.r .v{color:#e0457b}
.card.b .v{color:#4f8ef7}
.steps{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px}
.step{flex:1;min-width:220px;background:#fff;border-radius:12px;padding:12px 14px;font-size:13px;line-height:1.5}
.step b{display:inline-block;width:22px;height:22px;border-radius:50%;background:#4f8ef7;color:#fff;text-align:center;line-height:22px;margin-right:6px;font-size:12px}
.box{background:#fff;border-radius:14px;padding:16px;margin-bottom:16px}
.box h2{font-size:16px;margin-bottom:10px}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;color:#888;font-weight:600;font-size:12px;padding:6px 8px;border-bottom:1px solid #eee}
td{padding:8px;border-bottom:1px solid #f3f3f6;vertical-align:middle}
td.num{font-weight:700;white-space:nowrap}
.who{display:flex;align-items:center;gap:8px}.who img{width:30px;height:30px;border-radius:50%;background:#eee}
.who small{display:block;color:#999;font-size:11px}
.btn{padding:10px 18px;border:none;border-radius:10px;font-size:14px;font-weight:700;cursor:pointer;background:#4f8ef7;color:#fff}
.btn:disabled{background:#c9cbd4;cursor:default}
.btn.green{background:#22b56b}.btn.ghost{background:#fff;color:#555;border:1.5px solid #e4e6ef}.btn.red{background:#fff;color:#e0457b;border:1.5px solid #f3c0cf}
.btn.sm{padding:6px 10px;font-size:12px;border-radius:8px}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:12px}
.chip{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11px;font-weight:700}
.chip.p{background:#fff4e0;color:#c77700}.chip.s{background:#e3f6ec;color:#1e9e5a}.chip.c{background:#f1f1f4;color:#888}
.status{font-size:13px;color:#888;min-height:18px;margin-bottom:10px}.status.err{color:#ef4444}.status.ok{color:#1e9e5a}
.batch{border:1.5px solid #eceef4;border-radius:12px;padding:12px 14px;margin-bottom:10px}
.bhead{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}
.bhead .t{font-weight:700}.bhead .m{color:#777;font-size:12px}
details summary{cursor:pointer;color:#4f8ef7;font-size:12px;margin-top:8px}
.muted{color:#999;font-size:12px}
.empty{color:#999;font-size:13px;padding:10px 0}
.cfm{border:1.5px solid #f6e2c2;background:#fffaf2;border-radius:14px;padding:12px 14px;margin-bottom:10px}
.cfmTop{display:flex;align-items:center;gap:10px}.cfmAv{width:40px;height:40px;border-radius:50%;object-fit:cover;flex-shrink:0;background:#eee}
.cfmIni{display:flex;align-items:center;justify-content:center;background:#7c5cff;color:#fff;font-weight:800}
.cfmWho{flex:1;min-width:0}.cfmWho b{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.cfmWho small{color:#999;font-size:11px}
.cfmAmt{font-size:20px;font-weight:800;color:#1e9e5a;white-space:nowrap}
.cfmInfo{font-size:12px;color:#666;margin:8px 0 10px;line-height:1.6}
.cfmBtns{display:flex;gap:8px;flex-wrap:wrap}.cfmBtns .btn{flex:1;min-width:140px}
.plusBar{height:12px;border-radius:99px;background:#eee8fb;overflow:hidden;margin:6px 0 4px}.plusBar>i{display:block;height:100%;border-radius:99px;background:linear-gradient(90deg,#7c5cff,#e05ca8)}
.plusBig{font-size:26px;font-weight:800}.plusRow{display:flex;gap:14px;flex-wrap:wrap}.plusRow>div{flex:1;min-width:200px}
</style></head><body><div class="wrap">
<a class="back" href="#" id="backLink">← หน้าค่าคอม</a>
<h1>💸 จ่ายโรค่าคอม</h1>
<div class="sub">สร้างไฟล์ → อัปโหลดในหน้า Payouts ของกลุ่ม → กลับมากด "จ่ายแล้ว ตัดยอด" · เว็บไม่ส่งโรเอง</div>
<div class="status" id="status">กำลังโหลด...</div>
<div class="box" id="confirmBox" style="display:none;border:2px solid #f6d2a2"><h2>🔔 รอยืนยันตัดยอด <span class="muted" style="font-weight:600">(ระบบเจอการคืนโรจากกลุ่มหรือ Roblox Plus · ยังไม่ได้ตัดยอด จนกว่าจะกด ✓)</span></h2><div id="confirmList"></div></div>
<div class="box" id="plusBox" style="display:none"></div>
<div class="cards" id="cards"></div>
<div class="steps">
  <div class="step"><b>1</b>ติ๊กคนที่จะจ่าย แล้วกด <u>สร้างไฟล์จ่ายโร</u> จะได้ไฟล์ .csv</div>
  <div class="step"><b>2</b>ไปที่ <a href="https://create.roblox.com/dashboard/group/payouts" target="_blank" rel="noopener">Creator Hub → Payouts</a> → Send Robux → <u>Upload .csv</u> → ตรวจแล้วยืนยัน</div>
  <div class="step"><b>3</b>ส่งสำเร็จแล้ว กลับมาที่ <u>ประวัติ</u> ด้านล่าง กด <u>✓ จ่ายแล้ว ตัดยอด</u></div>
</div>
<div class="box" style="padding:12px 16px;font-size:13px;line-height:1.6">🤖 <b>ตัดยอดอัตโนมัติ:</b> ติดตั้ง <a href="/payout_sync.user.js" target="_blank" rel="noopener">สคริปต์ดักยอดจ่ายโร</a> ในแอป <a href="https://apps.apple.com/app/userscripts/id1463298887" target="_blank" rel="noopener">Userscripts</a> (ฟรี สำหรับ Safari) หรือ Tampermonkey (ครั้งเดียว) แล้วเปิดหน้านี้ค้างไว้ใน Safari (หรือหน้า Creator Hub → Payouts) · สคริปต์ดึงจาก Roblox ทุก 1 นาที · เว็บจะเห็นรายการคืนโร (จ่ายจากกลุ่ม + โอนผ่าน Roblox Plus) แล้วขึ้นในกล่อง 🔔 รอยืนยันตัดยอด ด้านบน (ตรงกับไฟล์จ่ายโร หรือส่งเองยอดใกล้เคียงยอดค้าง) · กด ✓ ถึงจะตัดยอด · ส่งให้คนที่ไม่ใช่ลูกค้า = ไม่สนใจ</div>
<div class="box"><h2>✅ พร้อมจ่าย <span class="muted">(ยังไม่ได้ตัดยอด · อยู่กลุ่มครบ 15 วัน · ยอดปัดเศษลง)</span></h2>
  <div id="ready"></div>
  <div class="row"><button class="btn" id="createBtn" onclick="createBatch()">⬇️ สร้างไฟล์จ่ายโร (.csv)</button><span class="muted" id="selInfo"></span></div>
</div>
<div class="box"><h2>📜 ประวัติการจ่าย <a id="allHistLink" href="#" target="_blank" rel="noopener" style="float:right;font-size:12px;font-weight:700;color:#c77700;text-decoration:none">ดูประวัติคืนโรทั้งหมด (กลุ่ม + ตัดยอดรายคน) →</a></h2><div id="history"></div></div>
<div class="box"><h2>⏳ ยังจ่ายไม่ได้</h2><div id="waiting"></div></div>
</div>
<script>
const TOKEN='__VIEW_TOKEN__'
document.getElementById('backLink').href='/commission/'+encodeURIComponent(TOKEN)
document.getElementById('allHistLink').href='/payhistory/'+encodeURIComponent(TOKEN)
const q=(p)=>p+(p.includes('?')?'&':'?')+'token='+encodeURIComponent(TOKEN)
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
const R=n=>'R$ '+Number(n||0).toLocaleString(undefined,{maximumFractionDigits:2})
let PV=null,BATCHES=[],SEL=new Set()
function setStatus(t,c){const s=document.getElementById('status');s.className='status '+(c||'');s.textContent=t}
async function api(path,opt){const r=await fetch(q(path),opt);if(!r.ok){let m=r.status;try{m=(await r.json()).message||m}catch(_){};throw new Error(m)}return r}
function who(r){return `<div class="who"><img src="${esc(r.avatar||'')}" alt="" onerror="this.style.visibility='hidden'"><div>${esc(r.name)}<small>${r.username?'@'+esc(r.username)+' · ':''}ID ${r.uid}</small></div></div>`}
function fmtTs(t){const d=new Date(t*1000),p=n=>String(n).padStart(2,'0');return p(d.getDate())+'/'+p(d.getMonth()+1)+'/'+d.getFullYear()+' '+p(d.getHours())+':'+p(d.getMinutes())}
const sum=(a,k)=>a.reduce((s,r)=>s+(r[k]||0),0)

function renderCards(){
  const pending=BATCHES.filter(b=>b.status==='pending')
  const paid=BATCHES.flatMap(b=>b.rows.filter(r=>r.settled))
  const pendRows=pending.flatMap(b=>b.rows.filter(r=>!r.settled))
  const waitAll=[...PV.waiting,...PV.notInGroup]
  document.getElementById('cards').innerHTML=
   `<div class="card g"><div class="v">${R(sum(PV.ready,'amount'))}</div><div class="l">พร้อมจ่ายตอนนี้ · ${PV.ready.length} คน</div></div>`+
   `<div class="card o"><div class="v">${R(sum(pendRows,'amount'))}</div><div class="l">สร้างไฟล์แล้ว รอกดตัดยอด · ${pendRows.length} คน</div></div>`+
   `<div class="card r"><div class="v">${R(sum(waitAll,'amount'))}</div><div class="l">ยังจ่ายไม่ได้ (รอ 15 วัน / ยังไม่เข้ากลุ่ม) · ${waitAll.length} คน</div></div>`+
   `<div class="card b"><div class="v">${R(sum(paid,'amount'))}</div><div class="l">จ่ายแล้วทั้งหมด (จากหน้านี้) · ${paid.length} รายการ</div></div>`
}
function renderReady(){
  const el=document.getElementById('ready')
  if(!PV.ready.length){el.innerHTML='<div class="empty">ตอนนี้ยังไม่มีใครพร้อมรับโร</div>';updSel();return}
  el.innerHTML=`<table><tr><th style="width:30px"><input type="checkbox" id="all" checked onchange="toggleAll(this.checked)"></th><th>ผู้เล่น</th><th>ยอดค้างจริง</th><th>จ่าย (ปัดลง)</th><th></th></tr>`+
   PV.ready.map(r=>`<tr><td><input type="checkbox" class="sel" data-uid="${r.uid}" ${SEL.has(r.uid)?'checked':''} onchange="tick(${r.uid},this.checked)"></td><td>${who(r)}</td><td>${R(r.exact)}</td><td class="num">${R(r.amount)}</td><td>${r.joinKnown?'':'<span class="muted" title="อยู่กลุ่มมาก่อนเปิดระบบจดวันเข้ากลุ่ม">ไม่รู้วันเข้ากลุ่ม</span>'}</td></tr>`).join('')+'</table>'
  updSel()
}
function tick(uid,on){on?SEL.add(uid):SEL.delete(uid);updSel()}
function toggleAll(on){SEL=new Set(on?PV.ready.map(r=>r.uid):[]);document.querySelectorAll('.sel').forEach(c=>c.checked=on);updSel()}
function updSel(){const rs=PV.ready.filter(r=>SEL.has(r.uid));document.getElementById('selInfo').textContent=rs.length?('เลือก '+rs.length+' คน · รวม '+R(sum(rs,'amount'))):'';document.getElementById('createBtn').disabled=!rs.length}
function renderWaiting(){
  const rows=[...PV.waiting.map(r=>({...r,why:'⏳ อีก '+r.daysLeft+' วันครบ 15 วัน'})),...PV.notInGroup.map(r=>({...r,why:'👥 ยังไม่เข้ากลุ่ม'})),...PV.failed.map(r=>({...r,why:'⚠️ โหลดยอดไม่ได้'}))]
  const el=document.getElementById('waiting')
  el.innerHTML=rows.length?`<table><tr><th>ผู้เล่น</th><th>ยอดค้าง (ปัดลง)</th><th>สาเหตุ</th></tr>`+rows.map(r=>`<tr><td>${who(r)}</td><td class="num">${r.amount!=null?R(r.amount):'-'}</td><td>${r.why}</td></tr>`).join('')+'</table><div class="muted" style="margin-top:8px">ยอดของคนกลุ่มนี้ค้างไว้ก่อน ครบเงื่อนไขแล้วจะย้ายขึ้นไปอยู่ "พร้อมจ่าย" เอง</div>':'<div class="empty">ไม่มี</div>'
}
function renderHistory(){
  const el=document.getElementById('history')
  if(!BATCHES.length){el.innerHTML='<div class="empty">ยังไม่เคยสร้างไฟล์จ่ายโร</div>';return}
  el.innerHTML=BATCHES.map(b=>{
    const left=b.rows.filter(r=>!r.settled)
    const chip=b.status==='settled'?'<span class="chip s">✓ ตัดยอดแล้ว</span>':b.status==='cancelled'?'<span class="chip c">ยกเลิก</span>':'<span class="chip p">⏳ รอจ่าย / รอตัดยอด</span>'
    const acts=b.status==='pending'?`<button class="btn sm ghost" onclick="dl('${b.id}')">⬇️ ไฟล์ .csv</button><button class="btn sm green" onclick="settle('${b.id}')">✓ จ่ายแล้ว ตัดยอด (${left.length} คน)</button>${b.rows.some(r=>r.settled)?'':`<button class="btn sm red" onclick="cancelB('${b.id}')">ยกเลิก</button>`}`:''
    return `<div class="batch"><div class="bhead"><div><div class="t">${fmtTs(b.created)} · ${b.rows.length} คน · ${R(b.total)}</div><div class="m">${chip} · ตัดยอดถึงเวลาที่สร้างไฟล์ (ซื้อหลังจากนั้นยกไปรอบหน้า)</div></div><div class="row" style="margin:0">${acts}</div></div>
      <details><summary>ดูรายชื่อ</summary><table style="margin-top:6px"><tr><th>ผู้เล่น</th><th>จ่าย</th><th>สถานะ</th></tr>${b.rows.map(r=>`<tr><td>${esc(r.name)} <span class="muted">ID ${r.uid}</span></td><td class="num">${R(r.amount)}</td><td>${r.settled?'<span class="chip s">✓ ตัดยอดแล้ว</span>':(b.status==='pending'?`<button class="btn sm ghost" onclick="settle('${b.id}',[${r.uid}])">✓ ตัดยอดคนนี้</button>`:'-')}</td></tr>`).join('')}</table></details></div>`}).join('')
}
async function load(){
  try{
    setStatus('กำลังโหลด...')
    const [a,b]=await Promise.all([api('/api/payout/preview').then(r=>r.json()),api('/api/payout/batches').then(r=>r.json())])
    PV=a;BATCHES=b.batches||[];SEL=new Set(PV.ready.map(r=>r.uid))
    loadPending();loadPlus();
    renderCards();renderReady();renderHistory();renderWaiting();setStatus('อัปเดตล่าสุด '+new Date().toLocaleTimeString())
  }catch(e){setStatus('โหลดไม่สำเร็จ: '+e.message,'err')}
}
let _phT=0;document.addEventListener('ph-synced',()=>{clearTimeout(_phT);_phT=setTimeout(()=>{loadPending();loadPlus()},800)})
async function loadPlus(){
  try{
    const j=await api('/api/plus/limit').then(r=>r.json());const el=document.getElementById('plusBox');el.style.display='block'
    if(!j.has){el.innerHTML='<h2>💜 ลิมิตส่งโร Roblox Plus</h2><div class="muted">ยังไม่มีข้อมูล · ติดตั้งสคริปต์ v1.6 แล้วเปิดหน้านี้ใน Safari (ล็อกอิน roblox.com ไว้) เว็บจะดึงจาก Roblox เอง</div>';return}
    const pct=Math.min(100,Math.round(j.used30/j.monthLimit*100)),full=j.canSend<=0
    const col=full?'#d6336c':(j.canSend<1000?'#c77700':'#1e9e5a')
    // รวมเป็นรายวัน + ยอดสะสม (ส่งได้รวมกี่โรภายในวันนั้น)
    const byDay=[];let acc=j.canSend
    for(const x of (j.releases||[])){const d=new Date(x.at*1000),k=d.toDateString();acc+=x.amount;const last=byDay[byDay.length-1]
      if(last&&last.k===k){last.amt+=x.amount;last.acc=acc;last.at=x.at}else byDay.push({k,at:x.at,amt:x.amount,acc})}
    let note=''
    if(j.left30<=0||j.left24<=0){const rel=j.left30<=0?(byDay[0]?{at:byDay[0].at,amount:byDay[0].amt}:null):null
      note=`<div style="margin-top:8px;padding:8px 12px;border-radius:10px;background:#ffe9f0;color:#b02a5b;font-weight:700">⛔ ตอนนี้ส่งผ่าน Roblox Plus ไม่ได้แล้ว${rel?` · จะส่งได้อีก ${R(rel.amount)} ภายใน ${fmtTs(rel.at)}`:(j.left24<=0?' · ลิมิตรายวันเต็ม รอ 24 ชม.':'')} · ระหว่างนี้ใช้โรกลุ่มจ่ายแทน</div>`}
    // แนะนำว่าคนไหนในรายการพร้อมจ่ายส่งผ่าน Plus ได้ไม่ติดลิมิต (ยอดมากก่อน)
    const ready=((PV&&PV.ready)||[]).slice().sort((a,b)=>b.amount-a.amount);let cap=j.canSend;const fit=[],rest=[]
    for(const r of ready){const a=Math.floor(r.amount);if(a>0&&a<=cap){fit.push(r);cap-=a}else rest.push(r)}
    const nm=r=>`${esc(r.name||r.username||r.uid)} <b>${R(Math.floor(r.amount))}</b>`
    const sug=ready.length?`<div style="margin-top:10px;font-size:13px;line-height:1.7">${fit.length?`✅ <b>ส่ง Plus ได้เลย (${fit.length} คน · รวม ${R(fit.reduce((s,r)=>s+Math.floor(r.amount),0))}):</b> ${fit.map(nm).join(' · ')}`:'✅ ตอนนี้ไม่มีใครในรายการพร้อมจ่ายที่ส่ง Plus ได้พอดีลิมิต'}${rest.length?`<br>🏦 <b>เกินลิมิต ใช้โรกลุ่มแทน (${rest.length} คน):</b> ${rest.map(nm).join(' · ')}`:''}</div>`:''
    const rels=byDay.slice(0,5).map(x=>`<li>ภายใน ${fmtTs(x.at)} → ได้คืน ${R(x.amt)} · <b>ส่งได้รวม ${R(Math.min(x.acc,j.monthLimit))}</b></li>`).join('')
    el.innerHTML=`<h2>💜 ลิมิตส่งโร Roblox Plus <span class="muted" style="font-weight:600">(30 วันล่าสุด · อัปเดต ${fmtTs(j.updatedAt)})</span></h2>
<div class="plusRow"><div><div class="muted">วันนี้ส่งผ่าน Plus ได้อีก <span style="font-size:11px">(คิดทั้งลิมิตวันละ 5,000 และ 30 วัน 10,000 แล้ว)</span></div><div class="plusBig" style="color:${col}">${R(j.canSend)}</div>
<div class="plusBar"><i style="width:${pct}%"></i></div><div class="muted">30 วัน: ส่งไป ${R(j.used30)} / ${R(j.monthLimit)} (เหลือ ${R(j.left30)}) · วันนี้: ${R(j.used24)} / ${R(j.dayLimit)} (เหลือ ${R(j.left24)})</div></div>
${rels?`<div><div class="muted">ลิมิตจะคืนมาเมื่อ</div><ul style="margin:6px 0 0 18px;padding:0;font-size:13px;line-height:1.7">${rels}</ul></div>`:''}</div>${note}${sug}`
  }catch(e){console.warn(e)}
}
async function loadPending(){
  try{
    const j=await api('/api/payout/pending').then(r=>r.json());const rows=j.rows||[]
    const box=document.getElementById('confirmBox');box.style.display=rows.length?'block':'none'
    const AVM={};for(const l of [PV&&PV.ready,PV&&PV.waiting,PV&&PV.notInGroup,PV&&PV.inBatch])for(const x of (l||[]))if(x.avatar)AVM[x.uid]=x.avatar
    document.getElementById('confirmList').innerHTML=rows.map(r=>{const av=AVM[r.uid]||r.avatar||'';const ini=esc((String(r.name||'?').trim()[0]||'?').toUpperCase())
      const how=r.plan&&r.plan.type==='batch'?'<span class="chip s">ไฟล์จ่ายโร</span>':(r.method==='plus'?'<span class="chip" style="background:#efe9ff;color:#7c3aed">Roblox Plus</span>':'<span class="chip p">ส่งเองในหน้า Payouts</span>')
      return `<div class="cfm"><div class="cfmTop">${av?`<img class="cfmAv" src="${esc(av)}" alt="">`:`<div class="cfmAv cfmIni">${ini}</div>`}<div class="cfmWho"><b>${esc(r.name)}</b><small>${r.username?'@'+esc(r.username)+' · ':''}ID ${r.uid}</small></div><div class="cfmAmt">${R(r.amount)}</div></div>`+
        `<div class="cfmInfo">${how} <span>จ่ายเมื่อ ${fmtTs(r.at)}</span>${r.plan&&r.plan.type==='manual'?' · <span>ตัดยอดถึง '+esc(r.plan.to.replace('T',' ').slice(0,16))+'</span>':''}<div class="muted" style="margin-top:3px">${esc(r.why||'')}</div></div>`+
        `<div class="cfmBtns"><button class="btn green sm" onclick="confirmPay('${esc(r.key)}',true)">✓ ยืนยันตัดยอด</button><button class="btn ghost sm" onclick="confirmPay('${esc(r.key)}',false)">✗ ไม่ใช่การคืนโร</button></div></div>`}).join('')
  }catch(e){console.warn(e)}
}
async function confirmPay(key,ok){
  if(ok&&!confirm('ยืนยันว่าเป็นการคืนโร และจะตัดยอดคนนี้?'))return
  try{await api('/api/payout/confirm',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({key,ok})});await load();setStatus(ok?'ตัดยอดแล้ว':'บันทึกว่าไม่ใช่การคืนโรแล้ว','ok')}
  catch(e){setStatus('ไม่สำเร็จ: '+e.message,'err')}
}
async function dl(id){
  try{const r=await api('/api/payout/csv?id='+encodeURIComponent(id));const blob=await r.blob();const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='payout_'+id+'.csv';document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(a.href),5000)}
  catch(e){setStatus('ดาวน์โหลดไม่สำเร็จ: '+e.message,'err')}
}
async function createBatch(){
  const uids=[...SEL];if(!uids.length)return
  const btn=document.getElementById('createBtn');btn.disabled=true
  try{
    const r=await api('/api/payout/create',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({uids})})
    const b=(await r.json()).batch
    await dl(b.id)
    await load()
    setStatus('สร้างไฟล์แล้ว '+b.rows.length+' คน รวม '+R(b.total)+' · ไปอัปโหลดใน Payouts แล้วกลับมากด "จ่ายแล้ว ตัดยอด"','ok')
  }catch(e){setStatus('สร้างไฟล์ไม่สำเร็จ: '+e.message,'err');btn.disabled=false}
}
async function settle(id,uids){
  const b=BATCHES.find(x=>x.id===id);const n=uids?uids.length:b.rows.filter(r=>!r.settled).length
  if(!confirm('ยืนยันว่าส่งโรให้ '+n+' คนนี้สำเร็จแล้ว และจะตัดยอด?'))return
  try{const r=await api('/api/payout/settle',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id,uids})});const j=await r.json();await load();setStatus('ตัดยอดแล้ว '+j.settled+' คน','ok')}
  catch(e){setStatus('ตัดยอดไม่สำเร็จ: '+e.message,'err')}
}
async function cancelB(id){
  if(!confirm('ยกเลิกไฟล์ชุดนี้? (ใช้เมื่อยังไม่ได้ส่งโร) คนในชุดจะกลับไปอยู่ "พร้อมจ่าย"'))return
  try{await api('/api/payout/cancel',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});await load();setStatus('ยกเลิกแล้ว','ok')}
  catch(e){setStatus('ยกเลิกไม่สำเร็จ: '+e.message,'err')}
}
load()
</script></body></html>"""



# (2026-12-19) หน้าประวัติคืนโรทั้งหมด (จ่ายผ่านกลุ่ม + ตัดยอดเอง/Roblox Plus) เรียงตามเวลา
PAYHISTORY_HTML = r"""<!DOCTYPE html>
<html lang="th"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#7c5cff">
<title>ประวัติคืนโร</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
:root{--bg:#f4f2fb;--card:#fff;--ink:#1f1a33;--sub:#8a84a3;--line:#eeebf7;--violet:#7c5cff;--green:#16a36a;--orange:#e08a00;--blue:#3a6fd8}
body{background:var(--bg);color:var(--ink);font-family:'Segoe UI',-apple-system,'Noto Sans Thai',sans-serif;-webkit-font-smoothing:antialiased;padding-bottom:env(safe-area-inset-bottom)}
.hero{background:linear-gradient(135deg,#7c5cff 0%,#b05cff 55%,#ff7eb3 100%);color:#fff;padding:22px 16px 64px}
.hero .in{max-width:900px;margin:0 auto}
.nav{display:flex;gap:8px;justify-content:flex-end;margin-bottom:14px;flex-wrap:wrap}
.nav a{padding:7px 12px;border-radius:999px;background:rgba(255,255,255,.18);color:#fff;font-size:12.5px;font-weight:700;text-decoration:none;backdrop-filter:blur(6px)}
.nav a:active{background:rgba(255,255,255,.3)}
h1{font-size:26px;font-weight:800;letter-spacing:.2px}
.lead{font-size:13px;opacity:.9;margin-top:6px;line-height:1.55}
.wrap{max-width:900px;margin:-46px auto 0;padding:0 12px 30px}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:12px}
.card{background:var(--card);border-radius:16px;padding:14px;box-shadow:0 6px 20px rgba(80,60,160,.08)}
.card .ic{font-size:18px}.card .v{font-size:21px;font-weight:800;margin-top:4px;white-space:nowrap}
.card .l{font-size:12px;color:var(--sub);margin-top:2px}
.card.all .v{color:var(--blue)}.card.grp .v{color:var(--green)}.card.per .v{color:var(--violet)}.card.mon .v{color:var(--orange)}
.note{background:#fff8e8;border:1px solid #f7dfae;color:#8a5a00;border-radius:12px;padding:10px 12px;font-size:12.5px;line-height:1.5;margin-bottom:12px;display:none}
.tools{position:sticky;top:0;z-index:5;background:var(--bg);padding:8px 0 10px;margin-bottom:4px}
.search{position:relative}
.search input{width:100%;padding:12px 14px 12px 40px;border:none;border-radius:14px;font-size:15px;background:var(--card);box-shadow:0 3px 12px rgba(80,60,160,.07);outline:none}
.search input:focus{box-shadow:0 0 0 2px var(--violet)}
.search span{position:absolute;left:14px;top:50%;transform:translateY(-50%);font-size:15px;opacity:.6}
.seg{display:flex;background:#e9e5f7;border-radius:12px;padding:3px;margin-top:8px}
.seg button{flex:1;padding:9px 6px;border:none;background:transparent;border-radius:9px;font-size:13px;font-weight:700;color:#6c6688;cursor:pointer;white-space:nowrap}
.seg button.on{background:#fff;color:var(--ink);box-shadow:0 2px 6px rgba(0,0,0,.08)}
.status{font-size:13px;color:var(--sub);text-align:center;padding:8px 0}.status.err{color:#e5484d}
.day{display:flex;justify-content:space-between;align-items:baseline;margin:16px 4px 8px}
.day b{font-size:14px}.day span{font-size:12px;color:var(--sub);font-weight:600}
.list{background:var(--card);border-radius:16px;overflow:hidden;box-shadow:0 4px 16px rgba(80,60,160,.06)}
.r{display:flex;align-items:center;gap:12px;padding:12px 14px;border-top:1px solid var(--line)}
.r:first-child{border-top:none}
.av{width:42px;height:42px;border-radius:50%;flex-shrink:0;background:#eee center/cover no-repeat;display:flex;align-items:center;justify-content:center;font-weight:800;color:#fff;font-size:16px}
.mid{flex:1;min-width:0}
.mid .n{font-weight:700;font-size:14.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.mid .m{font-size:12px;color:var(--sub);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.mid .d{font-size:11.5px;color:#aaa3c2;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.right{text-align:right;flex-shrink:0}
.amt{font-weight:800;font-size:16px}
.amt small{display:block;font-size:11px;color:#aaa3c2;font-weight:600}
.chip{display:inline-block;margin-top:4px;padding:2px 8px;border-radius:999px;font-size:10.5px;font-weight:700}
.chip.group{background:#e2f6ec;color:var(--green)}.chip.plus{background:#efe9ff;color:var(--violet)}.chip.back{background:#f0eff4;color:#8f8aa3}
.r.muted{opacity:.65}
/* (แยกสีให้ชัด) แถบสีซ้าย + พื้นอ่อน ตามประเภท */
.r{border-left:6px solid transparent}
.r.tg{border-left-color:#16a36a;background:#f3fbf7}.r.tg .amt{color:#12864f}
.r.tp{border-left-color:#7c5cff;background:#f6f3ff}.r.tp .amt{color:#6a45f0}
.r.tw{border-left-color:#f0a020;background:#fff8ec;opacity:1}
.r.tu{border-left-color:#c9c4d8;background:repeating-linear-gradient(135deg,#fafafc 0 10px,#f3f2f7 10px 20px);opacity:.8}
.r.tb{border-left-color:#c9c4d8}
.chip{font-size:11px;padding:3px 9px}
.chip.group{background:#16a36a;color:#fff}.chip.plus{background:#7c5cff;color:#fff}
.chip.wait{background:#f0a020;color:#fff}.chip.none{background:#fff;color:#8f8aa3;border:1px dashed #b9b3cc}
.empty{text-align:center;color:var(--sub);padding:40px 10px;font-size:14px}
.empty div{font-size:34px;margin-bottom:6px}
@media(max-width:640px){
  h1{font-size:22px}.hero{padding:16px 14px 58px}
  .cards{grid-template-columns:repeat(2,1fr);gap:8px}
  .card{padding:12px}.card .v{font-size:18px}
  .r{padding:11px 12px;gap:10px}.av{width:38px;height:38px}
  .mid .d{display:none}
}
</style></head><body>
<div class="hero"><div class="in">
  <div class="nav"><a href="#" id="payLink">💸 หน้าจ่ายโร</a><a href="#" id="backLink">← หน้าค่าคอม</a></div>
  <h1>📜 ประวัติคืนโร</h1>
  <div class="lead">ทุกครั้งที่คืนโรให้ลูกค้า เรียงจากล่าสุด<br>🟢 ผ่านกลุ่ม = จ่ายจากหน้าจ่ายโร · 🟣 ตัดยอดรายคน = ตั้งวันตัดยอดในหน้าค่าคอม (Plus หรือโรกลุ่ม)</div>
</div></div>
<div class="wrap">
  <div class="cards">
    <div class="card all"><div class="ic">💰</div><div class="v" id="cAll">-</div><div class="l">คืนโรทั้งหมด</div></div>
    <div class="card grp"><div class="ic">🟢</div><div class="v" id="cGroup">-</div><div class="l">ผ่านกลุ่ม</div></div>
    <div class="card per"><div class="ic">🟣</div><div class="v" id="cPlus">-</div><div class="l">ตัดยอดรายคน</div></div>
    <div class="card mon"><div class="ic">📅</div><div class="v" id="cMonth">-</div><div class="l">เดือนนี้</div></div>
  </div>
  <div class="note" id="sinceNote"></div>
  <div class="tools">
    <div class="search"><span>🔍</span><input id="q" placeholder="ค้นหาชื่อ / @username / ID" oninput="render()" autocomplete="off"></div>
    <div class="seg">
      <button class="on" data-f="all" onclick="setF('all')">ทั้งหมด</button>
      <button data-f="group" onclick="setF('group')">ผ่านกลุ่ม</button>
      <button data-f="plus" onclick="setF('plus')">ตัดยอดรายคน</button>
    </div>
  </div>
  <div class="status" id="status">กำลังโหลด...</div>
  <div id="list"></div>
</div>
<script>
const TOKEN='__VIEW_TOKEN__'
document.getElementById('backLink').href='/commission/'+encodeURIComponent(TOKEN)
document.getElementById('payLink').href='/payout/'+encodeURIComponent(TOKEN)
let ROWS=[],F='all',AV={}
const TH=7*3600e3
const R=n=>'R$ '+Number(n||0).toLocaleString('en-US',{maximumFractionDigits:2})
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
const dkey=t=>new Date(t*1000+TH).toISOString().slice(0,10)
const DOW=['อาทิตย์','จันทร์','อังคาร','พุธ','พฤหัสบดี','ศุกร์','เสาร์']
const MON=['ม.ค.','ก.พ.','มี.ค.','เม.ย.','พ.ค.','มิ.ย.','ก.ค.','ส.ค.','ก.ย.','ต.ค.','พ.ย.','ธ.ค.']
function dlabel(k){const d=new Date(k+'T00:00:00Z');const today=dkey(Date.now()/1000),yest=dkey(Date.now()/1000-86400)
  const base=DOW[d.getUTCDay()]+' '+d.getUTCDate()+' '+MON[d.getUTCMonth()]+' '+(d.getUTCFullYear()+543)
  return k===today?'วันนี้ · '+base:k===yest?'เมื่อวาน · '+base:'วัน'+base}
const hm=t=>new Date(t*1000+TH).toISOString().slice(11,16)
function fcut(c){if(!c)return '';const d=c.slice(0,10).split('-');return Number(d[2])+' '+MON[Number(d[1])-1]+(c.includes('T')?' '+c.slice(11,16):'')}
const COLORS=['#7c5cff','#ff7eb3','#16a36a','#e08a00','#3a6fd8','#e5484d','#0ea5a4']
function avatar(r){const u=AV[r.uid];if(u)return '<div class="av" style="background-image:url('+esc(u)+')"></div>'
  const ch=(String(r.name||'?').trim()[0]||'?').toUpperCase();return '<div class="av" style="background:'+COLORS[Number(r.uid)%COLORS.length]+'">'+esc(ch)+'</div>'}
function setF(f){F=f;document.querySelectorAll('.seg button').forEach(b=>b.classList.toggle('on',b.dataset.f===f));render()}
function amtOf(r){return r.kind==='cut'?(r.amount||0):0}
function render(){
  const q=document.getElementById('q').value.trim().toLowerCase()
  const list=ROWS.filter(r=>(F==='all'||r.method===F)&&(!q||String(r.name||'').toLowerCase().includes(q)||String(r.username||'').toLowerCase().includes(q)||String(r.uid).includes(q)))
  const el=document.getElementById('list')
  if(!list.length){el.innerHTML='<div class="list"><div class="empty"><div>🗂️</div>'+(q?'ไม่เจอรายการที่ค้นหา':F==='plus'?'ยังไม่มีการตัดยอดรายคน':'ยังไม่มีรายการ')+'</div></div>';return}
  const days={},order=[]
  for(const r of list){const k=dkey(r.t);if(!days[k]){days[k]=[];order.push(k)}days[k].push(r)}
  el.innerHTML=order.map(k=>{
    const rs=days[k],tot=rs.reduce((a,r)=>a+amtOf(r),0),n=rs.filter(r=>r.kind==='cut').length
    return '<div class="day"><b>'+dlabel(k)+'</b><span>'+n+' คน · '+R(tot)+'</span></div><div class="list">'+rs.map(r=>{
      const how=r.method==='plus'?'Roblox Plus':'ส่งเองในหน้า Payouts'
      const chip=r.kind==='pending'?'<span class="chip wait">⏳ รอยืนยันตัดยอด</span>':r.kind==='unmatched'?'<span class="chip none">✕ ไม่นับ · '+how+'</span>':r.method==='group'?'<span class="chip group">🟢 ผ่านกลุ่ม</span>':(r.kind==='cut'?'<span class="chip plus">🟣 ตัดยอดรายคน</span>':'<span class="chip back">'+(r.kind==='clear'?'ล้างวันตัดยอด':'ถอยวันตัดยอด')+'</span>')
      const tcls=r.kind==='pending'?' tw':r.kind==='unmatched'?' tu':r.kind!=='cut'?' tb':(r.method==='group'?' tg':' tp')
      let det=''
      if(r.method==='group')det=r.ref?'ชุดจ่าย '+esc(r.ref):''
      else if(r.kind==='cut')det=(r.from?'ยอดหลัง '+fcut(r.from):'ยอดทั้งหมด')+' → '+fcut(r.to)+(r.count?' · '+r.count+' ชิ้น':'')
      else det=(r.from?fcut(r.from):'-')+' → '+(r.to?fcut(r.to):'ไม่มี')
      if(r.note)det+=(det?' · ':'')+esc(r.note)
      const a=r.kind==='pending'?'<span style="color:#e08a00">'+R(r.amount)+'</span><small>รอยืนยัน</small>':r.kind==='unmatched'?'<span style="color:#aaa3c2">'+R(r.amount)+'</span><small>ไม่นับ</small>':r.kind!=='cut'?'<span style="color:#aaa3c2">-</span>':(r.amount==null?'<span style="color:#e5484d">?</span>':R(r.amount)+(r.exact!=null&&r.exact!==r.amount?'<small>('+r.exact+')</small>':''))
      return '<div class="r'+tcls+(r.kind==='cut'||r.kind==='pending'?'':' muted')+'">'+avatar(r)+'<div class="mid"><div class="n">'+esc(r.name||r.uid)+'</div><div class="m">'+hm(r.t)+' น.'+(r.username?' · @'+esc(r.username):'')+'</div><div class="d">ID '+r.uid+' · '+det+'</div></div><div class="right"><div class="amt">'+a+'</div>'+chip+'</div></div>'
    }).join('')+'</div>'
  }).join('')
}
async function loadAvatars(){
  const ids=[...new Set(ROWS.map(r=>r.uid))].filter(u=>u&&!(u in AV)).slice(0,100)
  if(!ids.length)return
  try{const r=await fetch('/api/members/users?token='+encodeURIComponent(TOKEN)+'&ids='+ids.join(','));if(!r.ok)return;const j=await r.json()
    for(const u of ids){const x=j[u]||{};AV[u]=x.avatar||''}render()}catch(_){}
}
async function load(){
  try{
    const r=await fetch('/api/payout/history');const j=await r.json()
    if(!r.ok)throw new Error(j.message||r.status)
    ROWS=j.rows||[]
    const sum=f=>ROWS.filter(f).reduce((a,r)=>a+amtOf(r),0)
    const mk=dkey(Date.now()/1000).slice(0,7)
    document.getElementById('cAll').textContent=R(sum(r=>true))
    document.getElementById('cGroup').textContent=R(sum(r=>r.method==='group'))
    document.getElementById('cPlus').textContent=R(sum(r=>r.method!=='group'))
    document.getElementById('cMonth').textContent=R(sum(r=>dkey(r.t).slice(0,7)===mk))
    const sn=document.getElementById('sinceNote')
    if(!j.since){sn.style.display='block';sn.textContent='ตัดยอดรายคนจะเริ่มขึ้นในหน้านี้ตั้งแต่ครั้งต่อไปที่ตั้งวันตัดยอด'}else sn.style.display='none'
    document.getElementById('status').textContent=''
    render();loadAvatars()
  }catch(e){const st=document.getElementById('status');st.className='status err';st.textContent='โหลดไม่สำเร็จ: '+e.message}
}
load()
</script></body></html>"""

# (2026-12-16) หน้าใส่รหัสสำหรับหน้าลิงก์ลับ (ค่าคอม / จ่ายโร / ทั้งหมด / inspect) -- ทุก /api/ แนบรหัสให้เอง · ผิด = เด้งหน้าใส่รหัส
LOGIN_GATE = r"""<script>
(function(){
  var K='phWebPw';
  function get(){try{return localStorage.getItem(K)||''}catch(e){return ''}}
  function put(v){try{v?localStorage.setItem(K,v):localStorage.removeItem(K)}catch(e){}}
  var of=window.fetch.bind(window);
  window.fetch=function(u,o){
    var url=typeof u==='string'?u:(u&&u.url)||'';
    if(url.indexOf('/api/')===0||url.indexOf(location.origin+'/api/')===0){
      o=Object.assign({},o||{});var h=new Headers(o.headers||{});h.set('X-Password',get());o.headers=h;
      return of(u,o).then(function(r){if(r.status===401||r.status===423){put('');show(r.status===423?'ใส่รหัสผิดหลายครั้ง รอ 10 นาทีแล้วลองใหม่':'')}return r});
    }
    return of(u,o);
  };
  function show(msg){
    if(document.getElementById('pwGate'))return;
    var d=document.createElement('div');d.id='pwGate';
    d.innerHTML='<div style="position:fixed;inset:0;background:rgba(15,18,30,.92);z-index:99999;display:flex;align-items:center;justify-content:center;font-family:Segoe UI,sans-serif">'+
      '<form id="pwForm" style="background:#fff;border-radius:16px;padding:26px 24px;width:min(340px,92vw);text-align:center">'+
      '<div style="font-size:30px">🔒</div><div style="font-weight:800;font-size:18px;margin:6px 0 4px;color:#1a1a2e">ใส่รหัสเว็บ</div>'+
      '<div style="font-size:12px;color:#888;margin-bottom:14px">รหัสเดียวกับหน้าแรกและแผงแอดมิน</div>'+
      '<input id="pwIn" type="password" autocomplete="current-password" style="width:100%;padding:11px 12px;border:1.5px solid #e4e6ef;border-radius:10px;font-size:15px" placeholder="รหัสผ่าน">'+
      '<div id="pwMsg" style="color:#ef4444;font-size:12px;min-height:18px;margin:8px 0">'+(msg||'')+'</div>'+
      '<button style="width:100%;padding:11px;border:none;border-radius:10px;background:#4f8ef7;color:#fff;font-weight:700;font-size:15px;cursor:pointer">เข้าสู่ระบบ</button></form></div>';
    (document.body||document.documentElement).appendChild(d);
    var f=document.getElementById('pwForm'),i=document.getElementById('pwIn'),m=document.getElementById('pwMsg');i.focus();
    f.onsubmit=function(e){e.preventDefault();m.textContent='กำลังตรวจ...';
      of('/api/auth',{headers:{'X-Password':i.value}}).then(function(r){
        if(r.ok){put(i.value);location.reload()}
        else{m.textContent=r.status===423?'ใส่รหัสผิดหลายครั้ง รอ 10 นาทีแล้วลองใหม่':'รหัสไม่ถูกต้อง';i.select()}
      }).catch(function(){m.textContent='เชื่อมต่อไม่ได้ ลองใหม่'})};
  }
  if(!get()){document.addEventListener('DOMContentLoaded',function(){show('')})}
})();
</script>"""


def with_login(html):
    return html.replace("<head>", "<head>" + LOGIN_GATE, 1)


COMMISSION_HTML = """<!DOCTYPE html>
<html lang="th">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ค่าคอมมิชชั่น</title><link rel="icon" type="image/png" href="data:image/png;base64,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"><link rel="apple-touch-icon" href="data:image/png;base64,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">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#f0f2f7;color:#1a1a2e;font-family:'Segoe UI',sans-serif;padding:28px 16px}
h1{color:#1a1a2e;font-size:22px;font-weight:700;margin-bottom:4px}
.sub{color:#888;font-size:12px;margin-bottom:22px}
.btn{padding:10px 24px;background:#4f8ef7;border:none;border-radius:9px;color:#fff;font-size:13px;font-weight:700;cursor:pointer}
.btn:hover{background:#3a7de8}.btn:disabled{background:#ccc;cursor:default}
.back{display:none;padding:8px 16px;background:#fff;border:1.5px solid #e4e6ef;border-radius:9px;color:#4f8ef7;font-size:13px;font-weight:700;cursor:pointer;margin-bottom:14px}
.back:hover{border-color:#4f8ef7}
.status{max-width:1400px;margin:0 auto 10px;font-size:13px;color:#aaa;min-height:16px}
.status.err{color:#ef4444}.status.ok{color:#22c55e}
.stats{max-width:1400px;margin:0 auto 14px;display:flex;gap:10px;flex-wrap:wrap}
.stat{flex:1;min-width:120px;background:#fff;border:1px solid #e4e6ef;border-radius:12px;padding:14px;text-align:center;box-shadow:0 1px 3px rgba(0,0,0,.04)}
.stat .val{font-size:22px;font-weight:700;color:#4f8ef7}
.stat .lbl{font-size:11px;color:#aaa;margin-top:3px;font-weight:600;text-transform:uppercase;letter-spacing:.5px}
.tbl-wrap{max-width:1400px;margin:0 auto;overflow-x:auto}
table{width:100%;border-collapse:separate;border-spacing:0 5px;font-size:13px}
thead th{padding:6px 14px;color:#bbb;font-size:11px;text-transform:uppercase;letter-spacing:.5px;text-align:left;font-weight:600}
tbody tr{background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.05)}
tbody tr.clickable{cursor:pointer}
tbody tr.clickable:hover{box-shadow:0 2px 8px rgba(79,142,247,.15)}
td{padding:11px 14px;border-top:1px solid #f0f2f7;border-bottom:1px solid #f0f2f7}
td:first-child{border-left:1px solid #f0f2f7;border-radius:10px 0 0 10px}
td:last-child{border-right:1px solid #f0f2f7;border-radius:0 10px 10px 0}
#listTbl td:last-child{position:sticky;right:0;background:#fff;box-shadow:-6px 0 8px -6px rgba(0,0,0,.12)}
#listTbl thead th:last-child{position:sticky;right:0;background:#f0f2f7}#listTbl thead{display:none}#listTbl tr.colHead{background:transparent;box-shadow:none}#listTbl tr.colHead th{padding:4px 14px 2px;color:#aaa;font-size:11px;letter-spacing:.3px;text-align:left;font-weight:700;background:transparent;border:none}#listTbl tr.colHead th:last-child{position:sticky;right:0;background:#f0f2f7}
.rank{color:#bbb;font-weight:700;font-size:13px}
.name-cell{color:#1a1a2e;font-weight:700}
.uid-cell{color:#aaa;font-size:11px;margin-top:2px}
.rowActs{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}.grp.wait{background:#fff4e0;color:#c77700;border-color:#f6d2a2}
.rbtn2{padding:3px 10px;border-radius:7px;font-size:11px;font-weight:700;cursor:pointer;border:1.5px solid #e4e6ef;background:#f7f8fc;color:#555;white-space:nowrap}
.rbtn2:hover{border-color:#4f8ef7;color:#4f8ef7}
.rbtn2.view{background:#4f8ef7;border-color:#4f8ef7;color:#fff}
.rbtn2.view:hover{background:#3b7be6;color:#fff}
.rbtn2.ok{border-color:#22a06b;color:#22a06b;background:#eafaf1}
.grp{display:inline-block;margin-left:6px;padding:1px 7px;border-radius:999px;font-size:10px;font-weight:700;vertical-align:middle}
.grp.in{background:#e3f6ec;color:#1e9e5a}
.grp.out{background:#fdeaea;color:#d04545}
.money{color:#2f6fd6;font-weight:700}
.comm{color:#1e9e5a;font-weight:700}
.base{color:#64748b;font-weight:700}
.buyerpay{color:#e0457b;font-weight:700}.pendSum{display:flex;flex-wrap:wrap;gap:10px;margin:10px 0 6px}.psCard{flex:1;min-width:150px;background:#fff;border-radius:12px;padding:10px 14px;border:2px solid #eee;box-shadow:0 2px 8px rgba(0,0,0,.04);text-align:center}.psCard .psVal{font-size:20px;font-weight:800}.psCard .psLbl{font-size:11px;font-weight:700;color:#999;margin-top:2px}.psCard.b{border-color:#f7b6cc}.psCard.b .psVal{color:#e0457b}.psCard.o{border-color:#f6d2a2}.psCard.o .psVal{color:#d97706}.psCard.c{border-color:#b5e6c8}.psCard.c .psVal{color:#1e9e5a}.psNote{font-size:11px;color:#c0392b;font-weight:600}.ownerpay{color:#d97706;font-weight:700}th.h-owner{color:#d97706!important}
.ownerpay{color:#d97a00;font-weight:700}
/* (2026-11-25) สีการ์ดสรุปตรงกับป้ายในเกม: ม่วง=คน · ชมพู=คนซื้อ 25% · ส้ม=เจ้าของแมพ 15% · เขียว=รวม 40% · ฟ้า=ยอดซื้อ */
#sPeople{color:#6b4fa3}
#sBuyerTotal,#dBuyerPay{color:#e0457b}
/* (2026-12-01) ค้างจ่ายลูกค้า + การ์ดคนซื้อได้ 25% ให้เด่น: ป้ายชมพูกระพริบเรืองแสง */
@keyframes owedPulse{0%,100%{box-shadow:0 0 0 0 rgba(224,69,123,.55);background:#ffe3ee}50%{box-shadow:0 0 0 6px rgba(224,69,123,0);background:#ffc2d9}}
@keyframes statPulse{0%,100%{box-shadow:0 0 0 0 rgba(224,69,123,.45);border-color:#e0457b}50%{box-shadow:0 0 0 9px rgba(224,69,123,0);border-color:#ff9cc0}}
.owed{display:inline-block;padding:4px 11px;border-radius:999px;background:#ffe3ee;color:#d6336c;font-weight:800;white-space:nowrap;animation:owedPulse 1.4s ease-in-out infinite}
.stat.hot{border:2px solid #e0457b;background:#fff5f9;animation:statPulse 1.4s ease-in-out infinite}
@media (prefers-reduced-motion:reduce){.owed,.stat.hot{animation:none}}
#sOwnerTotal,#dOwnerPay{color:#d97a00}
#sCommTotal,#dCommTotal{color:#1e9e5a}
#sSpentTotal,#dSpent{color:#2f6fd6}
#dCommBase{color:#64748b}
#dItems,#dAssets,#dBundles{color:#6b4fa3}
/* (2026-12-01) หัวคอลัมน์สีเดียวกับตัวเลขในคอลัมน์ (เจ้าของบอกว่าหัวข้อกับสีไม่ตรงกัน งง) */
th.h-spent{color:#2f6fd6!important}th.h-base{color:#64748b!important}th.h-buyer,th.h-owed{color:#e0457b!important}th.h-comm{color:#1e9e5a!important}th.h-count{color:#6b4fa3!important}
th[class^=h-]::before{content:'';display:inline-block;width:8px;height:8px;border-radius:50%;background:currentColor;margin-right:5px;vertical-align:middle}
#detailTbl .price{color:#2f6fd6}
.item-name{color:#1a1a2e;font-weight:600}
.price{color:#f59e0b;font-weight:700}
.badge{display:inline-block;padding:3px 9px;border-radius:6px;font-size:11px;font-weight:700}
.ba{background:#eff6ff;color:#3b82f6}.bb{background:#f5f3ff;color:#7c3aed}
.cyes{background:#f0fdf4;color:#22c55e}.cno{background:#f9fafb;color:#9ca3af}
.date-cell{color:#1a1a2e;font-size:13px;font-weight:500}
.time-cell{color:#aaa;font-size:12px;margin-top:2px}
.creator{color:#888;font-size:12px}
.thumb{width:48px;height:48px;border-radius:8px;object-fit:cover;background:#f0f2f7;display:block}
.wide{max-width:1400px}
.card{background:#fff;border:1px solid #e4e6ef;border-radius:14px;padding:16px 20px;max-width:1400px;margin:0 auto 14px;box-shadow:0 1px 4px rgba(0,0,0,.06)}
.date-row{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end}
.fg{display:flex;flex-direction:column;gap:4px}
.fg label{font-size:11px;color:#aaa;text-transform:uppercase;letter-spacing:.5px;font-weight:600}
input[type=date]{padding:8px 10px;background:#f7f8fc;border:1.5px solid #e4e6ef;border-radius:9px;color:#1a1a2e;font-size:13px;outline:none}
input[type=date]:focus{border-color:#4f8ef7}
input[type=text]{width:100%;padding:8px 12px;background:#f7f8fc;border:1.5px solid #e4e6ef;border-radius:9px;color:#1a1a2e;font-size:13px;outline:none}
input[type=text]:focus{border-color:#4f8ef7;background:#fff}
input[type=text]::placeholder{color:#bbb}
.qrow{display:flex;gap:6px;align-items:flex-end}
.qbtn{padding:8px 14px;background:#f7f8fc;border:1.5px solid #e4e6ef;border-radius:9px;color:#888;font-size:12px;cursor:pointer;font-weight:600}
.qbtn:hover{border-color:#4f8ef7;color:#4f8ef7}
.qbtn.active{background:#4f8ef7;color:#fff;border-color:#4f8ef7}
.searchBtn{padding:8px 16px;background:#4f8ef7;border:1.5px solid #4f8ef7;border-radius:9px;color:#fff;font-size:12px;cursor:pointer;font-weight:700;margin-left:6px}
.searchBtn:hover{background:#3a7de8}
.searchBtn.dirty{box-shadow:0 0 0 3px rgba(79,142,247,.35);animation:sbPulse 1.2s ease-in-out infinite}
@keyframes sbPulse{50%{box-shadow:0 0 0 6px rgba(79,142,247,.15)}}
.cutoffInput{width:190px;min-width:190px;padding:6px 4px;font-size:12px}
.cutoffWrap{display:flex;align-items:center;gap:6px}
/* (2026-12-17) เจ้าของขอซ่อนคอลัมน์ที่ไม่ได้ใช้: ฐานค่าคอม / คนซื้อได้ 25% / เจ้าของแมพได้ 15% / จำนวนครั้ง (ทุกขนาดจอ · ข้อมูลยังอยู่ ลบบรรทัดนี้ = กลับมา) */
#listTbl th.h-base,#listTbl th.h-buyer,#listTbl th.h-owner,#listTbl th.h-count,#listTbl td.base,#listTbl td.buyerpay,#listTbl td.ownerpay,#listTbl td.cnt{display:none!important}
/* (2026-12-17) จอเล็ก/มือถือ: แถวตาราง → การ์ดทีละคน (เดิมช่องตัดยอดตรึงขวากว้าง ~310px บังชื่อ/ยอดเกือบทั้งจอ)
   บน: รูป + ชื่อ + ป้าย · กลาง: ตัวเลข 2 ช่องต่อแถว (ค้างจ่ายเด่นสุด) · ล่าง: ตัดยอด เต็มความกว้าง */
@media (max-width:900px){
  .tbl-wrap{overflow-x:visible}
  #listTbl,#listTbl tbody{display:block;width:100%}
  #listTbl tr.colHead{display:none}
  #listTbl tr.groupRow{display:block}
  #listTbl tr.groupRow td{display:block}
  #listTbl tr.clickable{display:flex;flex-wrap:wrap;align-items:stretch;gap:6px;padding:12px;margin:0 0 10px;border-radius:14px;background:#fff;box-shadow:0 1px 4px rgba(0,0,0,.06)}
  #listTbl tr.clickable td{display:block;border:none;padding:0;position:static;box-shadow:none;background:transparent}
  #listTbl tr.clickable td.rank{display:none}
  #listTbl tr.clickable td:nth-child(2){flex:0 0 48px}
  #listTbl tr.clickable td:nth-child(3){flex:1 1 calc(100% - 60px);min-width:0}
  #listTbl tr.clickable td[data-label]{flex:1 1 calc(50% - 6px);min-width:120px;background:#f7f8fc;border-radius:10px;padding:7px 8px;font-size:13px;font-weight:700}
  #listTbl tr.clickable td[data-label]::before{content:attr(data-label);display:block;font-size:10px;color:#999;font-weight:600;margin-bottom:2px}
  #listTbl tr.clickable td.owedcell{background:#fff0f5}
  #listTbl tr.clickable td.cutcell{flex:1 1 100%;background:#f0f6ff}
  .cutoffWrap{flex-wrap:wrap;gap:6px}
  .cutoffInput{flex:1 1 170px;width:auto;min-width:0;font-size:13px;padding:8px 6px}
  .rowActs{flex-wrap:wrap}
  .qbtn,.searchBtn{white-space:nowrap}
  .searchBtn{margin-left:0}
}

#listTbl tr.groupRow{background:transparent;box-shadow:none}
#listTbl tr.groupRow td{position:static;background:transparent;box-shadow:none;border:none;padding:14px 4px 4px;font-size:14px;font-weight:800}
#listTbl tr.groupRow.pending td{color:#e67e22}
#listTbl tr.groupRow.done td{color:#22a55b}
#listTbl tr.settled td,#listTbl tr.settled td:last-child{background:#f3fbf6}
.settledMark{width:18px;font-size:16px;color:#22a55b;font-weight:800;text-align:center}
.cutoffLabel{font-size:13px;color:#1a1a2e;font-weight:700;padding:8px 0}
</style>
</head>
<body>

<div style="max-width:1400px;margin:0 auto 18px">
  <a id="joinsLink" href="/admin" target="_blank" rel="noopener" style="float:right;padding:8px 14px;background:#9b5de5;color:#fff;border-radius:9px;font-size:13px;font-weight:700;text-decoration:none">🛡️ แผงจัดการ (คนในเซิร์ฟ · ประวัติคนเข้า · สั่งคำสั่ง)</a>
  <h1>ค่าคอมมิชชั่น</h1>
  <div class="sub">ค่าคอม = 40% ของยอดที่เข้าเกณฑ์ (ไม่นับไอเทมราคา 5 Robux ลงไป และ Limited) — ยอดสะสมทั้งหมด ยังไม่หักส่วนที่จ่ายไปแล้ว กดชื่อเพื่อดูรายการซื้อ</div>
</div>

<button class="back" id="backBtn" onclick="showList()">← กลับไปรายชื่อทั้งหมด</button>

<div class="status" id="status"></div>
<div id="detailInfoNote" style="max-width:1400px;margin:-8px auto 10px;font-size:13px;color:#a99bc0"></div>

<div id="listView">
  <div class="card">
    <div class="date-row">
      <div class="fg"><label>จากวันที่</label><input type="date" id="listFromDate" onchange="listDirty()"></div>
      <div class="fg"><label>ถึงวันที่</label><input type="date" id="listToDate" onchange="listDirty()"></div>
      <div class="qrow">
        <button class="qbtn" onclick="listQuickFilter(1)">วันนี้</button>
        <button class="qbtn" onclick="listQuickFilter(7)">7 วัน</button>
        <button class="qbtn" onclick="listQuickFilter(30)">30 วัน</button>
        <button class="qbtn active" onclick="listQuickFilter(0)">ทั้งหมด</button>
        <button class="searchBtn" id="listSearchBtn" onclick="listSearch()">🔍 ค้นหา</button>
      </div>
    </div>
    <div class="date-row" style="margin-top:10px">
      <div class="fg" style="flex:1;min-width:200px"><label>ค้นหาชื่อ / User ID</label><input type="text" id="nameSearch" placeholder="พิมพ์ชื่อหรือ User ID..." oninput="filterListByName()"></div>
      <div class="qrow" style="align-self:flex-end"><button class="qbtn" id="xlsxBtn" onclick="downloadSheet()">⬇️ ดาวน์โหลดไฟล์ตัดยอด (.xlsx)</button> <a class="qbtn" id="payoutLink" href="#" onclick="this.href='/payout/'+encodeURIComponent(TOKEN)" target="_blank" rel="noopener" style="text-decoration:none;background:#e9fbf1;border-color:#9fe0bd;color:#1e9e5a">💸 หน้าจ่ายโร</a> <a class="qbtn" id="membersLink" href="#" onclick="this.href='/members/'+encodeURIComponent(TOKEN)" target="_blank" rel="noopener" style="text-decoration:none;background:#eef4ff;border-color:#b9cffb;color:#3a6fd8">👥 สมาชิกกลุ่ม</a> <a class="qbtn" id="payHistLink" href="#" onclick="this.href='/payhistory/'+encodeURIComponent(TOKEN)" target="_blank" rel="noopener" style="text-decoration:none;background:#fff4e0;border-color:#f6d2a2;color:#c77700">📜 ประวัติคืนโร</a> <a class="qbtn" id="plusChip" href="#" onclick="this.href='/payout/'+encodeURIComponent(TOKEN)" target="_blank" rel="noopener" style="display:none;text-decoration:none;background:#f3eeff;border-color:#d6c8fb;color:#7c3aed" title="ลิมิตโอนโรผ่าน Roblox Plus วันนี้"></a></div>
    </div>
    <div class="qrow" id="stFilterRow" style="margin-top:10px">
      <button class="qbtn active" data-st="all" onclick="setStFilter('all')">ทั้งหมด</button>
      <button class="qbtn" data-st="pending" onclick="setStFilter('pending')">⏳ ยังไม่ได้ตัดยอด <span id="stCntP"></span></button>
      <button class="qbtn" data-st="done" onclick="setStFilter('done')">✓ ตัดยอดแล้ว <span id="stCntD"></span></button>
    </div>
  </div>
  <div class="stats" id="listStats" style="display:none">
    <div class="stat"><div class="val" id="sPeople">0</div><div class="lbl" id="lPeople">คนที่ซื้อ</div></div>
    <div class="stat"><div class="val" id="sBuyerTotal">0</div><div class="lbl" id="lBuyerTotal">คนซื้อได้รวม 25% (Robux)</div></div>
    <div class="stat"><div class="val" id="sOwnerTotal">0</div><div class="lbl" id="lOwnerTotal">เจ้าของแมพได้รวม 15% (Robux)</div></div>
    <div class="stat"><div class="val" id="sCommTotal">0</div><div class="lbl" id="lCommTotal">ค่าคอมรวม 40% (Robux)</div></div>
    <div class="stat"><div class="val" id="sSpentTotal">0</div><div class="lbl" id="lSpentTotal">ยอดซื้อรวมทั้งหมด (ไม่หักค่าคอม)</div></div>
  </div>
  <div class="tbl-wrap">
    <table id="listTbl" style="display:none">
      <thead><tr><th>#</th><th style="width:52px"></th><th>ผู้เล่น</th><th class="h-spent">ยอดซื้อรวม</th><th class="h-base">ฐานค่าคอม</th><th class="h-buyer">คนซื้อได้ 25%</th><th class="h-owner">เจ้าของแมพได้ 15%</th><th class="h-owed">ค้างจ่ายลูกค้า 25%<br><span style="text-transform:none">(หลังวันตัดยอด → วันนี้)</span></th><th class="h-comm">รวม 40%</th><th class="h-count">จำนวนครั้ง</th><th>ซื้อล่าสุด</th><th>ตัดยอดล่าสุด</th></tr></thead>
      <tbody id="listBody"></tbody>
    </table>
  </div>
</div>

<div id="detailView" style="display:none">
  <div class="card">
    <div class="date-row">
      <div class="fg"><label>จากวันที่</label><input type="date" id="fromDate" onchange="renderDetail()"></div>
      <div class="fg"><label>ถึงวันที่</label><input type="date" id="toDate" onchange="renderDetail()"></div>
      <div class="qrow">
        <button class="qbtn" onclick="quickFilter(7)">7 วัน</button>
        <button class="qbtn" onclick="quickFilter(30)">30 วัน</button>
        <button class="qbtn active" onclick="quickFilter(0)">ทั้งหมด</button>
      </div>
    </div>
    <div class="date-row" style="margin-top:10px">
      <div class="fg"><label>ตัดยอดล่าสุด</label><div class="cutoffLabel" id="cutoffLabel">-</div></div>
      <button class="qbtn" onclick="saveDetailCutoff()">💾 บันทึกเป็นวันตัดยอดล่าสุด</button><button class="qbtn" style="background:#e9fbf1;border-color:#9fdcbd;color:#1f7a4d" onclick="saveDetailCutoff(nowTh())" title="ตัดยอดถึงเวลานี้ · ซื้อหลังจากนี้ (วันเดียวกันก็ได้) นับเป็นยอดรอบใหม่">⏱ ตัดยอดถึงตอนนี้</button>
    </div>
  </div>
  <div class="stats" id="detailStats">
    <div class="stat"><div class="val" id="dItems">0</div><div class="lbl">รายการที่ซื้อ</div></div>
    <div class="stat"><div class="val" id="dAssets">0</div><div class="lbl">Asset</div></div>
    <div class="stat"><div class="val" id="dBundles">0</div><div class="lbl">Bundle</div></div>
    <div class="stat"><div class="val" id="dSpent">0</div><div class="lbl">ยอดซื้อรวม</div></div>
    <div class="stat"><div class="val" id="dCommBase">0</div><div class="lbl">ฐานค่าคอม</div></div>
    <div class="stat"><div class="val" id="dBuyerPay">0</div><div class="lbl">คนซื้อได้ 25%</div></div>
    <div class="stat"><div class="val" id="dOwnerPay">0</div><div class="lbl">เจ้าของแมพได้ 15%</div></div>
    <div class="stat"><div class="val" id="dCommTotal">0</div><div class="lbl">รวมค่าคอม 40%</div></div>
  </div>
  <div class="tbl-wrap">
    <table id="detailTbl">
      <thead><tr><th style="width:60px"></th><th>สินค้า</th><th>ผู้สร้าง</th><th class="h-spent">ราคา</th><th>ประเภท</th><th>นับค่าคอม</th><th>วันที่</th><th>เวลา</th></tr></thead>
      <tbody id="detailBody"></tbody>
    </table>
  </div>
</div>

<script>
const TOKEN='__VIEW_TOKEN__'
// (2026-12-11) ปุ่มนี้ไปหน้าแผงจัดการ /admin แล้ว (ต้องใส่รหัสเว็บ)
function pad(n){return String(n).padStart(2,'0')}
function fmtParts(ts){
  const d=new Date(ts*1000)
  return{date:`${pad(d.getDate())}/${pad(d.getMonth()+1)}/${d.getFullYear()}`,time:`${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`}
}

function showList(){
  document.getElementById('detailView').style.display='none'
  document.getElementById('listView').style.display='block'
  document.getElementById('backBtn').style.display='none'
  document.getElementById('detailInfoNote').textContent=''
  _detailUid=0 // ชื่อ/รูปที่โหลดค้างอยู่ของคนเดิมจะไม่เขียนทับ
  history.replaceState(null,'','#')
}

const BLANK_PX="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
const COMMISSION_RATE=__COMMISSION_RATE__
const BUYER_RATE=__BUYER_RATE__
function fmtR(n){return 'R$ '+(n||0).toLocaleString(undefined,{maximumFractionDigits:2})}
// แบ่งค่าคอม 40% (ที่คำนวณแล้ว) เป็น คนซื้อ BUYER_RATE / เจ้าของแมพ ส่วนที่เหลือ -- คิดจากยอดที่ได้แล้ว ไม่คำนวณแยก 2 รอบ (กันคลาดเคลื่อนจากการปัดเศษซ้ำ)
function splitComm(total){const buyer=Math.round((total*BUYER_RATE/COMMISSION_RATE)*100)/100;return{buyer,owner:Math.round((total-buyer)*100)/100}}
let _listRows=[]

function filterListByName(){
  const q=(document.getElementById('nameSearch').value||'').trim().toLowerCase()
  if(!q){renderList(_listRows);return}
  const filtered=_listRows.filter(b=>{
    const name=(b.displayName||b.username||'').toLowerCase()
    const uname=(b.username||'').toLowerCase()
    const uid=String(b.userId||'')
    return name.includes(q)||uname.includes(q)||uid.includes(q)
  })
  renderList(filtered)
}

// (2026-12-15) ปุ่มกรอง: ทั้งหมด / ยังไม่ได้ตัดยอด / ตัดยอดแล้ว (ใช้ร่วมกับช่องค้นหาได้)
let _stFilter='all'
function setStFilter(v){
  _stFilter=v
  document.querySelectorAll('#stFilterRow .qbtn').forEach(b=>b.classList.toggle('active',b.dataset.st===v))
  filterListByName()
}
function renderList(rows){
  // แยก 2 กลุ่ม: ยังไม่ได้ตัดยอดถึงปัจจุบัน (บน) / ตัดยอดแล้ว ✓ (ล่าง) -- ลำดับในกลุ่มคงเดิม
  let pending=rows.filter(b=>!isSettled(b)), done=rows.filter(isSettled)
  const cP=document.getElementById('stCntP'),cD=document.getElementById('stCntD')
  if(cP)cP.textContent='('+pending.length+')'
  if(cD)cD.textContent='('+done.length+')'
  if(_stFilter==='pending')done=[]
  else if(_stFilter==='done')pending=[]
  // (2026-12-15) หัวข้อ "ยังไม่ได้ตัดยอด" รวมยอดค้าง: คนซื้อ 25% / เจ้าของแมพ 15% / รวม 40% (นับเฉพาะที่ซื้อหลังตัดยอด)
  const sumOf=(list,f)=>list.reduce((t,b)=>t+(Number(b[f])||0),0)
  const pendSum=list=>{const by=sumOf(list,'outstandingPay'),ow=sumOf(list,'outstandingOwner');const miss=list.some(b=>b.outstandingPay==null)
    const card=(cls,lbl,v)=>`<div class="psCard ${cls}"><div class="psVal">${fmtR(v)}</div><div class="psLbl">${lbl}</div></div>`
    return `<div class="pendSum">`+card('b','ค้างจ่ายคนซื้อ 25%',by)+card('o','เจ้าของแมพได้ 15%',ow)+card('c','รวม 40%',Math.round((by+ow)*100)/100)+`</div>`+(miss?'<div class="psNote">⚠️ บางคนดึงข้อมูลไม่สำเร็จ ยอดอาจขาด</div>':'')}
  // (2026-12-15) หัวตาราง (ชื่อคอลัมน์) ย้ายมาอยู่ใต้หัวข้อกลุ่ม ติดกับแถวข้อมูล
  const th=document.querySelector('#listTbl thead tr'),colHead=th?`<tr class="colHead">${th.innerHTML}</tr>`:''
  const group=(cls,label,list,start)=>list.length
    ?`<tr class="groupRow ${cls}"><td colspan="12">${label} (${list.length} คน)${cls==='pending'?pendSum(list):''}</td></tr>`+colHead+list.map((b,i)=>rowHtml(b,start+i)).join('')
    :''
  document.getElementById('listBody').innerHTML=
    group('pending','⏳ ยังไม่ได้ตัดยอดถึงวันที่ซื้อล่าสุด',pending,0)+
    group('done','✓ ตัดยอดถึงปัจจุบันแล้ว',done,pending.length)
}

// (2026-12-09) ปุ่มคัดลอก username ในแถว (ไม่มี username ใช้ User ID แทน) -> เอาไปวางค้นหา/ตัดยอดในหน้าหลักได้เลย
function copyUid(uid,btn){
    const txt=String(uid)
    const done=()=>{const o=btn.textContent;btn.textContent='✓ คัดลอกแล้ว';btn.classList.add('ok');setTimeout(()=>{btn.textContent=o;btn.classList.remove('ok')},1500)}
    const fallback=()=>{const t=document.createElement('textarea');t.value=txt;t.style.position='fixed';t.style.opacity='0';document.body.appendChild(t);t.select();try{document.execCommand('copy')}catch(e){}document.body.removeChild(t);done()}
    if(navigator.clipboard&&window.isSecureContext){navigator.clipboard.writeText(txt).then(done,fallback)}else{fallback()}
}

// (2026-12-15) นับ 15 วันหลังเข้ากลุ่ม (คืนโรผ่านกลุ่มได้) · (2026-12-19) วันที่จาก Roblox โดยตรง (เข้าล่าสุด)
function grp15(b){const at=Number(b.groupJoinAt)||0;if(!at)return '';const left=Math.ceil((at+15*86400-Date.now()/1000)/86400);const d=new Date((at+7*3600)*1000);const ds=String(d.getUTCDate()).padStart(2,'0')+'/'+String(d.getUTCMonth()+1).padStart(2,'0')+'/'+d.getUTCFullYear();
 return left>0?'<span class="grp wait" title="เข้ากลุ่มเมื่อ '+ds+' · ครบ 15 วันแล้วถึงส่งโรผ่านกลุ่มได้">⏳ อีก '+left+' วันครบ 15 วัน</span>':'<span class="grp in" title="เข้ากลุ่มเมื่อ '+ds+'">✓ ครบ 15 วัน</span>'}
function rowHtml(b,i){
    const name=b.displayName||b.username||('ID '+b.userId)
    const last=b.lastTs?fmtParts(b.lastTs).date:'-'
    const pay=b.commissionPay!=null?b.commissionPay:(b.commissionBase||0)*COMMISSION_RATE
    const buyerPay=b.buyerPay!=null?b.buyerPay:splitComm(pay).buyer
    return `<tr class="clickable${isSettled(b)?' settled':''}" onclick="openDetail(${b.userId},'${(name+'').replace(/'/g,"\\\\'")}')">
      <td class="rank">${i+1}</td>
      <td><img class="thumb" src="${b.avatar||BLANK_PX}" onerror="this.onerror=null;this.src=BLANK_PX"></td>
      <td><div class="name-cell">${name}${b.inGroup===true?'<span class="grp in" title="อยู่ในกลุ่ม TangsanSoulland แล้ว">เข้ากลุ่มแล้ว</span>'+grp15(b):(b.inGroup===false?'<span class="grp out" title="ยังไม่ได้เข้ากลุ่ม TangsanSoulland">ยังไม่เข้ากลุ่ม</span>':'')}</div><div class="uid-cell">User ID ${b.userId}${b.username&&b.username!==name?' · @'+b.username:''}</div><div class="rowActs"><button class="rbtn2 view" onclick="event.stopPropagation();openDetail(${b.userId},'${(name+'').replace(/'/g,"\\\\'")}')">🔎 ดูข้อมูล</button><button class="rbtn2" onclick="event.stopPropagation();copyUid('${(b.username||b.userId)+''}',this)" title="คัดลอก username ไปค้นหา/ตัดยอดในหน้าหลัก">📋 คัดลอก username</button><button class="rbtn2" onclick="event.stopPropagation();copyUid('${b.userId}',this)" title="คัดลอก User ID">🆔 คัดลอก ID</button><a class="rbtn2" href="https://www.roblox.com/users/${b.userId}/profile" target="_blank" rel="noopener" onclick="event.stopPropagation()" title="เปิดโปรไฟล์ Roblox (แท็บใหม่)" style="text-decoration:none">👤 โปรไฟล์</a></div></td>
      <td class="money" data-label="ยอดซื้อรวม">${fmtR(b.totalSpent)}</td>
      <td class="base" data-label="ฐานค่าคอม">${fmtR(b.commissionBase)}</td>
      <td class="buyerpay" data-label="คนซื้อได้ 25%">${fmtR(buyerPay)}</td>
      <td class="ownerpay" data-label="เจ้าของแมพ 15%">${fmtR(b.ownerPay!=null?b.ownerPay:Math.round((pay-buyerPay)*100)/100)}</td>
      <td class="owedcell" data-label="ค้างจ่าย 25%">${b.outstandingPay==null?'-':(b.outstandingPay>0?'<span class="owed">'+fmtR(b.outstandingPay)+'</span>':fmtR(b.outstandingPay))}</td>
      <td class="comm" data-label="รวม 40%">${fmtR(pay)}</td>
      <td class="cnt" data-label="จำนวนครั้ง" style="color:#6b4fa3;font-weight:700">${b.purchaseCount||0}</td>
      <td class="date-cell" data-label="ซื้อล่าสุด">${last}</td>
      <td class="cutcell" data-label="ตัดยอดล่าสุด" onclick="event.stopPropagation()"><div class="cutoffWrap"><input type="datetime-local" class="cutoffInput" value="${cutInputVal(b.cutoffDate)}" onchange="saveCutoff(${b.userId},this.value,this)" title="ตัดยอดถึงวัน+เวลานี้ · ซื้อหลังจากนี้นับเป็นยอดใหม่"><button class="rbtn2" style="white-space:nowrap" title="ตัดยอดถึงตอนนี้ (ซื้อหลังจากนี้นับเป็นยอดใหม่ของรอบถัดไป)" onclick="saveCutoff(${b.userId},nowTh(),this)">⏱ ตอนนี้</button><span class="settledMark" title="ตัดยอดถึงวันที่ซื้อล่าสุดแล้ว">${isSettled(b)?'✓':''}</span></div></td>
    </tr>`
}

// ตัดยอดถึงปัจจุบันแล้ว = วันตัดยอด >= วันที่ซื้อล่าสุด (เทียบแบบ YYYY-MM-DD ตามเวลาเครื่อง)
function isoDate(ts){const d=new Date(ts*1000);return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}`}
function isSettled(b){
  const last=b.lastTsAll||b.lastTs
  return !!(b.cutoffDate&&last&&cutFromTs(b.cutoffDate)>last)
}
// (2026-12-15) ตัดยอดเป็นครั้ง: เก็บ "YYYY-MM-DDTHH:MM:SS" (เวลาไทย) · แบบเดิม "YYYY-MM-DD" = ตัดถึงสิ้นวัน
function cutFromTs(c){if(!c)return 0;if(c.includes('T')){const s=c.length>=19?c.slice(0,19):c.slice(0,16)+':00';return Math.floor(Date.parse(s+'+07:00')/1000)+(c.length>=19?1:60)}return Math.floor(Date.parse(c+'T00:00:00+07:00')/1000)+86400}
function nowTh(){const d=new Date(Date.now()+7*3600e3);return d.toISOString().slice(0,19)}
function cutInputVal(c){if(!c)return '';return c.includes('T')?c.slice(0,16):c+'T23:59'}
function fmtCut(c){if(!c)return '';const d=c.slice(0,10).split('-');const t=c.includes('T')?c.slice(11,16):'';return d[2]+'/'+d[1]+'/'+d[0]+(t?' เวลา '+t+' น.':' (ทั้งวัน)')}

async function saveCutoff(uid,date,el){
  el.disabled=true
  try{
    const res=await fetch('/api/cutoff?token='+encodeURIComponent(TOKEN),{
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({uid,date})
    })
    if(!res.ok){alert('บันทึกวันตัดยอดไม่สำเร็จ')}
    else{
      const b=_listRows.find(x=>x.userId===uid)
      if(b){b.cutoffDate=date||null;filterListByName()}
    }
  }catch(e){alert('เกิดข้อผิดพลาด: '+e.message)}
  el.disabled=false
}

// (2026-12-17) เลือกวันที่/ปุ่มช่วงเวลา = ตั้งค่าอย่างเดียว · กด "ค้นหา" ค่อยโหลด (เดิมเปลี่ยนนิดเดียวก็โหลดใหม่ทั้งหน้า ซ้อนกันจน Roblox ตอบ 429)
function listDirty(){const b=document.getElementById('listSearchBtn');if(b)b.classList.add('dirty')
  document.querySelectorAll('#listView .date-row .qbtn').forEach(x=>x.classList.remove('active'))}
function listSearch(){const b=document.getElementById('listSearchBtn');if(b)b.classList.remove('dirty');loadList()}
function listQuickFilter(days){
  document.querySelectorAll('#listView .date-row .qbtn').forEach(b=>b.classList.remove('active'))
  event.target.classList.add('active')
  if(!days){document.getElementById('listFromDate').value='';document.getElementById('listToDate').value=''}
  else{
    const now=new Date(),from=new Date(now)
    from.setDate(now.getDate()-days+1);from.setHours(0,0,0,0)
    document.getElementById('listFromDate').value=toISO(Math.floor(from.getTime()/1000))
    document.getElementById('listToDate').value=toISO(Math.floor(now.getTime()/1000))
  }
  const b=document.getElementById('listSearchBtn');if(b)b.classList.add('dirty')
}

async function downloadSheet(){
  const btn=document.getElementById('xlsxBtn')
  const label=btn.textContent
  btn.disabled=true;btn.textContent='กำลังสร้างไฟล์...'
  try{
    const res=await fetch('/api/commission-xlsx?token='+encodeURIComponent(TOKEN))
    if(!res.ok){let m=res.status;try{m=(await res.json()).message||m}catch(_){};throw new Error(m)}
    const blob=await res.blob()
    const d=new Date(),pad=n=>String(n).padStart(2,'0')
    const a=document.createElement('a')
    a.href=URL.createObjectURL(blob)
    a.download='ตัดยอดค่าคอม_'+d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate())+'.xlsx'
    document.body.appendChild(a);a.click();a.remove()
    setTimeout(()=>URL.revokeObjectURL(a.href),5000)
  }catch(e){
    const s=document.getElementById('status');s.className='status err';s.textContent='ดาวน์โหลดไม่สำเร็จ: '+e.message
  }finally{btn.disabled=false;btn.textContent=label}
}

// (2026-12-16) ไฟล์ .csv สำหรับ Upload .csv ในหน้า Payouts ของกลุ่ม (เว็บไม่จ่ายเอง)
async function downloadPayout(){
  const btn=document.getElementById('payoutBtn')
  const label=btn.textContent
  const s=document.getElementById('status')
  btn.disabled=true;btn.textContent='กำลังสร้างไฟล์...'
  try{
    const res=await fetch('/api/payout-csv?token='+encodeURIComponent(TOKEN))
    if(!res.ok){let m=res.status;try{m=(await res.json()).message||m}catch(_){};throw new Error(m)}
    const n=+res.headers.get('X-Payout-Count')||0,tot=+res.headers.get('X-Payout-Total')||0
    const u15=+res.headers.get('X-Skip-Under15')||0,ng=+res.headers.get('X-Skip-NotInGroup')||0,fl=+res.headers.get('X-Skip-Failed')||0
    let msg='💸 ไฟล์จ่ายโร: '+n+' คน รวม R$ '+tot.toLocaleString()+' (ปัดเศษลงแล้ว)'
    const sk=[];if(u15)sk.push(u15+' คนยังอยู่กลุ่มไม่ครบ 15 วัน');if(ng)sk.push(ng+' คนยังไม่เข้ากลุ่ม');if(fl)sk.push(fl+' คนโหลดยอดไม่ได้')
    if(sk.length)msg+=' · ข้าม: '+sk.join(', ')
    if(!n){s.className='status err';s.textContent=msg+' — ไม่มีใครพร้อมรับโร เลยไม่ได้สร้างไฟล์';return}
    const blob=await res.blob()
    const d=new Date(),pad=x=>String(x).padStart(2,'0')
    const a=document.createElement('a')
    a.href=URL.createObjectURL(blob)
    a.download='payout_'+d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate())+'.csv'
    document.body.appendChild(a);a.click();a.remove()
    setTimeout(()=>URL.revokeObjectURL(a.href),5000)
    s.className='status';s.textContent=msg+' · จ่ายเสร็จแล้วอย่าลืมกดตัดยอดคนที่จ่าย'
  }catch(e){
    s.className='status err';s.textContent='สร้างไฟล์ไม่สำเร็จ: '+e.message
  }finally{btn.disabled=false;btn.textContent=label}
}

let _listReq=0
async function loadList(){
  const myReq=++_listReq  // (2026-12-17) เปลี่ยนวันที่ระหว่างโหลด → ใช้ผลของคำขอล่าสุดเท่านั้น
  const status=document.getElementById('status')
  status.className='status';status.textContent='กำลังโหลด...'
  document.getElementById('listStats').style.display='none'
  document.getElementById('listTbl').style.display='none'
  const from=dateToTs(document.getElementById('listFromDate').value,false)
  const to=dateToTs(document.getElementById('listToDate').value,true)
  const params=new URLSearchParams({token:TOKEN})
  if(from!==null)params.set('from',from)
  if(to!==null)params.set('to',to)
  try{
    const res=await fetch('/api/commission?'+params)
    if(myReq!==_listReq)return
    if(res.status===401||res.status===403){status.className='status err';status.textContent='ลิงก์ไม่ถูกต้อง';return}
    const data=await res.json()
    if(myReq!==_listReq)return
    if(!res.ok){status.className='status err';status.textContent='Error: '+(data.message||res.status);return}
    const rows=data.buyers||[]
    document.getElementById('lPeople').textContent=data.ranged?'คนที่ซื้อในช่วงนี้':'คนที่เคยซื้อ'
    document.getElementById('lBuyerTotal').textContent=(data.ranged?'คนซื้อได้รวม 25% ในช่วงนี้':'คนซื้อได้รวม 25% ทั้งหมด')+' (Robux)'
    document.getElementById('lOwnerTotal').textContent=(data.ranged?'เจ้าของแมพได้รวม 15% ในช่วงนี้':'เจ้าของแมพได้รวม 15% ทั้งหมด')+' (Robux)'
    document.getElementById('lCommTotal').textContent=(data.ranged?'ค่าคอมรวม 40% ในช่วงนี้':'ค่าคอมรวม 40% ทั้งหมด')+' (Robux)'
    document.getElementById('lSpentTotal').textContent=(data.ranged?'ยอดซื้อรวมในช่วงนี้':'ยอดซื้อรวมทั้งหมด')+' (ไม่หักค่าคอม)'
    if(!rows.length){status.className='status';status.textContent=data.ranged?'ไม่มีใครซื้อในช่วงวันที่นี้':'ยังไม่มีข้อมูลการซื้อ';return}
    status.textContent=''
    document.getElementById('sPeople').textContent=rows.length.toLocaleString()
    // (2026-11-25) + ยอดเจ้าของแมพรวม = ค่าคอมรวม − ส่วนคนซื้อรวม (ต่อคน ไม่คิดแยกรอบ กันปัดเศษคลาด) · สีการ์ดตรงกับป้ายในเกม
    const _comm=rows.reduce((s,b)=>s+(b.commissionPay!=null?b.commissionPay:(b.commissionBase||0)*COMMISSION_RATE),0)
    const _buyer=rows.reduce((s,b)=>{const pay=b.commissionPay!=null?b.commissionPay:(b.commissionBase||0)*COMMISSION_RATE;return s+(b.buyerPay!=null?b.buyerPay:splitComm(pay).buyer)},0)
    document.getElementById('sBuyerTotal').textContent=fmtR(_buyer)
    document.getElementById('sOwnerTotal').textContent=fmtR(_comm-_buyer)
    document.getElementById('sCommTotal').textContent=fmtR(_comm)
    document.getElementById('sSpentTotal').textContent=fmtR(rows.reduce((s,b)=>s+(b.totalSpent||0),0))
    document.getElementById('listStats').style.display='flex'
    _listRows=rows
    filterListByName()
    document.getElementById('listTbl').style.display='table'
  }catch(e){status.className='status err';status.textContent='เกิดข้อผิดพลาด: '+e.message}
}

function dateToTs(s,end=false){
  if(!s)return null
  const[y,m,d]=s.split('-').map(Number)
  return Math.floor(new Date(y,m-1,d,end?23:0,end?59:0,end?59:0).getTime()/1000)
}
function toISO(ts){const d=new Date(ts*1000);return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}`}

function quickFilter(days){
  document.querySelectorAll('#detailView .qbtn').forEach(b=>b.classList.remove('active'))
  event.target.classList.add('active')
  if(!days){document.getElementById('fromDate').value='';document.getElementById('toDate').value=''}
  else{
    const now=new Date(),from=new Date(now)
    from.setDate(now.getDate()-days+1);from.setHours(0,0,0,0)
    document.getElementById('fromDate').value=toISO(Math.floor(from.getTime()/1000))
    document.getElementById('toDate').value=toISO(Math.floor(now.getTime()/1000))
  }
  renderDetail()
}

let _detailItems=[],_detailName='',_detailUid=0,_detailCutoff=null

function updateCutoffLabel(){
  document.getElementById('cutoffLabel').textContent=_detailCutoff?fmtCut(_detailCutoff):'ยังไม่เคยตัดยอด'
}

async function saveDetailCutoff(at){
  const to=at||document.getElementById('toDate').value
  if(!to){alert('เลือก "ถึงวันที่" ก่อน แล้วค่อยบันทึกเป็นวันตัดยอด');return}
  try{
    const res=await fetch('/api/cutoff?token='+encodeURIComponent(TOKEN),{
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({uid:_detailUid,date:to})
    })
    if(res.ok){_detailCutoff=to;updateCutoffLabel();alert('บันทึกวันตัดยอดแล้ว: '+fmtCut(to));showList();loadList()} // (2026-12-08) กด Close แล้วกลับหน้ารายชื่อ + โหลดยอดใหม่เอง (เดิมต้องกดกลับ + รีเฟรชเอง)
    else alert('บันทึกไม่สำเร็จ')
  }catch(e){alert('เกิดข้อผิดพลาด: '+e.message)}
}

function renderDetail(){
  let from=dateToTs(document.getElementById('fromDate').value,false)
  if(_detailCutoff&&from!==null&&document.getElementById('fromDate').value===toISO(cutFromTs(_detailCutoff)))from=Math.max(from,cutFromTs(_detailCutoff)) // (2026-12-15) ซ่อนที่ซื้อก่อนเวลาตัดยอดในวันเดียวกัน
  const to=dateToTs(document.getElementById('toDate').value,true)
  const items=_detailItems.filter(e=>(from===null||e.ts>=from)&&(to===null||e.ts<=to))

  document.getElementById('status').className='status ok'
  const uname=(_listRows.find(x=>x.userId===_detailUid)||{}).username
  document.getElementById('status').textContent=_detailName+' ('+(uname&&uname!==_detailName?'@'+uname+' · ':'')+'ID '+_detailUid+')'+(from||to?' — กรองตามช่วงวันที่':'')
  {const st=document.getElementById('status');const w=document.createElement('span');w.className='rowActs';w.style.cssText='display:inline-flex;margin:0 0 0 10px;vertical-align:middle'
   w.innerHTML=`<button class="rbtn2" onclick="copyUid('${_detailUid}',this)">🆔 คัดลอก ID</button>`+(uname?`<button class="rbtn2" onclick="copyUid('${String(uname).replace(/[^A-Za-z0-9_]/g,'')}',this)">📋 คัดลอก username</button>`:'')+`<a class="rbtn2" href="https://www.roblox.com/users/${Number(_detailUid)}/profile" target="_blank" rel="noopener" style="text-decoration:none">👤 โปรไฟล์</a>`
   st.appendChild(w)} // (2026-12-15) ปุ่มคัดลอก ID / โปรไฟล์ ในหน้ารายละเอียด
  document.getElementById('dItems').textContent=items.length.toLocaleString()
  document.getElementById('dAssets').textContent=items.filter(e=>e.tp!=='B').length.toLocaleString()
  document.getElementById('dBundles').textContent=items.filter(e=>e.tp==='B').length.toLocaleString()
  document.getElementById('dSpent').textContent=fmtR(items.reduce((s,e)=>s+(e.p||0),0))
  const commBase=items.filter(e=>e.earns).reduce((s,e)=>s+(e.p||0),0)
  document.getElementById('dCommBase').textContent=fmtR(commBase)
  const {buyer:dBuyerPay,owner:dOwnerPay}=splitComm(commBase*COMMISSION_RATE)
  document.getElementById('dBuyerPay').textContent=fmtR(dBuyerPay)
  document.getElementById('dBuyerPay').parentElement.classList.toggle('hot',dBuyerPay>0)
  document.getElementById('dOwnerPay').textContent=fmtR(dOwnerPay)
  document.getElementById('dCommTotal').textContent=fmtR(dBuyerPay+dOwnerPay)
  document.getElementById('detailBody').innerHTML=items.map(e=>{
    const isB=e.tp==='B',{date,time}=fmtParts(e.ts)
    return `<tr>
      <td><img class="thumb" src="${e.thumb||BLANK_PX}"></td>
      <td class="item-name">${e.nm||('ID:'+e.id)}</td>
      <td><span class="creator">${e.cr||'—'}</span></td>
      <td class="price">${e.p?'R$ '+e.p:'ฟรี'}</td>
      <td><span class="badge ${isB?'bb':'ba'}">${isB?'Bundle':'Asset'}</span></td>
      <td><span class="badge ${e.earns?'cyes':'cno'}">${e.earns?'✓ นับ':'ไม่นับ'}</span></td>
      <td><div class="date-cell">${date}</div></td>
      <td><div class="time-cell">${time}</div></td>
    </tr>`
  }).join('')
}

async function openDetail(uid,name){
  const status=document.getElementById('status')
  document.getElementById('listView').style.display='none'
  document.getElementById('detailView').style.display='block'
  document.getElementById('backBtn').style.display='inline-block'
  document.getElementById('fromDate').value='';document.getElementById('toDate').value=''
  document.querySelectorAll('#detailView .qbtn').forEach(b=>b.classList.remove('active'))
  document.querySelector('#detailView .qbtn:last-child').classList.add('active')
  history.replaceState(null,'','#u='+uid)
  status.className='status';status.textContent='กำลังโหลดรายการของ '+name+'...'
  document.getElementById('detailBody').innerHTML=''
  try{
    const res=await fetch('/api/commission-detail?token='+encodeURIComponent(TOKEN)+'&uid='+uid)
    if(res.status===401||res.status===403){status.className='status err';status.textContent='ลิงก์ไม่ถูกต้อง';return}
    const data=await res.json()
    if(!res.ok){status.className='status err';status.textContent='Error: '+(data.message||res.status);return}
    _detailItems=data.entries||[];_detailName=name;_detailUid=uid;_detailCutoff=data.cutoffDate||null
    updateCutoffLabel()
    if(_detailCutoff){
      // (2026-12-15) เริ่มแสดงตั้งแต่หลังเวลาตัดยอด (ตัดเป็นครั้ง = วันเดียวกันได้)
      document.getElementById('fromDate').value=toISO(cutFromTs(_detailCutoff))
      document.querySelectorAll('#detailView .qrow .qbtn').forEach(b=>b.classList.remove('active'))
    }
    renderDetail()
    loadDetailInfo(uid)
  }catch(e){status.className='status err';status.textContent='เกิดข้อผิดพลาด: '+e.message}
}

// เติมชื่อ/ผู้สร้าง/รูปทีหลัง (ตารางขึ้นก่อนทันที) -- ราคาไม่แตะ ใช้ราคาที่จ่ายจริง e.p จาก log เสมอ
async function loadDetailInfo(uid){
  const unique=[...new Map(_detailItems.map(e=>[`${e.tp}_${e.id}`,{id:e.id,tp:e.tp}])).values()]
  if(!unique.length)return
  const note=document.getElementById('detailInfoNote')
  if(note)note.textContent='กำลังโหลดชื่อและรูปไอเทม...'
  try{
    const r=await fetch('/api/item-details',{method:'POST',headers:{'Content-Type':'application/json','X-View-Token':TOKEN},body:JSON.stringify(unique)})
    if(!r.ok)throw new Error(r.status)
    const map=await r.json()
    if(uid!==_detailUid)return // เปลี่ยนไปดูคนอื่นแล้ว
    _detailItems.forEach(e=>{
      const d=map[`${e.tp}_${e.id}`]
      if(!d)return
      e.nm=d.name||e.nm||''
      e.cr=d.creator||''
      e.thumb=d.thumb||''
    })
    renderDetail()
  }catch(err){
    if(uid===_detailUid&&note)note.textContent='โหลดชื่อ/รูปไอเทมไม่สำเร็จ ลองรีเฟรชหน้าอีกครั้ง'
    return
  }
  if(uid===_detailUid&&note)note.textContent=''
}

// เปิดตรงเข้ารายละเอียดได้ถ้ามี #u=<userId> ติดมาใน URL (เผื่อแชร์ลิงก์เฉพาะคน)
window.addEventListener('DOMContentLoaded',()=>{
  const m=location.hash.match(/^#u=(\\d+)/)
  if(m){openDetail(Number(m[1]),'ID '+m[1])}
  else{loadList()}
})
</script>
<script>
(function(){async function plusChip(){try{const r=await fetch('/api/plus/limit');if(!r.ok)return;const j=await r.json();const el=document.getElementById('plusChip');if(!el||!j.has)return
const n=j.canSend,c=n<=0?'#d6336c':(n<1000?'#c77700':'#7c3aed');el.style.display='';el.style.color=c
el.textContent=n<=0?'💜 Plus: เต็มแล้ว':'💜 Plus ส่งได้อีก R$ '+Number(n).toLocaleString('en-US')}catch(e){}}
plusChip();setInterval(plusChip,60000);document.addEventListener('ph-synced',()=>setTimeout(plusChip,800))})();
</script>
</body>
</html>"""

# ── หน้า "ซื้อผ่านหน้า Inspect" แบบแยก URL ลับ (เหมือน /all/) -- อ่าน InspectPurchaseLog_v1 อย่างเดียว ไม่ปนกับยอดซื้อ/ค่าคอม ──
INSPECT_HTML = """<!DOCTYPE html>
<html lang="th">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ซื้อผ่านหน้า Inspect</title><link rel="icon" type="image/png" href="data:image/png;base64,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"><link rel="apple-touch-icon" href="data:image/png;base64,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">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#f0f2f7;color:#1a1a2e;font-family:'Segoe UI',sans-serif;padding:28px 16px}
h1{color:#1a1a2e;font-size:22px;font-weight:700;margin-bottom:4px}
.sub{color:#888;font-size:12px;margin-bottom:22px;line-height:1.6}
.wrap{max-width:1100px;margin:0 auto}
.card{background:#fff;border:1px solid #e4e6ef;border-radius:14px;padding:16px 20px;margin:0 auto 14px;box-shadow:0 1px 4px rgba(0,0,0,.06)}
.btn{padding:8px 18px;background:#4f8ef7;border:none;border-radius:9px;color:#fff;font-size:13px;font-weight:700;cursor:pointer}
.btn:hover{background:#3a7de8}
.date-row{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end}
.fg{display:flex;flex-direction:column;gap:4px}
.fg label{font-size:11px;color:#aaa;text-transform:uppercase;letter-spacing:.5px;font-weight:600}
input[type=date],input[type=text]{padding:8px 10px;background:#f7f8fc;border:1.5px solid #e4e6ef;border-radius:9px;color:#1a1a2e;font-size:13px;outline:none}
input[type=text]{min-width:200px}
input:focus{border-color:#4f8ef7;background:#fff}
.qrow{display:flex;gap:6px;align-items:flex-end;flex-wrap:wrap}
.qbtn{padding:8px 14px;background:#f7f8fc;border:1.5px solid #e4e6ef;border-radius:9px;color:#888;font-size:12px;cursor:pointer;font-weight:600}
.qbtn:hover{border-color:#4f8ef7;color:#4f8ef7}
.qbtn.active{background:#4f8ef7;color:#fff;border-color:#4f8ef7}
.status{margin:0 auto 10px;font-size:13px;color:#aaa;min-height:16px}
.status.err{color:#ef4444}.status.ok{color:#22c55e}
.stats{margin:0 auto 14px;display:flex;gap:10px;flex-wrap:wrap}
.stat{flex:1;min-width:130px;background:#fff;border:1px solid #e4e6ef;border-radius:12px;padding:14px;text-align:center;box-shadow:0 1px 3px rgba(0,0,0,.04)}
.stat .val{font-size:22px;font-weight:700;color:#4f8ef7}
.stat .lbl{font-size:11px;color:#aaa;margin-top:3px;font-weight:600;letter-spacing:.3px}
.tbl-wrap{overflow-x:auto}
table{width:100%;border-collapse:separate;border-spacing:0 5px;font-size:13px}
thead th{padding:6px 12px;color:#bbb;font-size:11px;letter-spacing:.3px;text-align:left;font-weight:600;white-space:nowrap}
tbody tr{background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.05)}
td{padding:10px 12px;border-top:1px solid #f0f2f7;border-bottom:1px solid #f0f2f7;vertical-align:middle}
td:first-child{border-left:1px solid #f0f2f7;border-radius:10px 0 0 10px}
td:last-child{border-right:1px solid #f0f2f7;border-radius:0 10px 10px 0}
.thumb{width:50px;height:50px;border-radius:8px;object-fit:cover;background:#f0f2f7;display:block}
.name{color:#1a1a2e;font-weight:700}
.muted{color:#aaa;font-size:11px;margin-top:2px}
.item-name{color:#1a1a2e;font-weight:600}
.price{color:#f59e0b;font-weight:700;white-space:nowrap}
.badge{display:inline-block;padding:3px 8px;border-radius:6px;font-size:11px;font-weight:700;white-space:nowrap}
.blim{background:#fff7e6;color:#d97706}
.bok{background:#f0fdf4;color:#16a34a}.bwarn{background:#fff7ed;color:#ea580c}.bgray{background:#f3f4f6;color:#6b7280}.bblue{background:#eff6ff;color:#3b82f6}
.num{font-weight:700;text-align:center}
</style>
</head>
<body>
<div class="wrap">
  <h1>ซื้อผ่านหน้า Inspect</h1>
  <div class="sub">การซื้อที่เกิดในหน้า Inspect ของ Roblox เอง (ปุ่ม "🛒 ซื้อชุดเต็ม" ในแมพ) ซึ่งไม่ผ่านระบบบันทึกปกติ — เก็บแยกต่างหาก <b>ไม่นับรวม</b>ในยอดซื้อหรือค่าคอมของหน้าอื่น<br>
  ระบบตรวจจากไอเทมที่ผู้เล่นได้เป็นเจ้าของเพิ่มหลังเปิดหน้า Inspect (เช็คที่ 30 วิ, 1, 2, 5, 10 นาที) เวลาที่แสดงจึงเป็น "ช่วง" ที่ซื้อ ไม่ใช่เวลาเป๊ะ</div>

  <div class="card">
    <div class="date-row">
      <div class="fg"><label>จากวันที่</label><input type="date" id="fromDate" onchange="render()"></div>
      <div class="fg"><label>ถึงวันที่</label><input type="date" id="toDate" onchange="render()"></div>
      <div class="qrow">
        <button class="qbtn rbtn" onclick="quickFilter(1,this)">วันนี้</button>
        <button class="qbtn rbtn" onclick="quickFilter(7,this)">7 วัน</button>
        <button class="qbtn rbtn" onclick="quickFilter(30,this)">30 วัน</button>
        <button class="qbtn rbtn active" onclick="quickFilter(0,this)">ทั้งหมด</button>
      </div>
      <div class="fg"><label>ค้นหาผู้ซื้อ</label><input type="text" id="q" placeholder="ชื่อ หรือ User ID" oninput="render()"></div>
      <button class="btn" onclick="load()">โหลดใหม่</button>
    </div>
  </div>

  <div class="status" id="status"></div>
  <div class="stats" id="stats" style="display:none">
    <div class="stat"><div class="val" id="sItems">0</div><div class="lbl">ชิ้นที่ซื้อ</div></div>
    <div class="stat"><div class="val" id="sTotal">0</div><div class="lbl">ยอดรวม (Robux)</div></div>
    <div class="stat"><div class="val" id="sBuyers">0</div><div class="lbl">คนที่ซื้อ</div></div>
    <div class="stat"><div class="val" id="sOpens">0</div><div class="lbl">ครั้งที่เปิดหน้า Inspect</div></div>
  </div>

  <!-- ลิสต์เดียวรวมทุกเหตุการณ์ (ซื้อ + เปิดหน้า Inspect) เรียงใหม่สุดก่อน -->
  <div class="tbl-wrap">
    <table>
      <thead><tr><th></th><th>เวลา</th><th>เหตุการณ์</th><th>ผู้ซื้อ</th><th>รายละเอียด</th><th>ราคา / ยอด</th><th>ดูชุดของ</th></tr></thead>
      <tbody id="listBody"></tbody>
    </table>
  </div>
</div>

<script>
const TOKEN='__VIEW_TOKEN__'
const BLANK_PX="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
let _rows=[],_itemMap={}
function pad(n){return String(n).padStart(2,'0')}
function fmtDate(ts){const d=new Date(ts*1000);return `${pad(d.getDate())}/${pad(d.getMonth()+1)}/${d.getFullYear()}`}
function fmtTime(ts){const d=new Date(ts*1000);return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`}
function toISO(ts){const d=new Date(ts*1000);return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}`}
function dateToTs(s,end){if(!s)return null;const[y,m,d]=s.split('-').map(Number);return Math.floor(new Date(y,m-1,d,end?23:0,end?59:0,end?59:0).getTime()/1000)}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function fmtR(n){return 'R$ '+(n||0).toLocaleString()}
function who(r){const d=r.buyerDisplay||r.buyer||('ID '+r.uid);return `<div class="name">${esc(d)}</div><div class="muted">@${esc(r.buyer||'?')} · ${r.uid}</div>`}
function whose(r){return `<div class="name">${esc(r.fromName||('ID '+r.from))}</div><div class="muted">${r.from||''}</div>`}
const PSRC={reported:['ราคาที่ผู้เล่นเห็น','bok'],catalog_now:['ราคาปัจจุบัน','bblue'],unknown:['ไม่ทราบราคา','bwarn']}

function quickFilter(days,btn){
  document.querySelectorAll('.rbtn').forEach(b=>b.classList.remove('active'));btn.classList.add('active')
  if(!days){fromDate.value='';toDate.value=''}
  else{const now=new Date(),f=new Date(now);f.setDate(now.getDate()-days+1);f.setHours(0,0,0,0)
    fromDate.value=toISO(f.getTime()/1000);toDate.value=toISO(now.getTime()/1000)}
  render()
}

function filtered(){
  const f=dateToTs(fromDate.value,false),t=dateToTs(toDate.value,true)
  const q=(document.getElementById('q').value||'').trim().toLowerCase()
  return _rows.filter(r=>{
    if(f!==null&&(r.ts||0)<f)return false
    if(t!==null&&(r.ts||0)>t)return false
    if(q&&!((r.buyer||'').toLowerCase().includes(q)||(r.buyerDisplay||'').toLowerCase().includes(q)||String(r.uid).includes(q)))return false
    return true
  })
}

function render(){
  const rows=filtered()
  const buys=rows.filter(r=>r.ev==='buy')
  const opens=rows.filter(r=>r.ev==='open'||r.ev==='skip')
  sItems.textContent=buys.length.toLocaleString()
  sTotal.textContent=fmtR(buys.reduce((s,r)=>s+(r.p||0),0))
  sBuyers.textContent=new Set(buys.map(r=>r.uid)).size.toLocaleString()
  sOpens.textContent=opens.length.toLocaleString()
  stats.style.display='flex'

  // จับคู่แถว done กับ open ของรอบเดียวกัน (ผู้ซื้อ + เวลาเปิด + ชุดของใคร) -- done ไม่แสดงเป็นแถวเอง แต่ไปโชว์เป็นสถานะในแถว open
  const doneMap={}
  _rows.filter(r=>r.ev==='done').forEach(r=>{doneMap[r.uid+'|'+r.opened+'|'+r.from]=r})
  const now=Date.now()/1000
  const timeCell=ts=>`${fmtDate(ts)}<div class="muted">${fmtTime(ts)}</div>`

  // ลิสต์เดียว: ซื้อ + เปิดหน้า Inspect + ข้าม เรียงใหม่สุดก่อน (buy ใช้เวลาที่ตรวจเจอ)
  const list=rows.filter(r=>r.ev==='buy'||r.ev==='open'||r.ev==='skip').sort((a,b)=>(b.ts||0)-(a.ts||0))
  listBody.innerHTML=list.length?list.map(r=>{
    if(r.ev==='buy'){
      const ps=PSRC[r.pSrc]||['-','bgray']
      const time=r.boughtAfter&&r.boughtBefore
        ?`${fmtDate(r.boughtBefore)}<div class="muted">${fmtTime(r.boughtAfter)} – ${fmtTime(r.boughtBefore)}</div>`
        :timeCell(r.ts)
      return `<tr>
        <td><img class="thumb" data-key="A_${r.id}" src="${esc((_itemMap['A_'+r.id]||{}).thumb||BLANK_PX)}"></td>
        <td>${time}</td>
        <td><span class="badge bok">🛒 ซื้อ</span></td>
        <td>${who(r)}</td>
        <td><div class="item-name">${esc(r.nm||('ID:'+r.id))}</div><div class="muted">${esc(r.cr||'—')} · ID ${r.id}${r.lim?' · <span class="badge blim">💎 Limited</span>':''}</div></td>
        <td><div class="price">${r.p?fmtR(r.p):'ฟรี'}</div><div style="margin-top:3px"><span class="badge ${ps[1]}">${ps[0]}</span></div></td>
        <td>${whose(r)}</td>
      </tr>`
    }
    if(r.ev==='skip'){
      return `<tr>
        <td style="font-size:22px;text-align:center">👁</td>
        <td>${timeCell(r.ts)}</td>
        <td><span class="badge bgray">ข้าม</span></td>
        <td>${who(r)}</td>
        <td class="muted">เปิดหน้า Inspect ซ้อนเกิน 3 ครั้ง ไม่ได้เฝ้าการซื้อรอบนี้</td>
        <td class="muted">—</td>
        <td>${whose(r)}</td>
      </tr>`
    }
    const d=doneMap[r.uid+'|'+r.opened+'|'+r.from]
    let st
    if(d)st=d.left?'<span class="badge bwarn">ออกจากเกมก่อนเช็คครบ</span>':'<span class="badge bok">เช็คครบแล้ว</span>'
    else if(now-(r.opened||r.ts)<700)st='<span class="badge bblue">กำลังเช็ค…</span>'
    else st='<span class="badge bgray">ไม่มีผลสรุป</span>'
    const notOwned=Array.isArray(r.notOwned)?r.notOwned.length:0
    return `<tr>
      <td style="font-size:22px;text-align:center">👁</td>
      <td>${timeCell(r.ts)}</td>
      <td><span class="badge bblue">เปิดหน้า Inspect</span></td>
      <td>${who(r)}</td>
      <td><div>ชุด ${r.outfitN??'-'} ชิ้น · มีแล้ว ${r.ownedBefore??'-'} · ยังไม่มี ${notOwned}</div><div style="margin-top:3px">${st}${r.descOk===false?' <span class="muted">ดึงชุดไม่สำเร็จ</span>':''}</div></td>
      <td>${d?`<div class="price">${fmtR(d.total)}</div><div class="muted">ซื้อ ${d.bought} ชิ้น</div>`:'<span class="muted">—</span>'}</td>
      <td>${whose(r)}</td>
    </tr>`
  }).join(''):'<tr><td colspan="7" style="text-align:center;color:#aaa">ยังไม่มีข้อมูลในช่วงนี้</td></tr>'
}

async function loadThumbs(){
  const ids=[...new Set(_rows.filter(r=>r.ev==='buy'&&r.id).map(r=>r.id))].filter(id=>!_itemMap['A_'+id])
  if(!ids.length)return
  try{
    const res=await fetch('/api/item-details',{method:'POST',headers:{'Content-Type':'application/json','X-View-Token':TOKEN},body:JSON.stringify(ids.map(id=>({id,tp:'A'})))})
    Object.assign(_itemMap,await res.json())
    document.querySelectorAll('img.thumb[data-key]').forEach(img=>{const t=(_itemMap[img.dataset.key]||{}).thumb;if(t)img.src=t})
  }catch{}
}

async function load(){
  status.className='status';status.textContent='กำลังโหลด...'
  try{
    const res=await fetch('/api/inspect-log?token='+encodeURIComponent(TOKEN))
    if(res.status===401||res.status===403){status.className='status err';status.textContent='ลิงก์ไม่ถูกต้อง';return}
    const data=await res.json()
    if(!res.ok){status.className='status err';status.textContent='Error: '+(data.message||res.status);return}
    _rows=data.rows||[]
    status.className='status ok';status.textContent=_rows.length?`โหลดแล้ว ${_rows.length} แถว`:'ยังไม่มีข้อมูล (ระบบเริ่มเก็บหลัง Publish แมพ)'
    render();loadThumbs()
  }catch(e){status.className='status err';status.textContent='เกิดข้อผิดพลาด: '+e.message}
}
window.addEventListener('DOMContentLoaded',load)
</script>
</body>
</html>"""

# (2026-11-20) หน้า "ดูชุดผู้เล่น" /friends — โค้ดอยู่ใน friend_outfits.py
import friend_outfits as FO
import news as NEWS  # (2026-11-24) ข่าว Roblox ให้แมพ: GET /api/news
import joins as JN  # (2026-12-09) คนในเซิร์ฟ + ประวัติคนเข้า (เจ้าของเท่านั้น): GET /joins
JN.setup(API_KEY, UNIVERSE_ID, OWNER_ID)
import admin as ADM  # (2026-12-11) แผงแอดมินบนเว็บ: /admin (สั่งคำสั่ง Vantage เข้าแมพ · รหัสเว็บเท่านั้น)
import members as MB  # (2026-12-16) หน้าสมาชิกกลุ่ม + วันที่เข้ากลุ่มจาก Roblox: /members/<token> (รหัสเว็บ)
ADM.setup((next((v for k, v in os.environ.items() if k.lower() == "adminpanel" and v.strip()), "") or os.environ.get("ROBLOX_API_KEY") or "").strip() or API_KEY, UNIVERSE_ID, OWNER_ID)  # key ใหม่บน Render ชื่อ adminpanel
MB.setup([(next((v for k, v in os.environ.items() if k.lower() == "adminpanel" and v.strip()), "") or ""), os.environ.get("ROBLOX_API_KEY") or "", API_KEY], GROUP_ID)

# (2026-12-19) ธีมรวมทุกหน้า (web_theme.css) · ใส่ท้าย <head> ทับสไตล์เดิมอย่างเดียว ไม่แตะการทำงานของหน้า
# หน้าแผงแอดมิน / ดูชุดผู้เล่น / ประวัติคืนโร มีธีมของตัวเองอยู่แล้ว ไม่ใส่ซ้ำ
try:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "web_theme.css"), encoding="utf-8") as _f:
        THEME_CSS = _f.read()
except Exception as _e:
    print(f"[theme] {_e}")
    THEME_CSS = ""


def apply_theme(html, extra=""):
    if not THEME_CSS or "</head>" not in html:
        return html
    tag = '<meta name="theme-color" content="#7c5cff"><style id="webTheme">' + THEME_CSS + extra + "</style>"
    return html.replace("</head>", tag + "</head>", 1)


HTML = apply_theme(HTML)
ALL_HTML = apply_theme(ALL_HTML)
PAYOUT_HTML = apply_theme(PAYOUT_HTML)
COMMISSION_HTML = apply_theme(COMMISSION_HTML)
INSPECT_HTML = apply_theme(INSPECT_HTML)
MB.MEMBERS_HTML = apply_theme(MB.MEMBERS_HTML, "@media(max-width:640px){table th:nth-child(2),table td:nth-child(2),table th:nth-child(4),table td:nth-child(4){display:none}}")
FO.init(roblox_get=roblox_get, fetch_item_details=fetch_item_details, base=BASE,
        cache_get=cache_get, cache_set=cache_set, catalog_batch=catalog_items_batch)

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"  {args[0]} {args[1]}")

    def _client_ip(self):
        fwd = self.headers.get("X-Forwarded-For", "")
        return fwd.split(",")[0].strip() if fwd else self.client_address[0]

    def _check_auth(self):
        """(2026-12-16) รหัสเว็บ (PASSWORD บน Render) · ลิงก์ลับอย่างเดียวใช้ดูข้อมูลไม่ได้แล้ว · ผิด 5 ครั้ง = ล็อก 10 นาที (เหมือนแผงแอดมิน)"""
        given = self.headers.get("X-Password", "")
        if not given or not PASSWORD or PASSWORD == "admin":
            return False
        ip = self._client_ip()
        if ADM.locked(ip):
            return False
        if given.isascii() and hmac.compare_digest(given.encode(), PASSWORD.encode()):
            ADM.note_ok(ip)
            return True
        ADM.note_fail(ip)
        return False

    def _check_view(self):
        return token_ok(self.headers.get("X-View-Token", ""))

    def _admin_ok(self):
        """(2026-12-11) แผงแอดมิน: รหัสเว็บเท่านั้น (ลิงก์ลับใช้ไม่ได้) · ผิด 5 ครั้ง = ล็อก 10 นาที · รหัสเริ่มต้น 'admin' = ปิดไว้"""
        ip = self._client_ip()
        if ADM.locked(ip):
            self._json(423, {"message": "ใส่รหัสผิดหลายครั้ง รอ 10 นาทีแล้วลองใหม่"}); return False
        if not PASSWORD or PASSWORD == "admin":
            self._json(401, {"message": "ตั้งรหัส PASSWORD บน Render ก่อน (ห้ามใช้ admin)"}); return False
        given = self.headers.get("X-Password", "")
        if not (given.isascii() and hmac.compare_digest(given.encode(), PASSWORD.encode())):
            ADM.note_fail(ip)
            self._json(401, {"message": "รหัสผ่านไม่ถูกต้อง"}); return False
        ADM.note_ok(ip)
        return True

    def _body(self, limit=20000):
        try:
            n = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(min(n, limit)).decode() or "{}")
        except Exception:
            return {}

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/admin/img":  # (2026-12-15) ฝากรูปประกาศเต็มจอชั่วคราว (รหัสเว็บเท่านั้น)
            if not self._admin_ok():
                return
            body = self._body(limit=2_500_000)
            try:
                self._json(200, ADM.img_put(body.get("w"), body.get("h"), body.get("b64")))
            except ValueError as e:
                self._json(400, {"message": str(e)})
            return
        if parsed.path in ("/api/admin/run", "/api/admin/ban"):  # (2026-12-11) แผงแอดมิน
            if not self._admin_ok():
                return
            body = self._body()
            try:
                if parsed.path == "/api/admin/run":
                    self._json(200, {"id": ADM.publish(str(body.get("line") or ""), str(body.get("job") or ""), body.get("img"), body.get("dur"))})
                else:
                    secs = int(body.get("seconds") or 0)
                    self._json(200, ADM.ban(str(body.get("user") or ""), secs, str(body.get("reason") or ""), bool(body.get("unban"))))
            except ValueError as e:
                self._json(400, {"message": str(e)})
            except Exception as e:
                print(f"[admin {parsed.path}] {e}")
                self._json(500, {"message": str(e)})
            return
        if parsed.path.startswith("/api/fo/"):
            if not FO.rate_ok(self._client_ip()):
                self._json(429, {"message": "ขอถี่เกินไป รอสักครู่แล้วลองใหม่"}); return
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(min(length, 20000)).decode() or "{}")
            except Exception:
                body = {}
            r = FO.handle_post(parsed.path, body)
            if r is not None:
                self._json(*r); return
        if parsed.path == "/api/item-details":
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            try:
                length = int(self.headers.get("Content-Length", 0))
                body   = self.rfile.read(length)
                items  = json.loads(body.decode())
                self._json(200, fetch_item_details(items))
            except Exception as e:
                self._json(500, {"message": str(e)})
        elif parsed.path == "/api/payout/confirm":
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            body = self._body()
            try:
                self._json(200, {"row": payout_confirm(str(body.get("key") or ""), body.get("ok") is True)})
            except ValueError as e:
                self._json(400, {"message": str(e)})
            except Exception as e:
                print(f"[payout confirm] {e}")
                self._json(500, {"message": str(e)})
        elif parsed.path == "/api/plus/limit":
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            body = self._body(limit=200000)
            try:
                self._json(200, plus_limit_save(body if isinstance(body, dict) else {}))
            except Exception as e:
                print(f"[plus limit] {e}")
                self._json(500, {"message": str(e)})
        elif parsed.path == "/api/payout/sync":
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            body = self._body(limit=300000)
            ents = body.get("entries") if isinstance(body, dict) else None
            if not isinstance(ents, list):
                self._json(400, {"message": "entries?"}); return
            try:
                self._json(200, payout_sync(ents))
            except Exception as e:
                print(f"[payout sync] {e}")
                self._json(500, {"message": str(e)})
        elif parsed.path in ("/api/payout/create", "/api/payout/settle", "/api/payout/cancel"):
            p = urllib.parse.parse_qs(parsed.query)
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            body = self._body()
            uids = body.get("uids")
            uids = {int(u) for u in uids if str(u).isdigit()} if isinstance(uids, list) else None
            try:
                if parsed.path == "/api/payout/create":
                    self._json(200, {"batch": payout_create_batch(uids)})
                elif parsed.path == "/api/payout/settle":
                    self._json(200, payout_settle(str(body.get("id") or ""), uids))
                else:
                    self._json(200, {"batch": payout_cancel(str(body.get("id") or ""))})
            except ValueError as e:
                self._json(400, {"message": str(e)})
            except Exception as e:
                print(f"[payout post] {e}")
                self._json(500, {"message": str(e)})
        elif parsed.path == "/api/cutoff":
            p     = urllib.parse.parse_qs(parsed.query)
            token = (p.get("token") or [""])[0]
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            try:
                length   = int(self.headers.get("Content-Length", 0))
                body     = json.loads(self.rfile.read(length).decode())
                uid      = int(body.get("uid"))
                date_str = (body.get("date") or "").strip() or None
                if date_str and not CUTOFF_RE.match(date_str):
                    raise ValueError("รูปแบบวันตัดยอดไม่ถูกต้อง")
            except Exception as e:
                self._json(400, {"message": f"invalid body: {e}"}); return
            try:
                _old_cut = load_cutoffs().get(str(uid))  # (2026-12-19) จำวันตัดยอดเดิมไว้ จดประวัติคืนโร
                save_cutoff(uid, date_str)
                threading.Thread(target=record_manual_cutoff, args=(uid, _old_cut, date_str), daemon=True).start()
                _cache.pop(("payoutPreview",), None)  # (2026-12-16) หน้าจ่ายโรเห็นวันตัดยอดใหม่ทันที
                self._json(200, {"ok": True})
            except Exception as e:
                print(f"[save_cutoff {uid}] {e}")
                self._json(500, {"message": str(e)})
        elif parsed.path == "/api/looks":
            p     = urllib.parse.parse_qs(parsed.query)
            token = (p.get("token") or [""])[0]
            if not (self._check_view() or token_ok(token)):
                self._json(401, {"message": "Unauthorized"}); return
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length > 200000:
                    self._json(413, {"message": "too large"}); return
                body   = json.loads(self.rfile.read(length).decode())
                ids    = clean_look_ids(body.get("ids"))
                groups = {}
                for k, v in (body.get("groups") or {}).items():
                    if isinstance(k, str) and len(k) <= 40:
                        groups[k] = clean_look_ids(v)[:200]
                if len(ids) < 5:
                    self._json(400, {"message": "too few ids"}); return
                order  = [k for k in (body.get("order") or []) if isinstance(k, str)][:40]
                data = save_looks(ids, groups, order)
                self._json(200, {"ok": True, "count": len(ids), "updated": data["updated"]})
            except Exception as e:
                print(f"[save_looks] {e}")
                self._json(500, {"message": str(e)})
        else:
            self._json(404, {"message": "Not found"})

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/api/admin/img/"):  # (2026-12-15) เกมดึงรูปประกาศ (รหัสสุ่มของรูปนั้น · หมดอายุ 3 นาที)
            iid = parsed.path.rsplit("/", 1)[-1]
            key = (urllib.parse.parse_qs(parsed.query).get("k") or [""])[0]
            d = ADM.img_get(iid, key)
            if not d:
                self._json(404, {"message": "not found"}); return
            self._json(200, d); return
        if parsed.path in ("/friends", "/friends/"):
            b = FO.FO_HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if parsed.path == "/api/news/post":  # (2026-11-24) เนื้อหาเต็มของข่าว 1 หัวข้อ
            if not FO.rate_ok(self._client_ip()):
                self._json(429, {"message": "too many requests"}); return
            try:
                q = urllib.parse.parse_qs(parsed.query)
                self._json(200, NEWS.get_post((q.get("id") or [""])[0]))
            except ValueError as e:
                self._json(400, {"message": str(e)})
            except Exception as e:
                self._json(500, {"message": str(e)})
            return
        if parsed.path == "/api/news":
            if not FO.rate_ok(self._client_ip()):
                self._json(429, {"message": "too many requests"}); return
            try:
                self._json(200, NEWS.get_news())
            except Exception as e:
                self._json(500, {"message": str(e)})
            return
        if parsed.path.startswith("/api/fo/"):
            if not FO.rate_ok(self._client_ip()):
                self._json(429, {"message": "ขอถี่เกินไป รอสักครู่แล้วลองใหม่"}); return
            r = FO.handle_get(parsed.path, parsed.query)
            if r is not None:
                self._json(*r); return
        if parsed.path == "/api/looks":
            # (2026-11-18) ให้เกมอ่านรายการเลขชุดสำเร็จ (สาธารณะ ไม่มีข้อมูลส่วนตัว)
            self._json(200, load_looks())
            return
        if parsed.path.startswith("/all/") and token_ok(parsed.path[5:]):
            b = with_login(ALL_HTML).replace("__VIEW_TOKEN__", VIEW_TOKEN).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if parsed.path.startswith("/inspect/") and token_ok(parsed.path[len("/inspect/"):]):
            b = with_login(INSPECT_HTML).replace("__VIEW_TOKEN__", VIEW_TOKEN).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if parsed.path == "/api/inspect-log":
            p     = urllib.parse.parse_qs(parsed.query)
            token = (p.get("token") or [""])[0]
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            try:
                self._json(200, {"rows": fetch_inspect_log()})
            except Exception as e:
                print(f"[inspect-log error] {e}")
                self._json(500, {"message": str(e)})
            return
        if parsed.path in ("/joins", "/joins/") or (parsed.path.startswith("/joins/") and token_ok(parsed.path[len("/joins/"):])):
            # (2026-12-11) รวมเข้าแผงจัดการแล้ว → พาไป /admin (ลิงก์เก่ายังใช้ได้ แค่เด้งไปหน้าใหม่)
            self.send_response(302)
            self.send_header("Location", "/admin")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
            # (2026-12-09) หน้าคนในเซิร์ฟ/ประวัติคนเข้า -- /joins/<token> ไม่ต้องใส่รหัส · /joins เฉย ๆ ต้องใส่รหัสเว็บ
            html = JN.JOINS_HTML
            if parsed.path.startswith("/joins/") and len(parsed.path) > len("/joins/"):
                html = html.replace("__VIEW_TOKEN__", VIEW_TOKEN)
            b = html.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if parsed.path in ("/admin", "/admin/"):  # (2026-12-11) แผงแอดมิน (หน้าเว็บ · ข้อมูลต้องใส่รหัส)
            b = ADM.ADMIN_HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b)
            return
        if parsed.path in ("/api/admin/servers", "/api/admin/result", "/api/admin/history"):
            if not self._admin_ok():
                return
            q = urllib.parse.parse_qs(parsed.query)
            try:
                if parsed.path == "/api/admin/servers":
                    self._json(200, {"servers": ADM.servers()})
                elif parsed.path == "/api/admin/result":
                    mid = (q.get("id") or [""])[0][:40]
                    jobs = (q.get("jobs") or [""])[0].split(",")
                    self._json(200, {"results": ADM.results(mid, jobs)})
                else:
                    self._json(200, {"history": ADM.history()})
            except Exception as e:
                print(f"[admin {parsed.path}] {e}")
                self._json(500, {"message": str(e)})
            return
        if parsed.path == "/api/joins":
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            mode = (urllib.parse.parse_qs(parsed.query).get("mode") or ["both"])[0]
            try:
                self._json(200, JN.payload(mode if mode in ("both", "live", "history") else "both"))
            except Exception as e:
                print(f"[joins error] {e}")
                self._json(500, {"message": str(e)})
            return
        if parsed.path == "/api/joins/diag":  # (2026-12-09) หาสาเหตุคนในเซิร์ฟไม่ขึ้น
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            self._json(200, JN.diag())
            return
        if parsed.path == "/api/joins/groups":  # (2026-12-09) เข้ากลุ่ม TangsanSoulland แล้วหรือยัง (จำไว้ 10 นาที)
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            raw = (urllib.parse.parse_qs(parsed.query).get("ids") or [""])[0]
            ids = [int(x) for x in raw.split(",") if x.strip().isdigit()][:50]
            try:
                self._json(200, {str(k): v for k, v in fetch_group_status(ids).items()})
            except Exception as e:
                print(f"[joins groups] {e}")
                self._json(200, {})
            return
        if parsed.path == "/api/joins/avatars":
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            raw = (urllib.parse.parse_qs(parsed.query).get("ids") or [""])[0]
            ids = [int(x) for x in raw.split(",") if x.strip().isdigit()][:100]
            self._json(200, {str(k): v for k, v in fetch_avatars(ids).items()})
            return
        if parsed.path.startswith("/members/") and token_ok(parsed.path[len("/members/"):]):
            b = (with_login(MB.MEMBERS_HTML).replace("__VIEW_TOKEN__", VIEW_TOKEN)
                 .replace("__WAIT__", str(GROUP_WAIT_DAYS))).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if parsed.path in ("/api/members", "/api/members/users"):
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            try:
                if parsed.path == "/api/members":
                    self._json(200, MB.list_members())
                else:
                    raw = (urllib.parse.parse_qs(parsed.query).get("ids") or [""])[0]
                    ids = [int(x) for x in raw.split(",") if x.strip().isdigit()][:100]
                    self._json(200, {str(k): v for k, v in member_users(ids).items()})
            except MB.NoPermission as e:
                self._json(403, {"message": str(e), "code": "perm"})
            except Exception as e:
                print(f"[members] {e}")
                self._json(500, {"message": str(e)})
            return
        if parsed.path.startswith("/payout/") and token_ok(parsed.path[len("/payout/"):]):
            b = with_login(PAYOUT_HTML).replace("__VIEW_TOKEN__", VIEW_TOKEN).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if parsed.path.startswith("/payhistory/") and token_ok(parsed.path[len("/payhistory/"):]):
            b = with_login(PAYHISTORY_HTML).replace("__VIEW_TOKEN__", VIEW_TOKEN).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if parsed.path == "/payout_sync.user.js":  # (2026-12-19) สคริปต์ Tampermonkey ดักยอดจ่ายโรจากกลุ่ม (ไม่มีข้อมูลลับในไฟล์)
            try:
                with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "payout_sync.user.js"), "rb") as f:
                    b = f.read()
            except Exception:
                self._json(404, {"message": "not found"}); return
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript;charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if parsed.path == "/api/plus/limit":
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            try:
                self._json(200, plus_limit_view())
            except Exception as e:
                self._json(500, {"message": str(e)})
            return
        if parsed.path == "/api/payout/pending":
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            try:
                self._json(200, {"rows": payout_pending_list()})
            except Exception as e:
                self._json(500, {"message": str(e)})
            return
        if parsed.path == "/api/payout/history":
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            try:
                self._json(200, payout_history())
            except Exception as e:
                print(f"[payout history] {e}")
                self._json(500, {"message": str(e)})
            return
        if parsed.path in ("/api/payout/preview", "/api/payout/batches", "/api/payout/csv"):
            p = urllib.parse.parse_qs(parsed.query)
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            try:
                if parsed.path == "/api/payout/preview":
                    self._json(200, payout_preview())
                elif parsed.path == "/api/payout/batches":
                    self._json(200, {"batches": list(reversed(payouts_cached()))})
                else:
                    bid = (p.get("id") or [""])[0]
                    bt = next((b for b in _read_payouts() if b.get("id") == bid), None)
                    if not bt:
                        self._json(404, {"message": "ไม่เจอชุดนี้"}); return
                    body = payout_csv_bytes(bt)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/csv; charset=utf-8")
                    self.send_header("Content-Disposition", f"attachment; filename=\"payout_{bid}.csv\"")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
            except Exception as e:
                print(f"[payout get] {e}")
                self._json(500, {"message": str(e)})
            return
        if parsed.path.startswith("/commission/") and token_ok(parsed.path[len("/commission/"):]):
            b = (with_login(COMMISSION_HTML).replace("__VIEW_TOKEN__", VIEW_TOKEN)
                 .replace("__COMMISSION_RATE__", repr(COMMISSION_RATE))
                 .replace("__BUYER_RATE__", repr(BUYER_RATE))).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if parsed.path == "/api/debug-creator":
            p   = urllib.parse.parse_qs(parsed.query)
            iid = int((p.get("id") or ["0"])[0])
            tp  = (p.get("tp") or ["A"])[0]
            out = {}
            # Economy API
            try:
                url = f"https://economy.roblox.com/v2/assets/{iid}/details"
                d   = roblox_public(url)
                out["economy"] = {"ok": True, "Name": d.get("Name"), "PriceInRobux": d.get("PriceInRobux"), "Creator": d.get("Creator")}
            except Exception as e:
                out["economy"] = {"ok": False, "error": str(e)}
            # Catalog items API (with CSRF)
            try:
                ci = catalog_item_detail(iid, tp)
                if ci:
                    out["catalog"] = {"ok": True, "name": ci.get("name"), "price": ci.get("price"), "creatorName": ci.get("creatorName")}
                else:
                    out["catalog"] = {"ok": False, "error": "no data returned"}
            except Exception as e:
                out["catalog"] = {"ok": False, "error": str(e)}
            self._json(200, out)
            return
        if parsed.path == "/api/auth":
            if self._check_auth():
                self._json(200, {"ok": True})
            else:
                self._json(401, {"message": "Unauthorized"})
        elif parsed.path == "/api/history":
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            self._api(parsed.query)
        elif parsed.path == "/api/all-history":
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            self._api_all(parsed.query)
        elif parsed.path == "/api/commission":
            p     = urllib.parse.parse_qs(parsed.query)
            token = (p.get("token") or [""])[0]
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            from_s = (p.get("from") or [""])[0]
            to_s   = (p.get("to")   or [""])[0]
            from_ts = float(from_s) if from_s else None
            to_ts   = float(to_s)   if to_s   else None
            try:
                if from_ts or to_ts:
                    buyers = fetch_commission_data_ranged(from_ts, to_ts)
                else:
                    buyers = fetch_commission_data()
                cutoffs = load_cutoffs()
                # วันซื้อล่าสุดตลอดกาล (ไม่ขึ้นกับช่วงที่กรอง) -- ใช้ตัดสินว่าตัดยอดถึงปัจจุบันแล้วหรือยัง
                _all_rows = buyers if not (from_ts or to_ts) else fetch_commission_data()  # (2026-12-17) ไม่ดึงซ้ำถ้าเป็นชุดเดียวกัน
                last_all = {str(x.get("userId")): x.get("lastTs") or 0 for x in _all_rows}
                for b in buyers:
                    b["cutoffDate"] = cutoffs.get(str(b.get("userId")))
                    b["lastTsAll"]  = max(last_all.get(str(b.get("userId")), 0), b.get("lastTs") or 0)
                # (2026-12-16) ใช้ log ที่โหลดไว้แล้ว (จำไว้ 5 นาที) แทนดึงทีละคน = หน้าโหลดเร็วขึ้น · ดึงไม่ได้ค่อยถอยไปแบบเดิม
                try:
                    _ents = fetch_all_history(strict=True)
                except Exception as _e:
                    print(f"[commission outstanding logs] {_e}")
                    _ents = None
                add_outstanding_commission(buyers, cutoffs, _ents)
                self._json(200, {"buyers": buyers, "ranged": bool(from_ts or to_ts)})
            except Exception as e:
                print(f"[commission error] {e}")
                self._json(500, {"message": str(e)})
        elif parsed.path == "/api/commission-xlsx":
            p     = urllib.parse.parse_qs(parsed.query)
            token = (p.get("token") or [""])[0]
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            try:
                data = build_xlsx(SHEET_HEADERS, commission_sheet_rows(), "ตัดยอดค่าคอม")
            except Exception as e:
                print(f"[commission-xlsx error] {e}")
                self._json(500, {"message": str(e)}); return
            today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7))).strftime("%Y-%m-%d")
            fname = urllib.parse.quote(f"ตัดยอดค่าคอม_{today}.xlsx")
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            self.send_header("Content-Disposition", f"attachment; filename=\"commission_{today}.xlsx\"; filename*=UTF-8''{fname}")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif parsed.path == "/api/payout-csv":
            p     = urllib.parse.parse_qs(parsed.query)
            token = (p.get("token") or [""])[0]
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            try:
                rows, skipped = payout_csv_rows()
            except Exception as e:
                print(f"[payout-csv error] {e}")
                self._json(500, {"message": str(e)}); return
            body = ("userId,payoutInRobux\n" + "".join(f"{u},{a}\n" for u, a in rows)).encode("utf-8")
            today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7))).strftime("%Y-%m-%d")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f"attachment; filename=\"payout_{today}.csv\"")
            self.send_header("X-Payout-Count", str(len(rows)))
            self.send_header("X-Payout-Total", str(sum(a for _, a in rows)))
            self.send_header("X-Skip-Under15", str(skipped["under15"]))
            self.send_header("X-Skip-NotInGroup", str(skipped["notInGroup"]))
            self.send_header("X-Skip-Failed", str(skipped["failed"]))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path == "/api/commission-detail":
            p     = urllib.parse.parse_qs(parsed.query)
            token = (p.get("token") or [""])[0]
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            try:
                uid = int((p.get("uid") or ["0"])[0])
            except ValueError:
                self._json(400, {"message": "invalid uid"}); return
            self._api_commission_detail(uid)
        elif parsed.path == "/api/debug-list-keys":
            if not self._check_auth():
                self._json(401, {"message": "Unauthorized"}); return
            url = f"{BASE}/standard-datastores/datastore/entries?" + urllib.parse.urlencode(
                {"datastoreName": DS_NAME, "limit": 100, "prefix": "P_"}
            )
            req = urllib.request.Request(url, headers={"x-api-key": API_KEY})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    self._json(200, {"status": r.status, "body": json.loads(r.read().decode())})
            except urllib.error.HTTPError as e:
                self._json(200, {"status": e.code, "body": e.read().decode()})
            except Exception as e:
                self._json(200, {"status": None, "error": str(e)})
        else:
            b = HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    def _api(self, qs):
        p      = urllib.parse.parse_qs(qs)
        query  = (p.get("q") or [""])[0].strip()
        from_s = (p.get("from") or [""])[0]
        to_s   = (p.get("to")   or [""])[0]
        from_ts = float(from_s) if from_s else None
        to_ts   = float(to_s)   if to_s   else None

        if not query:
            self._json(400, {"message": "กรุณากรอกชื่อหรือ ID"}); return

        if query.isdigit():
            uid = int(query)
            username = get_display_name(uid)
        else:
            uid, username = resolve_username(query)
            if not uid:
                self._json(404, {"message": f"ไม่พบผู้เล่น: {query}"}); return

        entries = fetch_history(uid, from_ts, to_ts)
        if entries is None:
            self._json(500, {"message": "DataStore error"}); return

        self._json(200, {"userId": uid, "username": username, "entries": entries})

    def _api_all(self, qs):
        p      = urllib.parse.parse_qs(qs)
        from_s = (p.get("from") or [""])[0]
        to_s   = (p.get("to")   or [""])[0]
        from_ts = float(from_s) if from_s else None
        to_ts   = float(to_s)   if to_s   else None
        try:
            entries = fetch_all_history(from_ts, to_ts)
            self._json(200, {"entries": entries, "total": len(entries)})
        except Exception as e:
            print(f"[all-history error] {e}")
            self._json(500, {"message": str(e)})

    def _api_commission_detail(self, uid):
        try:
            entries = fetch_history(uid)
            if entries is None:
                self._json(500, {"message": "DataStore error"}); return
            for e in entries:
                e["earns"] = False if uid == OWNER_ID else entry_earns_commission(e)
            # (2026-11-03) ไม่เติมชื่อ/ผู้สร้าง/รูปตรงนี้แล้ว -- เดิมต้องรอครบทุกชิ้นก่อนตอบ (คนซื้อ 100+ ชิ้นรอ 1 นาที)
            # หน้าเว็บแสดงตารางทันที แล้วไปเติมชื่อ/รูปต่อผ่าน /api/item-details เหมือนหน้าอื่น
            cutoff = load_cutoffs().get(str(uid))
            self._json(200, {"entries": entries, "cutoffDate": cutoff})
        except Exception as e:
            print(f"[commission-detail error] {e}")
            self._json(500, {"message": str(e)})

    def _json(self, code, data):
        b = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json;charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

# (2026-12-17) อุ่นข้อมูลไว้ล่วงหน้า: เปิดเว็บแล้วใช้ข้อมูลที่โหลดไว้ทันที ไม่ต้องรอดึงจาก Roblox ตอนกดเปิดหน้า
#   รอบแรกหลังเว็บเริ่ม = ดึงทุกคน (ช้าๆ ไม่เกิน ~5 ครั้ง/วิ) · รอบต่อไปทุก 100 วิ ดึงเฉพาะคนที่ซื้อเพิ่ม/ข้อมูลเก่า
WARM_EVERY = 100


def _warm_loop():
    time.sleep(5)
    while True:
        t0 = time.time()
        try:
            fetch_all_history()
            fetch_commission_data()
        except Exception as e:
            print(f"[warm] {e}")
        print(f"[warm] done in {time.time() - t0:.1f}s · cached logs {len(_ulog)}")
        time.sleep(WARM_EVERY)


if __name__ == "__main__":
    threading.Thread(target=_warm_loop, daemon=True).start()
    if not API_KEY:
        print("⚠️  ไม่พบ API_KEY — ตั้งค่า environment variable ก่อน")
    print(f"\n Purchase History  →  http://localhost:{PORT}\n")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
