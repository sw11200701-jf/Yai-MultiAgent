'use client';
import {useEffect,useRef,useState} from 'react';
import {Button,Select,Skeleton,Tag} from 'antd';
import {DatabaseOutlined,HistoryOutlined,ReloadOutlined,RobotOutlined} from '@ant-design/icons';
import {currentIdentityEpoch,Json,list,reportClientError,send} from '@/lib/api';
import {formatError,type FormattedError} from '@/lib/errors';
import {canOpenPage} from '@/lib/permissions';
import {toMessageEnvelope} from '@/lib/workflow/messages';
import {Modal} from 'antd';
import {HarnessModel} from './harness-settings';
import MultiagentChat from './multiagent-chat';
import {conversationChoices} from '@/lib/conversation-home';
import type {MessageDraft} from '@/lib/workflow/types';
import {useSession} from './auth-gate';
import ConversationComposer from './conversation-composer';
import {runHref} from '@/lib/run-links';
import {ErrorBanner} from './shared';
import RunAnswer from './run-answer';
const MAIN_AGENT = 'zhangpu-main';

export default function HomeWorkspace({onNavigate}:{onNavigate:(page:string)=>void}){
 const {session,permissionsChecking}=useSession();
 const scope=`${currentIdentityEpoch()}:${session.user.tenant_id}:${session.user.workspace_id}:${session.user.id}:${[...(session.user.permissions||[])].sort().join(',')}`;
 return <Conversation key={scope} user={session.user} permissionsChecking={permissionsChecking} onNavigate={onNavigate}/>;
}
function Conversation({user,permissionsChecking,onNavigate}:{user:Json;permissionsChecking:boolean;onNavigate:(page:string)=>void}){
 const can=(page:string)=>!permissionsChecking&&canOpenPage(user,page),identityKey=String(currentIdentityEpoch()),active=useRef(true);
 const [modelOpen,setModelOpen]=useState(false),[revision,setRevision]=useState(0),[mainBusy,setMainBusy]=useState(false);
 const [agents,setAgents]=useState<Json[]>([]),[loading,setLoading]=useState(true),[attempt,setAttempt]=useState(0),[agentId,setAgentId]=useState(MAIN_AGENT);
 const [error,setError]=useState<string|FormattedError>(''),[busy,setBusy]=useState(false),[lastAttempt,setLastAttempt]=useState<{message:MessageDraft;agentId:string;kind:'agent'|'workflow'}>(),[run,setRun]=useState<Json>();
 const [missingReceipt, setMissingReceipt] = useState(false);
 useEffect(()=>{active.current=true;return()=>{active.current=false;};},[]);
 useEffect(()=>{
  if(permissionsChecking)return;
  const epoch=currentIdentityEpoch(),controller=new AbortController();
  const current=()=>!controller.signal.aborted&&epoch===currentIdentityEpoch();
  setLoading(true);setError('');setAgents([]);
  void list('/agents/conversations',{signal:AbortSignal.any([controller.signal,AbortSignal.timeout(15000)])}).then(values=>{
    if(!current())return;
    const choices=conversationChoices(values);setAgents(choices);
    setAgentId(previous=>previous===MAIN_AGENT||choices.some(choice=>choice.id===previous)?previous:MAIN_AGENT);
  },e=>{
    if(!current())return;
    const value=formatError(e);
    setError(value);
    const code=e?.name==='TimeoutError'?'CONVERSATION_LIST_TIMEOUT':e instanceof TypeError?'CONVERSATION_LIST_NETWORK':undefined;
    if(code)void reportClientError(code).then(reference=>{if(current()&&reference)setError({...value,request_id:reference});});
  }).finally(()=>{if(current())setLoading(false);});
  return()=>controller.abort();
 },[permissionsChecking,attempt]);
 const selected=agents.find(value=>value.id===agentId);
 const inputSchema=selected?.input_schema;
 useEffect(()=>{
   setRun(undefined);setMissingReceipt(false);setLastAttempt(undefined);
 },[agentId]);
 const project = selected ? {id:selected.id, kind:selected.kind==='workflow'?'workflow' as const:'agent' as const} : undefined;
 async function execute(draft:MessageDraft,inputs:Json):Promise<boolean>{
  const chosen=selected;
  if(!active.current||identityKey!==String(currentIdentityEpoch())||!chosen||permissionsChecking||busy||run&&['queued','running','pending','resuming','outcome_unknown'].includes(run.status))return false;
  if(chosen.access?.execute!==true){setError('当前账号还不能使用这个项目，请联系项目负责人开通权限。');return false;}
  const epoch=currentIdentityEpoch(),current=()=>active.current&&epoch===currentIdentityEpoch();
  const target=chosen.kind==='workflow'?{workflow_id:chosen.id}:{agent_id:chosen.id,agent_version_id:chosen.conversation_version_id};
  setLastAttempt({message:draft,agentId:chosen.id,kind:chosen.kind==='workflow'?'workflow':'agent'});setBusy(true);setError('');setRun(undefined);setMissingReceipt(false);
  try{const value=await send('/runs',{...target,inputs,message:toMessageEnvelope(draft)});if(current())setRun(value);return true;}
  catch(e){
    if(current()){
      const reason=formatError(e);
      const lost=e instanceof TypeError || (e as Json)?.name==='TimeoutError' || (e as Json)?.status>=500
        || ['OUTCOME_UNKNOWN','LEASE_LOST','REQUEST_OUTCOME_UNCONFIRMED'].includes(reason.code || '');
      setMissingReceipt(lost);
      setError(lost ? {...reason,message:'消息可能已经送达，请先核对运行记录，避免重复发送。'} : reason);
    }
    return false;
  }
  finally{if(current())setBusy(false);}
 }
 const choices=<div className="chat-composer-options">
   <Select aria-label="选择智能体或工作流" placeholder="选择已发布的智能体或工作流" value={agentId} disabled={mainBusy||busy||!!run&&['queued','running','pending','resuming','outcome_unknown'].includes(run.status)} onChange={id=>{setError('');setAgentId(id);}} options={[{value:MAIN_AGENT,label:'主智能体'},...agents.map(a=>({value:a.id,label:`${a.name} · ${a.kind==='workflow'?'工作流':a.workflow_agent?'带工作流的智能体':'智能体'}`}))]}/>
   <Button type="text" icon={<ReloadOutlined/>} aria-label="刷新对话助手" disabled={mainBusy||busy||!!run&&['queued','running','pending','resuming'].includes(run.status)} onClick={()=>{setAttempt(value=>value+1);setRevision(value=>value+1);}}/>
 </div>;
 const shortcuts=[
   {page:'data',label:'数据中心',icon:<DatabaseOutlined/>},
   {page:'agents',label:'AI 工作室',icon:<RobotOutlined/>},
 ].filter(({page})=>can(page));
 return <div className="home-stack">
  <section className="home-hero conversation-hero">
    <span className="conversation-orbit" aria-hidden="true"><span/></span>
    <div className="conversation-heading">
      <div><h1>有什么可以帮你？</h1><p>选择智能体或已发布工作流，开始处理你的任务。</p></div>
      {can('runs')&&<Button icon={<HistoryOutlined/>} href={runHref(project)} target="_blank" rel="noopener noreferrer">{project?'项目运行记录':'运行记录'}</Button>}
    </div>
    <ErrorBanner error={error}/>
    {missingReceipt && error && can('runs') && <Button href={runHref(project)} target="_blank" rel="noopener noreferrer">核对运行记录</Button>}
    {choices}
    <div hidden={agentId!==MAIN_AGENT}><MultiagentChat canConfigure={can('extensions')} onSetup={()=>setModelOpen(true)}
      revision={revision} onBusy={setMainBusy}/></div>
    {can('extensions')&&modelOpen&&<Modal title="配置主智能体模型" open centered footer={null} onCancel={()=>setModelOpen(false)}>
      <HarnessModel onManage={()=>{setModelOpen(false);onNavigate('models');}} onApplied={()=>{setModelOpen(false);setRevision(v=>v+1);}}/>
    </Modal>}
    {agentId!==MAIN_AGENT&&<>
      {loading&&<Skeleton active paragraph={{rows:2}}/>}
      {selected&&<ConversationComposer key={JSON.stringify([identityKey,agentId,selected?.conversation_version_id])} identityKey={identityKey} schema={inputSchema} disabled={selected?.access?.execute!==true||permissionsChecking||!!run&&run.status==='outcome_unknown'} busy={busy||!!run&&['queued','running','pending','resuming'].includes(run.status)} execute={execute}/>}

    </>}
  </section>
  {!run&&shortcuts.length>0&&<section className="panel conversation-shortcuts">
    <h2>常用入口</h2>{shortcuts.map(({page,label,icon})=><Button key={page} icon={icon} onClick={()=>onNavigate(page)}>{label}</Button>)}
  </section>}
  {agentId!==MAIN_AGENT&&run&&<section className="panel">{lastAttempt&&<div className="chat-sent-message"><p>{lastAttempt.message.text||({image:'图片消息',audio:'语音消息',file:'文件消息',mixed:'附件消息'} as Json)[lastAttempt.message.type]}</p>{lastAttempt.message.attachments.map(a=><Tag key={a.id}>{a.filename}</Tag>)}</div>}
    <RunAnswer key={run.id} run={run} update={setRun} canRead={can('runs')}
      scope={lastAttempt ? {kind:lastAttempt.kind,id:lastAttempt.agentId} : undefined}/>
  </section>}
 </div>;
}
