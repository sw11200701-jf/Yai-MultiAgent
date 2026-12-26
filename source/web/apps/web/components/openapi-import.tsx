'use client';
import {useDraftDialog} from './form-guide';
import {useRef, useState} from 'react';
import {Alert, App, Button, Checkbox, Collapse, Form, Modal, Select, Space} from 'antd';
import {request, send} from '@/lib/api';
import {errorMessage} from '@/lib/errors';
import {fileLimit, openApiDraft, previewOpenApi, type OpenApiPreview} from '@/lib/openapi-import';

export default function OpenApiImport({connections, onPublished}: {
  connections: {id: string; name: string}[];
  onPublished: () => Promise<void>;
}) {
  const {message} = App.useApp();
  const input = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [preview, setPreview] = useState<OpenApiPreview>();
  const [selected, setSelected] = useState<string[]>([]);
  const [connection, setConnection] = useState<string>();
  const [saved, setSaved] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [uncertain,setUncertain]=useState(false);
  const draft=useDraftDialog(open,busy,'导入设置',()=>setOpen(false),()=>!saved&&!uncertain&&!!(preview||connection));
  async function read(file: File) {
    setError('');
    setBusy(true);
    setPreview(undefined);
    setSelected([]);
    try {
      if (file.size > fileLimit) throw Error('OpenAPI 文件超过 1 MiB');
      const doc = previewOpenApi(await file.text());
      setPreview(doc);
      setSelected(doc.operations.slice(0, 32).map(op => op.key));
    } catch (e) { setError(errorMessage(e)); }
    finally {setBusy(false);}
  }
  async function confirm() {
    if (!preview || !connection || busy||uncertain||!selected.length) return;
    setError('');
    setBusy(true);
    try {
      if (saved) {
        const path = '/plugins/' + encodeURIComponent(saved);
        const current = await request(path);
        if (current.revision !== 1) throw Error('草稿已被修改，请在插件管理中核对并发布');
        if (current.status === 'draft') await send(path + '/publish');
        else if (current.status !== 'published') throw Error('该草稿已无法发布');
        message.success('插件已发布，可在调用设置中启用');
        setOpen(false);
        await onPublished();
      } else {
        const data = await send('/plugins', openApiDraft(preview, selected, connection));
        setSaved(data.id);
      }
    } catch (e) {if((e as any)?.writeUnconfirmed)setUncertain(true);setError(errorMessage(e));}
    finally {setBusy(false);}
  }
  return <>
    <Button onClick={() => {
      setOpen(true);setUncertain(false); setPreview(undefined); setConnection(undefined); setSelected([]); setSaved(''); setError('');
    }}>导入 OpenAPI</Button>
    <Modal open={open} width={700} title="导入 OpenAPI 插件" confirmLoading={busy} onOk={confirm}
      okText={saved ? '发布插件' : '创建插件草稿'} cancelText={uncertain?'关闭并核对':saved ? '保留草稿并关闭' : '取消'}
      okButtonProps={{disabled: !connection || !selected.length || busy||uncertain}} maskClosable={false} onCancel={draft.close}>
      <p>先选接口说明文件（OpenAPI 3.0 或 3.1 的 JSON，最大 1 MiB），再选择服务连接和需要的接口。创建草稿不会发布，也不会发出接口请求。</p>
      {error && <Alert showIcon type="error" message={error}/>}
      {saved && <Alert showIcon type="success" message="插件草稿已创建，可立即发布或保留草稿。"/>}
      <Space direction="vertical" style={{width:'100%'}}>
         {(!connections.length||uncertain)&&<p className="hint">{uncertain?'请在插件列表查看上一次操作的结果。':'还没有服务连接。请先添加服务地址，回来刷新调用设置。'} <a href="?page=plugins" target="_blank" rel="noopener noreferrer">打开插件与服务</a></p>}
        <Button disabled={busy || !!saved||uncertain} onClick={() => input.current?.click()}>{preview ? '重新选择文件' : '选择 JSON 文件'}</Button>
        <input hidden ref={input} type="file" accept=".json,application/json" onChange={e => {
          const file = e.currentTarget.files?.[0]; e.currentTarget.value = ''; if (file) void read(file);
        }}/>
        {preview && <>
          <h3>{preview.name}</h3>
          {preview.description && <p>{preview.description}</p>}
          <Form.Item label="服务连接"><Select aria-label="OpenAPI 服务连接" disabled={busy || !!saved}
            placeholder="选择对应的服务连接" style={{minWidth:220}} value={connection} onChange={setConnection}
            options={connections.map(c => ({value:c.id,label:c.name}))}/></Form.Item>
          <strong>可导入 {preview.operations.length} 个接口，已选 {selected.length} / 32</strong>
          <div style={{maxHeight:270,overflowY:'auto'}}>
            {preview.operations.map(op => <div key={op.key}>
              <Checkbox disabled={busy || !!saved || (!selected.includes(op.key) && selected.length >= 32)} checked={selected.includes(op.key)}
                onChange={e => setSelected(keys => e.target.checked ? [...keys, op.key] : keys.filter(k => k !== op.key))}>
                {op.endpoint.name} · <code>{op.key}</code>
              </Checkbox>
            </div>)}
          </div>
          {!!preview.skipped.length && <Collapse size="small" items={[{key: 'skipped',label: '已跳过 ' + preview.skipped.length + ' 项 · 查看原因',
            children: <ul>{preview.skipped.map((op, i) => <li key={i}><code>{op.key}</code> · {op.reason}</li>)}</ul>} ]}/>}
        </>}
      </Space>
    </Modal>
  </>;
}
