// Headless-Chromium Xiaomi miverify solver (GeeTest click, t=7) via a Chinese SOCKS proxy.
// Usage: node run_checkin.mjs <socks5 host:port> [k] [locale] [timeoutMs]
// Prints one JSON line: {success, token?, error?, stage?, challenge?, elapsedMs}
import { chromium } from 'playwright';
import { execFileSync } from 'node:child_process';
import crypto from 'node:crypto';
import path from 'node:path';
import os from 'node:os';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PYTHON_BIN = process.env.PYTHON_BIN || 'python3';
const PX = process.argv[2] || '';
const K = process.argv[3] || '3dc42a135a8d45118034d1ab68213073';
const LOCALE_TAG = process.argv[4] || 'zh_CN';
const TOTAL_MS = Number(process.argv[5] || 110000);
const UA = 'Mozilla/5.0 (Linux; Android 17; 24129PN74C Build/CP2A.260605.016; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/152.0.7977.54 Mobile Safari/537.36XiaoMi/HybridView/ app/vipaccount/dev.260301';
const N = '0xaf17cd2e4b8043f0581f3933570b6e83ed1a6e661105508449c4b31b12483ac7f157372ea9a28ef3b1f6a36c0171a703ddb44784c8d3921484ab13e343f1445ee27571d6e6af7f9bdc4411eb07ff71870cc76e3af3f43256843b0400cb48f79c421b6018e965902f9c2d837a31ddf85228ba53e5497f4a74abfb1ac544d9be147691af5fa89e3ee82e9c3a084879c8cc61034721a356f9e48aba77c5b17554f907cc0f4ab610cf70a36d1a2e7a2cdb8c83cd18e1f4725ceb17ebdfb8d196fd7f6e81bf10004c1bd1674e6df9c56ad54749f0ddca5817b199835dd089c4bf67012c49de07c9ba00aee3312413ef2b725daf8652db76e937471abd6389b01a9957';
const pub = crypto.createPublicKey({ key: { kty: 'RSA', n: Buffer.from(BigInt(N).toString(16).padStart(512, '0'), 'hex').toString('base64url'), e: 'AQAB' }, format: 'jwk' });
const CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz1234567890!@#$%^&*()-=_+~`{}[]|:<>?/.';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
// 只有「代理/隧道本身连不上」才算出口已死；页面慢、选择器等不到只是瞬时失败，下一轮重试即可。
const PROXY_DEAD_RE = /ERR_PROXY_CONNECTION_FAILED|ERR_TUNNEL_CONNECTION_FAILED|ERR_SOCKS_CONNECTION_FAILED|ERR_PROXY_AUTH|ERR_CONNECTION_REFUSED|ECONNREFUSED/i;
const isProxyDeadError = (msg) => PROXY_DEAD_RE.test(String(msg || ''));
const safeDecode = (s) => { try { return decodeURIComponent(s); } catch { return s; } };
const DEBUG = !!process.env.DEBUG;
const started = Date.now();
// 各阶段耗时（ms，相对开始），随结果 JSON 一起输出，方便看一轮到底慢在哪
const marks = {};
const mark = (name) => { marks[name] = Date.now() - started; };
const remain = () => Math.max(500, TOTAL_MS - (Date.now() - started));

