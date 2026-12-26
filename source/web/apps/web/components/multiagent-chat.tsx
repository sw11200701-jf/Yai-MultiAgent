'use client';
import type {ReactNode} from 'react';
import {App, Dropdown, Modal, Popconfirm} from 'antd';
import {ArrowUpOutlined, AuditOutlined, CloseOutlined, CommentOutlined, EditOutlined, FormOutlined, LineChartOutlined, PartitionOutlined, SettingOutlined} from '@ant-design/icons';
import TaskSources from './task-sources';
import AnswerTools from './answer-tools';
import {AnswerSources,readableAnswer,type Source} from './answer-sources';


import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Input, Space, Tag } from 'antd';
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

const starters=[
  {title:'预测现金流',icon:<LineChartOutlined/>,text:'请查找资金收支台账，按周预测未来四周的可用现金。用表格列出期初余额、预计流入、预计流出和期末余额，标明可能出现缺口的日期。只使用有依据的数据，缺少资料时先问我。'},
  {title:'审核报销',icon:<AuditOutlined/>,text:'请对照已发布的差旅报销制度，核对本月报销台账。按单据列出疑点、对应条款和需要补交的凭证，并注明来源。找不到依据的项目请标为待确认。'},
  {title:'对比融资方案',icon:<PartitionOutlined/>,text:'请根据可查到的融资报价，对比各方案的实际到账金额、综合成本和提前还款限制，先说主要差异，再用表格列出依据和需要确认的问题。不要补造缺失的数据。'},
];
function ApprovalParameters({data}:{data:Json}){
  const fields=Object.entries(data||{});
  if(!fields.length)return <p>本次没有附加参数。</p>;
  return <dl className="approval-input">{fields.map(([name,value])=>
    <div key={name}><dt>{name}</dt><dd>{typeof value==='string'&&value?value:JSON.stringify(value,null,2)}</dd></div>)}</dl>;
}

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

function ProjectResult({ receipt, settled, canSeeRuns, canSeeProjects }: { receipt: ProjectReceipt; settled: boolean; canSeeRuns:boolean; canSeeProjects:boolean }) {
  const [latest, setLatest] = useState<string>();
  const status = latest ?? receipt.run_status;
  // A long trial can outlive the chat response. Follow its original ID only.
  useEffect(() => {
    if (!canSeeRuns || !settled || !['queued', 'running', 'resuming'].includes(receipt.run_status)) return;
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
  }, [canSeeRuns, settled, receipt.run_id, receipt.run_status]);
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
      <p>{canSeeRuns?'请先查看本次运行，核对结果后再决定是否重试，避免重复提交。':'请联系项目负责人核对处理结果，暂时不要重复发送。'}</p>}
    {canSeeRuns && status === 'failed' && <p>打开本次运行可查看出错的步骤和原因。</p>}
    <div className={styles.actions}>
      {canSeeRuns && <a href={runHref(receipt, receipt.run_id)} target="_blank" rel="noreferrer">查看本次运行</a>}
      {canSeeProjects && <a href={editor} target="_blank" rel="noreferrer">{draft ? '查看和编辑草稿' : '查看项目'}</a>}
      {draft && <span>{canSeeProjects?'仅自己可见，需要发布时请在 AI 工作室确认。':'草稿仅自己可见，尚未发布。'}</span>}
    </div>
  </section>;
}

type Approval = { id: string; name: string; arguments: Json };
// Quoting stays local to this turn. Include an answer only when the user
// explicitly chooses it. Never put a quote into the next turn's recent_questions.
function composeMessage(question:string,excerpt?:string){
  if(!excerpt)return question;
  return '以下是我引用的回答，仅作参考：\n'+excerpt.split('\n').map(line=>'> '+line).join('\n')+'\n\n我的问题：\n'+question;
}

