import type {Json} from './api';
import type {PluginDraft} from './plugin-draft';

export const fileLimit = 1024 * 1024;
type Operation = {key: string; endpoint: Json; tool: Json};
export type OpenApiPreview = {name: string; description: string; operations: Operation[]; skipped: {key: string; reason: string}[]};
const reserved = new Set('url base_url host hostname headers authorization token api_key apikey secret secret_ref password access_token refresh_token bearer_token credential credential_ref tenant_id workspace_id actor_id operator_id allowed_entities allowed_origins allowed_binding_ids connection_id binding_id plugin_version_id tool_id __proto__ constructor prototype'.split(' '));
const unsafeKeys = new Set(['__proto__', 'constructor', 'prototype']);
const scalar = ['string', 'boolean', 'number', 'integer'];
function fail(reason: string): never {throw Error(reason);}
function object(value: unknown): Json {
  if (!value || typeof value !== 'object' || Array.isArray(value)) fail('文档中缺少有效的对象定义');
  return value as Json;
}
function label(value: unknown, limit: number, fallback: string) {
  return typeof value === 'string' && value.trim() ? value.trim().slice(0, limit) : fallback;
}

// Resolve only this file's component pointers. Bound the expanded tree as well as the file.
function expander(root: Json) {
  let nodes = 0, characters = 0;
  function expand(value: unknown, depth = 0, chain: string[] = []): unknown {
    if (++nodes > 30000 || depth > 20 || characters > 2 * fileLimit) fail('展开后的文档超过容量或深度限制');
    if (Array.isArray(value)) return value.map(v => expand(v, depth + 1, chain));
    if (!value || typeof value !== 'object') {
      if (typeof value === 'string') characters += value.length;
      return value;
    }
    const node = object(value);
    if ('$ref' in node) {
      const ref = node.$ref;
      if (typeof ref !== 'string' || !ref.startsWith('#/components/') || Object.keys(node).length !== 1)
        fail('仅支持没有附加属性的文档内 components 引用');
      if (chain.includes(ref)) fail('存在循环引用');
      let target = root;
      for (const segment of ref.slice(2).split('/')) {
        const key = segment.replace(/~1/g, '/').replace(/~0/g, '~');
        if (unsafeKeys.has(key) || !Object.prototype.hasOwnProperty.call(object(target), key)) fail('引用目标不存在');
        target = target[key];
      }
      return expand(target, depth + 1, [...chain, ref]);
    }
    return Object.fromEntries(Object.entries(node).map(([key, child]) => {
      if (unsafeKeys.has(key) || ['$dynamicRef', '$recursiveRef'].includes(key)) fail('包含不受支持的字段或引用');
      characters += key.length;
      return [key, expand(child, depth + 1, chain)];
    }));
  }
  return expand;
}

function schema(value: unknown, input: boolean): Json {
  const s = object(value);
  const output: Json = {};
  for (const [key, v] of Object.entries(s)) {
    if (['description','title','default','example','examples','deprecated','xml','externalDocs'].includes(key) || key.startsWith('x-')) continue;
    if (key === 'type' && [...scalar, 'object', 'array', 'null'].includes(v)) output.type = v;
    else if (key === 'properties') {
      output.properties = Object.fromEntries(Object.entries(object(v)).map(([name, p]) => {
        if (input && reserved.has(name.toLowerCase())) fail('业务参数含地址、凭据或平台保留字段');
        return [name, schema(p, input)];
      }));
    } else if (key === 'items') output.items = schema(v, input);
    else if (key === 'required' && Array.isArray(v) && v.every(x => typeof x === 'string') && new Set(v).size === v.length) output.required = v;
    else if (key === 'additionalProperties' && typeof v === 'boolean') output.additionalProperties = v;
    else if (key === 'enum' && Array.isArray(v) && v.length > 0 && v.every(x => x === null || ['boolean', 'number', 'string'].includes(typeof x))) output.enum = v;
    else if (['minimum', 'maximum'].includes(key) && Number.isFinite(v)) output[key] = v;
    else if (['minLength', 'maxLength', 'minItems', 'maxItems'].includes(key) && Number.isSafeInteger(v) && v >= 0) output[key] = v;
    else if (key === 'format' && ['int32','int64','float','double','date','date-time','uuid','email'].includes(v)) output.format = v;
    else fail('不支持的 Schema 属性或取值 · ' + key);
  }
  return output;
}