function rnd(n) { let s = ''; const b = crypto.randomBytes(n); for (let i = 0; i < n; i += 1) s += CHARS[b[i] % CHARS.length]; return s; }
function makeBody() {
  const key = rnd(16); const now = Date.now(); const start = now - (1500 + Math.floor(Math.random() * 2000));
  const href = 'https://web.vip.miui.com/page/info/mio/mio/checkIn?app_version=dev.260301';
  const sha1 = 'da39a3ee5e6b4b0d3255bfef95601890afd80709';
  const env = { p1: '0.1', p2: 'mobile', p3: 'Linux aarch64', p4: 'Gecko', p5: 'zh-CN', p6: 'Netscape', p7: 'Mozilla', p8: true, p9: UA, p10: 480, p11: start, p12: 400, p13: 889, p14: 400, p15: 889, p16: 400, p17: 889, p18: href, p19: '', p20: sha1, p21: [], p22: 0, p23: sha1, p24: [], p25: '7aa15835f0fb66193cee09677a16773e39acee87', p26: '49cef82d48f24a7d036c4ce9344570dd3a09e71c', p27: '', p28: '', p29: 8 + Math.floor(Math.random() * 28), p30: '', p31: '', p32: '0.74', p33: [], p34: href };
  const action = {}; for (let i = 1; i <= 14; i += 1) action['a' + i] = i === 1 ? [400, 889] : [];
  const payload = JSON.stringify({ type: 1, startTs: start, endTs: now, env, action, force: false, talkBack: false, uid: '', nonce: { t: Math.floor(now / 1000), r: Math.floor(Math.random() * 9007199254740991) }, version: '2.0', scene: 'GROW_UP_CHECKIN' });
  const cipher = crypto.createCipheriv('aes-128-cbc', Buffer.from(key), Buffer.from('0102030405060708'));
  const d = Buffer.concat([cipher.update(payload, 'utf8'), cipher.final()]).toString('base64');
  const s = crypto.publicEncrypt({ key: pub, padding: crypto.constants.RSA_PKCS1_PADDING }, Buffer.from(Buffer.from(key).toString('base64'))).toString('base64');
  return new URLSearchParams({ s, d, a: 'GROW_UP_CHECKIN' }).toString();
}
function curlThrough(px, url, body, headers, timeoutSec = 25) {
  const args = ['-sS', '--max-time', String(timeoutSec), '-x', 'socks5h://' + px];
  if (body != null) args.push('-X', 'POST', '-H', 'content-type: application/x-www-form-urlencoded', '--data-binary', body);
  for (const h of headers) args.push('-H', h);
  args.push(url);
  return execFileSync('curl', args, { encoding: 'utf8', timeout: (timeoutSec + 4) * 1000 });
}

