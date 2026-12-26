'use client';
import AnswerBody,{ResultTable} from './answer-body';
import {useEffect,useMemo,useState} from 'react';
import {Alert,Button,Drawer,Spin} from 'antd';
import {BookOutlined,ExportOutlined,LinkOutlined,TableOutlined} from '@ant-design/icons';
import {currentIdentityEpoch,request,type Json} from '@/lib/api';
import {errorMessage} from '@/lib/errors';

export type Source = {
  kind:'knowledge'|'table'|'agent'|'workflow'|'http'|'skill'|'mcp';
  ref:string; href:string; name?:string;
};
const names={knowledge:'知识库原文',table:'数据表字段说明',agent:'智能体运行',workflow:'工作流运行',http:'服务调用',skill:'技能',mcp:'工具调用'};

function SourceReader({source}:{source:Source}){
  const [busy,setBusy]=useState(true);
  const [error,setError]=useState('');
  const [hit,setHit]=useState<Json>();
  const [tableRows,setRows]=useState<Json[]>();
  const [fields,setFields]=useState<Json[]>([]);
  const [attempt,setAttempt]=useState(0);
  useEffect(()=>{
    const epoch=currentIdentityEpoch(),controller=new AbortController();
    const live=()=>!controller.signal.aborted && epoch===currentIdentityEpoch();
    const options={signal:AbortSignal.any([controller.signal,AbortSignal.timeout(16000)])};
    const document=/^\/api\/v1\/knowledge\/versions\/([\w-]+)$/.exec(source.href);
    const table=/^\/api\/v1\/database\/tables\/([\w-]+)\/dictionary\?version_id=([\w-]+)$/.exec(source.href);
    async function load(){
      if(!table&&!document)return;
      const path=source.href.slice('/api/v1'.length);
      const version=await request(path,options);
      if(!live())return;
      if(table){
        if(version.version_id && version.version_id!==table[2])return;
        setFields(Array.isArray(version.schema_fields)?version.schema_fields:[]);
        return;
      }
      if(version.id!==document![1])return;
      if(source.kind==='table'){
        const ref=/^dataset:([\w-]+):version:([\w-]+):sha256:[a-f0-9]{64}$/i.exec(source.ref);
        if(!ref||ref[1]!==version.resource_id||version.id!==ref[2]||version.resource_kind!=='knowledge_dataset')return;
        // For knowledge tables the authorized query (not a text chunk) applies
        // row and column restrictions. It is read only and pinned to this version.
        const res=await request('/knowledge/datasets/'+encodeURIComponent(ref[1])+'/query',{
          ...options,method:'POST',body:JSON.stringify({version_id:version.id})});
        if(live()&&res.dataset_id===ref[1]&&res.version_id===version.id&&Array.isArray(res.rows)
          &&Array.isArray(res.source_refs)&&res.source_refs.includes(source.ref)){
          setRows(res.rows.slice(0,10).map((r:Json)=>r.values).filter((v:unknown)=>v&&typeof v==='object'));
        }
        return;
      }
      const find=(items:Json[])=>items.find(item=>item.source_ref===source.ref);
      const first=find(version.preview||[]);
      if(first){setHit(first);return;}
      // The ordinal is only a hint. Filtered versions can have gaps. Never
      // substitute an adjacent paragraph, even if it has the same ordinal.
      const seq=Number(/:chunk:(\d+)$/.exec(source.ref)?.[1]);
      if(!seq||!Number.isSafeInteger(seq)||seq>5100)return;
      const offset=Math.min(5000,Math.max(0,seq-75));
      const page=await request(path+'/chunks?limit=100&offset='+offset,options);
      if(live()&&page.version_id===version.id)setHit(find(page.items));
    }
    setBusy(true);setError('');setFields([]);setHit(undefined);setRows(undefined);
    void load().catch(e=>{if(live())setError(errorMessage(e));}).finally(()=>{if(live())setBusy(false);});
    return ()=>controller.abort();
  },[source,attempt]);
  const text=hit&&[hit.original_paragraph,hit.text,hit.display_text].find(v=>typeof v==='string'&&v.trim());
  const keys=Object.keys(tableRows?.[0]||{});
  return <section className="source-reader">
    <h3>{sourceTitle(source)}</h3>
    {busy?<Spin/>:error?<Alert type="warning" showIcon message={error} action={<Button onClick={()=>setAttempt(n=>n+1)}>重新读取</Button>}/>:
      text?<>{typeof hit?.source_label==='string'&&<p>{hit.source_label}</p>}<blockquote>{text}</blockquote></>:
      tableRows?keys.length?<><p>这里是引用版本中你有权查看的前 {tableRows.length} 条数据。汇总范围请以回答为准。</p>
        <ResultTable plot={false} format={false} head={keys} rows={tableRows.map(row=>keys.map(key=>Object.hasOwn(row,key)?String(row[key]??''):'—'))}/></>:
        <p>当前权限范围内没有可展示的明细。</p>:
      fields.length?<><p>以下是这次查询所用数据版本的字段和统计口径。</p>
        <dl>{fields.map((field,i)=><div key={i}><dt>{field.name}{field.unit&&'（'+field.unit+'）'}</dt>
          <dd>{[field.meaning,field.caliber].filter(Boolean).join(' · ')||'未说明统计口径'}</dd></div>)}</dl></>:
      <p>这条引用保留了来源编号，暂时无法展示对应内容。请按编号核对原始资料。</p>}
    <details><summary>查看引用编号</summary><code>{source.ref}</code></details>
  </section>;
}

