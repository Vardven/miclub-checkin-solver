const $ = (s) => document.querySelector(s);
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmtTime = (ts) => ts ? new Date(Number(ts)).toLocaleString('zh-CN', {hour12:false}) : '—';

async function api(path, opts = {}) {
  const r = await fetch(path, Object.assign({credentials:'same-origin'}, opts,
    opts.body ? {headers: {'content-type':'application/json'}} : {}));
  if (r.status === 401) { showLogin(); throw new Error('unauthorized'); }
  return r.json();
}
const post = (path, data) => api(path, {method:'POST', body: JSON.stringify(data || {})});

function showLogin(err) {
  $('#login').hidden = false; $('#app').hidden = true;
  if (err) $('#login-err').textContent = err;
}
function showApp() { $('#login').hidden = true; $('#app').hidden = false; }

const VIEW_TITLES = {overview:'概览', kernels:'内核版本', proxies:'代理节点', subscriptions:'代理订阅', logs:'打码日志', settings:'设置', about:'关于'};
function switchView(v) {
  document.querySelectorAll('.view').forEach((el) => { el.hidden = el.id !== 'view-' + v; });
  document.querySelectorAll('#nav a').forEach((a) => a.classList.toggle('active', a.dataset.view === v));
  $('#page-title').textContent = VIEW_TITLES[v] || v;
  if (v === 'overview') loadOverview();
  if (v === 'kernels') loadKernels();
}