async function attempt(px) {
  // 1) fresh challenge from Xiaomi (via CN proxy)
  const dataUrl = `https://verify.sec.xiaomi.com/captcha/v2/data?k=${K}&locale=${LOCALE_TAG}&_t=${Date.now()}`;
  const raw = curlThrough(px, dataUrl, makeBody(), ['user-agent: ' + UA, 'origin: https://web.vip.miui.com', 'referer: https://web.vip.miui.com/', 'x-requested-with: com.xiaomi.vipaccount']);
  let j;
  try { j = JSON.parse(raw); } catch { throw Object.assign(new Error('data 非 JSON: ' + raw.slice(0, 120)), { stage: 'data' }); }
  const cu = j && ((j.data && j.data.url) || (j.entity && j.entity.url));
  if (!cu) throw Object.assign(new Error('data 无 url: ' + raw.slice(0, 160)), { stage: 'data' });
  const u = new URL(cu);
  const t = Number(u.searchParams.get('t') || 0);
  if (t !== 7) throw Object.assign(new Error('验证类型不是极验点选 t=' + t + '（代理非中国大陆出口？）'), { stage: 'data', nonCn: true });
  mark('data');
  // 2) real browser flow through same proxy
  const browser = await chromium.launch({ headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu'] });
  mark('browser');
  try {
    const ctx = await browser.newContext({ proxy: { server: 'socks5://' + px }, userAgent: UA, viewport: { width: 400, height: 800 }, deviceScaleFactor: 1, isMobile: true, hasTouch: true, locale: 'zh-CN' });
    const page = await ctx.newPage();
    let verifyBody = null;      // 只接受 commit 之后的成功响应，避免失败响应抢跑
    let lastVerifyBody = '';    // 最近一次响应原文，失败时用于诊断
    let statusToken = null;
    let ajaxInfo = '';
    let clickFailed = '';
    let committed = false;
    const recordVerify = (text) => {
      if (!committed) return;
      lastVerifyBody = text;
      try {
        const v = JSON.parse(text);
        if (v && v.code === 0 && v.data && v.data.result && v.data.token) verifyBody = text;
      } catch {}
    };
    const grabStatus = (u) => {
      if (!u || !/captcha\/status\?/.test(u)) return;
      try {
        const q = new URL(u).searchParams;
        if (q.get('code') === '0' && q.get('flag')) statusToken = q.get('flag');
      } catch {}
    };
    await page.route('**/captcha/v2/gt/dk/verify**', async (route) => {
      try {
        const resp = await route.fetch();
        const text = await resp.text();
        recordVerify(text);
        await route.fulfill({ response: resp, body: text });
      } catch (e) {
        await route.continue().catch(() => {});
      }
    });
    page.on('request', (req) => { grabStatus(req.url()); if (DEBUG && /verify\.sec\.xiaomi\.com/.test(req.url())) console.error('[xiaomi-req]', req.method(), req.url().slice(0, 120), 'body', String(req.postData() || '').slice(0, 60)); });
    page.on('framenavigated', (fr) => { if (fr === page.mainFrame()) grabStatus(fr.url()); });
    page.on('requestfailed', (req) => { if (DEBUG) console.error('[failed]', req.url().slice(0, 110), req.failure() && req.failure().errorText); });
    page.on('console', (m) => { if (DEBUG) console.error('[console]', m.text().slice(0, 140)); });
    page.on('response', async (resp) => {
      const url = resp.url();
      grabStatus(url);
      if (/api\.gee(visit|test)\.com\/ajax\.php/.test(url)) {
        try {
          const b = await resp.text();
          const nb = b.replace(/\s+/g, ' ').trim();
          if (DEBUG) console.error('[ajax]', url.slice(0, 110), '=>', nb.slice(0, 150));
          if (committed) {
            ajaxInfo = nb.slice(0, 160);
            const compact = b.replace(/\s+/g, '');
            if (/"result":"(fail|error)"/.test(compact) || /"status":"error"/.test(compact)) clickFailed = ajaxInfo;
          }
        } catch {}
      }
      if (/verify\.sec\.xiaomi\.com\/captcha\/v2\/(gt\/dk\/verify|recaptcha\/verify)/.test(url)) {
        try { recordVerify(await resp.text()); } catch {}
      }
    });
    try {
      await page.goto(cu, { waitUntil: 'domcontentloaded', timeout: Math.min(45000, remain()) });
    } catch (e) {
      // 代理隧道断开会带 ERR_PROXY_CONNECTION_FAILED / ERR_TUNNEL_CONNECTION_FAILED；普通超时只是慢
      throw Object.assign(e, { stage: isProxyDeadError(e && e.message) ? 'browser' : 'load' });
    }
    mark('load');
    try {
      await page.waitForSelector('.geetest_item_wrap', { timeout: Math.min(60000, remain()) });
    } catch (e) {
      throw Object.assign(e, { stage: 'wait' });
    }
    mark('selector');
    // 提示图（geetest_tip_img 的 background-image）一就绪就继续，不再固定干等 3 秒；
    // 最多轮询 3.6 秒（旧口径 3 秒 + 余量），图片到得早就省下 2 秒多。
    let info = { url: '', wrap: null };
    for (let i = 0; i < 24; i += 1) {
      info = await page.evaluate(() => {
        const wrap = document.querySelector('.geetest_item_wrap');
        const tip = document.querySelector('.geetest_tip_img');
        if (!wrap) return { url: '', wrap: null };
        const r = wrap.getBoundingClientRect();
        const m = tip ? getComputedStyle(tip).backgroundImage.match(/url\("(.*?)"\)/) : null;
        return { url: m ? m[1] : '', wrap: { x: r.x, y: r.y, w: r.width, h: r.height } };
      });
      if (info && info.url) break;
      await page.waitForTimeout(150);
    }
    if (!info || !info.url) throw Object.assign(new Error('未找到极验图片地址'), { stage: 'key' });
    mark('tip');
    const out = execFileSync(PYTHON_BIN, [path.join(__dirname, 'key.py'), info.url], { cwd: __dirname, encoding: 'utf8', timeout: 45000 });
    const key = (out.match(/KEYSTR:(.*)/) || [])[1] || '';
    const pts = key.trim().split(',').map((s) => s.split('_').map(Number)).filter((p) => p.length === 2 && p.every(Number.isFinite));
    if (!pts.length) throw Object.assign(new Error('模型未产出点击坐标: ' + out.slice(-120)), { stage: 'key' });
    mark('key');
    if (DEBUG) console.error('[key]', key, 'pic', info.url.slice(0, 110));
    for (const [kx, ky] of pts) {
      await page.mouse.move(info.wrap.x + (kx / 10000) * info.wrap.w, info.wrap.y + (ky / 10000) * info.wrap.h, { steps: 10 });
      await page.mouse.down(); await page.waitForTimeout(45 + Math.floor(Math.random() * 35)); await page.mouse.up();
      await page.waitForTimeout(220 + Math.floor(Math.random() * 120));
    }
    committed = true;
    await page.locator('.geetest_commit').click({ timeout: 5000 }).catch(() => {});
    mark('click');
    const deadline = Date.now() + Math.min(35000, Math.max(3000, remain() - 1500));
    while (Date.now() < deadline && !verifyBody && !statusToken && !clickFailed) {
      await sleep(150);
      grabStatus(page.url());
    }
    if (statusToken) return { success: true, token: statusToken };
    if (clickFailed) throw Object.assign(new Error('极验点选未通过：' + clickFailed), { stage: 'verify' });
    if (!verifyBody) {
      const m = page.url().match(/[?&]flag=([^&]+)/);
      if (m && /code=0/.test(page.url())) return { success: true, token: safeDecode(m[1]) };
      if (DEBUG) await page.screenshot({ path: path.join(os.tmpdir(), 'last_fail.png') }).catch(() => {});
      const detail = lastVerifyBody ? `（verify: ${lastVerifyBody.slice(0, 160)}）` : (ajaxInfo ? `（ajax: ${ajaxInfo}）` : '');
      throw Object.assign(new Error('未等到小米 verify 响应' + detail), { stage: 'verify' });
    }
    let vj; try { vj = JSON.parse(verifyBody); } catch { throw Object.assign(new Error('verify 非 JSON: ' + verifyBody.slice(0, 120)), { stage: 'verify' }); }
    const d = (vj && vj.data) || {};
    if (vj.code === 0 && d.result && d.token) return { success: true, token: String(d.token) };
    throw Object.assign(new Error('小米 verify 未通过: ' + verifyBody.slice(0, 160)), { stage: 'verify' });
  } finally {
    await browser.close().catch(() => {});
  }
}

try {
  if (!PX) throw Object.assign(new Error('缺少代理参数'), { stage: 'args' });
  const res = await attempt(PX);
  console.log(JSON.stringify({ ...res, proxy: PX, stages: marks, elapsedMs: Date.now() - started }));
} catch (err) {
  const stage = (err && err.stage) || 'browser';
  const nonCn = !!(err && err.nonCn);
  const msg = String((err && err.message) || err);
  // 瞬时失败（页面加载慢/选择器超时/点选未通过）不标死出口，让网关在时间预算内再试一轮；
  // 只有明确的隧道/代理连不上才标死，且网关的 DEAD_TTL 已缩短为 120s。
  const proxyDead = !nonCn && (stage === 'browser' || stage === 'data') && isProxyDeadError(msg);
  console.log(JSON.stringify({ success: false, error: msg.slice(0, 300), stage, nonCn: nonCn || undefined, proxyDead: proxyDead || undefined, transient: (proxyDead || nonCn) ? undefined : true, stages: marks, elapsedMs: Date.now() - started }));
}
process.exit(0);