function AnswerExcerpt({text,remove,pick}:{text:string;remove?:()=>void;pick?:()=>void}){
  return <div className="answer-excerpt" aria-label="引用的回答">
    <details>
      <summary><span>引用回答</span> <span>{text.slice(0,92)}</span></summary>
      <p>{text}</p>
    </details>
    {pick&&<Button type="text" size="small" onClick={pick}>选片段</Button>}
    {remove&&<Button type="text" size="small" onClick={remove} icon={<CloseOutlined/>} title="移除引用" aria-label="移除引用"/>}
  </div>;
}

function PickExcerpt({text,question,choose,close}:{
  text:string;question:string;choose:(text:string)=>void;close:()=>void;
}){
  const [part,setPart]=useState('');
  const remaining=3000-composeMessage(question,part).length;
  const enough=remaining>=(question.trim()?0:1);
  return <Modal title="选择要引用的内容" open centered width={590} onCancel={close}
    okButtonProps={{disabled:!part||!enough}} okText="引用选中内容" cancelText="取消"
    onOk={()=>{if(part&&enough)choose(part);}}>
    <p>在下方选中要提问的片段。引文和问题合计最多 3000 字。</p>
    <textarea className="pick-excerpt" aria-label="回答原文" readOnly rows={11} value={text}
      onSelect={event=>{
        const area=event.currentTarget;
        setPart(text.slice(area.selectionStart,area.selectionEnd).trim());
      }}/>
    <div className="excerpt-info" role="status">
      {!part?'尚未选中内容':!enough?'所选内容较长，请缩小选择范围。':'已选 '+part.length+' 字，还可输入 '+remaining+' 字'}
    </div>
  </Modal>;
}


type Turn = { question: string; excerpt?:string; progress: string[]; answer?: string; model?: string; sources?: Source[]; error?: string; approvals?: Approval[]; project?: ProjectReceipt; notes?: string[] };

