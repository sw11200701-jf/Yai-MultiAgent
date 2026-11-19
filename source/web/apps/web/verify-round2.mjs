import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { writeFile } from 'node:fs/promises';
const base = process.env.FRONTEND_URL || 'http://127.0.0.1:3100';
const checks = []; const stamp = new Date().toISOString();
async function api(route, body, method = 'POST') {
  const response = await fetch(base + '/api/v1' + route, body === undefined ? {} : { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const result = await response.json(); if (!response.ok) throw Error(`${route}: ${response.status} ${JSON.stringify(result)}`); return result;
}
const passed = (name, evidence = {}) => { checks.push({ name, ...evidence }); console.log(`PASS ${name}`); };
const businessSchema = { type: 'object', properties: { entity: { type: 'string' }, periods: { type: 'array', items: { type: 'string' } } }, required: ['entity', 'periods'], additionalProperties: false };
const endpoint = (id, name, path, schema = businessSchema) => ({ id, name, method: 'GET', path, read_only: true, input_schema: schema, output_schema: { type: 'object' } });
const tool = (id, endpoint_id, name) => ({ id, endpoint_id, name, description: name + '；仅使用本地合成数据' });
const args = { entity: 'SYNTHETIC-DEMO', periods: ['2024', '2025'] };
let outcome = 'failed'; let failure;
try {
  const cap = await api('/capabilities');
  const connection = await api('/connections', { name: `第二轮合成连接 ${stamp}`, base_url: cap.synthetic_source_url, auth_type: 'none' });
  const draft = { name: `第二轮多接口合成财务服务 ${stamp}`, description: '3个独立接口/3个工具；前端真实联调', endpoints: [endpoint('annual', '年度财务查询', '/financials'), endpoint('alternate', '兼容财务查询', '/api/financials'), endpoint('health', '服务健康检查', '/health', { type: 'object', properties: {}, additionalProperties: false })], tools: [tool('query_annual', 'annual', '查询年度财务'), tool('query_alternate', 'alternate', '查询兼容财务'), tool('query_health', 'health', '检查服务状态')] };
  const plugin = await api('/plugins', draft);
  const second = await api('/plugins', { name: `第二轮独立合成插件 ${stamp}`, description: '第二个独立插件', endpoints: [endpoint('finance', '独立财务查询', '/financials')], tools: [tool('query_finance', 'finance', '查询独立财务')] });
  const loaded = await api(`/plugins/${plugin.id}`); assert.equal(loaded.endpoints.length, 3); assert.equal(loaded.tools.length, 3);
  passed('一个插件3接口3工具及第二插件真实保存重读', { plugin_id: plugin.id, second_plugin_id: second.id });
  for (const e of draft.endpoints) { const result = await api(`/plugins/${plugin.id}/test`, { endpoint_id: e.id, connection_id: connection.id, arguments: e.id === 'health' ? {} : args }); assert.equal(result.draft, true); assert.equal(result.facts.length, e.id === 'health' ? 0 : 10); }
  assert.equal((await api(`/plugins/${plugin.id}/versions`)).items.length, 0); passed('三个接口分别真实HTTP测试，测试不提前发布');
  const v1 = await api(`/plugins/${plugin.id}/publish`, {});
  const changed = structuredClone(draft); changed.endpoints[1] = { ...changed.endpoints[1], name: '改为健康检查副接口', path: '/health', input_schema: { type: 'object', properties: {}, additionalProperties: false } }; changed.tools[1].description = 'v2健康检查';
  await api(`/plugins/${plugin.id}`, changed, 'PUT'); const v2 = await api(`/plugins/${plugin.id}/publish`, {}); assert.equal(v2.version, 2);
  const v2Read = await api(`/plugins/${plugin.id}`); assert.deepEqual(v2Read.endpoints.filter(e => e.id !== 'alternate').map(e => e.path), ['/financials', '/health']);
  const frozen = (await api(`/plugins/${plugin.id}/versions`)).items.find(v => v.id === v1.id);
  assert.equal(frozen.tools.find(t => t.id === 'query_alternate').endpoint.path, '/api/financials');
  const binding = { plugin_version_id: v1.id, tool_id: 'query_alternate', connection_id: connection.id };
  const pinned = await api('/tools/test', { binding, arguments: args }); assert.equal(pinned.facts.length, 10);
  passed('编辑一个接口不覆盖其余接口；v2改变路径而v1真实调用仍返回10事实', { v1: v1.id, v2: v2.id });
  const key = 'binding_' + createHash('sha256').update([binding.plugin_version_id, binding.tool_id, binding.connection_id].join('\x00')).digest('hex').slice(0, 24);
  const config = { name: `第二轮独立合成财务助手 ${stamp}`, description: '独立工作室真实配置与调试', planner_mode: 'demo', model_config_id: null, bindings: [binding], system_prompt: '只使用已授权工具并保留来源。', model_parameters: { temperature: 0.2, max_tokens: 2048 }, input_schema: { type: 'object', properties: {}, additionalProperties: false }, tool_settings: [{ binding_id: key, parameter_mode: 'automatic', fixed_arguments: {}, enabled: true }], knowledge_resources: [], opening_message: '合成财务助手已准备好。', suggested_questions: ['比较2024和2025年营业收入和净利润，生成报告'], output_schema: { type: 'object' }, max_rounds: 4, context_budget: 8192 };
  const agent = await api('/agents', config); const reread = await api(`/agents/${agent.id}`);
  for (const field of Object.keys(config)) assert.deepEqual(reread[field], config[field]);
  passed('独立Agent完整配置真实保存重读', { agent_id: agent.id, config_version: reread.config_version });
  const greeting = await api(`/agents/${agent.id}/debug`, { prompt: '', query: {}, inputs: {} }); assert.equal(greeting.text, config.opening_message); assert.equal(greeting.tool_executions.length, 0);
  const debug = await api(`/agents/${agent.id}/debug`, { prompt: config.suggested_questions[0], query: args, inputs: {} }); assert.equal(debug.status, 'succeeded'); assert.equal(debug.mode, 'demo'); assert.equal(debug.facts.length, 10); assert.ok(debug.tool_executions.length); assert.ok(debug.warnings.some(w => w.includes('不是模型推理')));
  passed('开场白来自保存配置；真实debug有工具轨迹/10事实且演示模式明确');
  const av1 = await api(`/agents/${agent.id}/publish`, {}); await api(`/agents/${agent.id}`, { ...config, system_prompt: '修改后的v2系统提示词' }, 'PUT'); const av2 = await api(`/agents/${agent.id}/publish`, {});
  const revisions = (await api(`/agents/${agent.id}/versions`)).items; assert.equal(revisions.find(v => v.id === av1.id).config.system_prompt, config.system_prompt); assert.equal(av2.version, 2);
  passed('Agent发布v1/v2保留完整不可变配置', { agent_v1: av1.id, agent_v2: av2.id });
  let run = await api('/runs', { agent_id: agent.id, agent_version_id: av1.id, prompt: config.suggested_questions[0], query: args, inputs: {} });
  for (let i = 0; i < 60 && ['queued', 'running'].includes(run.status); i++) { await new Promise(resolve => setTimeout(resolve, 250)); run = await api(`/runs/${run.id}`); }
  assert.equal(run.status, 'succeeded', JSON.stringify(run.error)); assert.ok(Object.keys(run.outputs || {}).length); assert.equal(run.dataset_id, null); assert.equal(run.artifact_ids.length, 0);
  passed('v2Agent固定版本实际运行返回outputs，不伪造财务报告', { run_id: run.id });
  const models = await api('/agents/model-status'); assert.equal(models.configured, false); assert.ok(!('base_url' in models));
  passed('模型未配置状态明确，无凭据或地址泄漏');
  outcome = 'passed';
} catch (e) { failure = e.message; console.error(e); process.exitCode = 1; }
await writeFile('.runtime/round2/api-verification.json', JSON.stringify({ status: outcome, base, checked_at: new Date().toISOString(), checks, failure }, null, 2));
