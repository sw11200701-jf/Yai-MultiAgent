import { createServer } from 'node:http';
import { randomUUID } from 'node:crypto';
import { nativeToolInstruction } from './native-profile.mjs';

const tools = new Set(['delegate_review', 'find_resources', 'search_knowledge', 'inspect_table', 'query_table', 'run_agent', 'find_projects', 'run_project', 'create_project',
  'list_extensions', 'load_skill', 'call_plugin']);

function contentOf(message) {
  return Array.isArray(message.content) ? message.content : [{ type: 'text', text: message.content }];
}

function reply(input) {
  const userText = input.messages.filter(m => m.role === 'user')
    .flatMap(contentOf).filter(block => block.type === 'text').map(block => block.text).join('\n');
  const blocks = input.messages.flatMap(contentOf);
  const calls = new Map(blocks.filter(block => block.type === 'tool_use').map(block => [block.id, block.name]));
  const outputs = new Map(blocks.filter(block => block.type === 'tool_result').map(block => [calls.get(block.tool_use_id), block]));
  if (userText.includes('FIXTURE_FAIL')) throw new Error('scripted failure');
  const textOf = (result) => Array.isArray(result.content)
    ? result.content.map(block => block.text).join('\n') : result.content;
  const value = (name) => JSON.parse(textOf(outputs.get(name)));
  const ask = (name, args) => ({ type: 'tool_use', id: 'toolu_' + randomUUID().replaceAll('-', ''), name, input: args });
  const say = (text) => ({ type: 'text', text });
  const failure = [...outputs].find(([, output]) => output.is_error);
  if (failure) {
    const [tool, error] = failure;
    const detail = textOf(error).replace(/^Error: /, '').slice(0, 300);
    if (process.env.ZHANGPU_VERIFY_FIXTURE === '1' && process.env.ZHANGPU_HARNESS_DEBUG === '1') {
      console.error(tool, detail);
    }
    if (['find_projects', 'create_project', 'run_project'].includes(tool)) return say('项目处理未完成。' + detail);
    if (['list_extensions', 'load_skill', 'call_plugin'].includes(tool)) {
      return say('无法完成扩展调用。' + detail);
    }
    return say('当前权限范围内无法完成该工具调用。');
  }
  const prompt = input.messages.filter(m => m.role === 'user').flatMap(contentOf)
    .find(part => part.type === 'text' && part.text.startsWith('本次问题：'))?.text || '';
  const current = prompt.slice('本次问题：'.length).split('\n前文问题，仅用于理解本次请求：')[0].trim();
  if (process.env.ZHANGPU_VERIFY_FIXTURE === '1' && current === 'FIXTURE_DAMAGED_TEXT') {
    return say('已完成核\uFFFD\uFFFD\uFFFD与汇总。\n合计 325.35 元。');
  }
  // Only the isolated acceptance gateway scripts project decisions. Production
  // uses the selected model, the real project tools and the normal DAG executor.
  if (process.env.ZHANGPU_VERIFY_FIXTURE === '1' && /工单周报|工单核算助手/.test(current) && !current.includes('FIXTURE_SCOPE')) {
    const agent = current.includes('工单核算助手');
    const failureTest = current.includes('验证异常工单周报');
    const invalidTest = current.includes('验证格式工单周报');
    const name = invalidTest ? '格式工单周报' : failureTest ? '异常工单周报' : agent ? '工单核算助手' : '工单周报';
    const data = current.match(/完成\s*(\d+)\s*件[，, ]+待处理\s*(\d+)\s*件/);
    if (!outputs.has('find_projects')) return ask('find_projects', {});
    const found = value('find_projects');
    const existing = found.items.find(p => p.name === name);
    if (!data) return say('请补充完成和待处理件数。');
    if (outputs.has('create_project') || outputs.has('run_project')) {
      const receipt = value(outputs.has('create_project') ? 'create_project' : 'run_project');
      if (current.includes('模拟汇总中断')) throw new Error('intentional post-admission failure');
      if (receipt.status !== 'succeeded') return say('试跑未完成，请查看项目运行记录。');
      const result = JSON.parse(receipt.output_excerpt);
      return say(result.text + '。');
    }
    // Intentionally stop after discovery. Test only the isolated gateway.
    if (current.includes('模拟检索停步')) return say('已提交，运行编号 run_invented');
    if (existing?.accepts_text) return ask('run_project', { id: existing.id });
    if (!found.can_create) return say('本次合计 ' + (Number(data[1]) + Number(data[2])) + ' 件。' + (found.reason ?? ''));
    const steps = [{ title: '汇总工单', instruction: '提取完成和待处理件数，给出总件数。' }];
    if (!agent) steps.push({ title: '生成周报', instruction: '复核上一步的汇总，形成工单周报。' });
    return ask('create_project', { kind: agent ? 'agent' : 'workflow', name,
      purpose: invalidTest ? '核对各期工单的格式' : failureTest ? '核对各期异常工单件数' : agent ? '核算当前工单数量' : '按周汇总并核对工单数量',
      reuse_reason: '需要对每期新工单重复进行同口径统计', steps_json: JSON.stringify(steps) });
  }
  const native = /^调用原生插件[ \t]+([\w.-]{1,128})(?:\r?\n([\s\S]+))?$/.exec(current);
  if (native) {
    const [, name, parameters] = native;
    if (tools.has(name) || !input.tools.some(tool => tool.name === name)) return say('本次对话中没有该原生工具。');
    if (outputs.has(name)) return say(textOf(outputs.get(name)));
    let args;
    try { args = JSON.parse(parameters || '{}'); } catch { return say('请在工具名称下一行填写 JSON 对象。'); }
    if (!args || typeof args !== 'object' || Array.isArray(args)) return say('工具参数须为 JSON 对象。');
    return ask(name, args);
  }
  const listRequested = current === '查看可用扩展';
  const selection = /^(读取技能|调用插件)[ \t]+([^\r\n]+)(?:\r?\n([\s\S]+))?$/.exec(current);
  if (listRequested || selection) {
    const query = selection?.[2].trim() ?? '';
    const pages = blocks.filter(block => block.type === 'tool_result' && calls.get(block.tool_use_id) === 'list_extensions')
      .map(block => JSON.parse(textOf(block)));
    if (pages.length < 8 && (!pages.length || pages.at(-1).next_offset != null)) {
      return ask('list_extensions', { query, offset: pages.at(-1)?.next_offset ?? 0 });
    }
    const items = pages.flatMap(page => page.items);
    if (listRequested) {
      const listing = items.map(item => item.name + '（' + item.kind + '）').join('\n') || '暂无可用扩展。';
      return say(listing + (pages.at(-1).next_offset != null ? '\n列表较长，本次仅显示部分结果。' : ''));
    }
    if (pages.at(-1).next_offset != null) return say('匹配项过多，请核对扩展名称。');
    const skill = selection[1] === '读取技能';
    const candidates = items.filter(item => item.name === query && (skill ? item.kind === 'skill' : item.kind !== 'skill'));
    if (candidates.length !== 1) return say(candidates.length ? '有多个同名扩展，请核对启用列表。' : '未找到已启用的同名扩展。');
    if (skill) {
      if (selection[3]) return say('请在“读取技能”后填写技能名称。');
      return outputs.has('load_skill') ? say(value('load_skill').text) : ask('load_skill', { id: candidates[0].id });
    }
    if (outputs.has('call_plugin')) return say(JSON.stringify(value('call_plugin').data));
    let args;
    try { args = JSON.parse(selection[3] || '{}'); } catch { return say('请在插件名称下一行填写 JSON 参数对象。'); }
    if (!args || typeof args !== 'object' || Array.isArray(args)) return say('插件参数须为 JSON 对象。');
    return ask('call_plugin', { id: candidates[0].id, arguments_json: JSON.stringify(args) });
  }
  if (process.env.ZHANGPU_VERIFY_FIXTURE === '1' && userText.includes('FIXTURE_EXTENSION_RECEIPT')) {
    if (!outputs.has('list_extensions')) return ask('list_extensions', {});
    const items = value('list_extensions').items;
    const skill = items.find(item => item.kind === 'skill' && item.name.includes('receipt'));
    const lookup = items.find(item => item.kind === 'http' && item.name.includes('lookup'));
    if (!skill || !lookup) return say('Fixture extensions unavailable.');
    if (!outputs.has('load_skill')) return ask('load_skill', { id: skill.id });
    const reference = value('load_skill').text.match(/RECEIPT-([a-f0-9]{16})/)?.[1];
    if (!reference) throw new Error('missing receipt guidance');
    if (!outputs.has('call_plugin')) return ask('call_plugin', {
      id: lookup.id, arguments_json: JSON.stringify({ reference }),
    });
    return say('Receipt service returned ' + JSON.stringify(value('call_plugin').data));
  }
  const childProbe = process.env.ZHANGPU_VERIFY_FIXTURE === '1' && userText.match(/FIXTURE_CHILD_SCOPE (\{[^\r\n]+\})/);
  if (childProbe && !userText.includes('CHILD_REVIEW')) {
    return outputs.has('delegate_review') ? say(textOf(outputs.get('delegate_review')))
      : ask('delegate_review', { task: childProbe[0] });
  }
  const scopeProbe = childProbe || (process.env.ZHANGPU_VERIFY_FIXTURE === '1' && userText.match(/FIXTURE_SCOPE (\{[^\r\n]+\})/));
  if (scopeProbe) {
    const { name, args } = JSON.parse(scopeProbe[1]);
    if (!tools.has(name) || name === 'delegate_review') throw new Error('unknown scope probe');
    return outputs.has(name) ? say(JSON.stringify(value(name))) : ask(name, args);
  }
  const foreign = userText.match(/FIXTURE_FOREIGN (knowledge|dataset) ([a-zA-Z0-9_-]+)/);
  if (foreign) {
    if (!outputs.size) return foreign[1] === 'knowledge'
      ? ask('search_knowledge', { library_id: foreign[2], query: '报销' })
      : ask('inspect_table', { kind: 'dataset', id: foreign[2] });
    return say('工具调用完成。');
  }
  const namedAgent = userText.match(/调用智能体[：:]\s*([^\r\n]+)/)?.[1].trim();
  if (namedAgent) {
    if (!outputs.size) return ask('find_resources', { kind: 'agent', query: namedAgent });
    const choices = value('find_resources').items;
    if (choices.length !== 1) return say(choices.length ? '有多个同名智能体。' : '未找到可调用的智能体。');
    if (!outputs.has('run_agent')) return ask('run_agent', {
      agent_id: choices[0].id, version_id: choices[0].version_id, prompt: '返回核对结果。',
    });
    const run = value('run_agent');
    return say('智能体运行 ' + run.run_id + '，状态 ' + run.status + '。\n' + (run.output_excerpt ?? ''));
  }
  const knowledgeRequested = /报销|检索|规则/.test(userText);
  const tableRequested = /台账|合计|汇总|金额/.test(userText);
  if (!knowledgeRequested && !tableRequested) return say('你好，我是 Yai 主智能体。可以帮你查找已发布资料、核对表格或调用已发布智能体。');
  if (!userText.includes('CHILD_REVIEW')) {
    if (!outputs.size) return ask('delegate_review', { task: userText.slice(0, 3000) });
    return say('核对结果（合成模型演示）\n' + textOf(outputs.get('delegate_review')));
  }
  if (knowledgeRequested && !outputs.has('search_knowledge')) {
    return ask('search_knowledge', { query: userText.match(/检索词[：:]\s*([^\r\n；;]+)/)?.[1].trim() || '报销' });
  }
  if (tableRequested && !outputs.has('find_resources')) {
    return ask('find_resources', { kind: 'dataset', query: '合成报销台账' });
  }
  const knowledge = knowledgeRequested ? value('search_knowledge').hits.map(hit => hit.text + ' [' + hit.source + ']') : [];
  if (!tableRequested) return say(knowledge.join('\n') || '当前范围内未找到相关知识。');
  const matches = value('find_resources').items;
  if (matches.length !== 1) return say([...knowledge, matches.length ? '找到多张同名台账，请说明是哪一张。' : '未找到可用的报销台账。'].join('\n'));
  const target = { kind: 'dataset', id: matches[0].id };
  if (!outputs.has('inspect_table')) return ask('inspect_table', target);
  const table = value('inspect_table');
  const field = table.fields.find(field => field.name === '金额');
  if (!field) return say([...knowledge, '未找到可核对的金额字段。'].join('\n'));
  if (!outputs.has('query_table')) return ask('query_table', {
    ...target, version_id: table.version_id,
    query_json: JSON.stringify({ aggregates: [{ op: 'sum', field: field.name, name: 'total_amount' }] }),
  });
  const query = value('query_table');
  return say([...knowledge, '金额合计 ' + (query.rows[0]?.total_amount ?? '无有效数字'), ...query.source_refs].join('\n'));
}

