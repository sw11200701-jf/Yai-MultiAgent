'use client';
import {useEffect, useState} from 'react';
import {Alert, Button, Checkbox, Select, Space} from 'antd';
import {list, send, type Json} from '@/lib/api';
import {formatError, type FormattedError} from '@/lib/errors';
import {ErrorBanner} from './shared';

export default function PublicationAccessCheck({path, version, onNavigate}: {
  path: string; version: Json; onNavigate: (page: string) => void;
}) {
  const [keys, setKeys] = useState<Json[]>([]);
  const [keyId, setKeyId] = useState<string>();
  const [upload, setUpload] = useState(() => new URLSearchParams(window.location.search).get('upload') === '1');
  const [checking, setChecking] = useState(false);
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);
  const [loadError, setLoadError] = useState<FormattedError>();
  const [error, setError] = useState<FormattedError>();
  const [result, setResult] = useState<{allowed: boolean; message?: string}>();

  useEffect(() => {
    let active = true;
    setLoading(true);
    setLoadError(undefined);
    list('/platform/keys').then(items => {
      if (!active) return;
      const available = items.filter(key => key.active);
      setKeys(available);
      const previous = new URLSearchParams(window.location.search).get('key');
      setKeyId(available.find(key => key.id === previous)?.id ?? (available.length === 1 ? available[0].id : undefined));
    }).catch(e => { if (active) setLoadError(formatError(e)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [attempt]);

  async function check() {
    if (!keyId || checking) return;
    setChecking(true);
    setResult(undefined);
    setError(undefined);
    try {
      const receipt = await send(path + '/versions/' + encodeURIComponent(version.id) + '/check-access', {
        key_id: keyId, check_material_upload: upload
      });
      setResult({allowed: receipt.allowed, message: receipt.message});
    } catch (e) {
      setError(formatError(e));
    } finally {
      setChecking(false);
    }
  }
  return <section aria-label="调用授权检查">
    <h3>这把密钥能调用 v{version.version} 吗？</h3>
    <Space wrap>
      <Select aria-label="要检查的平台密钥" style={{width:250, maxWidth:'100%'}}
        placeholder="选择调用方使用的密钥" loading={loading} disabled={checking || !keys.length}
        value={keyId} options={keys.map(key => ({value:key.id, label:key.name + ' · ' + key.prefix}))}
        onChange={id => { setKeyId(id); setResult(undefined); setError(undefined); }}/>
      <Checkbox disabled={checking} checked={upload} onChange={e => {
        setUpload(e.target.checked); setResult(undefined); setError(undefined);
      }}>同时检查创建材料知识库的权限</Checkbox>
      <Button disabled={!keyId} loading={checking} onClick={check}>检查授权</Button>
      {keyId && <Button disabled={checking} onClick={() => {
        const query = new URLSearchParams({page:'platform-access', key:keyId, kind:version.source.kind,
          id:version.source.id, version:version.id, upload:upload ? '1' : '0'});
        onNavigate('?' + query.toString());
      }}>修改这把密钥的授权</Button>}
    </Space>
    {loadError && <><ErrorBanner error={loadError}/><Button onClick={() => setAttempt(v => v + 1)}>重新加载密钥</Button></>}
    {!loading && !loadError && !keys.length && <p>当前没有可用密钥。<Button type="link" onClick={() => onNavigate('?'+new URLSearchParams({page:'platform-access',create:'1',
       kind:version.source.kind,id:version.source.id,version:version.id,upload:upload?'1':'0'}))}>前往创建密钥</Button></p>}
    <ErrorBanner error={error}/>
    <div aria-live="polite">{result && <Alert showIcon style={{marginTop:12}}
      type={result.allowed ? 'success' : 'warning'}
      message={result.allowed ? '调用授权检查通过' : '调用授权需要调整'}
      description={result.allowed
        ? '按当前授权换取的新令牌可通过此版本的调用权限检查。' + (upload ? '也可创建材料知识库。' : '') + '本次检查未运行模型。'
        : result.message}/>}</div>
  </section>;
}
