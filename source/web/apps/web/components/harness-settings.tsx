'use client';
import {useEffect, useState} from 'react';
import {Alert, Button, Select, Space} from 'antd';
import {request, send} from '@/lib/api';
import {errorMessage} from '@/lib/errors';

type Models = {model_id:string|null; options:{id:string;name:string;platform:string}[]};
export function HarnessModel({onManage}:{onManage:()=>void}) {
  const [data,setData]=useState<Models>(), [busy,setBusy]=useState(false), [error,setError]=useState('');
  useEffect(()=>{
    const ctrl=new AbortController();
    request<Models>('/multiagent/model',{signal:ctrl.signal}).then(setData).catch(e=>{if(!ctrl.signal.aborted)setError(errorMessage(e));});
    return ()=>ctrl.abort();
  },[]);
  async function change(id:string){
    setBusy(true);setError('');
    try {await send('/multiagent/model',{model_id:id||null},'PUT');setData(current=>current&&({...current,model_id:id||null}));}
    catch(e){setError(errorMessage(e));}finally{setBusy(false);}
  }
  return <section><Space wrap><label htmlFor="harness-model">我的主智能体模型</label>
    <Select id="harness-model" style={{minWidth:220}} loading={!data||busy} disabled={!data||busy}
      value={data?.model_id||''} onChange={change} options={[
        {value:'',label:'跟随启动配置'},
        ...(data?.model_id&&!data.options.some(m=>m.id===data.model_id)?[{value:data.model_id,label:'原模型已不可用',disabled:true}]:[]),
        ...(data?.options||[]).map(m=>({value:m.id,label:m.name+' · '+m.platform}))]}/>
    <Button onClick={onManage}>管理模型与密钥</Button></Space>
    <p>选择后从下一次提问生效。可选范围为当前账号获准使用、支持工具调用的 DeepSeek 官方模型。</p>
    {error&&<Alert type="error" message={error}/>}</section>;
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