function sourceTitle(source:Source){
  const n=/:chunk:(\d+)$/.exec(source.ref)?.[1];
  const title=source.name||(source.kind==='table'&&source.href?.startsWith('/api/v1/knowledge/')?'台账明细':names[source.kind])||'引用记录';
  return title+(n?' · 片段 '+n:'');
}

// Text is never treated as a URL. Match references from this turn only,
// with exact boundaries (e.g. paragraph 2 must not match paragraph 20).
function citations(sources:Source[]){
  const ids=new Map<string,number>();
  sources.forEach((source,index)=>{
    if(ids.size<64&&/^[\w.-]+:[\w.:-]{12,1500}$/.test(source.ref)&&!ids.has(source.ref))ids.set(source.ref,index);
  });
  if(!ids.size)return;
  const rule=new RegExp('(?:\\[('+pattern()+')\\]|(?<![\\w.:-])('+pattern()+')(?![\\w.:-]))','g');
  function pattern(){return [...ids.keys()].sort((a,b)=>b.length-a.length).map(id=>id.replaceAll('.','\\.')).join('|');}
  return {ids,rule};
}

// Keep standalone citations next to their paragraph, leaving tables and code blocks intact.
function prepareAnswer(text:string,sources:Source[]){
  const references=citations(sources);
  if(!references)return {body:text,references};
  const {ids}=references;
  const lines:string[]=[];
  let code=false;
  for(const line of text.split(/\r?\n/)){
    if(/^\s*\x60\x60\x60/.test(line))code=!code;
    const single=line.trim();
    const id=single.startsWith('[')&&single.endsWith(']')?single.slice(1,-1):single;
    const last=lines[lines.length-1];
    if(!code&&last?.trim()&&!/[|\x60]/.test(last)&&ids.has(id))lines[lines.length-1]=last.trimEnd()+' '+single;
    else lines.push(line);
  }
  return {body:lines.join('\n'),references};
}

export function readableAnswer(text:string,sources:Source[]=[]){
  const {body,references}=prepareAnswer(text,sources);
  if(!references)return text;
  const {rule,ids}=references;
  let matched=false;
  const result=body.replace(rule,(token,bracketed,bare)=>{
    const index=ids.get(bracketed||bare);
    if(index===undefined)return token;
    matched=true;
    return '['+(index+1)+']';
  });
  if(!matched)return result;
  return result+'\n\n参考来源\n'+sources.map((s,i)=>'['+(i+1)+'] '+sourceTitle(s)).join('\n');
}

export function AnswerSources({sources,text}:{sources:Source[];text:string}){
  const [current,select]=useState<Source>();
  const prepared=useMemo(()=>prepareAnswer(text,sources),[text,sources]);
  const mark=useMemo(()=>{
    if(!prepared.references)return;
    const {ids,rule}=prepared.references;
    return (value:string)=>{
      const out=[];let offset=0;
      for(const match of value.matchAll(rule)){
        const number=ids.get(match[1]||match[2]);
        if(number===undefined)continue;
        const at=match.index!,item=sources[number];
        out.push(value.slice(offset,at));
        out.push(<button className="answer-note" type="button" key={at} aria-label={'核对来源 '+(number+1)}
          title={sourceTitle(item)} onClick={()=>select(item)}>{number+1}</button>);
        offset=at+match[0].length;
      }
      if(!offset)return value;
      out.push(value.slice(offset));
      return out;
    };
  },[sources,prepared]);
  return <>
    <div className="yai-answer"><AnswerBody text={prepared.body} mark={mark}/></div>
    <div className="answer-sources" aria-label="本次参考资料">
    <span>参考来源</span>
    {sources.map((s,i)=>{
      const icon=s.kind==='knowledge'?<BookOutlined/>:s.kind==='table'?<TableOutlined/>:<LinkOutlined/>;
      const label=sourceTitle(s);
      const title=<><span className="source-number">{i+1}</span>{label}</>;
      const link=/^\/?\?page=(?:runs|data|extensions|plugins|agents)(?:&[^\\\s#]*)?$/.test(s.href);
      return link?<a key={i} href={s.href} target="_blank" rel="noopener noreferrer">{icon}{title}<ExportOutlined/></a>:
        <button type="button" key={i} onClick={()=>select(s)}>{icon}{title}</button>;
    })}
    <Drawer open={!!current} title="核对来源" width="min(480px, 100vw)" onClose={()=>select(undefined)}>
      {current&&<SourceReader key={current.href+' '+current.ref} source={current}/>}
    </Drawer>
    </div>
  </>;
}