function projectReply(input) {
  const content = input.messages.map(m => m.content).join('\n');
  const data = content.match(/完成\s*(\d+)\s*件[，, ]+待处理\s*(\d+)\s*件/);
  if (!data || input.tools?.length || input.stream) throw new Error('invalid project input');
  if (content.includes('验证异常工单周报')) throw new Error('intentional trial failure');
  const total = Number(data[1]) + Number(data[2]);
  if (content.includes('复核上一步的汇总')) {
    if (!content.includes('工单合计 ' + total + ' 件')) throw new Error('missing prior step');
    return '复核完成，共 ' + total + ' 件';
  }
  return '工单合计 ' + total + ' 件';
}

function slicingReply(input) {
  const stage = input.response_format?.json_schema?.name;
  const system = input.messages.find(message => message.role === 'system').content;
  const user = input.messages.find(message => message.role === 'user').content;
  const data = JSON.parse(user.match(/<stage_input>\s*(.*?)\s*<\/stage_input>/s)[1]);
  const custom = system.includes('VERIFY_WORKSPACE_SLICING');
  const expectedModel = stage === 'slicing_plan' && custom ? 'fixture-slicing-plan'
    : stage === 'slicing_audit' && custom ? 'fixture-slicing-audit' : 'fixture-slicing-default';
  if (input.model !== expectedModel || input.stream || input.tools?.length) throw new Error('wrong slicing route');
  const verdicts = () => data.candidate.items.map(({ knowledge_id, semantic_checks }) => ({
    knowledge_id, status: 'approved', semantic_checks,
  }));
  const coverage = () => data.sources.map(({ source_id }) => ({
    object_type: 'source', object_id: source_id, disposition: 'represented', knowledge_ids: [], reason: '',
  }));
  switch (stage) {
    case 'slicing_plan':
      return { tasks: [{ task_key: 'verification-rule', title: '审批记录', core_source_ids: data.core_source_ids,
        context_source_ids: [], task_type: '制度', requires_overview: false, overview_requirements: [],
        required_conditions: [], branch_sets: [], image_occurrence_ids: [], source_state: 'current' }], need_context: [] };
    case 'slicing_slice':
      return { complete: true, items: [{
        knowledge_id: 'fixture-approval', task_key: data.plan.tasks[0].task_key, title: '审批记录',
        knowledge_layer: 'atomic_detail', parent_task_key: '', kind: '制度',
        content: data.sources.map(source => source.text).join('\n'), source_ids: data.sources.map(source => source.source_id),
        attachment_occurrence_ids: [], branches: [], status: 'approved',
        semantic_checks: Object.fromEntries(['self_contained', 'conditions_complete', 'branches_valid', 'version_grounded',
          'image_evidence_sufficient', 'intent_packaged', 'answer_scoped', 'source_claims_traceable'].map(key => [key, true])),
      }], coverage: coverage(), issues: [] };
    case 'slicing_audit':
      if (system.includes('VERIFY_BLOCKING_AUDIT')) {
        const issue = { rule: 'FIXTURE_BLOCKER', severity: 'blocker', status: 'open', message: '验证停止分支',
          source_ids: data.sources.map(source => source.source_id), occurrence_ids: [] };
        return { complete: false, verdicts: verdicts().map(verdict => ({ ...verdict, status: 'pending_review' })), issues: [issue] };
      }
      return { complete: true, verdicts: verdicts(), issues: [] };
    case 'slicing_candidates':
      return { assessed_ids: data.items.map(item => item.knowledge_id), pairs: [] };
    case 'slicing_finalaudit':
      return data.audit_facet === 'units' ? { complete: true, verdicts: verdicts(), issues: [] }
        : { complete: true, coverage: coverage(), issues: [] };
    default: throw new Error('unexpected slicing stage');
  }
}

