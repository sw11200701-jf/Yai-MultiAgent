'use client';
import {useEffect, useState} from 'react';
import {Alert, Button, Empty, Input, Modal, Segmented, Spin} from 'antd';
import {BookOutlined, DatabaseOutlined, LeftOutlined, PlusOutlined, RightOutlined, SearchOutlined, TableOutlined} from '@ant-design/icons';
import {currentIdentityEpoch, list, type Json} from '@/lib/api';
import {errorMessage} from '@/lib/errors';

// Put the readable name in the editable question. The tools still resolve
// the resource and check its version and access at the time of the call.
export default function TaskSources({knowledge,databases,insert,disabled}:{
  knowledge:boolean; databases:boolean; disabled:boolean; insert:(text:string)=>boolean;
}){
  const [open,show]=useState(false);
  const [tab,select]=useState(knowledge?'library':'database');
  const [db,choose]=useState<Json>();
  const [query,search]=useState('');
  const [items,setItems]=useState<Json[]>([]);
  const [busy,loading]=useState(false);
  const [error,fail]=useState('');
  const [attempt,retry]=useState(0);
  const route=tab==='library'?'/knowledge-bases':db?'/databases/'+encodeURIComponent(db.id)+'/tables':'/databases';
  const [loaded,setLoaded]=useState('');
  useEffect(()=>{
    if(!open)return;
    const epoch=currentIdentityEpoch(),controller=new AbortController();
    const live=()=>!controller.signal.aborted&&epoch===currentIdentityEpoch();
    search('');fail('');loading(true);setItems([]);setLoaded('');
    void list(route,{signal:AbortSignal.any([controller.signal,AbortSignal.timeout(15000)])}).then(values=>{
      if(!live())return;
      setItems(values.filter(row=>row && row.id && !row.metadata_only && typeof row.name==='string' && row.name.trim() &&
        (tab!=='library'||row.status==='active') && (!db||!!row.published_version_id)));
      setLoaded(route);
    },cause=>{if(live())fail(errorMessage(cause));}).finally(()=>{if(live())loading(false);});
    return ()=>controller.abort();
  },[open,route,tab,db,attempt]);
  if(!knowledge&&!databases)return null;
  const matches=items.filter(item=>item.name.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
  const close=()=>{show(false);choose(undefined);setItems([]);setLoaded('');fail('');search('');};
  const title=tab==='library'?'知识库':db?'数据表':'数据库';
  return <>
    <Button icon={<BookOutlined/>} type="text" disabled={disabled} onClick={()=>show(true)}>选资料</Button>
    <Modal open={open} title="选择想查的资料" centered onCancel={close} footer={null} width={510}>
      {db ? <Button type="text" icon={<LeftOutlined/>} onClick={()=>choose(undefined)}>返回数据库</Button> :
        knowledge && databases && <Segmented options={[{label:'知识库',value:'library'},{label:'数据库',value:'database'}]}
          value={tab} onChange={v=>select(String(v))}/>}
      <p className="source-hint">{db?'从「'+db.name+'」选择已发布的表。':''}点击后把名称写入问题。发送后，主智能体会按你的权限查找，实际用到的资料见回答来源。</p>
      <Input aria-label={'搜索'+title} value={query} onChange={e=>search(e.target.value)} allowClear prefix={<SearchOutlined/>} placeholder={'搜索'+title}/>
      <div className="source-choices">
        {error?<Alert showIcon type="error" message={error} action={<Button onClick={()=>retry(v=>v+1)}>重新读取</Button>}/>:
          busy||loaded!==route?<Spin/>:matches.length?matches.map(item=>
          <button type="button" disabled={disabled} key={item.id} aria-label={item.name} onClick={()=>{
            if(!db&&tab==='database'){choose(item);return;}
            const quote=(name:string)=>'「'+name.replace(/[\r\n「」]/g,' ')+'」';
            const text=db?'请查阅数据库'+quote(db.name)+'中的数据表'+quote(item.name)+'，':'请参考知识库'+quote(item.name)+'，';
            if(insert(text))close();
          }}>
            {db?<TableOutlined/>:tab==='library'?<BookOutlined/>:<DatabaseOutlined/>}
            <span>{item.name}</span>{!db&&tab==='database'?<RightOutlined/>:<PlusOutlined/>}
          </button>):<Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={query.trim()?'没有找到，换个名称试试。':db?'暂无可查询的已发布数据表。':'暂无可选的'+title+'。'}/>}
      </div>
    </Modal>
  </>;
}
