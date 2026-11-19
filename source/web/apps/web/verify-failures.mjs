import assert from 'node:assert/strict';
import { readFile, writeFile } from 'node:fs/promises';
const base = process.env.FRONTEND_URL || 'http://127.0.0.1:3000';
const checks = [];
const get = async p => (await fetch(`${base}/api/v1${p}`)).json();
const post = async (p, b) => fetch(`${base}/api/v1${p}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(b) });
const invalidFile = new FormData(); invalidFile.append('file', new Blob([await readFile('../../samples/synthetic-invalid-cells.xlsx')]), 'frontend-invalid-cells.xlsx');
const preview = await (await fetch(`${base}/api/v1/imports/preview`, { method: 'POST', body: invalidFile })).json();
assert.equal(preview.status, 'invalid'); assert.ok(preview.errors.length > 0); assert.ok(preview.errors.every(e => e.row && e.cell));
const rejected = await post(`/imports/${preview.id}/commit`, {}); assert.equal(rejected.status, 422);
checks.push({ name: '错误 XLSX 逐行逐单元格定位且禁止发布', batch_id: preview.id, error_count: preview.errors.length });
const plugins = (await get('/plugins')).items;
let binding;
for (const p of plugins) {
  const versions = (await get(`/plugins/${p.id}/versions`)).items;
  const v = versions.find(v => v.tools.some(t => t.input_schema?.properties?.scenario));
  if (!v) continue;
  const tool = v.tools.find(t => t.input_schema?.properties?.scenario);
  const currentSource = JSON.parse(await readFile('../../.runtime/processes.json', 'utf8')).sample_url;
  const connection = (await get('/connections')).items.find(c => c.base_url === currentSource);
  if (connection) { binding = { plugin_version_id: v.id, tool_id: tool.id, connection_id: connection.id }; break; }
}
assert.ok(binding, '需要已有允许scenario的合成测试插件和当前源连接');
const types = ['start', 'plugin', 'calculate', 'chart', 'report', 'end'];
const body = { prompt: '合成错误验证', query: { entity: 'SYNTHETIC-DEMO', periods: ['2024', '2025'] }, workflow: { name: '前端联调合成 HTTP 错误', mode: 'demo', version: '1.0.0', nodes: types.map(type => ({ id: type, type, config: type === 'plugin' ? { binding, arguments: { scenario: 'http_error' } } : {} })), edges: types.slice(0, -1).map((source, i) => ({ source, target: types[i + 1] })) } };
const response = await post('/runs', body); assert.equal(response.status, 202); let run = await response.json();
for (let i = 0; i < 80 && ['queued', 'running'].includes(run.status); i++) { await new Promise(r => setTimeout(r, 250)); run = await get(`/runs/${run.id}`); }
assert.equal(run.status, 'failed'); assert.ok(run.error?.code); assert.equal(run.dataset_id, null); assert.equal(run.artifact_ids.length, 0);
const events = await get(`/runs/${run.id}/events`); assert.ok(events.items.some(e => e.type === 'node.failed'));
checks.push({ name: '真实 HTTP 503 导致本次运行失败，无旧数据或伪报告', run_id: run.id, error: run.error });
await writeFile('.runtime/api-negative-verification.json', JSON.stringify({ status: 'passed', checked_at: new Date().toISOString(), checks }, null, 2));
for (const c of checks) console.log(`PASS ${c.name}`);
