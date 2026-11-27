'use client';

import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Input, Space, Tag } from 'antd';
import { currentIdentityEpoch, request, send as post, type Json } from '@/lib/api';
import { errorMessage } from '@/lib/errors';

const labels: Record<string, string> = {
  list_extensions: '正在查找插件与 Skill',
  load_skill: '正在读取 Skill',
  call_plugin: '正在调用插件',
  delegate_review: '主智能体正在委派审阅',
  find_resources: '正在查找可用资料和智能体',
  inspect_table: '正在读取可用字段',
  query_table: '正在查询数据',
  run_agent: '正在调用其他智能体',
  search_knowledge: '正在检索已发布知识',
};

type Source = { kind: 'knowledge' | 'table' | 'agent' | 'http' | 'skill' | 'mcp'; ref: string; href: string; name?: string };
type Approval = { id: string; name: string; arguments: Json };
type Turn = { question: string; progress: string[]; answer?: string; sources?: Source[]; error?: string; approvals?: Approval[] };

export default function MultiagentChat() {
  const [status, setStatus] = useState<Json>();
  const [question, setQuestion] = useState('');
  const [turns, setTurns] = useState<Turn[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const run = useRef<AbortController | null>(null);
  const scope = useRef<string | undefined>(undefined);

  async function decide(id: string, approved: boolean) {
    try {
      await post('/multiagent/confirmations/' + encodeURIComponent(id), {approved});
      setTurns(values => values.map(turn => ({...turn, approvals: turn.approvals?.filter(item => item.id !== id)})));
    } catch (cause) {
      setError(errorMessage(cause));
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    let checking = false;
    async function checkScope() {
      if (checking || document.visibilityState === 'hidden') return;
      checking = true;
      try {
        const current = await request('/multiagent/status', { signal: controller.signal });
        if (controller.signal.aborted) return;
        if (scope.current && scope.current !== current.scope_epoch) {
          run.current?.abort();
          setTurns([]);
          setQuestion('');
          setError('授权范围已更新，请重新提问。');
        }
        scope.current = current.scope_epoch;
        setStatus(current);
      } catch (error) {
        if (!controller.signal.aborted) {
          if ([401, 403, 404].includes((error as Json)?.status)) {
            run.current?.abort();
            setTurns([]);
            setQuestion('');
            setStatus(undefined);
          }
          setError(errorMessage(error));
        }
      } finally {
        checking = false;
      }
    }
    void checkScope();
    const timer = window.setInterval(checkScope, 10000);
    document.addEventListener('visibilitychange', checkScope);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', checkScope);
      controller.abort();
      run.current?.abort();
    };
  }, []);

  async function send() {
    if (!question.trim() || run.current) return;
    const controller = new AbortController();
    run.current = controller;
    const epoch = currentIdentityEpoch();
    const recentQuestions = turns.filter(turn => turn.answer).slice(-3).map(turn => turn.question.slice(0, 1000));
    const update = (patch: (turn: Turn) => Turn) => {
      if (epoch !== currentIdentityEpoch() || controller.signal.aborted) return;
      setTurns(values => [...values.slice(0, -1), patch(values[values.length - 1])]);
    };
    setTurns(values => [...values.slice(-19), { question, progress: [] }]);
    setQuestion('');
    setBusy(true);
    try {
      await request('/multiagent/tasks', {
        method: 'POST',
        signal: controller.signal,
        body: JSON.stringify({ message: question, recent_questions: recentQuestions }),
      }, async response => {
        const reader = response.body?.pipeThrough(new TextDecoderStream()).getReader();
        if (!reader) throw new Error('未收到任务进度');
        let pending = '';
        let settled = false;
        try {
          while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            pending += value;
            const lines = pending.split('\n');
            pending = lines.pop() ?? '';
            for (const line of lines) {
              const event = JSON.parse(line);
              if (event.event === 'approval') {
                update(turn => ({...turn, approvals: [...(turn.approvals ?? []), event]}));
              } else if (event.event === 'approval_closed') {
                update(turn => ({...turn, approvals: turn.approvals?.filter(item => item.id !== event.id)}));
              } else if (event.event === 'answer') {
                settled = true;
                update(turn => ({ ...turn, answer: event.text, sources: event.sources }));
              } else if (event.event === 'error') {
                settled = true;
                if (event.code === 'HARNESS_SCOPE_CHANGED' && epoch === currentIdentityEpoch() && !controller.signal.aborted) {
                  setTurns([]);
                  setQuestion('');
                  setError(event.message);
                } else {
                  update(turn => ({ ...turn, error: event.message }));
                }
              } else {
                const progress = event.event === 'start' ? '已接收任务'
                  : event.event === 'child_start' ? '资料审阅员已开始'
                  : event.event === 'child_done' ? '资料审阅员已提交结果'
                  : event.event === 'tool' && typeof event.tool === 'string' && /^[\w.-]{1,128}$/.test(event.tool)
                    ? Object.hasOwn(labels, event.tool) ? labels[event.tool] : `已请求原生工具 · ${event.tool}`
                    : undefined;
                if (progress) update(turn => ({ ...turn, progress: [...turn.progress, progress] }));
              }
            }
          }
          if (!settled) throw new Error('任务连接中断，未收到结果');
        } finally {
          await reader.cancel().catch(() => {});
          reader.releaseLock();
        }
      });
    } catch (error) {
      update(turn => ({ ...turn, error: errorMessage(error) }));
    } finally {
      run.current = null;
      setBusy(false);
    }
  }

  return <section className="panel">
    <h2>主智能体</h2>
    <Space wrap><a href="?page=extensions&tab=model">配置主智能体模型</a><a href="?page=extensions&tab=market">插件市场</a></Space>
    <p>直接输入问题。主智能体会在你的权限范围内查找资料、查询数据和调用智能体。</p>
    {status?.mode === 'fixture' && <Alert showIcon type="info" message="合成模型演示"
      description="可用演示资料试问「核对报销规则，并汇总合成报销台账的金额」。" />}
    {status && !status.available && <Alert type="warning" showIcon message="独立模型或 Harness 运行时尚未配置" />}
    {error && <Alert type="error" showIcon message={error} />}
    <div role="log" aria-label="主智能体对话" aria-live="polite">
      {turns.map((turn, index) => <article key={index} style={{ borderTop: '1px solid #ddd', padding: '12px 0' }}>
        <p><strong>你</strong> · {turn.question}</p>
        <Space wrap>{[...new Set(turn.progress)].map(step => <Tag key={step}>{step}</Tag>)}</Space>
        {busy && index === turns.length - 1 && turn.approvals?.map(item => <div key={item.id} className="panel">
          <strong>确认调用 · {item.name}</strong>
          <p>请核对将发送的参数。确认后会立即调用该服务。</p>
          <pre style={{whiteSpace: 'pre-wrap', overflowWrap: 'anywhere'}}>{JSON.stringify(item.arguments, null, 2)}</pre>
          <Space><Button type="primary" onClick={() => void decide(item.id, true)}>确认调用</Button>
          <Button onClick={() => void decide(item.id, false)}>拒绝</Button></Space>
        </div>)}
        {turn.answer && <div style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', marginTop: 12 }}>
          <strong>主智能体</strong><p>{turn.answer}</p>
        </div>}
        {!!turn.sources?.length && <details>
          <summary>查看工具记录的 {turn.sources.length} 条来源</summary>
          <ul style={{ overflowWrap: 'anywhere' }}>
            {turn.sources.map(source => <li key={source.ref}>
              <a href={source.href} target="_blank" rel="noreferrer">
                {source.name || (source.kind === 'agent' ? '智能体运行' : source.kind === 'table' ? '数据版本' : '知识版本')}
              </a> · {source.ref}
            </li>)}
          </ul>
        </details>}
        {turn.error && <Alert type="error" showIcon message={turn.error} />}
      </article>)}
    </div>
    <form onSubmit={event => { event.preventDefault(); void send(); }}>
      <Input.TextArea aria-label="向主智能体提问" placeholder="输入问题，或告诉主智能体你要完成的任务" value={question}
        maxLength={3000} autoSize={{ minRows: 3, maxRows: 8 }} onChange={event => setQuestion(event.target.value)} />
      <Button htmlType="submit" type="primary" loading={busy} disabled={!status?.available || !question.trim()}
        style={{ marginTop: 12 }}>发送</Button>
    </form>
  </section>;
}

