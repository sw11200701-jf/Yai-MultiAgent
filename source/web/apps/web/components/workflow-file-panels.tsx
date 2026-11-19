'use client';
import {Alert,Empty,Select,Space,Tag} from 'antd';
import type {FileBindings,FileDiagnostic,FileBindingRequirement,WorkflowFilePreview} from '@/lib/workflow-file-view';
import styles from './workflow-file-io.module.css';

export function WorkflowFileReport({items}:{items:FileDiagnostic[]}){
 if (!items.length) return null;
 const unique = [...new Map(items.map(item=>[JSON.stringify([item.code,item.nodeId,item.field,item.message]),item])).values()];
 const blocking = unique.filter(item=>item.severity==='blocking').length;
 return <details className={styles.report} aria-label="工作流文件兼容报告" key={String(blocking)} open={blocking ? true : undefined}><summary>{blocking ? `${blocking} 项待处理 · 兼容报告` : `兼容说明 · ${unique.length} 项`}</summary>{unique.map((item,index)=><Alert key={`${item.code}:${index}`} type={item.severity==='blocking'?'error':item.severity==='warning'?'warning':'info'} showIcon message={item.message} description={<Space wrap>{item.nodeId&&<span>节点：{item.nodeId}</span>}{item.field&&<span>字段：{item.field}</span>}<small>{item.code}</small></Space>}/>)}</details>;
}
export function WorkflowFileBindings({requirements,value,onChange,disabled=false}:{requirements:FileBindingRequirement[];value:FileBindings;onChange:(value:FileBindings)=>void;disabled?:boolean}){
 if (!requirements.length) return null;
 return <section className={styles.bindings} aria-label="工作流资源映射"><h3>选择工作流要用的资源</h3>{requirements.map(item=>{const chosen=value[item.key];const selection=item.multiple&&Array.isArray(chosen)?chosen.filter(id=>item.choices.some(choice=>choice.id===id)):typeof chosen==='string'&&item.choices.some(choice=>choice.id===chosen)?chosen:undefined;return <article className={styles.binding} key={item.key}><label>{item.label}{item.required?'（必选）':'（可选）'}{item.nodeId&&<small>{item.nodeId}</small>}<Select aria-label={`映射资源 ${item.key}`} mode={item.multiple?'multiple':undefined} allowClear showSearch optionFilterProp="label" disabled={disabled||!item.choices.length} placeholder={item.choices.length?'选择当前可访问的资源':'没有可选择的授权资源'} value={selection} options={item.choices.map(choice=>({value:choice.id,label:choice.label}))} onChange={id=>{const next={...value};if(id&&(!Array.isArray(id)||id.length))next[item.key]=id;else delete next[item.key];onChange(next);}}/></label>{!item.choices.length&&<p className="hint">请先配置或授权资源，再重新导入。</p>}</article>;})}</section>;
}
export function WorkflowFileSummary({preview}:{preview:WorkflowFilePreview}){
 return <section className={styles.summary} aria-label="工作流转换预览">
  <h3>{preview.name||'待命名工作流'}</h3>
  <span>{preview.nodeCount} 个节点 · {preview.edgeCount} 条连线</span>
  <details><summary>查看节点列表</summary>
   <Space wrap><Tag>{preview.formatLabel}</Tag><Tag>{preview.versionLabel}</Tag></Space>
   {preview.nodes.length?<ol className={styles.nodes}>{preview.nodes.map(node=><li key={node.id}><strong>{node.label||node.id}</strong><small>{node.typeLabel}</small></li>)}</ol>:<Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有可预览的节点"/>}
  </details>
 </section>;
}