createServer(async (request, response) => {
  const slicing = process.env.ZHANGPU_VERIFY_FIXTURE === '1' && request.url === '/v1/chat/completions';
  if (request.method !== 'POST' || (request.url !== '/v1/messages' && !slicing)) {
    response.writeHead(404).end();
    return;
  }
  try {
    let raw = '';
    for await (const chunk of request) {
      raw += chunk;
      if (raw.length > 100000) throw new Error('fixture request too large');
    }
    const input = JSON.parse(raw);
    if (slicing) {
      if (input.model === 'zhangpu-fixture' && input.messages.some(m => m.content?.includes('验证格式工单周报'))) {
        response.writeHead(200, { 'Content-Type': 'application/json' }).end('not-json');
        return;
      }
      const value = input.model === 'zhangpu-fixture' ? projectReply(input) : JSON.stringify(slicingReply(input));
      response.writeHead(200, { 'Content-Type': 'application/json' });
      response.end(JSON.stringify({ choices: [{ message: { role: 'assistant', content: value },
        finish_reason: 'stop' }], usage: { prompt_tokens: 120, completion_tokens: 80, total_tokens: 200 } }));
      return;
    }
    const nativeProfile = contentOf({ content: input.system }).some(block =>
      block.type === 'text' && block.text?.includes(nativeToolInstruction));
    if (!input.stream || input.model !== 'zhangpu-fixture' || 'dsh_session_log' in input ||
        Object.keys(input).some(key => /inventory|telemetry/.test(key)) ||
        !input.tools?.length || (!nativeProfile && input.tools.some(tool => !tools.has(tool.name)))) {
      throw new Error('fixture request violates profile policy');
    }
    const block = reply(input);
    if (process.env.ZHANGPU_VERIFY_FIXTURE === '1' && block.type === 'text' &&
        input.messages.filter(message => message.role === 'user').flatMap(contentOf)
          .some(part => part.type === 'text' && part.text.includes('FIXTURE_HOLD_FINAL'))) {
      await new Promise(resolve => setTimeout(resolve, 2000));
    }
    response.writeHead(200, { 'Content-Type': 'text/event-stream' });
    const send = (type, properties = {}) => response.write(
      'event: ' + type + '\ndata: ' + JSON.stringify({ type, ...properties }) + '\n\n',
    );
    send('message_start', { message: {
      id: 'msg_' + randomUUID(), type: 'message', role: 'assistant', model: input.model,
      content: [], stop_reason: null, usage: { input_tokens: 12, output_tokens: 0 },
    } });
    send('content_block_start', { index: 0, content_block: block.type === 'tool_use' ? { ...block, input: {} } : block });
    if (block.type === 'tool_use') {
      send('content_block_delta', { index: 0, delta: { type: 'input_json_delta', partial_json: JSON.stringify(block.input) } });
    }
    send('content_block_stop', { index: 0 });
    send('message_delta', {
      delta: { stop_reason: block.type === 'tool_use' ? 'tool_use' : 'end_turn', stop_sequence: null },
      usage: { output_tokens: 10 },
    });
    send('message_stop');
    response.end();
  } catch (error) {
    if (process.env.ZHANGPU_HARNESS_DEBUG === '1') console.error(error.message);
    if (!response.headersSent) response.writeHead(400, { 'Content-Type': 'application/json' });
    response.end('{"type":"error","error":{"type":"invalid_request_error","message":"fixture rejected request"}}');
  }
}).listen(Number(process.env.ZHANGPU_FIXTURE_PORT || 8263), '127.0.0.1');

