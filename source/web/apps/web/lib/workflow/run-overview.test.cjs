const assert = require('node:assert/strict');
const test = require('node:test');
const path = require('node:path');
const compile = require('./test-module.cjs');

const runEvents = compile(path.join(__dirname, 'run-events.ts'));
const { runOverview } = compile(path.join(__dirname, 'run-overview.ts'), { './run-events': runEvents });
const event = (sequence, node_id, type, data) => ({ sequence, node_id, type, data, run_id: 'run' });

test('collapses a long history to one row per workflow node and surfaces a failure after the first 100 events', () => {
  const nodes = Array.from({ length: 55 }, (_, index) => ({ id: `node-${index}`, label: `审核 ${index}` }));
  const events = nodes.flatMap(({ id }, index) => [
    event(index * 2 + 1, id, 'node.started'),
    event(index * 2 + 2, id, index === 54 ? 'node.failed' : 'node.completed'),
  ]);
  const overview = runOverview([...events.reverse(), events[0], { ...event(111, 'private', 'node.failed'), run_id: 'other' }], nodes, 'run', true);
  assert.equal(overview.groups.length, 55);
  assert.equal(overview.counts.succeeded, 54);
  assert.equal(overview.attention[0].name, '审核 54');
  assert.equal(overview.attention[0].latest.event.sequence, 110);
});

test('keeps loop children and semantic batches together and retains failures inside the group', () => {
  const overview = runOverview([
    event(1, 'batch[0].extract', 'node.completed'),
    event(2, 'batch[1].extract', 'node.failed'),
    event(3, 'batch', 'node.completed'),
    event(4, 'semantic:job:model:plan:part_0', 'execution.step_started'),
    event(5, 'semantic:job:model:plan:part_0', 'execution.step_completed'),
    event(6, 'semantic:job:model:plan:part_1', 'execution.step_started'),
    event(7, 'semantic:job:model:plan:part_1', 'execution.step_completed'),
  ], [{ id: 'batch', label: '批处理' }], 'run', true);
  assert.deepEqual(Array.from(overview.groups, ({ name, count, status }) => [name, count, status]), [
    ['批处理', 3, 'failed'], ['规划与补读', 2, 'succeeded'],
  ]);
  assert.equal(overview.attention[0].latest.event.sequence, 2);
});

test('shows pending approval and skips inactive branches without labeling a terminated node as running', () => {
  const events = [event(1, 'branch', 'node.skipped'), event(2, 'review', 'approval.requested')];
  assert.equal(runOverview(events, [], 'run', false).attention[0].status, 'waiting_approval');
  assert.equal(runOverview(events, [], 'run', true).counts.unfinished, 1);
  assert.equal(runOverview(events, [], 'run', true).counts.skipped, 1);
});
