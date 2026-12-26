const test = require('node:test');
const assert = require('node:assert/strict');
const {create, act} = require('react-test-renderer');
const {React, ui, host, text} = require('./ui-harness.cjs');
const load = require('./ts-loader.cjs');

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

async function openMarket({canManage = true, failInstallation = false, installed = false} = {}) {
  const name = 'sample-plugin';
  const writes = [];
  let items = installed ? [{name, version: '1.0.0', enabled: true}] : [];
  let access = {role_ids: [], member_ids: [], roles: [{value: 'review', label: '审核员'}], members: [{value: 'member', label: '成员'}]};
  let reads = 0;
  const entry = {name, title: '示例插件', versions: ['2.0.0', '1.0.0'], installable_versions: ['2.0.0', '1.0.0']};
  const other = {...entry, name: 'git-only', installable_versions: []};
  async function request(url, init = {}) {
    if (url.includes('native-market?')) return {items: [entry, other], page: 1, total: 2, date: '2026-11-26'};
    if (url.endsWith('/native-access?name=sample-plugin')) return access;
    if (!init.method) {
      assert.ok(url.endsWith('/native-installed'));
      reads++;
    } else {
      const body = JSON.parse(init.body);
      const operation = url.split('/').pop();
      writes.push({operation, method: init.method, body});
      if (operation === 'native-access') {
        assert.ok(canManage);
        access = {...access, role_ids: body.role_ids, member_ids: body.member_ids};
        return access;
      }
      if (operation === 'native-install') {
        if (failInstallation) throw Error('下载失败，请重试。');
        items = [{name: body.name, version: body.version, enabled: false}];
      } else if (operation === 'native-enabled') {
        items = items.map(item => ({...item, enabled: body.enabled}));
      } else if (operation === 'native-uninstall') {
        items = [];
      }
    }
    return {items, can_manage: canManage};
  }
  const Component = load('components/dsh-native-market.tsx', {
    antd: {...ui, Card: host('ui-Card'), Col: host('ui-Col'), Row: host('ui-Row')},
    './form-guide':load('components/form-guide.ts',{
      antd:ui,
      './workflow-studio/use-leave-confirmation':load('components/workflow-studio/use-leave-confirmation.ts')
    },{window:new EventTarget()}),
    '@/lib/api': {request},
    '@/lib/errors': load('lib/errors.ts'),
  }).default;
  let renderer;
  await act(async () => { renderer = create(React.createElement(Component)); });
  const root = renderer.root;
  const buttons = label => root.findAllByType('ui-Button').filter(button => text(button.props.children).replace(/\s/g, '') === label);
  return {
    root, writes, buttons, reads: () => reads,
    click: label => act(async () => { buttons(label)[0].props.onClick(); }),
    confirm: () => act(async () => { await root.findByType('ui-Modal').props.onOk(); }),
    close: () => act(() => renderer.unmount()),
  };
}

test('confirmed installation uses the selected version; activation, deactivation and removal update the installed view', async () => {
  const view = await openMarket();
  try {
    assert.equal(view.buttons('安装').length, 1);
    const select = view.root.findByType('ui-Select');
    await act(() => select.props.onChange('1.0.0'));
    await view.click('安装');
    assert.equal(view.writes.length, 0);
    assert.equal(view.root.findByType('ui-Modal').props.okText, '信任并安装');
    await view.confirm();
    await view.click('已安装（1）');
    await view.click('启用');
    assert.equal(view.root.findByType('ui-Modal').props.okText, '信任并启用');
    await view.confirm();
    await view.click('停用');
    await view.click('卸载');
    await view.confirm();
    assert.deepEqual(view.writes, [
      {operation: 'native-install', method: 'POST', body: {name: 'sample-plugin', version: '1.0.0'}},
      {operation: 'native-enabled', method: 'PUT', body: {name: 'sample-plugin', enabled: true}},
      {operation: 'native-enabled', method: 'PUT', body: {name: 'sample-plugin', enabled: false}},
      {operation: 'native-uninstall', method: 'POST', body: {name: 'sample-plugin'}},
    ]);
    assert.equal(view.root.findByType('ui-Empty').props.description, '尚未安装原生插件');
  } finally { await view.close(); }
});

test('browsing with a regular account exposes no installation action', async () => {
  const view = await openMarket({canManage: false, installed: true});
  try {
    assert.equal(view.root.findAllByType('ui-Card').length, 2);
    assert.equal(view.buttons('安装').length, 0);
    assert.equal(view.buttons('调用权限').length, 0);
  } finally { await view.close(); }
});

test('an administrator can grant and revoke role and member access to an installed package', async () => {
  const view = await openMarket({installed: true});
  const select = label => view.root.findAllByType('ui-Select').find(node => node.props['aria-label'] === label);
  try {
    await view.click('已安装（1）');
    await view.click('调用权限');
    await act(() => select('允许调用的角色').props.onChange(['review']));
    await act(() => select('允许调用的成员').props.onChange(['member']));
    await view.confirm();
    assert.equal(view.root.findAllByType('ui-Modal').length, 0);
    await view.click('调用权限');
    assert.deepEqual(select('允许调用的角色').props.value, ['review']);
    assert.deepEqual(select('允许调用的成员').props.value, ['member']);
    await act(() => select('允许调用的角色').props.onChange([]));
    await act(() => select('允许调用的成员').props.onChange([]));
    await view.confirm();
    assert.deepEqual(view.writes.map(write => write.body), [
      {name: 'sample-plugin', role_ids: ['review'], member_ids: ['member']},
      {name: 'sample-plugin', role_ids: [], member_ids: []},
    ]);
  } finally { await view.close(); }
});

test('failed installation refreshes actual state and leaves the package available for retry', async () => {
  const view = await openMarket({failInstallation: true});
  try {
    await view.click('安装');
    await view.confirm();
    assert.equal(view.reads(), 2);
    assert.match(view.root.findByType('ui-Alert').props.message, /下载失败/);
    assert.equal(view.buttons('安装').length, 1);
    assert.equal(view.buttons('启用').length, 0);
  } finally { await view.close(); }
});
