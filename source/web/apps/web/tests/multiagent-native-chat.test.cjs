const test = require('node:test');
const assert = require('node:assert/strict');
const {create, act} = require('react-test-renderer');
const {React, ui, text} = require('./ui-harness.cjs');
const load = require('./ts-loader.cjs');
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const Answer = load('components/answer-body.tsx', {'./multiagent-chat.module.css': {}});

test('answer tables preserve labels, cell content and the original text on malformed input', async () => {
  const render = value => React.createElement(Answer.default, {text: value});
  let view;
  try {
    await act(async () => {
      view = create(render('## 核对表\n| 责任岗 | 待办 |\n| --- | ---: |\n| 资金岗 | **核对** <img src="https://example.invalid/test"> |'));
    });
    assert.equal(view.root.findAllByType('tr').length, 2);
    assert.deepEqual(view.root.findAllByType('td').map(x => x.props['data-label']), ['责任岗', '待办']);
    assert.equal(view.root.findAllByType('img').length, 0);
    assert.match(text(view.toJSON()), /<img src=/);
    const broken = '| 甲 | 乙 |\n| --- | --- |\n| 1 | 2 | 3 |';
    await act(async () => { view.update(render(broken)); });
    assert.equal(view.root.findAllByType('table').length, 0);
    assert.ok(text(view.toJSON()).includes('1 | 2 | 3'));
  } finally { if (view) await act(async () => { view.unmount(); }); }
});

test('chat shows named native calls alongside known tools and the streamed answer', async () => {
  const document = Object.assign(new EventTarget(), {visibilityState: 'visible'});
  const window = {setInterval() { return 1; }, clearInterval() {}};
  const events = [
    {event: 'start'},
    {event: 'tool', tool: 'list_extensions'},
    {event: 'tool', tool: 'yai_sample_count'},
    {event: 'tool', tool: 'invalid tool name'},
    {event: 'tool', tool: 'find_projects'},
    {event: 'tool', tool: 'create_project'},
    {event: 'project', project: {id: 'workflow_123', kind: 'workflow', name: '字数统计', created: true,
      status: 'draft', run_id: 'run_123', run_status: 'queued'}},
    {event: 'answer', text: '共 3 个字符。', sources: [], project: {id: 'workflow_123', kind: 'workflow',
      name: '字数统计', created: true, status: 'draft', run_id: 'run_123', run_status: 'succeeded'}},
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
    './reveal-composer':load('components/reveal-composer.ts'),
    './task-symbol':load('components/task-symbol.tsx'),
    './answer-tools':load('components/answer-tools.tsx'),
    './task-sources':load('components/task-sources.tsx',{antd:ui,'@/lib/api':{},'@/lib/errors':load('lib/errors.ts')}),
    './answer-sources':load('components/answer-sources.tsx',{'./answer-body':Answer,antd:ui,'@/lib/api':{},'@/lib/errors':load('lib/errors.ts')}),
    './answer-body': Answer,
    antd: ui,
    '@/lib/api': {request, currentIdentityEpoch: () => 1},
    '@/lib/errors': load('lib/errors.ts'),
    '@/lib/run-links': load('lib/run-links.ts'),
    './multiagent-chat.module.css': {},
  }, {document, window, TextDecoderStream}).default;
  let renderer;
  await act(async () => { renderer = create(React.createElement(Chat,{canSeeRuns:true,canSeeProjects:true})); });
  try {
    await act(() => renderer.root.findByType('ui-TextArea').props.onChange({target: {value: '统计 abc'}}));
    await act(async () => {
      renderer.root.findByType('form').props.onSubmit({preventDefault() {}});
      await finished;
    });
    const tags = renderer.root.findAllByType('ui-Tag').map(tag => text(tag.props.children));
    assert.deepEqual(tags, ['已接收任务', '正在查找插件与 Skill', '已请求原生工具 · yai_sample_count',
      '查找可复用的智能体和工作流', '创建并试跑私有草稿', '已创建私有草稿', '试跑成功']);
    assert.match(text(renderer.toJSON()), /仅自己可见，需要发布时请在 AI 工作室确认/);
    const links = renderer.root.findAllByType('a').map(a => a.props.href);
    assert.ok(links.includes('?page=runs&workflow=workflow_123&run=run_123'));
    assert.ok(links.includes('?page=agents&workflow=workflow_123&view=canvas'));
    assert.match(text(renderer.toJSON()), /共 3 个字符/);
    await act(async()=>{renderer.update(React.createElement(Chat,{canSeeRuns:false,canSeeProjects:false}));});
    assert.equal(renderer.root.findAllByType('a').filter(link=>/^\?page=(agents|runs)/.test(link.props.href||'')).length,0);
    assert.match(text(renderer.toJSON()), /草稿仅自己可见，尚未发布/);
  } finally { await act(() => renderer.unmount()); }
});

