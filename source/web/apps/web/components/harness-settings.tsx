'use client';
import {useEffect, useRef, useState} from 'react';
import {Alert, Button, Select, Space} from 'antd';
import {request, send} from '@/lib/api';
import {errorMessage} from '@/lib/errors';

type SetupChoice = {id:string;name:string;platform:string;version:string};
type Models = {model_id:string|null; automatic_model_id?:string|null; default_mode?:string;
  options:{id:string;name:string;platform:string}[]; setup?:SetupChoice[]};
export function HarnessModel({onManage,onApplied}:{onManage:()=>void;onApplied?:()=>void}) {
  const [data,setData]=useState<Models>(), [busy,setBusy]=useState(false), [error,setError]=useState('');
  const [saved,setSaved]=useState(false), [source,setSource]=useState('');
  const pending=useRef(false);
  const [attempt,setAttempt]=useState(0);
  const recheck=<Button disabled={busy} onClick={()=>{setSaved(false);setData(undefined);setError('');setSource('');setAttempt(v=>v+1);}}>刷新可用模型</Button>;
  const choices=data?.setup||[];
  const selected=choices.find(item=>item.id===source)||choices[0];
  const automatic=data?.options.find(m=>m.id===data.automatic_model_id);
  const defaultLabel=automatic?'自动选择 · '+automatic.name:
    data?.default_mode==='fixture'?'使用本机演示模型':data?.default_mode==='deepseek'?'使用服务端 DeepSeek':
    data?.options.length?'请选择一个模型':'暂无可用模型';
  useEffect(()=>{
    const ctrl=new AbortController();
    request<Models>('/multiagent/model',{signal:ctrl.signal}).then(setData).catch(e=>{if(!ctrl.signal.aborted)setError(errorMessage(e));});
    return ()=>ctrl.abort();
  },[attempt]);
  async function change(id:string){
    if(pending.current)return;
    pending.current=true;setBusy(true);setError('');setSaved(false);
    try {
      await send('/multiagent/model',{model_id:id||null},'PUT');
      setData(current=>current&&({...current,model_id:id||null}));setSaved(true);
      onApplied?.();
    }catch(e){setError(errorMessage(e));}finally{pending.current=false;setBusy(false);}
  }
  async function setup(){
    if(!selected||pending.current)return;
    pending.current=true;setBusy(true);setError('');setSaved(false);
    try{
      setData(await send<Models>('/multiagent/model/setup',{
        source_id:selected.id,version:selected.version,confirm_workspace_use:true,
      }));
      setSaved(true);
      onApplied?.();
    }catch(e){
      setError(errorMessage(e));
      // A lost acknowledgement must not automatically issue another creation.
      try {setData(await request<Models>('/multiagent/model'));}catch{/* Keep the first error visible. */}
    }finally{pending.current=false;setBusy(false);}
  }
  return <section style={{maxWidth:740,display:'grid',gap:16,minWidth:0}}>
    {error&&<Alert type="error" showIcon message={error}/>}
    {saved&&<Alert type="success" showIcon message={data?.model_id?'主智能体模型已选好，下一次提问生效。':defaultLabel}
      action={<Button href="?page=workbench">返回工作台</Button>}/>}
    {data && !data.options.length && selected ? <div className="panel" style={{display:'grid',gap:14,minWidth:0}}>
      <strong>用已有的 DeepSeek 配置主智能体</strong>
      <div>当前模型未开启工具调用。可沿用现有密钥，为主智能体新增一个支持工具调用的 deepseek-flash。现有工作流和模型保持不变。</div>
      {choices.length>1?<Select aria-label="选择已有模型" disabled={busy} value={selected.id}
        style={{width:'100%',minWidth:0}} options={choices.map(x=>({value:x.id,label:x.platform+' · '+x.name}))} onChange={setSource}/>
        :<strong style={{overflowWrap:'anywhere'}}>{selected.platform} · {selected.name}</strong>}
      <div>新模型在本空间公开。有权限的成员可使用，只有一个可用模型时会自动选用。配置不调用模型，提问可能产生费用。</div>
      <Space wrap>
        <Button type="primary" loading={busy} onClick={setup}>新建并使用</Button>
        <Button disabled={busy} onClick={onManage}>管理模型与密钥</Button>{recheck}
      </Space>
    </div> : <>
    <Space wrap><label htmlFor="harness-model">我的主智能体模型</label>
    <Select id="harness-model" style={{width:'min(340px, 65vw)'}} loading={(!data&&!error)||busy} disabled={!data||busy}
      value={data?.model_id||''} onChange={change} options={[
        {value:'',label:defaultLabel,disabled:!automatic && !['fixture','deepseek'].includes(data?.default_mode||'')},
        ...(data?.model_id&&!data.options.some(m=>m.id===data.model_id)?[{value:data.model_id,label:'原模型已不可用',disabled:true}]:[]),
        ...(data?.options||[]).map(m=>({value:m.id,label:m.name+' · '+m.platform}))]}/>
    <Button disabled={busy} onClick={onManage}>管理模型与密钥</Button>{recheck}</Space>
    <p>主智能体会自动使用唯一可用的 DeepSeek 模型。有多个时，请选择一个。修改后从下一次提问开始使用。</p>
    {data && !data.options.length && !['fixture','deepseek'].includes(data.default_mode||'') && <Alert showIcon type="info" message="暂无可选主模型"
      description="请先在“模型管理”打开 DeepSeek 平台，添加并启用支持工具调用的模型。确认账号有使用权限后，回到这里刷新。已有工作流可以继续使用原模型。"/>}
    </>}</section>;
}

