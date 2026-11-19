'use client';
import {useEffect,useRef,useState} from 'react';
import {Alert,Button,Input,Modal,Space,Spin} from 'antd';
import {currentIdentityEpoch} from '@/lib/api';
import {formatError,type FormattedError} from '@/lib/errors';
import {bindingProblems,canCreateFilePreview,type FileBindings,type FileDiagnostic,type WorkflowFilePreview} from '@/lib/workflow-file-view';
import type {WorkflowDefinition} from '@/lib/workflow/types';
import {ErrorBanner} from './shared';
import {WorkflowFileBindings,WorkflowFileReport,WorkflowFileSummary} from './workflow-file-panels';
import styles from './workflow-file-io.module.css';

type Props={open:boolean;maxBytes?:number;onClose:()=>void;onPreview:(file:File,signal:AbortSignal,archiveEntry?:string)=>Promise<WorkflowFilePreview>;onCheck:(preview:WorkflowFilePreview,bindings:FileBindings,signal:AbortSignal)=>Promise<WorkflowFilePreview>;beforeCreate:()=>boolean|Promise<boolean>;onCreate:(preview:WorkflowFilePreview,bindings:FileBindings,name:string,idempotencyKey:string,saveMigration?:boolean)=>Promise<WorkflowDefinition>;onCreated:(workflow:WorkflowDefinition)=>void|Promise<void>};
/** No transport guesses: the frozen backend adapter supplies all inspection/confirmation calls. */
export default function WorkflowFileImport(props:Props){
 const [file,setFile]=useState<File>(),[preview,setPreview]=useState<WorkflowFilePreview>(),[bindings,setBindings]=useState<FileBindings>({}),[name,setName]=useState(''),[busy,setBusy]=useState(''),[dragging,setDragging]=useState(false),[error,setError]=useState<string|FormattedError>('');
 const [member,setMember]=useState('');
 const needsMember=!!preview?.archiveEntries?.length&&!preview.archiveEntry;
 const [serverReport,setServerReport]=useState<FileDiagnostic[]>([]);
 const generation=useRef(0),active=useRef(true),pending=useRef(''),controller=useRef(new AbortController()),confirmationKey=useRef(''),migrationKey=useRef('');
 function invalidate(){setMember('');generation.current++;controller.current.abort();controller.current=new AbortController();setPreview(undefined);setBindings({});setName('');confirmationKey.current='';migrationKey.current='';setError('');setServerReport([]);}
 useEffect(()=>{active.current=true;if(props.open){invalidate();setFile(undefined);pending.current='';setBusy('');}return()=>{active.current=false;generation.current++;controller.current.abort();};},[props.open]);
 useEffect(()=>{const clear=()=>{invalidate();setFile(undefined);pending.current='';setBusy('');props.onClose();};window.addEventListener('zhangpu:session-expired',clear);window.addEventListener('zhangpu:access-denied',clear);window.addEventListener('zhangpu:data-policy-changed',clear);return()=>{window.removeEventListener('zhangpu:session-expired',clear);window.removeEventListener('zhangpu:access-denied',clear);window.removeEventListener('zhangpu:data-policy-changed',clear);};},[props.onClose]);
 function choose(value?:File){
  if(pending.current==='create')return;
  invalidate();pending.current='';setBusy('');setFile(value);
  if(!value)return;
  if(props.maxBytes&&value.size>props.maxBytes){setError(`文件超过当前服务允许的${props.maxBytes}字节，请缩小文件后重试。`);return;}
  void inspect(value);
 }
 async function action(kind:string,run:(current:()=>boolean)=>Promise<void>){if(pending.current)return;const epoch=currentIdentityEpoch(),ticket=generation.current,current=()=>active.current&&epoch===currentIdentityEpoch()&&ticket===generation.current;pending.current=kind;setBusy(kind);setError('');setServerReport([]);try{await run(current);}catch(error){if(current()){setError(formatError(error));const report=(error as {fileDiagnostics?:FileDiagnostic[]}).fileDiagnostics;if(Array.isArray(report))setServerReport(report);}}finally{if(current()){pending.current='';setBusy('');}}}
 async function inspect(source?:File,archiveEntry?:string){if(!source||props.maxBytes&&source.size>props.maxBytes)return;await action('preview',async current=>{const result=await props.onPreview(source,controller.current.signal,archiveEntry);if(!current())return;setPreview(result);setName(result.name);setBindings({});confirmationKey.current='';});}
 const canImport=!!preview&&!needsMember&&!preview.diagnostics.some(item=>item.severity==='blocking')&&
  (preview.canCreate||preview.bindings.length>0);
 const canConfirm=!!preview&&canImport&&bindingProblems(preview.bindings,bindings).length===0;
 async function create(saveMigration=false){
  if(!preview||!name.trim()||(saveMigration?!preview.canSaveMigration:!canConfirm))return;
  await action('create',async current=>{
   let confirmed=preview;
   if(!saveMigration){
    if(preview.bindings.length){
     confirmed=await props.onCheck(preview,bindings,controller.current.signal);
     if(!current())return;
     setPreview(confirmed);
    }
    if(!canCreateFilePreview(confirmed,bindings)){
     if(current())setError('所选资源暂不可用。请查看兼容报告，或重新选择资源。');
     return;
    }
   }
   if(await props.beforeCreate()!==true||!current())return;
   const key=saveMigration?migrationKey:confirmationKey;
   if(!key.current)key.current=crypto.randomUUID();
   const workflow=await props.onCreate(confirmed,saveMigration?{}:bindings,name.trim(),key.current,saveMigration);
   if(!current())return;
   await props.onCreated(workflow);
   if(current())props.onClose();
  });
 }
 function close(){if(pending.current==='create')return;invalidate();setFile(undefined);pending.current='';setBusy('');props.onClose();}
 return <Modal open={props.open} title="导入工作流文件" centered className={styles.dialog} width="min(1040px,calc(100vw - 24px))" onCancel={close} footer={<div className={styles.footer}>
  <Button disabled={busy==='create'} onClick={close}>取消</Button>
  {!preview?<Button type="primary" loading={busy==='preview'} disabled={!file||!!busy||!!props.maxBytes&&file.size>props.maxBytes} onClick={()=>void inspect(file)}>{busy==='preview'?'正在读取':'读取文件'}</Button>:needsMember?<>
   <Button disabled={!!busy} onClick={()=>choose(undefined)}>更换文件</Button><Button type="primary" disabled={!member||!!busy} loading={busy==='preview'} onClick={()=>void inspect(file,member)}>继续</Button>
  </>:<>
   <Button disabled={!!busy} onClick={()=>choose(undefined)}>更换文件</Button>
   {preview.bindings.some(item=>item.required&&!item.choices.length)&&<Button disabled={!!busy} onClick={()=>void inspect(file,preview.archiveEntry)}>刷新可选资源</Button>}
   {preview.canSaveMigration&&!canConfirm&&<Button type={canImport?'default':'primary'} loading={busy==='create'} disabled={!!busy||!name.trim()} onClick={()=>void create(true)}>先导入，稍后配置</Button>}
   {canImport&&<Button type="primary" loading={busy==='create'&&canConfirm} disabled={!!busy||!name.trim()||!canConfirm} onClick={()=>void create()}>导入工作流</Button>}
  </>}
 </div>}>
  <ErrorBanner error={error}/>
  {!preview&&<label className={styles.picker} data-dragging={dragging} onDragOver={event=>{event.preventDefault();setDragging(true);}} onDragLeave={()=>setDragging(false)} onDrop={event=>{event.preventDefault();setDragging(false);if(event.dataTransfer.files.length!==1){setError('请每次选择一个工作流文件。');return;}choose(event.dataTransfer.files[0]);}}>选择或拖入工作流文件<input type="file" accept=".json,.yaml,.yml,.dsl,.zip" aria-label="选择工作流导入文件" disabled={busy==='create'} onChange={event=>choose(event.target.files?.[0])}/><small>支持 Yai、Dify 工作流文件和 ZIP</small>{file&&<strong>{file.name}</strong>}</label>}
  {busy&&busy!=='create'&&<div className={styles.status} role="status"><Spin size="small"/> 正在进行服务端检查，可取消；尚未创建流程。</div>}
  {needsMember&&<label className={styles.name}>ZIP 中的工作流<select aria-label="ZIP 中的工作流" value={member} onChange={event=>setMember(event.target.value)}><option value="">请选择一份</option>{preview?.archiveEntries?.map(path=><option key={path} value={path}>{path}</option>)}</select></label>}
  {preview&&!needsMember&&<>{preview.canSaveMigration&&!preview.bindings.length&&!preview.canCreate&&<Alert type="warning" showIcon closable message="有需要适配的节点，可以先导入再处理。" />}<WorkflowFileSummary preview={preview}/><WorkflowFileBindings requirements={preview.bindings} value={bindings} disabled={!!busy} onChange={value=>{setBindings(value);setServerReport([]);confirmationKey.current='';}}/><label className={styles.name}>工作流名称<Input aria-label="导入工作流名称" maxLength={200} value={name} disabled={!!busy} onChange={event=>{setName(event.target.value);confirmationKey.current='';migrationKey.current='';}}/></label><WorkflowFileReport items={[...preview.diagnostics,...serverReport]}/></>}
 </Modal>;
}
