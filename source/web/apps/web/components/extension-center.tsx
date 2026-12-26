'use client';
import {useDraftDialog} from './form-guide';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, App, Button, Form, Input, Modal, Select, Space, Switch, Table, Tabs, Tag } from 'antd';
import { ReloadOutlined } from '@ant-design/icons';
import { request, send, time } from '@/lib/api';
import { errorMessage } from '@/lib/errors';
import SkillLibrary from './skill-library';
import OpenApiImport from './openapi-import';
import {HarnessModel, Marketplace} from './harness-settings';
import NativeMarket from './dsh-native-market';

type Extension = {
  id: string;
  kind: 'http' | 'skill' | 'mcp';
  name: string;
  description: string;
  enabled: boolean;
  allow_child: boolean;
  dependencies: string[];
  available: boolean;
  write: boolean;
  version?: number;
  connection?: string;
};
type Catalog = {items: Extension[]; connections: {id: string; name: string}[]};
const kinds = { http: 'HTTP 插件', skill: 'Skill', mcp: 'MCP 工具' };
const endpoint = '/multiagent/extensions';

function tabRoute() {
  const query = new URLSearchParams(typeof window === 'undefined' ? '' : window.location.search);
  const tab = query.get('tab');
  return {tab: tab && ['skills','history','model','market','mcp'].includes(tab) ? tab : 'catalog', run: query.get('run') || ''};
}
type CallRow = {run_id: string; id: string; name: string; kind: Extension['kind']; status: 'issued' | 'completed' | 'failed' | 'denied' | 'unconfirmed'; code?: string; created_at: string; child: boolean};
const statusLabels = {issued: '已发起', completed: '已完成', failed: '失败', denied: '已拒绝', unconfirmed: '已发送，结果待核实'};
const statusColors = {issued: 'blue', completed: 'green', failed: 'red', denied: 'orange', unconfirmed: 'gold'};

function CallHistory({run, onFilter}: {run: string; onFilter: (id: string) => void}) {
  const [filter, setFilter] = useState(run);
  const [rows, setRows] = useState<CallRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setRows([]); setError(''); setFilter(run);
    const path = endpoint + '/history' + (run ? '?run_id=' + encodeURIComponent(run) : '');
    void request<{items: CallRow[]}>(path, {signal: controller.signal})
      .then(data => {if (!controller.signal.aborted) setRows(data.items);})
      .catch(e => {if (!controller.signal.aborted) setError(errorMessage(e));})
      .finally(() => {if (!controller.signal.aborted) setLoading(false);});
    return () => controller.abort();
  }, [run, revision]);
  return <>
    <Space wrap style={{marginBottom:16}}>
      <strong>我的调用记录</strong>
      <small>最近 50 次</small>
      <Input.Search aria-label="输入运行编号查找" placeholder="输入运行编号查找" allowClear value={filter}
        onChange={e => setFilter(e.target.value)} onSearch={value => onFilter(value.trim())}/>
      <Button aria-label="刷新调用记录" disabled={loading} icon={<ReloadOutlined/>} onClick={() => setRevision(n => n + 1)}/>
    </Space>
    {error && <Alert type="error" showIcon message={error}/>}
    <Table<CallRow> size="small" scroll={{x:760}} loading={loading} rowKey={row => row.run_id + ':' + row.id}
      dataSource={rows} locale={{emptyText: run ? '本次运行暂无可见调用记录' : '当前账号暂无调用记录'}}
      columns={[
        {title:'调用时间', render:(_, row) => time(row.created_at)},
        {title:'工具或技能', render:(_, row) => <><strong>{row.name}</strong><div>{kinds[row.kind]}</div></>},
        {title:'调用方', render:(_, row) => row.child ? '子智能体' : '主智能体'},
        {title:'结果', render:(_, row) => <><Tag color={statusColors[row.status]}>{statusLabels[row.status]}</Tag> {row.code&&<><div>{errorMessage({code:row.code})}</div>
            <details className="subtle"><summary>查看错误码</summary>{row.code}</details></>}</>},
        {title:'运行记录', dataIndex:'run_id', render:id => <details><summary>查看运行编号</summary><code>{id}</code></details>}
      ]}/>
  </>;
}

