// 针对 run_checkin.mjs 修复的回归测试（实体包裹/双层解码/verifyBody 竞态）
// 直接从源文件抽取真实函数定义在 vm 中运行，避免 playwright 依赖。
const fs = require('fs');
const vm = require('vm');
const path = require('path');

const src = fs.readFileSync(path.join(__dirname, 'run_checkin.mjs'), 'utf8');

let failed = 0;
function check(name, cond) {
  console.log((cond ? 'PASS' : 'FAIL') + ' ' + name);
  if (!cond) failed++;
}
function evalLine(expr, ctxVars) {
  const ctx = Object.assign({ decodeURIComponent, JSON }, ctxVars || {});
  vm.createContext(ctx);
  vm.runInContext(expr, ctx);
  return ctx;
}

// --- 1. safeDecode: 畸形 % 序列不能抛异常 ---
const safeDecodeLine = src.split('\n').find(l => l.includes('const safeDecode ='));
check('safeDecode 定义存在', !!safeDecodeLine);
if (safeDecodeLine) {
  const ctx = evalLine(safeDecodeLine + '\nglobalThis.fn = safeDecode;');
  check('safeDecode 正常解码', ctx.fn('%E4%B8%AD') === '中');
  check('safeDecode 畸形输入不抛', ctx.fn('%zz') === '%zz');
  check('safeDecode 普通串原样', ctx.fn('abc') === 'abc');
}

// --- 2. cu 必须从 data 或 entity 取 url ---
const cuLine = src.split('\n').find(l => l.includes('const cu = j &&'));
check('cu 取值逻辑存在', !!cuLine);
if (cuLine) {
  const c1 = evalLine(cuLine + '\nglobalThis.cu = cu;', { j: { entity: { url: 'https://x/entity' } } });
  check('entity 包裹能被识别', c1.cu === 'https://x/entity');
  const c2 = evalLine(cuLine + '\nglobalThis.cu = cu;', { j: { data: { url: 'https://x/data' } } });
  check('data 包裹能被识别', c2.cu === 'https://x/data');
  const c3 = evalLine(cuLine + '\nglobalThis.cu = cu;', { j: {} });
  check('无 url 时为 falsy', !c3.cu);
}

// --- 3. recordVerify: 只有 committed 后成功响应才写入 verifyBody ---
const lines = src.split('\n');
const rvIdx = lines.findIndex(l => l.includes('const recordVerify ='));
const rvMatch = rvIdx >= 0 ? lines.slice(rvIdx, rvIdx + 8).join('\n') : null;
check('recordVerify 定义存在', !!rvMatch);
if (rvMatch) {
  const ctx = { JSON };
  vm.createContext(ctx);
  const code = 'let committed = false; let lastVerifyBody = ""; let verifyBody = "";\n' +
               rvMatch + '\n' +
               'globalThis.rv = recordVerify;' +
               'globalThis.setCommitted = (v) => { committed = v; };' +
               'globalThis.getState = () => ({verifyBody, lastVerifyBody});';
  vm.runInContext(code, ctx);
  const ok = JSON.stringify({ code: 0, data: { result: 'pass', token: 't' } });
  const fail = JSON.stringify({ code: 1, message: 'fail' });
  ctx.rv(fail);
  check('commit 前失败响应不污染 verifyBody', ctx.getState().verifyBody === '');
  ctx.setCommitted(true);
  ctx.rv(fail);
  check('commit 后失败响应不写入 verifyBody', ctx.getState().verifyBody === '');
  ctx.rv(ok);
  check('commit 后成功响应写入 verifyBody', ctx.getState().verifyBody === ok);
  check('lastVerifyBody 记录最新诊断', ctx.getState().lastVerifyBody === ok);
}

console.log('TOTAL checks, FAILED ' + failed);
process.exit(failed ? 1 : 0);
