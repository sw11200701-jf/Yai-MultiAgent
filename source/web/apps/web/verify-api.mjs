// Local integration smoke using the same Next proxy and JSON payloads as the UI.
// Does not control a browser; synthetic resources are clearly named and retained.
import assert from 'node:assert/strict';
import { mkdir, writeFile, readFile } from 'node:fs/promises';
const base = process.env.FRONTEND_URL || 'http://127.0.0.1:3000';
const sourceUrl = process.env.SAMPLE_API_URL || JSON.parse(await readFile('../../.runtime/processes.json', 'utf8')).sample_url;
const prefix = `前端联调合成样例 ${new Date().toISOString()}`;
const evidence = { frontend: base, started_at: new Date().toISOString(), checks: [] };
const check = (name, data = {}) => { evidence.checks.push({ name, ...data }); console.log(`PASS ${name}`); };
async function api(path, body, method = 'POST') {
  const r = await fetch(`${base}/api/v1${path}`, body === undefined ? {} : { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const json = await r.json(); if (!r.ok) throw new Error(`${path}: ${r.status} ${JSON.stringify(json)}`); return json;
}
async function completedRun(body) {
  const initial = await api('/runs', body); let run = initial;
  for (let attempt = 0; attempt < 80; attempt++) {
    if (!['queued', 'running'].includes(run.status)) break;
    await new Promise(r => setTimeout(r, 250)); run = await api(`/runs/${run.id}`);
  }
  assert.equal(run.status, 'succeeded', JSON.stringify(run.error));
  const dataset = await api(`/datasets/${run.dataset_id}`);
  assert.equal(dataset.rows.find(r => r.metric_code === 'revenue_yoy')['2025'], '0.2');
  assert.equal(dataset.rows.find(r => r.metric_code === 'net_profit_yoy')['2025'], '0.5');
  assert.equal(run.chart_spec.dataset_id, dataset.id);
  const events = await api(`/runs/${run.id}/events`); assert.equal(events.items.filter(e => e.type === 'node.completed').length, 6);
  const artifacts = await api(`/runs/${run.id}/artifacts`);
  for (const type of ['docx', 'xlsx']) {
    const a = artifacts.items.find(a => a.type === type); assert.ok(a); assert.equal(a.dataset_id, dataset.id); assert.ok(!a.path);
    const r = await fetch(`${base}/api/v1/artifacts/${a.id}/download`); assert.equal(r.status, 200);
    const bytes = new Uint8Array(await r.arrayBuffer()); assert.equal(bytes[0], 0x50); assert.equal(bytes[1], 0x4b);
  }
  check('六节点运行、20%/50%、同一数据集图表和真实 DOCX/XLSX 下载', { run_id: run.id, dataset_id: dataset.id, snapshot_id: dataset.snapshot_id, event_count: events.items.length });
}
try {
  const cap = await api('/capabilities'); assert.ok(cap.modules.includes('agents')); check('Next 同源代理及全部核心模块可用');
  const schema = { type: 'object', properties: { entity: { type: 'string' }, periods: { type: 'array', items: { type: 'string' } } }, required: ['entity', 'periods'], additionalProperties: false };
  const plugin = await api('/plugins', { name: prefix, description: '真实前端代理联调；合成数据', endpoints: [{ id: 'annual_finance', name: '年度财务查询', method: 'GET', path: '/financials', read_only: true, input_schema: schema, output_schema: { type: 'object' } }], tools: [{ id: 'query_annual_finance', name: '查询年度财务指标', description: '查询合成主体2024/2025年财务', endpoint_id: 'annual_finance' }] });

  const connection = await api('/connections', { name: `${prefix} · 只读连接`, base_url: sourceUrl, auth_type: 'none', api_key_header: 'X-API-Key' });
  const draft = await api(`/plugins/${plugin.id}/test`, { endpoint_id: 'annual_finance', connection_id: connection.id, arguments: { entity: 'SYNTHETIC-DEMO', periods: ['2024', '2025'] } });
  assert.equal(draft.draft, true); assert.equal(draft.facts.length, 10);
  assert.equal((await api(`/plugins/${plugin.id}/versions`)).items.length, 0); check('发布前草稿真实测试，未创建版本');
  const version = await api(`/plugins/${plugin.id}/publish`, {});
  assert.ok(!connection.secret && !connection.secret_ref); check('新建插件、发布 v1 和掩码连接', { plugin_id: plugin.id, version_id: version.id, connection_id: connection.id });
  const binding = { plugin_version_id: version.id, tool_id: 'query_annual_finance', connection_id: connection.id };
  const query = { entity: 'SYNTHETIC-DEMO', periods: ['2024', '2025'], metric_codes: ['revenue', 'net_profit', 'operating_cash_flow', 'total_assets', 'total_liabilities'], currency: 'CNY', unit: 'yuan', scope: 'consolidated' };
  const test = await api('/tools/test', { binding, arguments: { entity: query.entity, periods: query.periods } }); assert.equal(test.facts.length, 10); check('插件工具真实 HTTP 测试返回十条事实');
  const agent = await api('/agents', { name: `${prefix} · 年度助手`, description: '合成年度对比', planner_mode: 'demo', bindings: [binding] });
  const second = await api('/agents', { name: `${prefix} · 复用助手`, description: '复用同一插件v1', planner_mode: 'demo', bindings: [binding] });
  const v2 = await api(`/plugins/${plugin.id}/publish`, {}); assert.equal(v2.version, 2);
  const preserved = await api(`/agents/${agent.id}`); assert.equal(preserved.bindings[0].plugin_version_id, version.id);
  const refs = await api(`/plugins/${plugin.id}/references`); assert.ok(refs.items.some(r => r.id === second.id)); check('两个智能体复用；发布 v2 后 v1 绑定保持', { agent_id: agent.id, second_agent_id: second.id });
  const types = ['start', 'plugin', 'calculate', 'chart', 'report', 'end'];
  const workflow = { name: `${prefix} · 六节点流程`, mode: 'demo', version: '1.0.0', nodes: types.map(type => ({ id: type, type, config: type === 'plugin' ? { binding, arguments: {} } : {} })), edges: types.slice(0, -1).map((source, i) => ({ source, target: types[i + 1] })) };
  assert.equal((await api('/workflows/validate', workflow)).valid, true);
  const saved = await api('/workflows', workflow); assert.equal((await api(`/workflows/${saved.id}`)).nodes.length, 6); check('六节点服务端校验、保存及重新读取', { workflow_id: saved.id });
  await completedRun({ agent_id: agent.id, query, prompt: '比较2024和2025年营业收入和净利润，生成报告' });
  await completedRun({ workflow_id: saved.id, query, prompt: '比较两年营业收入和净利润，生成报告' });
  const invalid = { ...workflow, edges: workflow.edges.slice(1) };
  const rejected = await fetch(`${base}/api/v1/workflows/validate`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(invalid) }); assert.equal(rejected.status, 422); check('断开流程被明确拒绝');
  const template = await fetch(`${base}/api/v1/imports/template`); assert.equal(template.status, 200); assert.ok((await template.arrayBuffer()).byteLength > 1000); check('真实 XLSX 标准模板下载');
  if (process.env.SMOKE_XLSX) {
    const data = new FormData(); data.append('file', new Blob([await readFile(process.env.SMOKE_XLSX)]), 'frontend-synthetic.xlsx');
    const previewResponse = await fetch(`${base}/api/v1/imports/preview`, { method: 'POST', body: data }); assert.equal(previewResponse.status, 200);
    const preview = await previewResponse.json(); assert.equal(preview.error_count, 0);
    const committed = await api(`/imports/${preview.id}/commit`, {}); assert.equal(committed.status, 'committed'); check('Excel 上传、真实校验和批次发布', { batch_id: preview.id });
    const excelTypes = ['start', 'query', 'calculate', 'chart', 'report', 'end'];
    await completedRun({ query: { ...query, batch_id: preview.id }, prompt: '比较两年营业收入和净利润，生成报告', workflow: { name: 'Excel合成样例分析', version: '1.0.0', mode: 'demo', nodes: excelTypes.map(type => ({ id: type, type, config: {} })), edges: excelTypes.slice(0, -1).map((source, i) => ({ source, target: excelTypes[i + 1] })) } });
  }
  evidence.status = 'passed';
} catch (e) { evidence.status = 'failed'; evidence.error = e.message; console.error(e); process.exitCode = 1; }
finally { evidence.finished_at = new Date().toISOString(); await mkdir('.runtime', { recursive: true }); await writeFile('.runtime/api-verification.json', JSON.stringify(evidence, null, 2)); }
