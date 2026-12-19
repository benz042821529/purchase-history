// ==UserScript==
// @name         รวมมิจ · ดักยอดจ่ายโรจากกลุ่ม → เว็บค่าคอม
// @namespace    purchase-history-nnlr
// @version      1.4
// @description  เปิดหน้า Payouts / Transactions ใน Creator Hub แล้วส่งรายการคืนโร (จ่ายจากกลุ่ม + โอนผ่าน Roblox Plus) ไปรอกดยืนยันตัดยอดในเว็บค่าคอม
// @match        https://create.roblox.com/dashboard/group/payouts*
// @match        https://create.roblox.com/dashboard/transactions*
// @match        https://www.roblox.com/transactions*
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM.xmlHttpRequest
// @grant        GM.getValue
// @grant        GM.setValue
// @connect      purchase-history-nnlr.onrender.com
// @run-at       document-idle
// ==/UserScript==
(function () {
  'use strict';
  // ใช้ได้ทั้ง Tampermonkey (GM_*) และแอป Userscripts ของ Safari (GM.*)
  const G = (typeof GM !== 'undefined' && GM) || {};
  const getV = async (k, d) => (G.getValue ? await G.getValue(k, d) : (typeof GM_getValue === 'function' ? GM_getValue(k, d) : d));
  const setV = async (k, v) => (G.setValue ? G.setValue(k, v) : (typeof GM_setValue === 'function' ? GM_setValue(k, v) : null));
  const xhr = (o) => (G.xmlHttpRequest ? G.xmlHttpRequest(o) : GM_xmlhttpRequest(o));
  const GROUP_ID = 1058733592;
  const SITE = 'https://purchase-history-nnlr.onrender.com';
  const DAYS = 14;          // อ่านย้อนหลังกี่วัน
  const EVERY = 60 * 1000;  // เปิดหน้าค้างไว้ = เช็กซ้ำทุก 1 นาที (จ่ายเสร็จแล้วรอแป๊บเดียวก็ขึ้น)

  function toast(msg, bad) {
    let el = document.getElementById('phSyncToast');
    if (!el) {
      el = document.createElement('div'); el.id = 'phSyncToast';
      el.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:999999;max-width:340px;padding:10px 14px;border-radius:12px;font:600 13px/1.45 Segoe UI,sans-serif;color:#fff;box-shadow:0 6px 20px rgba(0,0,0,.35);transition:opacity .3s';
      document.body.appendChild(el);
    }
    el.style.background = bad ? '#d6336c' : 'linear-gradient(135deg,#7c5cff,#a35cff)';
    el.style.opacity = '1'; el.textContent = msg;
    clearTimeout(el._t); el._t = setTimeout(() => { el.style.opacity = '0'; }, bad ? 9000 : 6000);
  }

  async function password() {
    let pw = await getV('phPw', '');
    if (!pw) {
      pw = prompt('ใส่รหัสเว็บค่าคอม (ครั้งแรกครั้งเดียว · เก็บไว้ในส่วนเสริมสคริปต์)') || '';
      if (pw) await setV('phPw', pw);
    }
    return pw;
  }

  async function readAudit() {
    const since = Date.now() - DAYS * 86400e3;
    const out = []; let cursor = '';
    for (let i = 0; i < 10; i++) {
      const r = await fetch(`https://groups.roblox.com/v1/groups/${GROUP_ID}/audit-log?actionType=SpendGroupFunds&limit=100&sortOrder=Desc` + (cursor ? '&cursor=' + encodeURIComponent(cursor) : ''), { credentials: 'include' });
      if (!r.ok) throw new Error('อ่านบันทึกกลุ่มไม่ได้ (HTTP ' + r.status + ')');
      const j = await r.json();
      let old = false;
      for (const d of j.data || []) {
        const t = Date.parse(d.created);
        if (t < since) { old = true; break; }
        const desc = d.description && d.description.ItemDescription;
        if (!desc || !/payout/i.test(desc)) continue;
        out.push({ id: d.created + '|' + (d.description.Amount || ''), at: Math.floor(t / 1000), desc: String(desc) });
      }
      if (old || !j.nextPageCursor) break;
      cursor = j.nextPageCursor;
    }
    return out;
  }

  // (1.3) โอนโรผ่าน Roblox Plus จากบัญชีส่วนตัว (ฝั่งผู้ส่ง)
  async function readPlus() {
    const since = Date.now() - DAYS * 86400e3;
    const me = await (await fetch('https://users.roblox.com/v1/users/authenticated', { credentials: 'include' })).json();
    if (!me || !me.id) return [];
    const out = []; let cursor = '';
    for (let i = 0; i < 5; i++) {
      const r = await fetch(`https://economy.roblox.com/v2/users/${me.id}/transactions?transactionType=CurrencyTransfer&limit=100` + (cursor ? '&cursor=' + encodeURIComponent(cursor) : ''), { credentials: 'include' });
      if (!r.ok) break;
      const j = await r.json(); let old = false;
      for (const t of j.data || []) {
        const at = Date.parse(t.created);
        if (at < since) { old = true; break; }
        const d = t.details || {};
        if (d.transferRole !== 'Sender' || !d.receiverTargetId) continue;
        out.push({ id: 'plus|' + (d.transferRequestId || t.created), at: Math.floor(at / 1000), desc: 'Roblox Plus → ' + (d.counterPartyName || ''),
                   plus: { uid: Number(d.receiverTargetId), name: d.counterPartyName || '', amount: Math.abs(Number(t.currency && t.currency.amount) || 0) } });
      }
      if (old || !j.nextPageCursor) break;
      cursor = j.nextPageCursor;
    }
    return out;
  }

  // (1.4) ลิมิตส่งโร Roblox Plus → บอกในเว็บว่าส่งได้อีกกี่โร
  let lastLimit = 0;
  async function syncLimit() {
    if (Date.now() - lastLimit < 5 * 60e3) return;
    lastLimit = Date.now();
    const me = await (await fetch('https://users.roblox.com/v1/users/authenticated', { credentials: 'include' })).json();
    if (!me || !me.id) return;
    const tot = await (await fetch(`https://economy.roblox.com/v2/users/${me.id}/transaction-totals?timeFrame=Month&transactionType=summary`, { credentials: 'include' })).json();
    const since = Date.now() - 31 * 86400e3;
    const sends = []; let cursor = '';
    for (let i = 0; i < 10; i++) {
      const r = await fetch(`https://economy.roblox.com/v2/users/${me.id}/transactions?transactionType=CurrencyTransfer&limit=100` + (cursor ? '&cursor=' + encodeURIComponent(cursor) : ''), { credentials: 'include' });
      if (!r.ok) break;
      const j = await r.json(); let old = false;
      for (const t of j.data || []) {
        const at = Date.parse(t.created); if (at < since) { old = true; break; }
        const d = t.details || {}; if (d.transferRole !== 'Sender') continue;
        sends.push([Math.floor(at / 1000), Math.abs(Number(t.currency && t.currency.amount) || 0)]);
      }
      if (old || !j.nextPageCursor) break; cursor = j.nextPageCursor;
    }
    const pw = await password(); if (!pw) return;
    xhr({ method: 'POST', url: SITE + '/api/plus/limit', data: JSON.stringify({ sent30: Math.abs(tot.outgoingRobuxTransferTotal || 0), sends }),
      headers: { 'Content-Type': 'application/json', 'X-Password': pw },
      onload: (res) => { let j = {}; try { j = JSON.parse(res.responseText); } catch (e) {}
        if (res.status === 200 && j.has && j.canSend < 1000) toast('💜 Roblox Plus ส่งได้อีก ' + j.canSend.toLocaleString() + ' โร' + (j.canSend <= 0 ? ' (เต็มแล้ว)' : ''), j.canSend <= 0); } });
  }

  let busy = false;
  async function sync(manual) {
    if (busy) return; busy = true;
    try {
      const entries = (await readAudit()).concat(await readPlus().catch(() => []));
      if (!entries.length) { if (manual) toast('ไม่มีรายการจ่ายโรใน ' + DAYS + ' วันล่าสุด'); return; }
      const pw = await password(); if (!pw) return;
      xhr({
        method: 'POST', url: SITE + '/api/payout/sync', data: JSON.stringify({ entries }),
        headers: { 'Content-Type': 'application/json', 'X-Password': pw },
        onload: (res) => {
          if (res.status === 401 || res.status === 423) { setV('phPw', ''); toast('รหัสเว็บไม่ถูกต้อง · รีเฟรชหน้าแล้วใส่ใหม่', true); return; }
          let j = {}; try { j = JSON.parse(res.responseText); } catch (e) {}
          if (res.status !== 200) { toast('เว็บค่าคอมตอบ ' + res.status + ': ' + (j.message || ''), true); return; }
          const p = (j.pending || []).length, w = j.waiting || 0;
          if (p) toast('🔔 เว็บค่าคอม: เจอการคืนโรใหม่ ' + p + ' รายการ (' + (j.pending || []).map(x => x.name + ' ' + x.amount).join(', ') + ')\nไปกด ✓ ยืนยันตัดยอดในหน้าจ่ายโร');
          else if (manual) toast(w ? '🔔 เว็บค่าคอม: มี ' + w + ' รายการรอกดยืนยันในหน้าจ่ายโร' : '✓ เว็บค่าคอม: ไม่มีรายการใหม่');
        },
        onerror: () => toast('ส่งไปเว็บค่าคอมไม่สำเร็จ (เว็บอาจกำลังตื่น ลองใหม่อีกครั้ง)', true),
      });
    } catch (e) { toast(e.message, true); }
    finally { busy = false; }
  }

  setTimeout(() => { syncLimit().catch(() => {}); }, 1500);
  setTimeout(() => sync(true), 2500);
  setInterval(() => { if (document.visibilityState === 'visible') { sync(false); syncLimit().catch(() => {}); } }, EVERY);
})();
