'use client';

import {useDraftDialog} from './form-guide';
import {useCallback, useEffect, useRef, useState} from 'react';
import {Alert, Button, Card, Col, Empty, Input, Modal, Pagination, Row, Select, Space, Spin, Tag} from 'antd';
import {request} from '@/lib/api';
import {errorMessage} from '@/lib/errors';

type Plugin = {name:string;title:string;description:string;author:string;category:string;versions:string[];installable_versions:string[];url:string};
type Results = {items:Plugin[];page:number;total:number;date:string;refresh_failed:boolean};
type Installed = {name:string;version:string;enabled:boolean};
type Inventory = {can_manage:boolean;items:Installed[]};
type Action = {type:'install'|'enable'|'disable'|'uninstall'; name:string; version:string};
const base='/multiagent/extensions/native-';
const operations={install:'安装',enable:'启用',disable:'停用',uninstall:'卸载'};

type Option = {value: string; label: string};
type Access = {role_ids: string[]; member_ids: string[]; roles: Option[]; members: Option[]};

function AccessDialog({name, close, saved}: {name: string; close: () => void; saved: () => void}) {
  const [access, setAccess] = useState<Access>();
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [saving, setSaving] = useState(false);
  const draft=useDraftDialog(true,saving,'插件调用权限',close);
  const savingRef = useRef(false);
  useEffect(() => {
    const controller = new AbortController();
    setError('');
    request<Access>(base + 'access?name=' + encodeURIComponent(name), {signal: controller.signal})
      .then(result => { if (!controller.signal.aborted) setAccess(result); })
      .catch(cause => { if (!controller.signal.aborted) setError(errorMessage(cause)); });
    return () => controller.abort();
  }, [name, attempt]);

  async function save() {
    if (savingRef.current || !access) return;
    savingRef.current = true;
    setSaving(true);
    setError('');
    try {
      await request<Access>(base + 'access', {method: 'PUT',
        body: JSON.stringify({name, role_ids: access.role_ids, member_ids: access.member_ids})});
      saved();
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  }
  return <Modal open title={'调用权限 · ' + name} okText="保存权限" cancelText="取消"
    onOk={save} onCancel={draft.close} confirmLoading={saving}
    okButtonProps={{disabled: !access}} cancelButtonProps={{disabled: saving}} closable={!saving}
    keyboard={!saving} maskClosable={!saving}>
    <p>所选角色和成员均可使用此插件。清空两项后，仅超级管理员可调用。</p>
    {error && <Alert type="error" showIcon message={error} action={!access &&
      <Button onClick={() => setAttempt(value => value + 1)}>重新读取</Button>}/>}
    {!access && !error && <Spin/>}
    {access && <Space direction="vertical" style={{width: '100%'}}>
      <div>允许调用的角色<Select aria-label="允许调用的角色" mode="multiple" showSearch allowClear optionFilterProp="label"
        style={{width: '100%'}} placeholder="选择角色" options={access.roles} value={access.role_ids} disabled={saving}
        onChange={role_ids => {draft.mark();setAccess({...access, role_ids});}}/></div>
      <div>允许调用的成员<Select aria-label="允许调用的成员" mode="multiple" showSearch allowClear optionFilterProp="label"
        style={{width: '100%'}} placeholder="选择成员" options={access.members} value={access.member_ids} disabled={saving}
        onChange={member_ids => {draft.mark();setAccess({...access, member_ids});}}/></div>
    </Space>}
  </Modal>;
}

export default function NativeMarket(){
  const [input,setInput]=useState('');
  const [filter,setFilter]=useState({query:'',page:1,refresh:false});
  const [data,setData]=useState<Results>(), [busy,setBusy]=useState(true), [error,setError]=useState('');
  const [installedOnly,setInstalledOnly]=useState(false);
  const [inventory,setInventory]=useState<Inventory>(), [inventoryError,setInventoryError]=useState('');
  const [chosen,setChosen]=useState<Record<string,string>>({});
  const [confirmation,setConfirmation]=useState<Action>();
  const [accessName,setAccessName]=useState('');
  const [pending,setPending]=useState<Action>(), [operationError,setOperationError]=useState(''), [notice,setNotice]=useState('');
  const locked=useRef(false), active=useRef(false), readSeq=useRef(0);
  const readInventory=useCallback(async()=>{
    const seq=++readSeq.current;
    try{
      const next=await request<Inventory>(base+'installed');
      if(active.current&&seq===readSeq.current){setInventory(next);setInventoryError('');}
    }catch(cause){
      if(active.current&&seq===readSeq.current){setInventory(undefined);setInventoryError(errorMessage(cause));}
    }
  },[]);
  useEffect(()=>{
    active.current=true;void readInventory();
    return ()=>{active.current=false;readSeq.current++;};
  },[readInventory]);
  useEffect(()=>{
    const controller=new AbortController();
    setBusy(true);setError('');
    const params=new URLSearchParams({query:filter.query,page:String(filter.page),refresh:String(filter.refresh)});
    request<Results>('/multiagent/extensions/native-market?'+params,{signal:controller.signal})
      .then(value=>{if(!controller.signal.aborted)setData(value);})
      .catch(e=>{if(!controller.signal.aborted)setError(errorMessage(e));})
      .finally(()=>{if(!controller.signal.aborted)setBusy(false);});
    return ()=>controller.abort();
  },[filter]);
  async function perform(action:Action){
    if(locked.current||!inventory?.can_manage)return;
    locked.current=true;readSeq.current++;setPending(action);setOperationError('');setNotice('');
    const toggling=action.type==='enable'||action.type==='disable';
    try{
      const body=toggling?{name:action.name,enabled:action.type==='enable'}:action.type==='install'?{name:action.name,version:action.version}:{name:action.name};
      const next=await request<Inventory>(base+(toggling?'enabled':action.type),{
        method:toggling?'PUT':'POST',body:JSON.stringify(body),signal:AbortSignal.timeout(125000)
      });
      if(active.current){
        setInventory(next);setInventoryError('');
        setNotice(action.name+' 已'+operations[action.type]+(action.type==='install'?'，启用后可用于新的主智能体对话。':'。'));
      }
    }catch(cause){
      if(active.current){setOperationError(action.name+' · '+errorMessage(cause));await readInventory();}
    }finally{locked.current=false;if(active.current){setPending(undefined);setConfirmation(undefined);}}
  }
  function installedControls(row:Installed){
    return <Space wrap><Tag color={row.enabled?'green':'default'}>{row.enabled?'已启用':'已安装 · 已停用'} · {row.version}</Tag>
      {inventory?.can_manage&&<>
        <Button disabled={!!pending} onClick={()=>{
          const action:Action={type:row.enabled?'disable':'enable',name:row.name,version:row.version};
          if(row.enabled)void perform(action);else setConfirmation(action);
        }}>{row.enabled?'停用':'启用'}</Button>
        <Button disabled={!!pending} onClick={()=>setAccessName(row.name)}>调用权限</Button>
        <Button danger disabled={!!pending} onClick={()=>setConfirmation({type:'uninstall',name:row.name,version:row.version})}>卸载</Button></>}
    </Space>;
  }
  return <section aria-label="DeepSeek Harness 原生插件市场">
    <h2>DeepSeek Harness 原生插件</h2>
    <Space wrap style={{marginBottom:12}}>
      <Button type={!installedOnly?'primary':'default'} aria-pressed={!installedOnly} onClick={()=>setInstalledOnly(false)}>全部插件</Button>
      <Button type={installedOnly?'primary':'default'} aria-pressed={installedOnly} onClick={()=>{setInstalledOnly(true);if(!locked.current)void readInventory();}}>已安装{inventory?'（'+inventory.items.length+'）':''}</Button>
    </Space>
    {inventory&&!inventory.can_manage&&<p>由超级管理员管理本机原生插件。</p>}
    {inventoryError&&<Alert type="error" showIcon message={'无法获取安装状态 · '+inventoryError} action={<Button onClick={()=>void readInventory()}>重新读取</Button>}/>}
    {pending&&<p role="status">正在{operations[pending.type]} {pending.name}…</p>}
    {operationError&&<Alert type="error" showIcon message={operationError}/>}
    {notice&&<p role="status">{notice}</p>}
    {installedOnly?<section aria-label="已安装原生插件">
      {!inventory&&!inventoryError&&<Spin/>}
      {inventory?.items.length===0&&<Empty description="尚未安装原生插件"/>}
      {inventory?.items.map(row=><Card size="small" key={row.name} style={{marginBottom:8,overflowWrap:'anywhere'}}>
        <Space wrap><strong>{row.name}</strong>{installedControls(row)}</Space>
      </Card>)}
    </section>:<>
    <Space wrap><Input.Search aria-label="搜索 DSH 原生插件" placeholder="搜索插件名称、作者或用途" value={input} maxLength={120} allowClear
      onChange={e=>setInput(e.target.value)} onSearch={value=>setFilter({query:value.trim(),page:1,refresh:false})}/>
      <Button disabled={busy} onClick={()=>setFilter({...filter,refresh:true})}>更新索引</Button>
      <a href="https://dpharness.com/market" target="_blank" rel="noopener noreferrer">DeepSeek Harness Hub 社区索引 ↗</a></Space>
    {error&&<Alert type="error" showIcon message={error}/>}
    {data?.refresh_failed&&<Alert type="warning" showIcon message="暂时无法更新，当前显示最近一次读取的目录。"/>}
    {busy&&<div role="status"><Spin size="small"/> 正在读取目录</div>}
    {data&&!error&&<><p>{data.total.toLocaleString()} 个匹配插件 · 索引读取于 {new Date(data.date).toLocaleDateString()}</p>
      {data.items.length===0&&<Empty description="没有找到匹配插件"/>}
      <Row gutter={[12,12]}>{data.items.map(plugin=>{
        const row=inventory?.items.find(item=>item.name===plugin.name);
        const versions=plugin.installable_versions||[];
        const version=versions.includes(chosen[plugin.name])?chosen[plugin.name]:versions[0];
        return <Col xs={24} md={12} xl={8} key={plugin.name}>
        <Card size="small" style={{height:'100%',overflowWrap:'anywhere'}}>
          <strong>{plugin.title}</strong><div><small>{plugin.name}</small></div>
          {plugin.description&&<p>{plugin.description}</p>}
          <Space wrap size={4}>{plugin.category&&<Tag>{plugin.category}</Tag>}<small>{plugin.author}</small></Space>
          <details><summary>版本（{plugin.versions.length}）</summary>{plugin.versions.join('、')}</details>
          <Space wrap style={{marginTop:8}}>
            {row?installedControls(row):inventory?.can_manage&&(version?<><Select aria-label={plugin.name+' 安装版本'} value={version}
              disabled={!!pending} style={{minWidth:95}} options={versions.map(v=>({value:v,label:v}))}
              onChange={v=>setChosen(values=>({...values,[plugin.name]:v}))}/>
              <Button type="primary" disabled={!!pending} onClick={()=>setConfirmation({type:'install',name:plugin.name,version})}>安装</Button>
            </>:<small>当前发布来源暂不支持安装</small>)}
            {plugin.url&&<a href={plugin.url} target="_blank" rel="noopener noreferrer">插件详情 ↗</a>}
          </Space>
        </Card></Col>;
      })}</Row>
      <Pagination style={{marginTop:16}} current={data.page} total={data.total} pageSize={20} showSizeChanger={false} hideOnSinglePage
        onChange={page=>setFilter({...filter,page,refresh:false})}/></>}
    </>}
    {accessName && inventory?.can_manage && <AccessDialog name={accessName} key={accessName} close={()=>setAccessName('')}
      saved={()=>{setNotice(accessName+' 的调用权限已保存。');setOperationError('');setAccessName('');}}/>}
    <Modal open={!!confirmation} title={confirmation&&operations[confirmation.type]+'原生插件'} confirmLoading={!!pending}
      keyboard={!pending} maskClosable={!pending} closable={!pending} cancelButtonProps={{disabled:!!pending}}
      okButtonProps={{danger:confirmation?.type==='uninstall'}} cancelText="取消"
      okText={confirmation&&(confirmation.type==='uninstall'?'确认卸载':'信任并'+operations[confirmation.type])}
      onOk={()=>confirmation&&perform(confirmation)} onCancel={()=>{if(!locked.current)setConfirmation(undefined);}}>
      {confirmation&&<><p><strong>{confirmation.name}</strong> · {confirmation.version}</p>
        <p>{confirmation.type==='uninstall'?'卸载后，新对话将无法加载此插件。':'插件会在运行主智能体的电脑或服务器上执行代码，拥有与该服务相同的系统权限。请先确认来源和版本可信。'}</p>
        {confirmation.type==='install'&&<p>安装完成后默认停用。</p>}
      </>}
    </Modal>
  </section>;
}
