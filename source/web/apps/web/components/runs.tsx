'use client';
import { menuLabels } from '@/lib/ui-labels';
import { formatError, type FormattedError } from '@/lib/errors';
import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Collapse, Space, Table, Tag } from 'antd';
import { ReloadOutlined, StopOutlined } from '@ant-design/icons';
import { Json, list, request, send, time, currentIdentityEpoch } from '@/lib/api';
import { Artifacts, ErrorBanner, JsonView, PageTitle, Status } from './shared';
import DatasetResult from './dataset-result';
import RunRetentionSummary from './run-retention-summary';
import { PresentationResult } from './workflow-studio/presentation-result';
import {useSession} from './auth-gate';
import {runHref, runInScope, selectedRunAsset} from '@/lib/run-links';
import RunEventLinks from './run-event-links';
import RunHistory from './run-history';
import type { RunEventPage, StudioEvent } from '@/lib/workflow/types';

type EventOverview = { id: string; cursor: number; items: StudioEvent[] };

async function readOverview(id: string, signal: AbortSignal, previous?: EventOverview): Promise<EventOverview> {
  const items = previous?.items.slice() ?? [];
  let cursor = previous?.cursor ?? 0;
  while (true) {
    const page = await request<RunEventPage>(`/runs/${encodeURIComponent(id)}/events?overview=true&after=${cursor}&limit=200`, {signal});
    items.push(...page.items);
    const next = page.last_sequence ?? cursor;
    if (!page.has_more) return previous && next === previous.cursor ? previous : { id, cursor: next, items };
    if (next <= cursor) throw Error('节点记录加载中断，请刷新后重试。');
    cursor = next;
  }
}
export default function Runs({onNavigate}:{onNavigate?:(page:string)=>unknown}={}) {
  const {session,permissionsChecking}=useSession();
  const scope = typeof window === 'undefined' ? undefined : selectedRunAsset(location.search);
  const filter = scope ? '?' + new URLSearchParams({[scope.kind + '_id']: scope.id}).toString() : '';
  const scopeName = scope?.kind === 'workflow' ? '工作流' : '智能体';
  const [assetName, setAssetName] = useState('');
  useEffect(() => {
    setAssetName('');
    if (!scope || permissionsChecking) return;
    const controller = new AbortController();
    const path = scope.kind === 'workflow' ? '/workflows/' : '/agents/';
    request(path + encodeURIComponent(scope.id), {signal: controller.signal}).then(value => {
      if (!controller.signal.aborted && typeof value.name === 'string') setAssetName(value.name);
    }).catch(() => {});
    return () => controller.abort();
  }, [filter, session.user.id, session.workspace?.id, permissionsChecking]);
  const [runs, setRuns] = useState<Json[]>([]); const [selected, setSelected] = useState<Json>(); const [events, setEvents] = useState<StudioEvent[]>([]); const [artifacts, setArtifacts] = useState<Json[]>([]); const [dataset, setDataset] = useState<Json>(); const [error, setError] = useState<string|FormattedError>(''); const [loading, setLoading] = useState(false);
  const [controlBusy,setControlBusy]=useState('');const [listLoading,setListLoading]=useState(true),[listReady,setListReady]=useState(false);
  const alive=useRef(true),reads=useRef(0),lists=useRef(0),control=useRef(false),poll=useRef(false);
  const overview=useRef<EventOverview | undefined>(undefined);
  const detailRequest=useRef<AbortController | undefined>(undefined);
  function clear(){reads.current++;lists.current++;detailRequest.current?.abort();overview.current=undefined;setRuns([]);setSelected(undefined);setEvents([]);setArtifacts([]);setDataset(undefined);setControlBusy('');}
  async function load() {const ticket=++lists.current,epoch=currentIdentityEpoch();setListLoading(true);setError('');try {const r=await list('/runs' + filter);if(alive.current&&ticket===lists.current&&epoch===currentIdentityEpoch()){setRuns(r.slice().sort((a,b)=>String(b.created_at||'').localeCompare(String(a.created_at||''))));setListReady(true);}}catch(e){if(alive.current&&ticket===lists.current&&epoch===currentIdentityEpoch()){clear();setListReady(false);setListLoading(false);setError(formatError(e));}}finally{if(alive.current&&ticket===lists.current&&epoch===currentIdentityEpoch())setListLoading(false);}}
  async function detail(id:string,quiet=false){
    const ticket=++reads.current,epoch=currentIdentityEpoch();const current=()=>alive.current&&ticket===reads.current&&epoch===currentIdentityEpoch();
    detailRequest.current?.abort();
    const controller=new AbortController();
    detailRequest.current=controller;
    const {signal}=controller;
    if(!quiet){overview.current=undefined;setError('');setLoading(true);setSelected(undefined);setEvents([]);setArtifacts([]);setDataset(undefined);}
    try{
      const safe=encodeURIComponent(id);
      const [r,e,a]=await Promise.all([request(`/runs/${safe}`,{signal}),readOverview(id, signal, overview.current?.id===id ? overview.current : undefined),list(`/runs/${safe}/artifacts`,{signal})]);
      if (scope && !runInScope(r, scope)) throw Error('此运行不属于当前资产');
      const d=r.dataset_id?await request(`/datasets/${encodeURIComponent(r.dataset_id)}`,{signal}):undefined;
      if(current()){overview.current=e;setSelected(r);setEvents(e.items);setArtifacts(a);setDataset(d);}
    }catch(e){if(current()){overview.current=undefined;setSelected(undefined);setEvents([]);setArtifacts([]);setDataset(undefined);setError(formatError(e));}}
    finally{controller.abort();if(current())setLoading(false);}
  }
  async function act(action:'resume'|'cancel'){
    if(!selected||control.current||selected.capabilities?.[action==='resume'?'can_resume':'can_cancel']!==true)return;
    const id=selected.id,epoch=currentIdentityEpoch();control.current=true;const version=++reads.current;setControlBusy(action);setError('');
    try{const value=await send(`/runs/${encodeURIComponent(id)}/${action}`);if(value.id!==id)throw Error('运行标识不一致，请刷新核对');if(alive.current&&epoch===currentIdentityEpoch()&&reads.current===version){await detail(id);await load();}}
    catch(e){if(alive.current&&epoch===currentIdentityEpoch()&&reads.current===version){setSelected(undefined);setEvents([]);setArtifacts([]);setDataset(undefined);setError(formatError(e));}}
    finally{control.current=false;if(alive.current&&epoch===currentIdentityEpoch())setControlBusy('');}
  }
  useEffect(()=>{alive.current=true;clear();if(!permissionsChecking)void load();const id=new URLSearchParams(location.search).get('run');if(!permissionsChecking&&id&&/^[A-Za-z0-9_-]{1,160}$/.test(id))void detail(id);
    const reset=()=>{clear();setLoading(false);setListReady(false);setListLoading(true);};const leave=(event:Event)=>{if(control.current)event.preventDefault();};
    window.addEventListener('zhangpu:permissions-changed',reset);window.addEventListener('zhangpu:data-policy-changed',reset);window.addEventListener('zhangpu:session-expired',reset);window.addEventListener('zhangpu:before-navigation',leave);
    return()=>{alive.current=false;reads.current++;lists.current++;detailRequest.current?.abort();window.removeEventListener('zhangpu:permissions-changed',reset);window.removeEventListener('zhangpu:data-policy-changed',reset);window.removeEventListener('zhangpu:session-expired',reset);window.removeEventListener('zhangpu:before-navigation',leave);};
  },[session.user.id,session.workspace?.id,permissionsChecking,filter]);
  useEffect(()=>{if(!selected||!['queued','running','resuming','waiting_approval','paused'].includes(selected.status))return;const id=selected.id;
    const timer=setInterval(async()=>{if(control.current||poll.current)return;poll.current=true;try{await detail(id,true);}finally{poll.current=false;}},1500);return()=>clearInterval(timer);
  },[selected?.id,selected?.status]);
  const outputs = selected?.outputs;
  const outputText = [outputs?.text, outputs?.answer, outputs?.result?.text].find(value => typeof value === 'string' && value.trim());
  return <>
    <PageTitle eyebrow="RUNS & REPORTS"
      title={selected ? '运行详情' : scope ? scopeName + '运行记录' : menuLabels.runs}
      description={scope ? assetName || scope.id : ''}
      action={<Space wrap>
        {selected && <a href={runHref(scope)}>返回运行列表</a>}
        {scope ? <a href={runHref()}>全部运行</a> : !selected && <RunRetentionSummary/>}
        <Button disabled={Boolean(controlBusy)} icon={<ReloadOutlined/>} onClick={() => {
          if (selected) void detail(selected.id);
          else void load();
        }}>刷新记录</Button>
        {onNavigate && session.user.permissions?.includes("runs.approve") && <Button onClick={() => onNavigate("approvals")}>待我审批</Button>}
      </Space>}
    />
    <ErrorBanner error={error}/>
    {!selected && <section className="panel">
      <div className="panel-heading"><h2>运行记录</h2><small>{listLoading ? '正在读取' : listReady ? `${runs.length} 次运行` : '记录未能读取'}</small></div>
      <Table rowKey="id" size="middle" dataSource={runs} loading={listLoading || loading}
        locale={{emptyText: listReady ? '暂无运行记录' : '记录尚未加载，请点击刷新记录'}}
        pagination={{pageSize: 6}}
        columns={[
          {title: '运行编号', dataIndex: 'id', render: (id, run) => <div>
            <Button type="link" style={{padding: 0}} disabled={run.metadata_only === true} onClick={() => {
              if (scope) window.location.assign(runHref(scope, run.id));
              else void detail(run.id);
            }}>{id}</Button>
            {run.metadata_only && <Tag>仅状态 · 内容权限已变化</Tag>}
          </div>},
          {title: '状态', dataIndex: 'status', render: value => <Status value={value}/>},
          {title: '模式', dataIndex: 'mode', render: value => <Tag>{value === 'demo' ? '流程执行' : '真实模型'}</Tag>},
          {title: '开始时间', dataIndex: 'created_at', render: time},
          {title: '报告', dataIndex: 'artifact_ids', render: value => `${value?.length || 0} 份`},
        ]}
      />
    </section>}
    {selected && <>
      <div className="run-summary" style={{flexWrap: 'wrap', overflowWrap: 'anywhere'}}>
        {selected.status === 'waiting_approval' && selected.capabilities?.can_resume === true
          ? <Tag color="blue">审批已通过，待继续</Tag> : <Status value={selected.status}/>}
        {selected.workflow_snapshot?.name && <strong>{selected.workflow_snapshot.name}</strong>}
        <span>{time(selected.created_at)}</span><code>{selected.id}</code>
        {selected.capabilities?.can_resume === true && <Button type="primary" disabled={Boolean(controlBusy)}
          loading={controlBusy === 'resume'} onClick={() => void act('resume')}>继续此运行</Button>}
        {selected.capabilities?.can_cancel === true && <Button danger size="small" disabled={Boolean(controlBusy)}
          loading={controlBusy === 'cancel'} icon={<StopOutlined/>} onClick={() => void act('cancel')}>取消运行</Button>}
      </div>
      {selected.status === 'waiting_approval' && <Alert type="info" showIcon
        message={selected.capabilities?.can_resume === true ? '审批已通过，可以继续运行。' : '等待审批人在「待我审批」处理。'}/>}
      {selected.error && <ErrorBanner error={formatError({
        ...selected.error, request_id: selected.error.request_id || selected.error.details?.request_id || selected.request_id,
      })}/>}
      {((selected.presentations?.length || 0) > 0 || Object.keys(outputs || {}).length > 0 || artifacts.length > 0 || dataset) &&
        <section className="panel"><div className="panel-heading"><h2>运行结果</h2></div>
          {selected.presentations?.length ? <PresentationResult items={selected.presentations}/>
            : outputText ? <p style={{whiteSpace: 'pre-wrap', overflowWrap: 'anywhere'}}>{outputText}</p> : null}
          {artifacts.length > 0 && <Artifacts items={artifacts} runId={selected.id} onError={setError}/>}
          {(dataset || Object.keys(outputs || {}).length > 0) && <Collapse ghost items={[
            ...(dataset ? [{key: 'dataset', label: '结果数据表', children: <DatasetResult dataset={dataset} chartSpec={selected.chart_spec}/>}]:[]),
            ...(Object.keys(outputs || {}).length > 0 ? [{key: 'outputs', label: '原始输出', children: <JsonView value={outputs}/>}]:[]),
          ]}/>}
        </section>
      }
      <RunHistory key={selected.id} run={selected} events={events}/>
      <RunEventLinks run={selected} events={events}/>
    </>}
  </>;
}
