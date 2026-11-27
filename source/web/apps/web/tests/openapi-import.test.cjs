const {test} = require('node:test');
const assert = require('node:assert/strict');
const {previewOpenApi, openApiDraft} = require('./ts-loader.cjs')('lib/openapi-import.ts');

const response = {200: {content: {'application/json': {schema: {$ref: '#/components/schemas/Result'}}}}};
const components = {schemas: {Result: {type:'object', properties:{count:{type:'integer'}}}}};
const preview = (paths, extra = {}) => previewOpenApi(JSON.stringify({openapi:'3.1.0',info:{title:'Reports'},
  components, paths, servers: [{url:'https://ignored.example/'}], ...extra}));

test('converts relative path and local response refs, with explicit selected connection and operations', () => {
  const result = preview({'/report/{id}': {
    parameters: [{name:'id',in:'path',required:true,schema:{type:'integer'}}],
    get:{summary:'Find report', responses:response}, delete:{responses:response}
  }, '/other': {get:{responses:response}}});
  assert.equal(result.operations.length,2);
  assert.match(result.skipped[0].reason,/GET/);
  const draft = openApiDraft(result,['GET /report/{id}'],'chosen');
  assert.equal(draft.default_connection_id,'chosen');
  assert.equal(draft.endpoints.length,1);
  assert.equal(draft.endpoints[0].input_fields[0].position,'path');
  assert.equal(draft.endpoints[0].output_schema.properties.count.type,'integer');
  assert.equal(draft.tools[0].endpoint_id,draft.endpoints[0].id);
  assert.ok(!JSON.stringify(draft).includes('ignored.example'));
});

test('resolves local JSON request schemas and rejects unsupported inputs independently', () => {
  const requestBody = {content:{'application/json':{schema:{$ref:'#/components/schemas/Result'}}}};
  const result = preview({'/reports':{post:{requestBody,responses:response}}, '/invalid':{get:{
    parameters:[{name:'token',in:'query',schema:{type:'string'}}],responses:response}}});
  const draft = openApiDraft(result,['POST /reports'],'service');
  assert.equal(draft.endpoints[0].input_schema.additionalProperties,false);
  assert.equal(draft.endpoints[0].input_schema.properties.count.type,'integer');
  assert.equal(result.skipped.length,1);
});

test('rejects remote refs, cycles, unsafe paths, malformed schemas and non-JSON responses', () => {
  const get = schema => ({get:{responses:{200:{content:{'application/json':{schema}}}}}});
  const result = preview({'/remote': get({$ref:'https://example.org/doc'}), '/cycle':get({$ref:'#/components/schemas/Cycle'}),
    '/bad/../path':get({}), '/unsupported':get({allOf:[]}), '/html':{get:{responses:{200:{content:{'text/html':{}}}}}}},
    {components:{schemas:{Cycle:{$ref:'#/components/schemas/Cycle'}}}});
  assert.equal(result.skipped.length,5);
  assert.equal(result.operations.length,0);
  assert.match(result.skipped[1].reason,/循环/);
});

test('enforces version, file, expanded refs and selected operation bounds', () => {
  assert.throws(()=>preview({}, {openapi:'2.0'}));
  assert.throws(()=>previewOpenApi(' '.repeat(1048577)));
  const nodes = {Leaf:{type:'string'}};
  for(let i=0;i<14;i++) {
    const child = {$ref:'#/components/schemas/'+(i?'Node'+(i-1):'Leaf')};
    nodes['Node'+i] = {type:'object',properties:{a:child,b:child}};
  }
  const result = preview({'/large':{get:{responses:response}}},{components:{schemas:{...nodes,Result:{$ref:'#/components/schemas/Node13'}}}});
  assert.equal(result.operations.length,0);
  const many = preview(Object.fromEntries(Array.from({length:33},(_,i)=>['/op'+i,{get:{responses:response}}])));
  assert.throws(()=>openApiDraft(many,many.operations.map(r=>r.key),'service'));
  assert.throws(()=>openApiDraft(many,[many.operations[0].key],''));
});
