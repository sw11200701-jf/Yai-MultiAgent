const test = require('node:test');
const assert = require('node:assert/strict');
const {create, act} = require('react-test-renderer');
const {React, ui, text} = require('./ui-harness.cjs');
const load = require('./ts-loader.cjs');
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

test('chat shows named native calls alongside known tools and the streamed answer', async () => {
  const document = Object.assign(new EventTarget(), {visibilityState: 'visible'});
  const window = {setInterval() { return 1; }, clearInterval() {}};
  const events = [
    {event: 'start'},
    {event: 'tool', tool: 'list_extensions'},
    {event: 'tool', tool: 'yai_sample_count'},
    {event: 'tool', tool: 'invalid tool name'},
    {event: 'answer', text: '共 3 个字符。', sources: []},
  ];
  let finish;
  const finished = new Promise(resolve => { finish = resolve; });
  async function request(path, options, consume) {
    if (path === '/multiagent/status') return {available: true, scope_epoch: 'initial'};
    assert.equal(path, '/multiagent/tasks');
    assert.equal(JSON.parse(options.body).message, '统计 abc');
    try {
      return await consume(new Response(events.map(event => JSON.stringify(event) + '\n').join('')));
    } finally { finish(); }
  }
  const Chat = load('components/multiagent-chat.tsx', {
    antd: ui,
    '@/lib/api': {request, currentIdentityEpoch: () => 1},
    '@/lib/errors': load('lib/errors.ts'),
  }, {document, window, TextDecoderStream}).default;
  let renderer;
  await act(async () => { renderer = create(React.createElement(Chat)); });
  try {
    await act(() => renderer.root.findByType('ui-TextArea').props.onChange({target: {value: '统计 abc'}}));
    await act(async () => {
      renderer.root.findByType('form').props.onSubmit({preventDefault() {}});
      await finished;
    });
    const tags = renderer.root.findAllByType('ui-Tag').map(tag => text(tag.props.children));
    assert.deepEqual(tags, ['已接收任务', '正在查找插件与 Skill', '已请求原生工具 · yai_sample_count']);
    assert.match(text(renderer.toJSON()), /共 3 个字符/);
  } finally { await act(() => renderer.unmount()); }
});
