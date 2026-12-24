import assert from 'node:assert/strict';
import test from 'node:test';
import { tableArguments } from '../harness/business-tools.mjs';

const target = { kind: 'table', id: 'test', version_id: 'v1' };
const cond = [{ field: '日期', op: 'lte', value: 20300101 }, { field: '标记', op: 'eq', value: '有效' }];
const filters_json = JSON.stringify(cond);
const sum_field = '金额';
const aggregates = [{ op: 'sum', field: sum_field, name: 'total' }, { op: 'count', name: 'row_count' }];
test('single filtered sum includes its row count, exact fields and version', () => {
  const expected = { ...target, query: { filters: cond, aggregates } };
  for (const values of [{ filters_json }, { query_json: JSON.stringify({ filters: cond }) },
    { filters_json: filters_json.replace('lte', '<=').replace('eq', '=') }]) {
    assert.deepEqual(tableArguments({ ...target, sum_field, ...values }), expected);
  }
  assert.deepEqual(tableArguments({ ...target, sum_field }), { ...target, query: { aggregates } });
});
test('existing aggregate names and table query semantics are retained', () => {
  const query = { group_by: ['机构'], filters: cond, aggregates: [{ op: 'sum', name: '合计', field: sum_field }] };
  assert.deepEqual(tableArguments({ ...target, query_json: JSON.stringify(query) }), { ...target, query });
  assert.deepEqual(tableArguments({ ...target, query_json: JSON.stringify(query).replace('"name"', '"alias"') }), { ...target, query });
  const raw = { aggregates: [{ op: 'sum', field: sum_field }] };
  assert.deepEqual(tableArguments({ ...target, query_json: JSON.stringify(raw) }).query.aggregates, [aggregates[0]]);
});
test('reject conflicting scopes, malformed input and missing query', () => {
  for (const args of [{}, { filters_json }, { query_json: 'null' }, { sum_field, filters_json: 'null' },
    { sum_field, query_json: '{"filters":[]}', filters_json }, { sum_field, query_json: '{"limit":2}' },
    { sum_field, query_json: '{"aggregates":[{"op":"sum","field":"其他"}]}' },
    { sum_field, filters_json: '[null]' }, { sum_field, filters_json: ' '.repeat(6000) }]) {
    assert.throws(() => tableArguments({ ...target, ...args }));
  }
});
