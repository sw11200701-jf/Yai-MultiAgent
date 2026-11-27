'use client';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, App, Button, Collapse, Form, Input, Modal, Popconfirm, Space, Table, Tag } from 'antd';
import { PlusOutlined, ReloadOutlined, UploadOutlined } from '@ant-design/icons';
import { request, send } from '@/lib/api';
import { errorMessage } from '@/lib/errors';

type Draft = {name: string; description: string; instructions: string; references: {path: string; text: string}[]};
type Skill = {id: string; name: string; description: string; revision: number; status: 'draft' | 'published' | 'archived'; published_version_id?: string};
type Editor = {draft: Draft; skill?: Skill; file?: File};
const endpoint = '/plugins/skills';
const statuses = {draft: '草稿', published: '已发布', archived: '已归档'};
const empty = (): Draft => ({name: '', description: '', instructions: '', references: []});

export default function SkillLibrary({onChange}: {onChange: () => Promise<void>}) {
  const {message} = App.useApp();
  const [skills, setSkills] = useState<Skill[]>([]);
  const [editor, setEditor] = useState<Editor>();
  const [error, setError] = useState('');
  const [editorError, setEditorError] = useState('');
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const chooser = useRef<HTMLInputElement>(null);
  const generation = useRef(0);
  const load = useCallback(async () => {
    const current = ++generation.current;
    setLoading(true);
    setError('');
    try {
      const {items} = await request<{items: Skill[]}>(endpoint);
      if (current === generation.current) setSkills(items);
    } catch (e) { if (current === generation.current) setError(errorMessage(e)); }
    finally { if (current === generation.current) setLoading(false); }
  }, []);
  useEffect(() => {void load(); return () => {generation.current++;};}, [load]);

  function open(value: Editor) {setEditorError(''); setEditor(value);}
  async function action(work: () => Promise<void>, inEditor = false) {
    const showError = inEditor ? setEditorError : setError;
    showError('');
    setBusy(true);
    try { await work(); }
    catch (e) { showError(errorMessage(e)); }
    finally { setBusy(false); }
  }
  async function changed(notice: string) {
    setEditor(undefined);
    message.success(notice);
    await Promise.all([load(), onChange()]);
  }
  function fileRequest<T>(operation: 'preview' | 'upload', file: File) {
    return request<T>(endpoint + '/' + operation + '?filename=' + encodeURIComponent(file.name),
      {method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: file});
  }
  function preview(file: File) {
    void action(async () => {
      if (file.size > 1048576 || file.size === 0) throw Error('请选择大小为 1 字节至 1 MiB 的技能文件');
      const result = await fileRequest<{draft: Draft}>('preview', file);
      open({file, draft: result.draft});
    });
  }
  function detail(skill: Skill) {
    void action(async () => {
      const data = await request<Skill & {draft: Draft}>(endpoint + '/' + encodeURIComponent(skill.id));
      open({skill: data, draft: data.draft});
    });
  }
  function save() {
    if (!editor) return;
    const {file, skill, draft} = editor;
    void action(async () => {
      if (file) await fileRequest('upload', file);
      else {
        if (!/^[a-z][a-z0-9-]{0,63}$/.test(draft.name)) throw Error('名称须以小写字母开头，最多 64 位，可包含小写字母、数字和连字符');
        if (!draft.description.trim() || !draft.instructions.trim()) throw Error('请填写用途说明和指导正文');
        if (skill) await send(endpoint + '/' + encodeURIComponent(skill.id), {expected_revision: skill.revision, draft}, 'PUT');
        else await send(endpoint, draft);
      }
      await changed(file ? 'Skill 已导入为草稿' : 'Skill 草稿已保存');
    }, true);
  }
  function transition(skill: Skill, operation: 'publish' | 'archive') {
    void action(async () => {
      await send(endpoint + '/' + encodeURIComponent(skill.id) + '/' + operation, {expected_revision: skill.revision});
      await changed(operation === 'publish' ? 'Skill 版本已发布' : 'Skill 已归档');
    });
  }
  function update(field: 'name' | 'description' | 'instructions', value: string) {
    setEditor(previous => previous && {...previous, draft: {...previous.draft, [field]: value}});
  }
  const archived = editor?.skill?.status === 'archived';
  const readOnly = archived || !!editor?.file;
  const locked = loading || busy;
  return <>
    {error && <Alert type="error" showIcon message={error}/>}
    <Space wrap style={{marginBottom: 16}}>
      <Button type="primary" icon={<PlusOutlined/>} disabled={locked} onClick={() => open({draft: empty()})}>新建 Skill</Button>
      <Button icon={<UploadOutlined/>} disabled={locked} onClick={() => chooser.current?.click()}>导入 SKILL.md 或 ZIP</Button>
      <Button aria-label="刷新 Skill 列表" icon={<ReloadOutlined/>} disabled={locked} onClick={load}/>
      <input ref={chooser} type="file" accept=".md,.zip" hidden onChange={event => {
        const file = event.currentTarget.files?.[0];
        event.currentTarget.value = '';
        if (file) preview(file);
      }}/>
    </Space>
    <Table<Skill> rowKey="id" dataSource={skills} loading={locked} size="middle" scroll={{x: 650}}
      locale={{emptyText: '暂无 Skill，可新建草稿或导入文件。'}}
      columns={[
        {title: 'Skill', render: (_, r) => <><strong>{r.name}</strong><div>{r.description}</div></>},
        {title: '状态', render: (_, r) => <Tag color={r.status === 'published' ? 'green' : undefined}>
          {r.status === 'draft' && r.published_version_id ? '有待发布的修改' : statuses[r.status]}</Tag>},
        {title: '操作', render: (_, r) => <Space size="small" wrap>
          <Button size="small" disabled={locked} onClick={() => detail(r)}>{r.status === 'archived' ? '查看' : '编辑'}</Button>
          {r.status === 'draft' && <Button size="small" disabled={locked} onClick={() => transition(r, 'publish')}>发布</Button>}
          {r.status !== 'archived' && <Popconfirm title={'归档 ' + r.name + '？'} description="归档后，智能体将无法加载该 Skill。"
            okText="归档" cancelText="取消" onConfirm={() => transition(r, 'archive')}>
            <Button size="small" disabled={locked}>归档</Button>
          </Popconfirm>}
        </Space>}
      ]}/>
    <Modal open={!!editor} title={editor?.file ? '导入预览 · ' + editor.file.name : archived ? '查看已归档 Skill' : editor?.skill ? '编辑 Skill 草稿' : '新建 Skill'}
      okText={editor?.file ? '导入为草稿' : '保存草稿'} cancelText={archived ? '关闭' : '取消'}
      okButtonProps={{style: archived ? {display: 'none'} : undefined}} confirmLoading={busy}
      onCancel={() => {if (!busy) setEditor(undefined);}} onOk={save} width={660}>
      {editor && <Form layout="vertical">
        {editorError && <Alert type="error" showIcon message={editorError}/>}
        <Form.Item label="名称" htmlFor="skill-name"><Input id="skill-name" readOnly={readOnly} value={editor.draft.name} maxLength={64}
          placeholder="如 invoice-review" onChange={e => update('name', e.target.value)}/></Form.Item>
        <Form.Item label="用途说明" htmlFor="skill-description"><Input.TextArea id="skill-description" readOnly={readOnly}
          rows={2} maxLength={2000} value={editor.draft.description} onChange={e => update('description', e.target.value)}/></Form.Item>
        <Form.Item label="指导正文" htmlFor="skill-instructions"><Input.TextArea id="skill-instructions" readOnly={readOnly}
          rows={8} maxLength={32768} value={editor.draft.instructions} onChange={e => update('instructions', e.target.value)}/></Form.Item>
        {editor.draft.references.length > 0 && <Form.Item label="参考附件"><Collapse size="small" items={editor.draft.references.map(ref => ({
          key: ref.path, label: ref.path, children: <pre style={{whiteSpace: 'pre-wrap', overflowWrap: 'anywhere'}}>{ref.text}</pre>
        }))}/></Form.Item>}
      </Form>}
    </Modal>
  </>;
}