test('a long draft trial follows its original run and never submits a second task', async () => {
  const document = Object.assign(new EventTarget(), {visibilityState:'visible'});
  const timers = new Map();
  const window = {
    setInterval: () => 1, clearInterval() {},
    setTimeout(fn, delay) { assert.equal(delay, 6000); timers.set(2, fn); return 2; },
    clearTimeout(token) { timers.delete(token); },
  };
  let prompts = 0, reads = 0;
  const receipt={id:'agent_a',kind:'agent',name:'工单助手',created:false,status:'draft',run_id:'run_a',run_status:'running'};
  async function request(path, options, consume) {
    if (path === '/multiagent/status') return {available:true,scope_epoch:'stable'};
    if (path === '/runs/run_a') { reads++; return {id:'run_a',status:'succeeded'}; }
    assert.equal(path,'/multiagent/tasks');
    prompts++;
    const events=[{event:'project',project:receipt},{event:'answer',text:'已提交',sources:[]}];
    return consume(new Response(events.map(event => JSON.stringify(event)+'\n').join('')));
  }
  const Chat=load('components/multiagent-chat.tsx', {
    './reveal-composer':load('components/reveal-composer.ts'),
    './task-symbol':load('components/task-symbol.tsx'),
    './answer-tools':load('components/answer-tools.tsx'),
    './task-sources':load('components/task-sources.tsx',{antd:ui,'@/lib/api':{},'@/lib/errors':load('lib/errors.ts')}),
    './answer-sources':load('components/answer-sources.tsx',{'./answer-body':Answer,antd:ui,'@/lib/api':{},'@/lib/errors':load('lib/errors.ts')}),
    './answer-body': Answer,
    antd:ui, '@/lib/api':{request,currentIdentityEpoch:()=>1}, '@/lib/errors':load('lib/errors.ts'),
    '@/lib/run-links':load('lib/run-links.ts'), './multiagent-chat.module.css':{},
  },{document,window,TextDecoderStream}).default;
  let renderer;
  await act(async()=>{ renderer=create(React.createElement(Chat,{canSeeRuns:true,canSeeProjects:true})); });
  try {
    await act(()=>renderer.root.findByType('ui-TextArea').props.onChange({target:{value:'使用工单助手'}}));
    await act(async()=>{ renderer.root.findByType('form').props.onSubmit({preventDefault(){}}); });
    assert.match(text(renderer.toJSON()),/试跑进行中/);
    assert.match(text(renderer.toJSON()),/复用私有草稿/);
    await act(async()=>{ await timers.get(2)(); });
    assert.match(text(renderer.toJSON()),/试跑成功/);
    const links=renderer.root.findAllByType('a').map(link=>link.props.href);
    assert.ok(links.includes('?page=runs&agent=agent_a&run=run_a'));
    assert.equal(prompts,1);
    assert.equal(reads,1);
  } finally { await act(()=>renderer.unmount()); }
  assert.equal(timers.size,0);
});