function convert(method: string, path: string, op: Json, inherited: unknown[], index: number): Operation {
  if (!/^\/(?!\/)/.test(path) || path.length > 500 || /[%?#\\\s]/.test(path) || path.split('/').some(p => p === '..' || p === '.')) fail('需要固定的根相对路径');
  const key = method + ' ' + path;
  if (op.callbacks) fail('不支持回调接口');
  const id = 'operation_' + index;
  const name = label(op.summary, 100, label(op.operationId, 100, key.slice(0, 100)));
  const endpoint: Json = {id, name, method, path, read_only: true};
  if (typeof op.operationId === 'string' && /^[A-Za-z][A-Za-z0-9_-]{0,63}$/.test(op.operationId)) endpoint.operation_id = op.operationId;
  const params = new Map<string, Json>();
  if (!Array.isArray(op.parameters ?? [])) fail('参数列表格式无效');
  for (const item of [...inherited, ...(op.parameters || [])]) {
    const p = object(item);
    params.set(p.in + ':' + p.name, p);
  }
  const placeholders = new Set([...path.matchAll(/\{([A-Za-z_][A-Za-z0-9_-]*)\}/g)].map(m => m[1]));
  if (/[{}]/.test(path.replace(/\{[A-Za-z_][A-Za-z0-9_-]*\}/g, ''))) fail('路径模板无效');
  const fields: Json[] = [];
  for (const p of params.values()) {
    if (!['path', 'query'].includes(p.in) || typeof p.name !== 'string' || !/^[A-Za-z_][A-Za-z0-9_-]{0,63}$/.test(p.name) || reserved.has(p.name.toLowerCase()))
      fail('仅支持有效的 path 和 query 业务参数');
    if (fields.some(f => f.name === p.name)) fail('参数名称在多个位置重复');
    if ((p.style && p.style !== (p.in === 'path' ? 'simple' : 'form')) || p.allowReserved || p.content) fail('参数使用不支持的序列化方式');
    const s = schema(p.schema, true);
    if (!scalar.includes(s.type) || Object.keys(s).some(k => k !== 'type')) fail('path 和 query 参数仅支持无附加约束的标量');
    if (p.in === 'path' && (!p.required || !placeholders.delete(p.name))) fail('path 参数与路径模板不匹配');
    fields.push({name: p.name, position: p.in, required: p.required === true, type: s.type, description: label(p.description, 1000, '')});
  }
  if (placeholders.size || fields.length > 128) fail('路径参数缺失或参数数量超过限制');
  if (op.requestBody) {
    if (method !== 'POST' || fields.length) fail('JSON 请求体目前仅支持无 path/query 参数的 POST');
    const body = schema(op.requestBody.content?.['application/json']?.schema, true);
    if (body.type !== 'object' || body.additionalProperties === true) fail('请求体须为具有明确字段的 JSON 对象');
    endpoint.input_schema = {...body, additionalProperties: false};
  } else endpoint.input_fields = fields;
  const responses = Object.entries(object(op.responses)).filter(([status]) => /^2(?:\d\d|XX)$/i.test(status));
  if (!responses.length) fail('缺少 2xx JSON 响应');
  const outputs = responses.map(([, response]) => {
    const content = object(response).content?.['application/json'];
    if (!content) fail('成功响应须返回 application/json');
    return schema(content.schema ?? {}, false);
  });
  endpoint.output_schema = outputs.length === 1 ? outputs[0] : {anyOf: outputs};
  return {key, endpoint, tool: {id, endpoint_id: id, name, description: label(op.description, 2000, name)}};
}

export function previewOpenApi(text: string): OpenApiPreview {
  if (new TextEncoder().encode(text).length > fileLimit) fail('OpenAPI 文件超过 1 MiB');
  let root: Json;
  try {root = object(JSON.parse(text));} catch {return fail('请选择有效的 OpenAPI JSON 文件');}
  if (typeof root.openapi !== 'string' || !/^3\.[01]\.\d+$/.test(root.openapi)) fail('仅支持 OpenAPI 3.0 和 3.1 JSON');
  const paths = Object.entries(object(root.paths));
  if (paths.length > 256) fail('文档最多支持 256 个路径');
  const result: OpenApiPreview = {name: label(root.info?.title, 100, 'OpenAPI 插件'), description: label(root.info?.description, 2000, ''), operations: [], skipped: []};
  const expand = expander(root);
  const ids = new Set<string>();
  for (const [path, value] of paths) {
    try {
      const item = object(value);
      if (item.$ref) fail('不支持路径项引用');
      for (const [verb, raw] of Object.entries(item)) {
        if (!['get','post','put','patch','delete','options','trace','head'].includes(verb)) continue;
        const method = verb.toUpperCase();
        try {
          if (!['GET','POST'].includes(method)) fail('插件执行器仅支持 GET 和 POST');
          const inherited = expand(item.parameters ?? []);
          if (!Array.isArray(inherited)) fail('路径参数列表无效');
          const converted = convert(method, path, object(expand(raw)), inherited, result.operations.length + 1);
          const id = converted.endpoint.operation_id || converted.endpoint.id;
          if (ids.has(id)) fail('操作 ID 重复');
          ids.add(id);
          result.operations.push(converted);
        } catch (e) {result.skipped.push({key: method + ' ' + path, reason: (e as Error).message});}
      }
    } catch (e) {result.skipped.push({key: path, reason: (e as Error).message});}
  }
  return result;
}

export function openApiDraft(preview: OpenApiPreview, keys: string[], connection: string): PluginDraft {
  const selected = preview.operations.filter(op => keys.includes(op.key));
  if (!connection || !selected.length || selected.length > 32) fail('请选择服务连接及 1 至 32 个接口');
  return {name: preview.name, description: preview.description, default_connection_id: connection,
    endpoints: selected.map(op => op.endpoint), tools: selected.map(op => op.tool)};
}