function metric(label, value, sub) {
  return `<div class="metric"><div class="metric-label">${esc(label)}</div><div class="metric-value">${esc(value)}</div><div class="metric-sub">${esc(sub || '')}</div></div>`;
}
function kv(rows) {
  return rows.map(([k, v]) => `<div><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join('');
}
function runRow(r) {
  const ok = !!r.success;
  return `<div class="run-row"><span class="badge ${ok ? 'ok' : 'bad'}">${ok ? '成功' : '失败'}</span>
    <span class="run-time">${esc(fmtTime(r.ts))}</span><span class="run-api">${esc(r.api || '')}</span>
    <span class="run-ver">${esc(r.version || '')}</span><span class="run-ms">${r.ms ? r.ms + ' ms' : '—'}</span>
    <span class="run-err">${esc((r.error || r.proxy || '').toString().slice(0, 90))}</span></div>`;
}

async function loadOverview() {
  try {
    const [s, runs] = await Promise.all([api('/api/status'), api('/api/logs/runs?limit=15')]);
    const m = s.metrics || {};
    $('#metrics').innerHTML = [
      metric('当前内核', s.activeVersion || '未安装', '版本目录 ' + (s.kernels || 0) + ' 个'),
      metric('今日求解', m.today ?? '—', '成功率 ' + (m.todaySuccessRate != null ? Math.round(m.todaySuccessRate * 100) + '%' : '—')),
      metric('平均耗时', m.avgMs ? (m.avgMs / 1000).toFixed(1) + ' s' : '—', '仅统计成功请求'),
      metric('可用代理', s.proxies ?? 0, '自定义节点 ' + (s.customProxies || 0) + ' 个'),
    ].join('');
    $('#ov-kernel').innerHTML = kv([
      ['版本', s.activeVersion || '—'], ['来源分支', (s.kernel && s.kernel.branch) || '—'],
      ['提交', (s.kernel && s.kernel.commit) || '—'], ['内核状态', (s.kernel && s.kernel.healthy) ? '文件完整' : '不完整'],
      ['运行时长', Math.round((s.uptimeSec || 0) / 60) + ' 分钟'], ['代理池刷新', s.refreshing ? '进行中' : '空闲'],
    ]);
    $('#ov-proxies').innerHTML = kv([
      ['可用代理', s.proxies ?? 0], ['自定义节点', s.customProxies ?? 0],
      ['最近成功节点', s.lastGood || '—'], ['刷新周期', '超过 30 分钟自动刷新'],
    ]);
    $('#ov-runs').innerHTML = (runs.items || []).length ? runs.items.map(runRow).join('') : '<div class="empty">暂无求解记录</div>';
    $('#top-status').textContent = s.activeVersion ? '运行中 · ' + s.activeVersion : '未安装内核';
    $('#brand-ver').textContent = s.activeVersion || '';
  } catch (e) { $('#top-status').textContent = '状态读取失败'; }
}

let activeVer = '';
function kernelCard(k, active) {
  const meta = [k.branch, k.commit].filter(Boolean).map(esc).join('@');
  return `<div class="kernel-card ${k.version === active ? 'is-active' : ''}">
    <div class="kernel-info">
      <div class="kernel-name">${esc(k.version)}
        ${k.version === active ? '<span class="badge ok">运行中</span>' : '<span class="badge idle">未启用</span>'}
        ${k.healthy ? '' : '<span class="badge bad">文件不完整</span>'}</div>
      <div class="kernel-meta">${meta || '来源未知'} · 安装于 ${esc(fmtTime((k.installedAt || 0) * 1000))}</div>
    </div>
    <div class="kernel-actions">
      ${k.version === active ? '' : `<button class="btn" data-act="activate" data-v="${esc(k.version)}">启用此版本</button>`}
      <button class="btn" data-act="params" data-v="${esc(k.version)}">参数</button>
      ${k.version === active ? '' : `<button class="btn danger" data-act="remove" data-v="${esc(k.version)}">删除</button>`}
    </div></div>`;
}

async function loadKernels() {
  const d = await api('/api/kernels');
  activeVer = d.active;
  const items = d.items || [];
  const branch = (items.find(k => k.version === d.active) || {}).branch || 'main';
  $('#active-kernel').innerHTML = `<div class="active-ver">${esc(d.active || '未安装')}</div>
    <div class="active-sub">切换内核不会重启服务，下一个请求即生效；在途请求仍使用原版本。</div>
    <div class="card-actions"><span class="hint">安装新内核后默认不启用，确认正常再切换</span>
      <input id="install-branch" value="${esc(branch)}" title="分支名" style="width:110px;padding:6px 10px;border:1px solid #d9e0ea;border-radius:8px">
      <button class="btn" id="install-btn">检查并安装新内核</button>
      ${items.filter(k => k.version !== d.active).length
        ? `<button class="btn" id="rollback-btn">回滚到上一个版本</button>` : ''}</div>`;
  $('#kernel-list').innerHTML = items.length ? items.map(k => kernelCard(k, d.active)).join('') : '<div class="empty">尚未安装任何内核版本</div>';
  const rb = $('#rollback-btn');
  if (rb) rb.onclick = () => activate(items.filter(k => k.version !== d.active)[0].version);
  $('#install-btn').onclick = async () => {
    const b = $('#install-branch').value.trim() || 'main';
    $('#install-btn').disabled = true; $('#install-btn').textContent = '检查中…';
    try {
      const r = await post('/api/kernels/install', {branch: b});
      if (!r.success) alert('安装失败：' + (r.error || '未知错误'));
      else { $('#top-status').textContent = r.alreadyInstalled ? '已是最新内核 ' + r.version : '已安装新内核 ' + r.version + '（未启用）'; }
      await loadKernels();
    } catch (e) { alert('安装失败：' + e.message); }
  };
  document.querySelectorAll('#kernel-list [data-act]').forEach((b) => {
    b.onclick = () => {
      if (b.dataset.act === 'activate') activate(b.dataset.v);
      else if (b.dataset.act === 'params') loadParams(b.dataset.v);
      else if (b.dataset.act === 'remove') removeKernel(b.dataset.v);
    };
  });
  loadParams(d.active || (items[0] && items[0].version));
}

async function activate(v) {
  if (!v) return;
  const r = await post('/api/kernels/activate', {version: v});
  if (r.success) { await loadKernels(); $('#top-status').textContent = '已切换内核 · ' + v; }
  else alert('切换失败：' + (r.error || '未知错误'));
}
async function removeKernel(v) {
  if (!confirm('确定删除内核 ' + v + '？该版本目录与其专属参数会一并移除，当前激活版本不可删除。')) return;
  const r = await api('/api/kernels/' + encodeURIComponent(v), {method:'DELETE'});
  if (r.success) loadKernels(); else alert('删除失败：' + (r.error || ''));
}

const PARAM_LABELS = {
  configTimeoutSec:'config_ok 超时（秒）', sampleConfigTimeoutSec:'抽样超时（秒）', dataTimeoutSec:'data 筛查超时（秒）',
  cnCheckWorkers:'CN 并发数', sampleCheckWorkers:'抽样并发数', dataCheckWorkers:'data 并发数',
  oldCheckWorkers:'旧节点复查并发', sampleSize:'大列表抽样上限',
  subscriptionIntervalMin:'订阅拉取周期（分钟）', logRetention:'求解日志保留条数',
  xiaomiK:'验证公共 k 值', customProxies:'自定义代理节点（每行 host:port）',
};
let paramVer = '';
async function loadParams(v) {
  if (!v) { $('#param-card').innerHTML = '<div class="empty">请先安装内核版本</div>'; return; }
  paramVer = v;
  $('#param-title').textContent = v + ' 的专属参数';
  const d = await api('/api/kernels/' + encodeURIComponent(v) + '/params');
  const p = d.params || {};
  $('#param-card').innerHTML = `<div class="param-grid">${Object.keys(PARAM_LABELS).map(k =>
    `<label><span>${esc(PARAM_LABELS[k])}</span>${k === 'customProxies'
      ? `<textarea data-k="${k}" rows="3">${esc(p[k] || '')}</textarea>`
      : `<input data-k="${k}" value="${esc(p[k] ?? '')}">`}</label>`).join('')}</div>
    <div class="card-actions"><span class="hint">保存后下一次求解/刷新即生效，无需重启；每个版本参数互相独立。</span>
    <button class="btn primary" id="save-params">保存并立即生效</button></div>`;
  $('#save-params').onclick = async () => {
    const patch = {};
    document.querySelectorAll('#param-card [data-k]').forEach((el) => { patch[el.dataset.k] = el.value; });
    const r = await post('/api/kernels/' + encodeURIComponent(v) + '/params', patch);
    if (r.success) { $('#top-status').textContent = '已保存 ' + v + ' 的参数'; }
    else alert('保存失败：' + (r.error || ''));
  };
}

async function init() {
  $('#login-btn').onclick = async () => {
    const tok = $('#login-token').value.trim();
    $('#login-err').textContent = '';
    try {
      const r = await fetch('/api/login', {method:'POST', credentials:'same-origin',
        headers:{'content-type':'application/json'}, body: JSON.stringify({token: tok})});
      if (!r.ok) { $('#login-err').textContent = '令牌不正确，请检查安装时输出的 SOLVER_TOKEN'; return; }
      showApp(); loadOverview();
    } catch (e) { $('#login-err').textContent = '连接失败，请确认服务已启动'; }
  };
  $('#login-token').onkeydown = (e) => { if (e.key === 'Enter') $('#login-btn').click(); };
  $('#logout-btn').onclick = async () => { await post('/api/logout'); showLogin(); };
  $('#refresh-btn').onclick = async () => { await post('/api/proxies/refresh'); loadOverview(); };
  document.querySelectorAll('#nav a').forEach((a) => { a.onclick = () => switchView(a.dataset.view); });
  try { const s = await api('/api/status'); showApp(); loadOverview(); }
  catch (e) { showLogin(); }
  setInterval(() => { if (!$('#app').hidden && !$('#view-overview').hidden) loadOverview(); }, 30000);
}
init();
