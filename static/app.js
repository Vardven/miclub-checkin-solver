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
  if (v === 'proxies') loadProxies();
  if (v === 'subscriptions') loadSubscriptions();
  if (v === 'logs') renderLogs();
  if (v === 'settings') loadSettings();
  if (v !== 'logs') stopLive();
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
function kernelCard(k, roles) {
  const active = k.version === roles.current;
  const meta = [k.branch, k.commit].filter(Boolean).map(esc).join('@');
  const roleBadge = active ? '<span class="badge ok">运行中</span>'
    : k.version === roles.previous ? '<span class="badge idle">上一版 · 可回滚</span>'
    : k.version === roles.next ? '<span class="badge ok soft">下一版 · 可更新</span>' : '';
  const actionLabel = k.version === roles.previous ? '回滚到此版本'
    : k.version === roles.next ? '更新到此版本' : '启用此版本';
  return `<div class="kernel-card ${active ? 'is-active' : ''}">
    <div class="kernel-info">
      <div class="kernel-name">${esc(k.version)} ${roleBadge}
        ${k.healthy ? '' : '<span class="badge bad">文件不完整</span>'}</div>
      <div class="kernel-meta">${meta || '来源未知'} · 安装于 ${esc(fmtTime((k.installedAt || 0) * 1000))}</div>
    </div>
    <div class="kernel-actions">
      ${active ? '' : `<button class="btn" data-act="activate" data-v="${esc(k.version)}">${actionLabel}</button>`}
      <button class="btn" data-act="params" data-v="${esc(k.version)}">参数</button>
      ${active ? '' : `<button class="btn danger" data-act="remove" data-v="${esc(k.version)}">删除</button>`}
    </div></div>`;
}

