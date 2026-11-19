const test = require('node:test');
const assert = require('node:assert/strict');
const React = require('react');
const { create, act } = require('react-test-renderer');
const compile = require('./test-module.cjs');
const { nextWorkflowStep } = compile('lib/workflow/next-step.ts');
global.IS_REACT_ACT_ENVIRONMENT = true;

test('workflow guidance progresses from configuration to run, publish and workbench', () => {
  const guided = flags => nextWorkflowStep({ saved: true, canTest: true, canPublish: true, ...flags }).action;
  assert.equal(guided({ newEmptyWorkflow: true, saved: false }), 'configure');
  assert.equal(guided({ nodeDraftDirty: true, migrationNeedsAdapter: true }), 'configure');
  assert.equal(guided({ migration: true, dirty: true }), 'save');
  assert.equal(guided({ migration: true }), 'migration');
  assert.equal(guided({ dirty: true, tested: true }), 'save');
  assert.equal(guided({}), 'test');
  assert.equal(guided({ running: true }), 'results');
  assert.equal(guided({ runFailed: true }), 'results');
  assert.equal(guided({ tested: true }), 'publish');
  assert.equal(guided({ publishedCurrent: true }), 'workbench');
  assert.equal(guided({ readOnly: true, tested: true }), 'none');
});

const noOpEvents = { addEventListener() {}, removeEventListener() {} };
const native = tag => ({ children, ...props }) => React.createElement(tag, props, children);
const Modal = ({ children, footer }) => React.createElement('form', {}, children, footer);
const preview = {
  token: 'preview', inputHash: 'source', name: 'SOC text', nodes: [], nodeCount: 22, edgeCount: 26,
  canCreate: false, canSaveMigration: true, diagnostics: [],
  bindings: [{ key: 'model', label: 'Model', required: true, choices: [{ id: 'selected', label: 'DeepSeek' }] }],
};

async function importView({ rejected = false, leave = true } = {}) {
  const calls = [];
  const Import = compile('components/workflow-file-import.tsx', {
    antd: { Alert: native('aside'), Button: native('button'), Input: native('input'), Modal, Spin: native('span') },
    './shared': { ErrorBanner: ({ error }) => error ? React.createElement('p', {}, error) : null },
    './workflow-file-panels': {
      WorkflowFileBindings: props => React.createElement('bindings', props),
      WorkflowFileReport: () => null, WorkflowFileSummary: () => null,
    },
    '@/lib/api': { currentIdentityEpoch: () => 0 },
  }, { window: noOpEvents });
  let tree;
  await act(async () => { tree = create(React.createElement(Import.default, {
    open: true,
    onPreview: async file => { calls.push(['preview', file.name]); return preview; },
    onCheck: async (_, bindings) => { calls.push(['check', bindings]); return { ...preview, token: 'verified', canCreate: !rejected }; },
    beforeCreate: async () => { calls.push(['leave']); return leave; },
    onCreate: async (verified, bindings) => { calls.push(['create', verified.token, bindings]); return { id: 'imported' }; },
    onCreated: async workflow => { calls.push(['open', workflow.id]); },
    onClose: () => {},
  })); });
  const button = label => tree.root.findAllByType('button').find(item => item.props.children === label);
  async function pick() {
    await act(async () => { tree.root.findByType('input').props.onChange({ target: { files: [{ name: 'SOC.json', size: 128 }] } }); });
    assert.equal(button('导入工作流').props.disabled, true);
    await act(async () => { tree.root.findByType('bindings').props.onChange({ model: 'selected' }); });
    await act(async () => { button('导入工作流').props.onClick(); });
  }
  return { tree, calls, pick };
}

test('selecting a file previews it and one import action checks the resource and opens the saved draft', async () => {
  const view = await importView();
  try {
    await view.pick();
    assert.deepEqual(view.calls.map(call => call[0]), ['preview', 'check', 'leave', 'create', 'open']);
    assert.deepEqual(view.calls[3], ['create', 'verified', { model: 'selected' }]);
  } finally { await act(async () => view.tree.unmount()); }
});

test('an unavailable binding or declined unsaved-work warning prevents creation', async () => {
  for (const options of [{ rejected: true }, { leave: false }]) {
    const view = await importView(options);
    try {
      await view.pick();
      assert(view.calls.some(call => call[0] === 'check'));
      assert(!view.calls.some(call => call[0] === 'create'));
    } finally { await act(async () => view.tree.unmount()); }
  }
});
