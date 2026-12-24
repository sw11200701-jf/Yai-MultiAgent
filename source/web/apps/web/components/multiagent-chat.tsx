'use client';

import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Alert, Button, Input, Space, Tag, Tooltip } from 'antd';
import { ArrowUpOutlined, BookOutlined, ControlOutlined, DatabaseOutlined, NodeIndexOutlined, ShopOutlined } from '@ant-design/icons';
import { currentIdentityEpoch, request, send as post, type Json } from '@/lib/api';
import { errorMessage } from '@/lib/errors';
import { runHref } from '@/lib/run-links';
import styles from './multiagent-chat.module.css';
import AnswerBody from './answer-body';

const labels: Record<string, string> = {
  list_extensions: '正在查找插件与 Skill',
  load_skill: '正在读取 Skill',
  call_plugin: '正在调用插件',
  delegate_review: '主智能体正在委派审阅',
  find_resources: '正在查找可用资料和智能体',
  inspect_table: '正在读取可用字段',
  query_table: '正在查询数据',
  run_agent: '正在调用其他智能体',
  find_projects: '查找可复用的智能体和工作流',
  create_project: '创建并试跑私有草稿',
  run_project: '复用已有项目',
  search_knowledge: '正在检索已发布知识',
};

type Source = { kind: 'knowledge' | 'table' | 'agent' | 'workflow' | 'http' | 'skill' | 'mcp'; ref: string; href: string; name?: string };
type ProjectReceipt = {
  id: string; name: string; purpose: string; kind: 'agent' | 'workflow';
  status: 'published' | 'draft'; created: boolean; reuse_reason?: string; run_id: string; run_status: string;
};
const runLabels: Record<string, string> = {
  queued: '已排队', running: '进行中', resuming: '恢复中', succeeded: '成功', failed: '失败',
  paused: '已暂停', waiting_approval: '待审批', outcome_unknown: '结果待核实', cancelled: '已取消', interrupted: '已中断',
};

function TaskProgress() {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const started = Date.now();
    const timer = window.setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const elapsed = Math.floor(seconds / 60) + ' 分 ' + (seconds % 60) + ' 秒';
  return <div data-task-wait="" style={{display:'flex',alignItems:'baseline',gap:10,flexWrap:'wrap',color:'#446083',fontSize:13}}>
    <span role="status">{seconds < 20 ? '正在处理…' : '还在等待处理结果，保留此页即可，无需重复发送。'}</span>
    <span aria-hidden style={{fontVariantNumeric:'tabular-nums'}}>{seconds < 60 ? seconds+' 秒' : elapsed}</span>
  </div>;
}

