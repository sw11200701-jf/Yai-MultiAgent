'use client';
import {useEffect,useState} from 'react';
import {Button,Collapse,Descriptions,InputNumber,Select,Space,Switch,Tag,App} from 'antd';
import {Json,list,request,send} from '@/lib/api';
import {hasPermission} from '@/lib/permissions';
import {formatError,type FormattedError} from '@/lib/errors';
import PublicationAccessCheck from './publication-access-check';
import {useSession} from './auth-gate';
import {ErrorBanner,JsonView,PageTitle} from './shared';

function example(schema:Json):unknown{
 if(schema.default!==undefined)return schema.default;
 if(schema.enum?.length)return schema.enum[0];
 if(schema.type==='object')return Object.fromEntries(Object.entries(schema.properties||{}).map(([key,value])=>[key,example(value as Json)]));
 if(schema.type==='array')return [];
 return schema.type==='boolean'?false:schema.type==='number'||schema.type==='integer'?0:'';
}
export default function AssetApiAccess({onNavigate}:{onNavigate:(page:string)=>void}){
 const {session}=useSession();const {modal}=App.useApp();const [asset,setAsset]=useState({kind:'agent',id:''});const {kind,id}=asset;
 useEffect(()=>{const query=new URLSearchParams(window.location.search);setAsset({kind:query.get('kind')==='workflow'?'workflow':'agent',id:query.get('id')||''});},[]);
 const [resourceAccess,setResourceAccess]=useState<Json>(),[config,setConfig]=useState<Json>(),[versions,setVersions]=useState<Json[]>([]),[sourceVersion,setSourceVersion]=useState<string>(),[selected,setSelected]=useState<string>(),[advanced,setAdvanced]=useState(false),[budget,setBudget]=useState<number|null>(null),[timeout,setTimeoutSeconds]=useState<number|null>(null),[fileTypes,setFileTypes]=useState<string[]>([]),[busy,setBusy]=useState(false),[error,setError]=useState<string|FormattedError>('');
 const canPublish=hasPermission(session.user,'platform.api.publish')&&resourceAccess?.edit===true;const canManageKeys=['platform.keys.manage','platform.keys.admin','spaces.manage'].some(key=>hasPermission(session.user,key));
 const path=`/platform/assets/${kind}/${encodeURIComponent(id)}/api`;
 async function act(fn:()=>Promise<void>){setBusy(true);setError('');try{await fn();}catch(e){setError(formatError(e));}finally{setBusy(false);}}
 async function load(){const [result,source]=await Promise.all([request(path),request(`/${kind==='agent'?'agents':'workflows'}/${encodeURIComponent(id)}`)]);setResourceAccess(source.access);setConfig(result);setSelected(current=>{const preferred=current||new URLSearchParams(window.location.search).get('version');return result.versions.some((v:Json)=>v.id===preferred)?preferred:result.versions.at(-1)?.id;});if(kind==='agent'){const values=await list(`/agents/${encodeURIComponent(id)}/versions`);setVersions(values);setSourceVersion(current=>current||values.at(-1)?.id);}}
 useEffect(()=>{if(id)void act(load);},[kind,id]);
 async function publishVersion(){
   if(!config || busy)return;
   await act(async()=>{
     try{
       const result=await send(path+'/publish',{
         expected_revision:config.revision, ...(kind==='agent'?{agent_version_id:sourceVersion}:{}),
         auto_configure:true,
         ...(advanced?{runtime_policy:{
           ...(budget!==null?{token_reservation:budget}:{}),
           ...(timeout!==null?{timeout_seconds:timeout}:{}),
           allowed_file_types:fileTypes
         }}:{})
       });
       await load();
       setSelected(result.id);
     }catch(e){
       if(formatError(e).code==='APP_FILE_POLICY_REQUIRED')setAdvanced(true);
       throw e;
     }
   });
 }
 const version=config?.versions.find((value:Json)=>value.id===selected);const absolute=(url:string)=>new URL(url,location.origin).href;
 const canCheckKeys=['platform.keys.manage','platform.keys.admin'].some(key=>hasPermission(session.user,key));
 const parameters=version?example(version.input_schema):{};
 const tokenSample=config?`curl -X POST '${absolute(config.token_url)}' \\\n  -H 'Content-Type: application/json' \\\n  --data '{"api_key":"<平台密钥>"}'`:'';
 const invokeSample=version?`curl -X POST '${absolute(version.invoke_url)}' \\\n  -H 'Authorization: Bearer <短令牌>' \\\n  -H 'Idempotency-Key: <每次新任务的唯一标识>' \\\n  -H 'Content-Type: application/json' \\\n  --data '${JSON.stringify({parameters,...(kind==='agent'?{prompt:'本次任务描述'}:{})}).replace(/'/g,"'\\''")}'`:'';
 return <><PageTitle eyebrow="API ACCESS" title="API 接入配置" description="发布时自动计算令牌预留和调用超时。发布后可检查接入方的密钥授权。" action={<Button onClick={()=>onNavigate(kind==='workflow'?`?page=agents&workflow=${encodeURIComponent(id)}&view=canvas`:`?page=agents&agent=${encodeURIComponent(id)}`)}>返回详情</Button>}/><ErrorBanner error={error}/><section className="panel"><Descriptions column={1} items={[{key:'source',label:'资源ID',children:id},{key:'space',label:'空间ID',children:config?.workspace_id},{key:'state',label:'状态',children:<Space><Tag>{config?.enabled?'已开放调用':'未开放调用'}</Tag>{config&&config.versions.length>0&&canPublish&&<Switch checked={config.enabled} checkedChildren="启用" unCheckedChildren="停用" disabled={busy} onChange={enabled=>modal.confirm({title:enabled?'启用此资源API？':'停用后将拒绝新调用和结果读取。',onOk:()=>act(async()=>{await send(path,{expected_revision:config.revision,enabled},'PUT');await load();})})}/>}</Space>}]} /><Space wrap style={{marginTop:16}}>{kind==='agent'&&<Select aria-label="固定智能体发布版本" style={{minWidth:230}} value={sourceVersion} placeholder="选择已发布智能体版本" options={versions.map(v=>({value:v.id,label:`v${v.version} · ${v.id}`}))} onChange={setSourceVersion}/>}<Button type="primary" disabled={!config||!canPublish||(kind==='agent'&&!sourceVersion)} loading={busy} onClick={publishVersion}>发布 API 版本</Button>
 <Button type="text" aria-expanded={advanced} onClick={()=>setAdvanced(!advanced)}>{advanced?'使用自动设置':'自定义发布设置'}</Button>
 {advanced&&<Space wrap>
   <label>每次调用令牌预留 <InputNumber<number> aria-label="调用令牌预留" placeholder="自动" min={1} max={1000000} precision={0} value={budget} onChange={setBudget}/></label>
   <label>调用超时（秒） <InputNumber<number> aria-label="调用超时秒数" placeholder="自动" min={1} max={600} precision={0} value={timeout} onChange={setTimeoutSeconds}/></label>
   <Select mode="multiple" aria-label="允许的输出文件类型" style={{minWidth:220}} placeholder="允许的输出文件类型" value={fileTypes} onChange={setFileTypes} options={['text','image','audio','pdf','docx','xlsx','pptx','csv'].map(value=>({value,label:value.toUpperCase()}))}/>
 </Space>}
 {canManageKeys&&<Button onClick={()=>onNavigate('platform-access')}>管理平台密钥与空间授权</Button>}</Space>{!canPublish&&<p role="status">发布需要此资源的编辑权限和 API 发布权限。</p>}</section>
 {version?<section className="panel"><div className="panel-heading"><h2>调用已发布版本</h2><Select aria-label="API发布版本" style={{minWidth:200}} value={selected} onChange={setSelected} options={config!.versions.map((v:Json)=>({value:v.id,label:`v${v.version} · ${v.id}`}))}/></div>{canCheckKeys&&<PublicationAccessCheck key={version.id+':'+config!.revision} path={path} version={version} onNavigate={onNavigate}/>}<Descriptions style={{marginTop:20}} column={1} items={[{key:'id',label:'发布版本ID',children:version.id},...(version.runtime_policy?[{key:'policy',label:'本版本运行设置',children:`预留 ${version.runtime_policy.token_reservation} 个令牌 · 超时 ${version.runtime_policy.timeout_seconds} 秒`}]:[]),{key:'invoke',label:'调用地址 · POST',children:absolute(version.invoke_url)},{key:'result',label:'结果地址 · GET',children:absolute(version.result_url).replace('%7Brun_id%7D','{run_id}')}]}/><Collapse style={{marginTop:20}} items={[{key:'input',label:'输入参数与示例',children:<><JsonView value={version.input_schema}/><JsonView value={{parameters,...(kind==='agent'?{prompt:'本次任务描述'}:{})}}/></>},{key:'output',label:'返回结果字段',children:<JsonView value={version.output_schema}/>},{key:'token',label:'交换短令牌 · curl (Bash)',children:<pre style={{whiteSpace:'pre-wrap'}}>{tokenSample}</pre>},{key:'invoke',label:'调用示例 · curl (Bash)',children:<pre style={{whiteSpace:'pre-wrap'}}>{invokeSample}</pre>}]} /></section>:<section className="panel"><p>尚未发布 API 版本。</p></section>}</>;
}