async function loadKernels() {
  const d = await api('/api/kernels');
  activeVer = d.active;
  const items = d.items || [];
  const roles = d.roles || {current: d.active, previous: '', next: ''};
  const branch = (items.find(k => k.version === d.active) || {}).branch || 'main';
  const slotLine = [
    '上一版：' + (roles.previous || '无'),
    '当前：' + (roles.current || '无'),
    '下一版：' + (roles.next || '无'),
  ].join('　·　');
  $('#active-kernel').innerHTML = `<div class="active-ver">${esc(d.active || '未安装')}</div>
    <div class="active-sub">只保留 3 个版本（上一版 / 当前 / 下一版）。切换内核不会重启服务，下一个请求即生效；在途请求仍使用原版本。</div>
    <div class="slot-line">${esc(slotLine)}</div>
    <div class="card-actions"><span class="hint">安装新内核后默认不启用，确认正常再切换</span>
      <input id="install-branch" value="${esc(branch)}" title="分支名" style="width:110px;padding:6px 10px;border:1px solid #d9e0ea;border-radius:8px">
      <button class="btn" id="install-btn">检查并安装新内核</button>
      ${roles.previous ? `<button class="btn" id="rollback-btn">回滚上一版</button>` : ''}
      ${roles.next ? `<button class="btn primary" id="update-btn">更新下一版</button>` : ''}</div>`;
  $('#kernel-list').innerHTML = items.length ? items.map(k => kernelCard(k, roles)).join('') : '<div class="empty">尚未安装任何内核版本</div>';
  const rb = $('#rollback-btn');
  if (rb) rb.onclick = () => activate(roles.previous);
  const ub = $('#update-btn');
  if (ub) ub.onclick = () => activate(roles.next);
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
  logRetention:'求解日志保留条数',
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

// ---------- 代理节点 ----------
let poolTimer = null;
const SRC_NAME = {custom:'自定义', subscription:'订阅', free:'免费源'};
function renderPool(p) {
  $('#pool-count').textContent = '共 ' + (p.count || 0) + ' 个';
  $('#pool-body').innerHTML = (p.items || []).length ? p.items.map(x =>
    `<tr><td class="mono">${esc(x.proxy)}</td><td>${esc(SRC_NAME[x.source] || x.source)}</td>
     <td>${x.lastGood ? '<span class="badge ok">最近成功</span>' : x.deadUntil ? '<span class="badge bad">临时降权</span>' : '<span class="badge idle">可用</span>'}</td></tr>`).join('')
     : '<tr><td colspan="3" class="empty">代理池为空，点「立即刷新代理池」或填入自定义节点</td></tr>';
}
async function loadProxies() {
  const [c, p] = await Promise.all([api('/api/proxies/custom'), api('/api/proxies')]);
  $('#custom-text').value = c.text || '';
  $('#custom-state').textContent = '当前 ' + (c.items || []).length + ' 个启用节点';
  renderPool(p);
  $('#save-custom').onclick = async () => {
    const r = await post('/api/proxies/custom', {text: $('#custom-text').value});
    if (r.success) { $('#custom-state').textContent = '已保存，' + r.items.length + ' 个节点（下次刷新生效）'; }
  };
  $('#pool-refresh').onclick = async () => {
    const r = await post('/api/proxies/refresh', {});
    $('#pool-refresh-state').textContent = r.refreshing ? '刷新已开始（约 3~8 分钟）…' : '已提交刷新';
    if (poolTimer) clearInterval(poolTimer);
    let n = 0;
    poolTimer = setInterval(async () => {
      const s = await api('/api/proxies');
      renderPool(s);
      if (!s.refreshing || ++n > 120) {
        clearInterval(poolTimer); poolTimer = null;
        $('#pool-refresh-state').textContent = s.refreshing ? '刷新仍在后台进行' : '刷新完成，共 ' + s.count + ' 个节点';
      }
    }, 5000);
  };
}

// ---------- 代理订阅 ----------
function subCard(it) {
  const st = it.error ? `<span class="badge bad">${esc(it.error.slice(0, 60))}</span>`
    : it.count ? `<span class="badge ok">${it.count} 个节点</span>` : '<span class="badge idle">未拉取</span>';
  return `<div class="sub-card">
    <div class="sub-info"><div class="sub-url mono">${esc(it.url)}</div>
      <div class="kernel-meta">${it.enabled ? '已启用' : '已停用'} · 上次拉取 ${esc(fmtTime((it.lastFetch || 0) * 1000))} · ${st}</div></div>
    <div class="kernel-actions">
      <button class="btn" data-act="pull" data-id="${esc(it.id)}">拉取</button>
      <button class="btn" data-act="toggle" data-id="${esc(it.id)}">${it.enabled ? '停用' : '启用'}</button>
      <button class="btn danger" data-act="del" data-id="${esc(it.id)}">删除</button>
    </div></div>`;
}
async function loadSubscriptions() {
  const d = await api('/api/subscriptions');
  $('#sub-interval').value = d.intervalMin;
  $('#sub-summary').innerHTML = kv([
    ['订阅数量', d.items.length], ['已解析节点', d.nodeCount],
    ['拉取间隔', d.intervalMin + ' 分钟'], ['上次拉取', d.lastPull ? fmtTime(d.lastPull * 1000) : '从未'],
  ]);
  $('#sub-count').textContent = '共 ' + d.items.length + ' 条';
  $('#sub-nodes-count').textContent = '共 ' + d.nodeCount + ' 个';
  $('#sub-nodes').innerHTML = d.nodes.length ? d.nodes.map(n => `<span class="chip mono">${esc(n)}</span>`).join('') : '<div class="empty">暂无节点</div>';
  $('#sub-list').innerHTML = d.items.length ? d.items.map(subCard).join('') : '<div class="empty">还没有订阅，填上面的链接添加</div>';
  document.querySelectorAll('#sub-list [data-act]').forEach((b) => {
    b.onclick = async () => {
      const id = b.dataset.id;
      if (b.dataset.act === 'pull') await post('/api/subscriptions/' + encodeURIComponent(id) + '/refresh', {});
      else if (b.dataset.act === 'toggle') {
        const cur = await api('/api/subscriptions');
        const it = cur.items.find(x => x.id === id);
        await post('/api/subscriptions/' + encodeURIComponent(id) + '/toggle', {enabled: !it.enabled});
      } else {
        if (!confirm('确定删除这条订阅？')) return;
        await api('/api/subscriptions/' + encodeURIComponent(id), {method:'DELETE'});
      }
      $('#sub-state').textContent = '操作完成';
      await loadSubscriptions();
    };
  });
  $('#sub-add').onclick = async () => {
    const r = await post('/api/subscriptions', {url: $('#sub-url').value.trim()});
    if (!r.success) { $('#sub-state').textContent = '添加失败：' + (r.error || ''); return; }
    $('#sub-url').value = ''; $('#sub-state').textContent = '已添加，正在拉取…';
    await post('/api/subscriptions/pull', {});
    await loadSubscriptions();
  };
  $('#sub-interval-save').onclick = async () => {
    await post('/api/subscriptions/interval', {minutes: $('#sub-interval').value});
    $('#sub-state').textContent = '拉取周期已保存';
    await loadSubscriptions();
  };
  $('#sub-pull').onclick = async () => {
    $('#sub-state').textContent = '正在拉取…';
    const r = await post('/api/subscriptions/pull', {});
    $('#sub-state').textContent = '拉取完成，共 ' + r.nodeCount + ' 个节点（仍需 t=7 验证）';
    await loadSubscriptions();
  };
}

// ---------- 打码日志 ----------
let logType = 'runs', liveSource = null;
function stopLive() {
  if (liveSource) { liveSource.close(); liveSource = null; }
  const cb = $('#log-live'); if (cb) cb.checked = false;
}
function logLineHtml(line) {
  if (logType === 'runs') {
    try { return runRow(JSON.parse(line)); } catch (e) { return ''; }
  }
  return `<div class="log-line mono">${esc(line)}</div>`;
}
async function renderLogs() {
  const q = $('#log-q').value.trim(), result = $('#log-result').value;
  const d = await api('/api/logs?type=' + logType + '&q=' + encodeURIComponent(q) + '&result=' + result + '&limit=300');
  const items = d.items || [];
  $('#log-meta').textContent = (logType === 'runs' ? '结构化求解记录' : '文本日志尾部')
    + ' · 显示 ' + items.length + ' 条' + (d.total ? ' / 文件共 ' + d.total + ' 行' : '');
  $('#log-result').disabled = logType !== 'runs';
  $('#log-body').innerHTML = items.length
    ? (logType === 'runs' ? items.map(runRow).join('') : items.map(logLineHtml).join(''))
    : '<div class="empty">暂无日志</div>';
}
function setLogType(t) {
  logType = t; stopLive();
  document.querySelectorAll('#log-tabs button').forEach(b => b.classList.toggle('active', b.dataset.t === t));
  renderLogs();
}

// ---------- 设置 ----------
async function loadSettings() {
  const d = await api('/api/settings');
  $('#sec-mode').value = d.settings.securityMode;
  $('#sec-whitelist').value = d.settings.ipWhitelist || '';
  $('#settings-kernel').textContent = d.activeVersion || '未安装';
  const p = d.params || {};
  $('#settings-param-grid').innerHTML = Object.keys(PARAM_LABELS).map(k =>
    `<label><span>${esc(PARAM_LABELS[k])}</span>${k === 'customProxies'
      ? `<textarea data-k="${k}" rows="2">${esc(p[k] || '')}</textarea>`
      : `<input data-k="${k}" value="${esc(p[k] ?? '')}">`}</label>`).join('');
  $('#save-security').onclick = async () => {
    const r = await post('/api/settings', {securityMode: $('#sec-mode').value, ipWhitelist: $('#sec-whitelist').value});
    if (r.success) $('#top-status').textContent = '安全设置已保存';
    else alert('保存失败：' + (r.error || ''));
  };
  $('#save-settings-params').onclick = async () => {
    if (!d.activeVersion) { alert('请先安装内核版本'); return; }
    const patch = {};
    document.querySelectorAll('#settings-param-grid [data-k]').forEach(el => { patch[el.dataset.k] = el.value; });
    const r = await post('/api/kernels/' + encodeURIComponent(d.activeVersion) + '/params', patch);
    if (r.success) $('#top-status').textContent = '参数已保存，下一次请求生效';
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
  document.querySelectorAll('#log-tabs button').forEach((b) => { b.onclick = () => setLogType(b.dataset.t); });
  $('#log-apply').onclick = () => renderLogs();
  $('#log-q').onkeydown = (e) => { if (e.key === 'Enter') renderLogs(); };
  $('#log-result').onchange = () => renderLogs();
  $('#log-download').onclick = () => { window.location.href = '/api/logs/download?type=' + logType; };
  $('#log-clear').onclick = async () => {
    if (!confirm('确定清空当前这一类日志？此操作不可恢复。')) return;
    await api('/api/logs?type=' + logType, {method:'DELETE'});
    renderLogs();
  };
  $('#log-live').onchange = () => {
    if (!$('#log-live').checked) { stopLive(); return; }
    stopLive(); $('#log-live').checked = true;
    liveSource = new EventSource('/api/logs/stream?type=' + logType);
    liveSource.onmessage = (ev) => {
      let d; try { d = JSON.parse(ev.data); } catch (e) { return; }
      const box = $('#log-body');
      (d.lines || []).forEach((l) => { const h = logLineHtml(l); if (h) box.insertAdjacentHTML('beforeend', h); });
      while (box.childElementCount > 500) box.removeChild(box.firstElementChild);
      box.scrollTop = box.scrollHeight;
    };
    liveSource.onerror = () => { $('#log-meta').textContent = '实时连接中断，浏览器会自动重连…'; };
  };
  try { const s = await api('/api/status'); showApp(); loadOverview(); }
  catch (e) { showLogin(); }
  setInterval(() => { if (!$('#app').hidden && !$('#view-overview').hidden) loadOverview(); }, 30000);
}
init();