type Entry={name:string;url:string};
const featured:Entry[]=[{name:'Microsoft Learn 文档',url:'https://learn.microsoft.com/api/mcp'}];
type ServerEntry={server?:{name?:string;remotes?:{type?:string;url?:string;headers?:{isRequired?:boolean}[]}[]}};
function eligible(url:string){
  try{const u=new URL(url);return u.protocol==='https:'&&!u.username&&!u.password&&!u.search&&!u.hash&&!/[{}]/.test(url);}catch{return false;}
}
export function Marketplace({installed,onConnections}:{installed:()=>Promise<void>;onConnections:()=>void}){
  const [query,setQuery]=useState(''),[items,setItems]=useState<Entry[]>(featured),[busy,setBusy]=useState(false);
  const [selected,setSelected]=useState<string[]>([]);
  const [error,setError]=useState(''),[message,setMessage]=useState('');
  async function search(){
    setBusy(true);setError('');setMessage('');
    try{
      const url=new URL('https://registry.modelcontextprotocol.io/v0.1/servers');
      url.search=new URLSearchParams({search:query.trim(),limit:'50',version:'latest'}).toString();
      const res=await fetch(url,{credentials:'omit',referrerPolicy:'no-referrer',signal:AbortSignal.timeout(10000)});
      if(!res.ok)throw Error();
      const body=await res.json() as {servers:ServerEntry[]};const entries=new Map<string,Entry>();
      for(const {server} of body.servers)for(const remote of server?.remotes||[]){
        if(remote.type==='streamable-http'&&remote.url&&eligible(remote.url)&&server?.name&&!remote.headers?.some(h=>h.isRequired))
          entries.set(remote.url,{url:remote.url,name:server.name});
      }
      setSelected([]);setItems([...entries.values()]);if(!entries.size)setMessage('当前搜索结果中没有可直接连接的远程插件。');
    }catch{setError('暂时无法读取 MCP 官方目录，请重试。');}finally{setBusy(false);}
  }
  async function install(chosen:Entry[]){
    setBusy(true);setError('');setMessage('');
    try{
      const connections=await request<{items:{id:string;base_url:string;auth_type:string;enabled:boolean}[]}>('/connections');
      const failed:string[]=[];
      for(const item of chosen){
        try{
          const connection=connections.items.find(c=>c.base_url===item.url&&c.auth_type==='none'&&c.enabled)
            ??await send<{id:string}>('/connections',{name:item.name.slice(0,100),base_url:item.url,auth_type:'none'});
          await send('/multiagent/extensions/mcp/discover',{connection_id:connection.id});
        }catch(e){failed.push(item.name+' · '+errorMessage(e));}
      }
      await installed();
      setMessage(`已接入 ${chosen.length-failed.length}/${chosen.length} 个服务。请在「调用设置」启用需要的工具。`);
      if(failed.length)setError(failed.join('；')+'。请核对允许的服务地址和鉴权要求。');
    }catch(e){setError(errorMessage(e)+' 请在连接设置核对允许的服务地址和鉴权要求。');}finally{setBusy(false);}
  }
  return <section><form onSubmit={e=>{e.preventDefault();if(!busy)void search();}}><Space wrap>
    <input aria-label="市场关键词" placeholder="搜索 MCP 官方目录" value={query} onChange={e=>setQuery(e.target.value)}/>
    <Button htmlType="submit" disabled={busy}>搜索市场</Button><Button onClick={onConnections}>连接设置</Button></Space></form>
    {error&&<Alert type="error" message={error}/>} {message&&<p role="status">{message}</p>}
    {items.map(item=><p key={item.url}><Space wrap><label><input type="checkbox" disabled={busy} checked={selected.includes(item.url)}
      onChange={e=>setSelected(prev=>e.target.checked?[...prev,item.url]:prev.filter(url=>url!==item.url))}/> {item.name}</label><small>{item.url}</small>
      <Button disabled={busy} onClick={()=>install([item])}>接入并发现工具</Button></Space></p>)}
    {items.length>1&&<Button disabled={busy||!selected.length} onClick={()=>install(items.filter(i=>selected.includes(i.url)))}>接入选中服务（{selected.length}）</Button>}</section>;
}