const modelIssue:Record<string,string>={
  runtime:'主智能体运行服务未就绪，请联系管理员检查安装。',
  tools:'已找到 DeepSeek，但现有模型未开启工具调用。',
  choose:'有多个可用模型，请为主智能体选择一个。',
  credential:'主智能体无法读取密钥，请管理员检查模型平台或启动设置。',
  selection:'原来选择的模型已停用或不可用，请重新选择。',
  model:'暂未找到已授权、支持工具调用的 DeepSeek 官方模型。',
};
export default function MultiagentChat({canConfigure=false, onSetup, revision=0, onBusy, onDraft, header, onThread, onAvailability, knowledge=false, databases=false, hasAlternatives=false, canSeeRuns=false, canSeeProjects=false}:{
  canSeeRuns?:boolean;canSeeProjects?:boolean;
  header?:ReactNode;onThread?:(active:boolean)=>void;onAvailability?:(available?:boolean)=>void;
  knowledge?:boolean;databases?:boolean;hasAlternatives?:boolean;
  canConfigure?:boolean; onSetup?:()=>void; revision?:number; onBusy?:(value:boolean)=>void; onDraft?:(value:boolean)=>void;
}={}) {
  const [status, setStatus] = useState<Json>();
  const [question, setQuestion] = useState('');
  const [excerpt,setExcerpt]=useState('');
  const [picking,setPicking]=useState('');
  const total=composeMessage(question,excerpt).length;
  function clearExcerpt(){setExcerpt('');setPicking('');}
  const [turns, setTurns] = useState<Turn[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const run = useRef<AbortController | null>(null);
  const scope = useRef<string | undefined>(undefined);
  useEffect(()=>{onBusy?.(busy);},[busy,onBusy]);

  useEffect(()=>{onDraft?.(!!question.trim()||!!excerpt);},[question,excerpt,onDraft]);
  const decisions=useRef(new Set<string>());
  const [deciding,setDeciding]=useState<string[]>([]);
  async function decide(id: string, approved: boolean) {
    if(decisions.current.has(id))return;
    decisions.current.add(id);setDeciding([...decisions.current]);
    try {
      await post('/multiagent/confirmations/' + encodeURIComponent(id), {approved});
      setTurns(values => values.map(turn => ({...turn, approvals: turn.approvals?.filter(item => item.id !== id)})));
    } catch (cause) {
      setError(errorMessage(cause));
    }finally{
      decisions.current.delete(id);setDeciding([...decisions.current]);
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
          setTurns([]);clearExcerpt();
          setQuestion('');
          setError('授权范围已更新，请重新提问。');
        }
        scope.current = current.scope_epoch;
        setStatus(current);
      } catch (error) {
        if (!controller.signal.aborted) {
          if ([401, 403, 404].includes((error as Json)?.status)) {
            run.current?.abort();
            setTurns([]);clearExcerpt();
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
  }, [revision]);

  async function send() {
    if (!status?.available || !question.trim() || total>3000 || run.current) return;
    const controller = new AbortController();
    run.current = controller;
    const epoch = currentIdentityEpoch();
    const recentQuestions = turns.filter(turn => turn.answer).slice(-3).map(turn => turn.question.slice(0, 1000));
    const update = (patch: (turn: Turn) => Turn) => {
      if (epoch !== currentIdentityEpoch() || controller.signal.aborted) return;
      setTurns(values => [...values.slice(0, -1), patch(values[values.length - 1])]);
    };
    setTurns(values => [...values.slice(-19), { question, excerpt, progress: [] }]);
    clearExcerpt();
    setQuestion('');
    setBusy(true);
    try {
      await request('/multiagent/tasks', {
        method: 'POST',
        signal: controller.signal,
        body: JSON.stringify({ message: composeMessage(question,excerpt), recent_questions: recentQuestions }),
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
                  setTurns([]);clearExcerpt();
                  setQuestion('');
                  setError(errorMessage(event.message));
                } else {
                  update(turn => ({ ...turn, error: errorMessage(event.message) }));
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

  const {message:notice}=App.useApp();
  const form=useRef<HTMLFormElement>(null);
  const last=useRef<HTMLElement>(null);
  const events=useRef<HTMLDivElement>(null);
  useEffect(()=>{onThread?.(turns.length>0);},[turns.length,onThread]);
  useEffect(()=>{onAvailability?.(status?.available);},[status?.available,onAvailability]);
  const latest=turns[turns.length-1];
  // Keep the beginning of a long answer in view. Do not chase each update
  // or pull someone back to the bottom while they read earlier answers.
  useEffect(()=>{
    const active=last.current;
    if(!active||active.closest('[hidden]'))return;
    const container=active.closest('main');
    if(container && active.getBoundingClientRect().top>=container.getBoundingClientRect().top-40)
      active.scrollIntoView({block:'start'});
  },[latest?.question, latest?.approvals?.length, !!latest?.answer, !!latest?.error]);
  function focus(){
    const input=form.current?.querySelector('textarea');
    if(!input)return;
    requestAnimationFrame(()=>{
      input.focus({preventScroll:true});
      input.setSelectionRange(input.value.length,input.value.length);
      input.scrollIntoView({block:'nearest'});
    });
  }
  function insert(text:string){
    if(busy)return false;
    const next=question?question.trimEnd()+'\n'+text:text;
    if(composeMessage(next,excerpt).length>3000){void notice.info('内容超过 3000 字，请先缩短输入。');return false;}
    setQuestion(next);focus();return true;
  }
  function quote(text:string){
    if(busy)return;
    if(composeMessage(question,text).length>(question.trim()?3000:2870)){setPicking(text);return;}
    setExcerpt(text);focus();
  }
  const connected=status?.available===true;
  const waitingForSetup=status?.available===false&&!canConfigure&&!busy&&!question&&!turns.length;
  return <section className="yai-chat" aria-label="主智能体">
    <div role="log" ref={events} aria-label="主智能体对话" aria-live="polite">
      {turns.map((turn,index)=>{
        const running=busy && index===turns.length-1 && !turn.answer && !turn.error;
        const acting=running&&!!turn.approvals?.length;
        const progress=[...new Set(turn.progress)];
        return <article key={index} ref={index===turns.length-1?last:undefined}>
          <div className="yai-question">
            {turn.excerpt&&<AnswerExcerpt text={turn.excerpt}/>}
            {turn.question}
          </div>
          <div className="answer-head">
            <span className="task-y" aria-hidden>Y</span>
            <strong>{acting?'请确认下一步':running?(turn.progress.at(-1)||'正在准备'):
              turn.error?'任务未完成':turn.project?.run_status==='succeeded'?'本次运行结果':'主智能体'}</strong>
            {turn.model&&<span className="answer-model">DeepSeek · {turn.model}</span>}
          </div>
          {running && !acting && <TaskProgress/>}
          {acting && turn.approvals?.map(item=><section key={item.id} className="confirm-call">
            <strong>即将调用「{item.name}」</strong>
            <p>请核对要发送的内容。确认后会立即调用该服务。</p>
            <ApprovalParameters data={item.arguments}/>
            <Space wrap><Button type="primary" loading={deciding.includes(item.id)} onClick={()=>void decide(item.id,true)}>确认调用</Button>
            <Button disabled={deciding.includes(item.id)} onClick={()=>void decide(item.id,false)}>拒绝</Button></Space>
          </section>)}
          {!!turn.notes?.length&&<Alert showIcon type="warning" message="有数字需要复核"
            description={turn.notes.map((note,i)=><div key={i}>{note}</div>)}/>}
          {turn.answer&&(turn.sources?.length?<AnswerSources text={turn.answer} sources={turn.sources}/>:
            <div className="yai-answer"><AnswerBody text={turn.answer}/></div>)}
          {turn.error&&<Alert type="error" showIcon message={turn.error}/>}
          {progress.length>0&&<details className="process-check">
            <summary>查看处理过程</summary>
            <ol className="yai-process">{progress.map(step=><li key={step}><Tag>{step}</Tag></li>)}</ol>
          </details>}
          {turn.project && <ProjectResult canSeeRuns={canSeeRuns} canSeeProjects={canSeeProjects} key={turn.project.run_id} receipt={turn.project} settled={!!turn.answer||!!turn.error}/>}
          {!running&&<div className="answer-next">
            {turn.answer&&<AnswerTools text={readableAnswer(turn.answer,turn.sources)}/>}
            <button type="button" disabled={busy||!!question.trim()||!!excerpt} onClick={()=>{setQuestion(turn.question);setExcerpt(turn.excerpt||"");focus();}}>
              <EditOutlined/>修改原问题
            </button>
            {turn.answer&&<button type="button" disabled={busy} title="引用这份回答，再写下你的问题"
              onClick={()=>quote(readableAnswer(turn.answer!,turn.sources))}>
              <CommentOutlined/>引用这份回答
            </button>}
          </div>}
        </article>;
      })}
    </div>
    {error && <Alert type="error" showIcon message={error}/>}
    <form ref={form} className="task-box primary-box" data-idle={waitingForSetup} onSubmit={event=>{event.preventDefault();void send();}}>
      {header}
      {status?.mode==='fixture'&&<Alert showIcon type="info" message="合成模型演示"
        description="可用演示资料试问「核对报销规则，并汇总合成报销台账的金额」。"/>}
      {waitingForSetup&&<p role="status">主智能体暂不可用。{hasAlternatives?'你可以直接使用下方的项目。':'请联系管理员确认是否已为你开通可用的模型或助手。'}</p>}
      {status&&!status.available&&!waitingForSetup&&<Alert type="warning" showIcon
        message={canConfigure?modelIssue[status.reason]||modelIssue.model:'主智能体暂时无法使用。'+(hasAlternatives?'可以先切换到其他助手。':'请联系管理员检查模型设置。')}
        action={canConfigure&&onSetup&&status.reason!=='runtime'&&<Button onClick={onSetup}>
          {status.reason==='tools'?'使用已有平台':'选择模型'}</Button>}/>}
      <div className="primary-writing" hidden={waitingForSetup}>
      {!!excerpt&&<AnswerExcerpt text={excerpt} remove={()=>{clearExcerpt();focus();}} pick={()=>setPicking(excerpt)}/>}
      {!!picking&&<PickExcerpt text={picking} question={question} close={()=>setPicking('')}
        choose={value=>{setPicking('');setExcerpt(value);focus();}}/>}
      <Input.TextArea aria-label="向主智能体提问" variant="borderless"
        placeholder={excerpt?'针对引用的内容，你想确认什么？':turns.length?'继续提问，或引用上面的回答':'描述你的任务，或选一份资料开始提问…'}
        value={question} maxLength={3000} autoSize={{minRows:turns.length?2:3,maxRows:8}}
        onChange={event=>setQuestion(event.target.value)}
        onKeyDown={event=>{if(event.key==='Enter'&&!event.shiftKey&&!event.repeat&&!event.nativeEvent.isComposing&&event.keyCode!==229){
          event.preventDefault();if(!busy&&question.trim()&&connected)void send();
        }}}/>
      {total>3000&&<p className="over-limit" role="alert">引文和问题合计超过 3000 字，请缩短问题或只引用一段。</p>}
      <div className="chat-composer-controls" data-live={busy}>
        {(knowledge||databases)&&<TaskSources knowledge={knowledge} databases={databases} disabled={busy} insert={insert}/>}
        {canConfigure&&<Dropdown trigger={['click']} disabled={busy} menu={{items:[
          {key:'model',label:'配置主智能体模型',onClick:()=>onSetup?.()},
          {key:'tools',label:<a href="?page=extensions&tab=market" target="_blank" rel="noopener noreferrer">插件市场</a>},
        ]}}><Button type="text" aria-label="主智能体设置" title="模型和插件" icon={<SettingOutlined/>}/></Dropdown>}
        {!!turns.length&&<Popconfirm title="开始新对话？" description="将清空此页对话和未发送的内容，项目运行记录会保留。"
          okText="开始新对话" cancelText="保留对话" disabled={busy}
          onConfirm={()=>{if(!run.current){setTurns([]);clearExcerpt();setQuestion('');setError('');focus();}}}>
          <Button type="text" aria-label="开始新对话" title="开始新对话" icon={<FormOutlined/>} disabled={busy}/>
        </Popconfirm>}
        <span className="chat-composer-status">
          {total>2400||excerpt?total+' / 3000':busy?'处理中…':'Shift + Enter 换行'}
        </span>
        <Button className="task-send" htmlType="submit" shape="circle" aria-label="发送" title="回车发送，Shift + 回车换行"
          type="primary" icon={<ArrowUpOutlined/>} loading={busy} disabled={!connected||!question.trim()||total>3000}/>
      </div>
      </div>
    </form>
    {!turns.length&&status?.available&&<section className="task-options" aria-label="任务示例">
      <div className="task-options-label"><span>试试这些任务</span></div>
      <div className="task-list">
        {starters.map((item,i)=><button className="task-tile" data-tint={i} key={item.title}
          type="button" disabled={busy} title={item.text} aria-label={item.title} onClick={()=>insert(item.text)}>
          <span className="task-symbol">{item.icon}</span>
          <span className="task-summary"><strong>{item.title}</strong><small>
            {['按周查看余额和资金缺口','对照制度标出疑点','比较到账金额和成本'][i]}
          </small></span>
          <ArrowUpOutlined className="task-forward" rotate={45}/>
        </button>)}
      </div>
    </section>}
  </section>;
}