export default function ExtensionCenter({onNavigate}: {onNavigate: (page: string) => unknown}) {
  const {message} = App.useApp();
  const [route, setRoute] = useState(tabRoute);
  useEffect(() => {
    const sync = () => setRoute(tabRoute());
    window.addEventListener('zhangpu:route-accepted', sync);
    window.addEventListener('zhangpu:navigation', sync);
    return () => {window.removeEventListener('zhangpu:route-accepted', sync); window.removeEventListener('zhangpu:navigation', sync);};
  }, []);
  function openTab(tab: string, run = '') {
    const params = new URLSearchParams({page: 'extensions', tab});
    if (tab === 'history' && run) params.set('run', run);
    onNavigate('?' + params.toString());
  }
  const [catalog, setCatalog] = useState<Catalog>({items: [], connections: []});
  const [connection, setConnection] = useState<string>();
  const [search, setSearch] = useState('');
  const [editing, setEditing] = useState<Extension>();
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [saveError, setSaveError] = useState('');
  const generation = useRef(0);
  const load = useCallback(async () => {
    const current = ++generation.current;
    setLoading(true);
    setError('');
    try {
      const data = await request<Catalog>(endpoint);
      if (current === generation.current) {
        setCatalog(data);
        setConnection(old=>data.connections.some(c=>c.id===old)?old:undefined);
      }
    } catch (e) {
      if (current === generation.current) setError(errorMessage(e));
    } finally {
      if (current === generation.current) setLoading(false);
    }
  }, []);
  useEffect(() => {void load(); return () => {generation.current++;};}, [load]);

  async function discover() {
    if (!connection||busy||loading) return;
    setBusy(true);
    setError('');
    try {
      const data = await send<Catalog>(endpoint + '/mcp/discover', {connection_id: connection});
      setCatalog(data);
      message.success('已刷新该连接的 MCP 工具');
    } catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); }
  }
  async function save() {
    if (!editing||busy)return;
    if(invalidDependencies){setSaveError('请先移除不可用的工具，或在调用设置中检查这些工具的使用范围。');return;}
    setBusy(true);
    setSaveError('');
    try {
      const {enabled, allow_child, dependencies} = editing;
      await send(endpoint + '/' + encodeURIComponent(editing.id), {enabled, allow_child, dependencies}, 'PATCH');
      setEditing(undefined);
      message.success('调用设置已保存');
      await load();
    } catch (e) { setSaveError(errorMessage(e)); }
    finally { setBusy(false); }
  }
  const original=catalog.items.find(entry=>entry.id===editing?.id);
  const permissions=useDraftDialog(!!editing,busy,'调用设置',()=>setEditing(undefined),
    ()=>!!editing&&!!original&&(original.enabled!==editing.enabled||original.allow_child!==editing.allow_child||
      JSON.stringify(original.dependencies)!==JSON.stringify(editing.dependencies)));
  const invalidDependencies=editing?.kind==='skill'&&editing.enabled&&editing.dependencies.some(id=>{
    const item=catalog.items.find(row=>row.id===id);
    return !item?.available||!item.enabled||(editing.allow_child&&!item.allow_child);
  });
  const names = new Map(catalog.items.map(row => [row.id, row.name]));
  const query = search.trim().toLowerCase();
  const items = catalog.items.filter(row => [row.name, row.description, kinds[row.kind]].join(' ').toLowerCase().includes(query));
  return <>
    <div className="page-title"><div className="page-title-copy"><h1>插件与 Skill</h1>
      <p>选择当前账号的主智能体和子智能体可以调用的工具与技能。</p></div>
      <Button onClick={() => onNavigate('plugins')}>配置插件与连接</Button>
    </div>
    <section className="panel">
      <Tabs activeKey={route.tab} onChange={tab => openTab(tab)} items={[
        {key: 'catalog', label: '调用设置', children: <>
          {error && <Alert type="error" showIcon message={error}/>}
          <Space wrap style={{marginBottom: 16}}>
            <Input.Search aria-label="搜索工具或 Skill" placeholder="搜索名称、说明或类型" allowClear value={search} onChange={e => setSearch(e.target.value)}/>
            <Select notFoundContent="请先添加服务连接" showSearch optionFilterProp="label" aria-label="MCP 服务连接" placeholder="选择 MCP 服务连接" value={connection} style={{minWidth: 180}}
              disabled={busy || loading} onChange={setConnection} options={catalog.connections.map(c => ({value: c.id, label: c.name}))}/>
            <Button loading={busy && !editing} disabled={!connection || loading} onClick={discover}>发现 MCP 工具</Button>
            <OpenApiImport connections={catalog.connections} onPublished={load}/>
            <Button aria-label="刷新调用设置" icon={<ReloadOutlined/>} disabled={busy || loading} onClick={load}/>
          </Space>
          <p className="hint">点工具右侧的「配置」选择谁可以调用。添加或发布插件后，请先在这里启用。</p>
          <Table<Extension> rowKey="id" loading={loading} dataSource={items} scroll={{x: 820}} size="middle"
            locale={{emptyText: query ? '没有匹配的工具或 Skill' : '还没有可用工具。请先发布插件、创建技能或添加 MCP 服务。'}}
            columns={[
              {title: '名称', render: (_, r) => <><strong>{r.name}</strong>{r.version && <Tag>v{r.version}</Tag>}
                <div>{r.description}</div>{r.connection && <small>服务连接 · {r.connection}</small>}</>},
              {title: '类型', render: (_, r) => kinds[r.kind]},
              {title: '调用权限', render: (_, r) => <Space wrap size={4}>
                <Tag color={r.enabled ? 'blue' : undefined}>{r.enabled ? '已启用' : '已停用'}</Tag>
                {!r.available && <Tag color="orange">当前不可用</Tag>}
                {r.enabled && <Tag>{r.allow_child ? '主、子智能体' : '仅主智能体'}</Tag>}
                {r.write && <Tag color="gold">调用前需确认</Tag>}
              </Space>},
              {title: '依赖', render: (_, r) => r.dependencies.map(id => names.get(id) || id).join('、') || '无'},
              {title: '操作', render: (_, r) => <Button type="link" disabled={busy||loading} onClick={() => {setSaveError(''); setEditing({...r});}}>配置</Button>}
            ]}/>
        </>},
        {key:'market',label:'DSH 插件市场',children:route.tab==='market'&&<NativeMarket/>},
        {key:'mcp',label:'MCP 服务',children:route.tab==='mcp'&&<Marketplace installed={load} onConnections={()=>onNavigate('plugins')}/>},
        {key:'model',label:'主智能体模型',children:route.tab==='model'&&<HarnessModel onManage={()=>onNavigate('models')}/>},
        {key: 'skills', label: 'Skill 管理', children: <SkillLibrary onChange={load} onSettings={()=>openTab('catalog')}/>},
        {key: 'history', label: '调用记录', children: route.tab === 'history' && <CallHistory run={route.run} onFilter={run => openTab('history', run)}/>}
      ]}/>
    </section>
    <Modal title={editing && '配置 · ' + editing.name} open={!!editing} okText="保存" cancelText="取消"
      maskClosable={false} confirmLoading={busy} onCancel={permissions.close} onOk={save}>
      {editing && <Form disabled={busy} layout="vertical">
        {saveError && <Alert type="error" showIcon message={saveError}/>}
        <p className="hint">这里的设置只影响你的账号。关闭后，新的任务将不再使用这项工具或技能。</p>
        <Form.Item label="允许主智能体使用"><Switch aria-label="启用能力" checked={editing.enabled} onChange={enabled => setEditing({...editing, enabled})}/></Form.Item>
        <Form.Item label="也允许子智能体使用" extra={editing.enabled?undefined:"先启用主智能体。原来的子智能体设置会保留。"}><Switch aria-label="允许子智能体调用" disabled={!editing.enabled||busy} checked={editing.allow_child}
          onChange={allow_child => setEditing({...editing, allow_child})}/></Form.Item>
        {editing.kind === 'skill' && <Form.Item label="依赖工具" extra="可选择已启用的工具。允许子智能体调用时，依赖工具也须开放给子智能体。"><Select aria-label="所需依赖" mode="multiple" maxCount={16} optionFilterProp="label" value={editing.dependencies}
          options={catalog.items.filter(row => row.kind !== 'skill').map(row => ({label: row.name + ' · ' + kinds[row.kind], value: row.id, disabled: !row.enabled || !row.available || (editing.allow_child && !row.allow_child)}))}
          onChange={dependencies => setEditing({...editing, dependencies})}/></Form.Item>}
        {invalidDependencies&&<Alert type="warning" message="有些依赖工具已停用，或未开放给子智能体。请核对所选工具和调用范围。"/>}
        {editing.write && <Alert type="info" showIcon message="调用此工具前需要用户确认。"/>}
      </Form>}
    </Modal>
  </>;
}
