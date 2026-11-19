// Actual local API evidence only. Run after engineering declares runtime-v2 ready.
import fs from 'node:fs/promises';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { createRequire } from 'node:module';
import { createHash } from 'node:crypto';
const require = createRequire(import.meta.url);
const ts = require('typescript');
const adapterModule = { exports: {} };
vm.runInNewContext(ts.transpileModule(await fs.readFile(new URL('./adapter.ts', import.meta.url), 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText, adapterModule);
const base = process.env.WORKFLOW_API || 'http://127.0.0.1:8000/api/v1';
const evidence = { date: new Date().toISOString(), base, checks: [], resources: {} };
async function api(path, body, method = 'POST') {
  const response = await fetch(base + path, body === undefined ? {} : { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const value = await response.json(); if (!response.ok) throw new Error(`${response.status}: ${JSON.stringify(value)}`); return value;
}
const check = (name, details) => evidence.checks.push({ name, passed: true, details });
async function finish(body) {
  const created = await api('/runs', body); evidence.resources.last_run = created.id;
  const stop = Date.now() + 20000; let current = created;
  while (['queued', 'running'].includes(current.status) && Date.now() < stop) { await new Promise(r => setTimeout(r, 150)); current = await api(`/runs/${created.id}`); }
  return { run: current, events: (await api(`/runs/${created.id}/events`)).items };
}
try {
  const registry = await api('/workflows/node-registry'); assert.equal(registry.version, '2.0.0');
  for (const kind of ['code', 'trigger', 'human_approval']) assert.equal(registry.items.find(n => n.type === kind).status, 'unavailable');
  check('live registry and unavailable safety states', registry.items.map(n => ({ type: n.type, status: n.status })));
  const flow = { name: `07画布联调 · 分支布局保留 ${new Date().toISOString()}`, version: '1.0.0', schemaVersion: '2.0', mode: 'demo', ui: { viewport: { x: 14, y: 22, zoom: .8 }, evidence_owner: '07' }, input_schema: { type: 'object', properties: { approved: { type: 'boolean' } }, required: ['approved'] }, nodes: [
    { id: 'start', type: 'start', config: {}, ui: { position: { x: 42, y: 91 } } },
    { id: 'decision', type: 'if_else', config: { operator: 'eq' }, inputs: { left: { $ref: 'inputs.approved' }, right: true }, ui: { position: { x: 310, y: 91 }, label: '是否通过' } },
    { id: 'yes', type: 'template', config: { template: '已通过 {{ value }}' }, inputs: { value: '合成测试' } },
    { id: 'no', type: 'template', config: { template: '未通过' } },
    { id: 'merge', type: 'aggregate', config: { strategy: 'first_non_null', join: 'any' }, inputs: { values: [{ $ref: 'nodes.yes.text', optional: true }, { $ref: 'nodes.no.text', optional: true }] } },
    { id: 'answer', type: 'answer', config: {}, inputs: { text: { $ref: 'nodes.merge.value' } } },
  ], edges: [{ source: 'start', target: 'decision' }, { source: 'decision', source_port: 'true', target: 'yes' }, { source: 'decision', source_port: 'false', target: 'no' }, { source: 'yes', target: 'merge' }, { source: 'no', target: 'merge' }, { source: 'merge', target: 'answer' }] };
  await api('/workflows/validate', flow); const saved = await api('/workflows', flow); evidence.resources.workflow = saved.id;
  const reload = await api(`/workflows/${saved.id}`); assert.deepEqual(reload.nodes[1].ui, flow.nodes[1].ui); assert.deepEqual(reload.ui, flow.ui); assert.deepEqual(reload.nodes[4].inputs, flow.nodes[4].inputs);
  reload.nodes[0].ui.position = { x: 177, y: 255 }; await api(`/workflows/${saved.id}`, reload, 'PUT');
  assert.deepEqual((await api(`/workflows/${saved.id}`)).nodes[0].ui.position, { x: 177, y: 255 });
  check('save/GET/PUT retain layout, viewport, config and explicit variable references', saved.id);
  for (const approved of [true, false]) {
    const { run, events } = await finish({ workflow_id: saved.id, inputs: { approved } }); assert.equal(run.status, 'succeeded', JSON.stringify(run.error));
    const skipped = approved ? 'no' : 'yes'; assert(events.some(e => e.node_id === skipped && (e.status === 'skipped' || e.type === 'node.skipped')));
    assert(run.outputs && JSON.stringify(run.outputs).includes(approved ? '已通过' : '未通过'));
    check(`IF=${approved} real output and inactive branch skipped`, { run_id: run.id, outputs: run.outputs, events: events.map(e => ({ sequence: e.sequence, type: e.type, node_id: e.node_id, status: e.status })) });
  }
  const broken = structuredClone(flow); broken.nodes[5].inputs.text = { $ref: 'nodes.absent.text' };
  await assert.rejects(() => api('/workflows/validate', broken), /422|INVALID_WORKFLOW/); check('invalid variable reference rejected by real server');
  await assert.rejects(() => api('/runs', { workflow_id: saved.id, inputs: {} }), /422|VARIABLE_TYPE_MISMATCH/); check('missing required run input is rejected before scheduling');
  const failFlow = structuredClone(flow); failFlow.input_schema.required = [];
  const failed = await finish({ workflow: failFlow, inputs: {} }); assert.equal(failed.run.status, 'failed'); assert(!failed.run.dataset_id); assert.equal(failed.run.artifact_ids?.length || 0, 0); assert(failed.events.some(e => e.type === 'node.failed')); check('missing referenced input fails with node.failed and no fabricated financial results', { run_id: failed.run.id, error: failed.run.error });
  const original = (await api('/workflows')).items.find(w => w.schemaVersion !== '2.0' && w.nodes.some(n => n.type === 'plugin') && w.nodes.some(n => n.type === 'report'));
  if (original) {
    const before = JSON.stringify(original); const local = structuredClone(original); local.nodes[0].config.ui_position = { x: 77, y: 123 };
    const converted = JSON.parse(JSON.stringify(adapterModule.exports.convertLegacy(local, registry)));
    await api('/workflows/validate', converted); const copy = await api('/workflows', converted); evidence.resources.converted_copy = copy.id;
    assert.deepEqual(copy.nodes[0].ui.position, { x: 77, y: 123 }); assert.deepEqual(copy.nodes[0].ui.legacy_config.ui_position, { x: 77, y: 123 });
    const execution = await finish({ workflow_id: copy.id }); assert.equal(execution.run.status, 'succeeded', JSON.stringify(execution.run.error)); assert(execution.run.dataset_id);
    const artifacts = (await api(`/runs/${execution.run.id}/artifacts`)).items; assert(artifacts.length >= 3);
    for (const artifact of artifacts) { const response = await fetch(`${base}/artifacts/${artifact.id}/download`); assert.equal(response.status, 200); const bytes = Buffer.from(await response.arrayBuffer()); assert.equal(createHash('sha256').update(bytes).digest('hex'), artifact.sha256); }
    assert.equal(JSON.stringify(await api(`/workflows/${original.id}`)), before);
    check('legacy copy conversion executes real plugin/Decimal/chart/report, preserves original and downloads checksummed artifacts', { original_id: original.id, copy_id: copy.id, run_id: execution.run.id, dataset_id: execution.run.dataset_id, artifacts: artifacts.map(a => ({ type: a.type, sha256: a.sha256 })) });
  }
  evidence.passed = true;
} catch (e) { evidence.passed = false; evidence.error = String(e); process.exitCode = 1; }
await fs.writeFile(new URL('./live-evidence.json', import.meta.url), JSON.stringify(evidence, null, 2));
console.log(JSON.stringify(evidence, null, 2));
