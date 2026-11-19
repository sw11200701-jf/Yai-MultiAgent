'use client';

import type {ReactNode} from 'react';
import {promptVariablePaths} from '@/lib/workflow/local-prompts';
import type {ObjectValue, Schema, VariableOption} from '@/lib/workflow/types';
import styles from './studio.module.css';

const roleLabels: Record<string, string> = {system: '系统提示词', user: '用户提示词', assistant: '示例回复'};

export function ModelInputBindings({values, schema, workflowSchema, variables, config, prompt, children}: {
  values: ObjectValue;
  schema: Schema;
  workflowSchema?: Schema;
  variables: VariableOption[];
  config: ObjectValue;
  prompt?: unknown;
  children: ReactNode;
}) {
  const messages = Array.isArray(config.prompt_messages) ? config.prompt_messages : [
    {role: 'system', content: config.system_prompt},
    {role: 'user', content: config.user_prompt ?? prompt},
  ];
  const uses = new Map<string, Set<string>>();
  for (const message of messages) {
    if (typeof message?.content !== 'string' || !Object.hasOwn(roleLabels, message.role)) continue;
    for (const path of promptVariablePaths(message.content)) {
      const name = path.split('.')[0];
      const roles = uses.get(name) ?? new Set<string>();
      roles.add(roleLabels[message.role]);
      uses.set(name, roles);
    }
  }
  const objectRef = typeof values.$ref === 'string' ? values.$ref : undefined;
  const names = objectRef === undefined ? [...new Set([...Object.keys(schema.properties || {}), ...Object.keys(values)])] : [];
  return <section className={styles.editorSection} aria-label="模型输入变量">
    <h3>输入变量 {names.length > 0 && <small className={styles.inputCount}>{names.length}</small>}</h3>
    {objectRef !== undefined ? <div className={styles.modelBindingSource}>
      <strong>完整变量对象</strong>
      <span>{variables.find(variable => variable.ref === objectRef)?.label || objectRef || '尚未选择来源'}</span>
    </div> : names.length > 0 ? <dl className={styles.modelBindingList}>
      {names.map(name => {
        const value = values[name];
        const ref = value && typeof value.$ref === 'string' ? value.$ref : undefined;
        const source = ref ? variables.find(variable => variable.ref === ref) : undefined;
        const configured = ref !== undefined ? Boolean(ref.trim()) : value !== undefined;
        const roles = [...(uses.get(name) ?? [])];
        const startField = ref?.match(/^inputs\.([^.]+)/)?.[1];
        const requiredAtRun = startField && workflowSchema?.required?.includes(startField);
        return <div key={name} className={styles.modelBindingRow}>
          <dt><code>{name}</code>{schema.required?.includes(name) && <small>必填</small>}</dt>
          <dd>
            <div className={styles.modelBindingSource}>
              <strong>{!configured ? '未设置来源' : ref ? source?.label || ref : '固定值'}</strong>
              {ref && source && <code>{ref}</code>}
              {requiredAtRun && <small>运行时必填</small>}
              {configured && ref === undefined && (value === null || typeof value !== 'object') && <code>{JSON.stringify(value)?.slice(0, 120)}</code>}
              {ref && value.optional && <small>分支跳过时允许为空</small>}
            </div>
            {roles.length > 0 && <div className={styles.modelBindingUses}>{roles.map(role => <span key={role}>{role}</span>)}</div>}
          </dd>
        </div>;
      })}
    </dl> : <p className={styles.hint}>此节点暂无输入变量。</p>}
    <details className={styles.details}>
      <summary>编辑输入</summary>
      {children}
    </details>
  </section>;
}