function ProjectResult({ receipt, settled }: { receipt: ProjectReceipt; settled: boolean }) {
  const [latest, setLatest] = useState<string>();
  const status = latest ?? receipt.run_status;
  // A long trial can outlive the chat response. Follow its original ID only.
  useEffect(() => {
    if (!settled || !['queued', 'running', 'resuming'].includes(receipt.run_status)) return;
    const controller = new AbortController();
    const epoch = currentIdentityEpoch();
    let timer: number;
    let remaining = 20;
    async function check() {
      if (controller.signal.aborted || epoch !== currentIdentityEpoch()) return;
      try {
        const run = await request('/runs/' + encodeURIComponent(receipt.run_id), { signal: controller.signal });
        if (controller.signal.aborted || epoch !== currentIdentityEpoch() || run.id !== receipt.run_id) return;
        setLatest(run.status);
        if (['queued', 'running', 'resuming'].includes(run.status) && --remaining > 0) {
          timer = window.setTimeout(check, 6000);
        }
      } catch {
        // A failed read never resubmits, cancels or changes a trial.
        if (!controller.signal.aborted && epoch === currentIdentityEpoch()) setLatest('unconfirmed');
      }
    }
    timer = window.setTimeout(check, 6000);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [settled, receipt.run_id, receipt.run_status]);
  const draft = receipt.status === 'draft';
  const kind = receipt.kind === 'agent' ? '智能体' : '工作流';
  const editor = '?page=agents&' + receipt.kind + '=' + encodeURIComponent(receipt.id) + '&view=canvas';
  const label = draft ? (receipt.created ? '已创建私有草稿' : '复用私有草稿') : '复用已发布项目';
  const succeeded = status === 'succeeded';
  const failed = ['failed', 'interrupted', 'outcome_unknown', 'cancelled', 'unconfirmed'].includes(status);
  return <section className={styles.receipt} aria-label="项目运行结果">
    <div className={styles.heading}>
      <strong>{kind} · {receipt.name}</strong>
      <Space wrap size={6}>
        <Tag bordered={false}>{label}</Tag>
        <Tag bordered={false} color={succeeded ? 'success' : failed ? 'error' : 'processing'}>
          {(draft ? '试跑' : '运行') + (runLabels[status] ?? '状态待核实')}
        </Tag>
      </Space>
    </div>
    {receipt.purpose && <p>{receipt.purpose}</p>}
    {receipt.reuse_reason && <p>创建理由 · {receipt.reuse_reason}</p>}
    {(status === 'outcome_unknown' || status === 'unconfirmed') &&
      <p>请先查看本次运行，核对结果后再决定是否重试，避免重复提交。</p>}
    {status === 'failed' && <p>打开本次运行可查看出错的步骤和原因。</p>}
    <div className={styles.actions}>
      <a href={runHref(receipt, receipt.run_id)} target="_blank" rel="noreferrer">查看本次运行</a>
      <a href={editor} target="_blank" rel="noreferrer">{draft ? '查看和编辑草稿' : '查看项目'}</a>
      {draft && <span>尚未共享，发布需在 AI 工作室手动确认。</span>}
    </div>
  </section>;
}

type Approval = { id: string; name: string; arguments: Json };
type Turn = { question: string; progress: string[]; answer?: string; model?: string; sources?: Source[]; error?: string; approvals?: Approval[]; project?: ProjectReceipt; notes?: string[] };

const starters = [
  {icon:<BookOutlined/>, title:'查阅知识库', text:'请从知识库查找与这件事相关的最新规定，列出需要满足的条件，并附上出处。\n我要核对的事项是'},
  {icon:<DatabaseOutlined/>, title:'分析表格', text:'请先查看可用的数据表和字段，核对统计口径，再汇总数据并标出异常项。\n要分析的数据和时间范围是'},
  {icon:<NodeIndexOutlined/>, title:'创建每周助手', text:'每周我都要把会议纪要整理为待办。请先查找现有助手，找不到就创建私有智能体草稿并试跑。列出负责人、事项和截止时间，缺失信息标为待确认，暂不发布。\n会议纪要：'},
];
export default function MultiagentChat({options,canConfigure=false}:{options?:ReactNode;canConfigure?:boolean}={}) {
  const composer=useRef<HTMLFormElement>(null);
  function startWith(text:string){
    if(question||busy)return;
    setQuestion(text);
    requestAnimationFrame(()=>{const input=composer.current?.querySelector('textarea');input?.focus();input?.setSelectionRange(text.length,text.length);});
  }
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
              if (event.event === 'start') {
                update(turn => ({ ...turn, model: event.mode === 'deepseek' ? event.model : undefined,
                  progress: [...turn.progress, '已接收任务'] }));
              } else if (event.event === 'approval') {
                update(turn => ({...turn, approvals: [...(turn.approvals ?? []), event]}));
              } else if (event.event === 'approval_closed') {
                update(turn => ({...turn, approvals: turn.approvals?.filter(item => item.id !== event.id)}));
              } else if (event.event === 'project') {
                update(turn => ({ ...turn, project: event.project }));
              } else if (event.event === 'answer') {
                settled = true;
                update(turn => ({ ...turn, answer: event.text, sources: event.sources, project: event.project ?? turn.project,
                  notes: Array.isArray(event.review_notes) ? event.review_notes : undefined }));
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
                const progress = event.event === 'child_start' ? '资料审阅员已开始'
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

  return <section className="yai-chat" aria-label="主智能体">
    {status?.mode === 'fixture' && <Alert showIcon type="info" message="合成模型演示"
      description="可用演示资料试问「核对报销规则，并汇总合成报销台账的金额」。" />}
    {status && !status.available && <Alert type="info" showIcon
      message={status.reason==='runtime'?'主智能体服务还未就绪，请联系管理员检查运行环境。':canConfigure?'选择一个支持工具调用的 DeepSeek 模型，即可开始对话。':'请联系管理员配置主智能体模型，或选择已发布的项目。'}
      action={canConfigure && status.reason!=='runtime' && <Button type="primary" href="?page=extensions&tab=model">配置主智能体模型</Button>}/>}
    {error && <Alert type="error" showIcon message={error} />}
    <div role="log" aria-label="主智能体对话" aria-live="polite">
      {turns.map((turn, index) => <article key={index}>
        <p className="yai-question">{turn.question}</p>
        <Space className="yai-process" wrap size={[4, 6]}>
          {turn.model && <Tag color="blue" bordered={false}>DeepSeek · {turn.model}</Tag>}
          {[...new Set(turn.progress)].map(step => <Tag key={step}>{step}</Tag>)}
        </Space>
        {busy && index === turns.length - 1 && !turn.approvals?.length && !turn.answer && !turn.error && <TaskProgress/>}
        {busy && index === turns.length - 1 && turn.approvals?.map(item => <div key={item.id} className="panel">
          <strong>确认调用 · {item.name}</strong>
          <p>请核对将发送的参数。确认后会立即调用该服务。</p>
          <pre style={{whiteSpace: 'pre-wrap', overflowWrap: 'anywhere'}}>{JSON.stringify(item.arguments, null, 2)}</pre>
          <Space><Button type="primary" onClick={() => void decide(item.id, true)}>确认调用</Button>
          <Button onClick={() => void decide(item.id, false)}>拒绝</Button></Space>
        </div>)}
        {!!turn.notes?.length && <Alert showIcon type="warning" message="有数字需要复核"
          description={turn.notes.map((note, i) => <div key={i}>{note}</div>)}/>}
        {turn.answer && <div className="yai-answer">
          <strong>{turn.project?.run_status === 'succeeded' ? '本次运行结果' : '主智能体'}</strong>
          <AnswerBody text={turn.answer}/>
        </div>}
        {turn.project && <ProjectResult key={turn.project.run_id} receipt={turn.project} settled={!!turn.answer || !!turn.error} />}
        {!!turn.sources?.length && <details>
          <summary>查看工具记录的 {turn.sources.length} 条来源</summary>
          <ul style={{ overflowWrap: 'anywhere' }}>
            {turn.sources.map(source => <li key={source.ref}>
              <a href={source.href} target="_blank" rel="noreferrer">
                {source.name || (source.kind === 'agent' ? '智能体运行' : source.kind === 'table' ? '数据版本' : '知识版本')}
              </a><span className="yai-source-ref">{source.ref}</span>
            </li>)}
          </ul>
        </details>}
        {turn.error && <Alert type="error" showIcon message={turn.error} />}
      </article>)}
    </div>
    <form className="yai-prompt" ref={composer} onSubmit={event=>{event.preventDefault();if(status?.available&&!busy&&question.trim())void send();}}>
      <Input.TextArea aria-label="向主智能体提问" placeholder={turns.length?'接着提问，或输入下一个任务':'输入任务，或粘贴需要处理的材料…'} value={question}
        maxLength={3000} autoSize={{minRows:3,maxRows:8}} onChange={event=>setQuestion(event.target.value)}
        onKeyDown={event=>{if(event.key==='Enter'&&(event.ctrlKey||event.metaKey)&&!event.nativeEvent.isComposing){
          event.preventDefault();if(!busy&&question.trim()&&status?.available)void send();
        }}}/>
      <div className="yai-prompt-controls">
        {options}
        {canConfigure&&<span className="yai-tools">
          <Tooltip title="配置主智能体模型"><a href="?page=extensions&tab=model" aria-label="配置主智能体模型"><ControlOutlined/></a></Tooltip>
          <Tooltip title="插件市场"><a href="?page=extensions&tab=market" aria-label="插件市场"><ShopOutlined/></a></Tooltip>
        </span>}
        <span className="yai-prompt-limit" aria-live="polite">{question.length>2400?question.length+' / 3000':''}</span>
        <Button htmlType="submit" aria-label="发送" title="发送 (Ctrl + Enter)" type="primary" icon={<ArrowUpOutlined/>} loading={busy} disabled={!status?.available||!question.trim()}>发送</Button>
      </div>
    </form>

    {!turns.length&&!question&&!busy&&status?.available&&<div className="yai-starters" aria-label="示例任务">
      {starters.map(row=><button key={row.title} type="button" onClick={()=>startWith(row.text)}>{row.icon}{row.title}</button>)}
    </div>}
    {!turns.length&&status?.available&&<p className="yai-draft-hint">可复用的任务可以先试跑私有草稿，发布由你确认。</p>}
  </section>;
}

