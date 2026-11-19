const test = require('node:test');
const assert = require('node:assert/strict');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const { ModelInputBindings } = require('./test-module.cjs')('components/workflow-studio/model-input-bindings.tsx');

function render(props) {
  return renderToStaticMarkup(React.createElement(ModelInputBindings, {
    schema: { type: 'object' }, variables: [], config: {},
    ...props,
    children: React.createElement('button', null, '添加输入'),
  }));
}

test('imported variable references show their sources, prompt roles and required run inputs without changing bindings', () => {
  const values = {
    rules: { $ref: 'nodes.select.value' },
    context: { $ref: 'inputs.context' },
    证据: { $ref: 'nodes.read.text' },
  };
  const before = JSON.stringify(values);
  const html = render({
    values, workflowSchema: { required: ['context'] },
    variables: [{ ref: 'nodes.select.value', label: '复核规则输出', type: 'string' }],
    config: { prompt_messages: [
      { role: 'system', content: '{{ rules }}' },
      { role: 'user', content: '{{context}} {{证据.0}}' },
    ] },
  });
  assert.match(html, /复核规则输出.*nodes\.select\.value.*系统提示词/);
  assert.match(html, /inputs\.context.*运行时必填.*用户提示词/);
  assert.match(html, /证据.*nodes\.read\.text.*用户提示词/);
  assert.match(html, /<details><summary>编辑输入<\/summary>/);
  assert.equal(JSON.stringify(values), before);
});

test('zero, false and a whole variable object keep their actual input mode', () => {
  const literals = render({ values: { count: 0, enabled: false, missing: { $ref: '' } } });
  assert.match(literals, /count.*固定值.*<code>0<\/code>/);
  assert.match(literals, /enabled.*固定值.*<code>false<\/code>/);
  assert.match(literals, /missing.*未设置来源/);
  const object = render({ values: { $ref: 'nodes.previous.value' } });
  assert.match(object, /完整变量对象.*nodes\.previous\.value/);
  assert.doesNotMatch(object, /暂无输入变量/);
});
