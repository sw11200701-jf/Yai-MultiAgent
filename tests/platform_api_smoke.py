"""Platform publications and knowledge sync against a fresh synthetic database."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from unittest.mock import patch
import os
import time

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.main import app
from model_network_smoke import ORIGIN, body, post

PREFIX = '/api/platform/v1'
WORKFLOW = {
    'name': 'Synthetic flow', 'schemaVersion': '2.0', 'mode': 'demo',
    'nodes': [{'id': 'start', 'type': 'start'}, {'id': 'answer', 'type': 'answer', 'inputs': {'text': 'synthetic answer'}}],
    'edges': [{'source': 'start', 'target': 'answer'}],
}


def key(owner, workspace, **grant):
    return body(post(owner, '/platform/keys', {'name': 'Synthetic fixture', 'spaces': [
        {'workspace_id': workspace, **grant}]}), 201)['api_key']


def token(client, raw):
    return body(client.post(PREFIX + '/token', json={'api_key': raw}), 200)['access_token']


def human_publish(owner):
    workflow = body(post(owner, '/workflows', WORKFLOW), 201)
    flow_publication = body(post(owner, f"/platform/assets/workflow/{workflow['id']}/api/publish",
        {'auto_configure': True, 'runtime_policy': {'timeout_seconds':480}}), 201)
    agent = body(post(owner, '/agents', {'name': 'Synthetic agent', 'agent_type': 'advanced',
        'main_workflow_id': workflow['id']}), 201)
    version = body(post(owner, f"/agents/{agent['id']}/publish", {}), 201)
    agent_publication = body(post(owner, f"/platform/assets/agent/{agent['id']}/api/publish",
        {'agent_version_id': version['id']}), 201)
    return flow_publication, agent_publication


def check_access_preview(owner, workspace, flow, agent):
    from sqlalchemy import func, select
    from app.db import Resource, SessionLocal

    def count(kind):
        with SessionLocal() as session:
            return session.scalar(select(func.count()).select_from(Resource).where(Resource.kind == kind))

    def make_key(**grant):
        return body(post(owner, '/platform/keys', {'name': 'Preview fixture', 'spaces': [
            {'workspace_id': workspace, **grant}]}), 201)['key']['id']

    def path(publication, version_id=None):
        source = publication['source']
        return f"/platform/assets/{source['kind']}/{source['id']}/api/versions/{version_id or publication['id']}/check-access"

    def preview(publication, key_id, upload=False):
        return body(post(owner, path(publication), {'key_id': key_id, 'check_material_upload': upload}), 200)

    before = [count(kind) for kind in ('platform_api_token', 'platform_invocation', 'run')]
    scoped = make_key(access='read', execute=True, resources=[
        {'kind': 'workflow', 'resource_id': flow['source']['id'], 'access': 'read', 'execute': True}])
    assert preview(flow, scoped) == {'allowed': True}
    assert preview(flow, scoped, True)['code'] == 'PLATFORM_WRITE_DENIED'
    assert preview(agent, scoped)['code'] == 'EXECUTE_DENIED'
    closed = make_key(access='write', allow_create=True, all_resources=True)
    assert '空间用途' in preview(flow, closed)['message']
    wide = make_key(access='write', allow_create=True, execute=True, all_resources=True)
    assert preview(agent, wide, True) == {'allowed': True}
    body(post(owner, path(flow, agent['id']), {'key_id': wide}), 404)
    body(post(owner, '/platform/keys/' + wide + '/revoke', {}), 200)
    assert preview(agent, wide)['code'] == 'PLATFORM_KEY_REVOKED'
    assert before == [count(kind) for kind in ('platform_api_token', 'platform_invocation', 'run')]


def check():
    assert os.environ.get('FINANCE_DATA_DIR')
    with TestClient(app, base_url=ORIGIN, client=('127.0.0.1', 53000)) as owner:
        user = body(post(owner, '/auth/setup', {'username': 'platform_owner', 'password': 'FixtureOnly!893'}), 201)['user']
        workspace = user['workspace_id']
        root = f'{PREFIX}/spaces/{workspace}'
        with closing(TestClient(app, base_url=ORIGIN)) as client, patch.dict(os.environ):
            wide = token(client, key(owner, workspace, access='write', execute=True, all_resources=True, allow_create=True))
            headers = {'Authorization': f'Bearer {wide}'}

            def call(method, path, status=200, **kwargs):
                result = client.request(method, root + path, headers={**headers, **kwargs.pop('headers', {})}, **kwargs)
                assert result.status_code == status, (method, path, result.status_code, result.text[:450])
                return result

            contract = body(client.get(PREFIX + '/openapi.json', headers=headers), 200)
            assert PREFIX + '/token' in contract['paths']
            assert root.replace(workspace, '{workspace_id}') + '/knowledge/search' in contract['paths']
            assert contract['paths'][PREFIX + '/token']['post']['security'] == []
            kb_response = call('POST', '/knowledge-bases', 201, json={'name': 'Integration KB'})
            kb = kb_response.json()['id']
            call('PATCH', f'/knowledge-bases/{kb}', 428, json={'description': 'Configured'})
            call('PATCH', f'/knowledge-bases/{kb}', headers={'If-Match': kb_response.headers['etag']}, json={'description': 'Configured'})
            ext = f'/knowledge-bases/{kb}/documents/by-external-id/finance-policy-42'

            def upload(text, expected=None, status=200):
                extra = {'If-Match': expected} if expected else {}
                return call('PUT', ext, status, files={'file': ('policy.txt', text.encode())}, headers=extra)

            created = upload('Original approval evidence policy.', status=201)
            doc = created.json()['id']
            old_file = created.json()['file_id']
            doc_path = f'/knowledge/documents/{doc}'
            assert not upload('Original approval evidence policy.').json()['changed']
            assert call('GET', ext).json()['id'] == doc
            concurrent_path = f'/knowledge-bases/{kb}/documents/by-external-id/concurrent-create'
            with ThreadPoolExecutor(max_workers=2) as pool:
                attempts = list(pool.map(lambda _: client.put(root + concurrent_path, headers=headers,
                    files={'file': ('same.txt', b'Same synthetic original.')}), range(2)))
            assert sorted(result.status_code for result in attempts) == [200, 201]
            assert len({result.json()['id'] for result in attempts}) == 1
            first = call('POST', doc_path + '/parse', json={}).json()['id']
            assert call('POST', doc_path + '/parse?reuse_draft=true', json={}).json()['id'] == first
            call('POST', doc_path + '/publish', json={'version_id': first})
            old_head = call('GET', doc_path).headers['etag']
            upload('Replacement invoice reimbursement rules.', status=428)
            upload('Replacement invoice reimbursement rules.', expected=created.headers['etag'], status=412)
            updated = upload('Replacement invoice reimbursement rules.', expected=old_head)
            assert updated.json()['id'] == doc and updated.json()['file_id'] != old_file
            assert updated.json()['published_version_id'] == first
            assert not upload('Replacement invoice reimbursement rules.', expected=old_head).json()['changed']
            assert call('GET', f'/knowledge/files/{old_file}/download').content == b'Original approval evidence policy.'

            def search(query, **filters):
                return call('POST', '/knowledge/search',
                            json={'query': query, 'knowledge_base_ids': [kb], **filters}).json()['hits']

            assert search('approval evidence', file_ids=[old_file])
            assert not search('invoice reimbursement')
            call('POST', doc_path + '/publish', 409, json={'version_id': first})
            call('POST', doc_path + '/revisions', 409,
                 json={'base_version_id': first, 'corrections': [{'chunk_id': 'old', 'text': 'not applied'}]})
            draft = call('POST', doc_path + '/parse', json={'strategy': 'paragraph'}).json()['id']
            chunks = call('GET', doc_path + '/chunks').json()['items']
            saved = call('POST', doc_path + '/revisions', json={
                'base_version_id': draft, 'corrections': [{'chunk_id': chunks[0]['id'], 'text': 'Updated invoice reimbursement evidence.'}],
            }).json()['id']
            call('POST', doc_path + '/publish', json={'version_id': saved})
            assert search('invoice reimbursement')
            assert len(call('GET', doc_path + '/versions').json()['items']) == 3
            exported = call('GET', doc_path + '/chunks/latest.xlsx', params={'expected_version_id': saved})
            assert exported.content.startswith(b'PK') and exported.headers['x-knowledge-version-id'] == saved
            knowledge = chunks[0]['knowledge_id']
            item_path = f'{doc_path}/items/{knowledge}'
            workbook = load_workbook(BytesIO(exported.content), read_only=True)
            try:
                assert list(workbook.active.values) == [
                    ('序号', '语义', '原文段落'),
                    (1, 'Updated invoice reimbursement evidence.', 'Replacement invoice reimbursement rules.'),
                ]
            finally:
                workbook.close()
            legacy = call('GET', doc_path + '/chunks/latest.xlsx', params={'expected_version_id': saved,
                'columns': 'knowledge_id,knowledge_content'})
            workbook = load_workbook(BytesIO(legacy.content), read_only=True)
            try:
                assert workbook.active['A2'].value == knowledge
            finally:
                workbook.close()
            assert call('GET', item_path).json()['item']['text'] == 'Updated invoice reimbursement evidence.'
            assert call('GET', item_path, params={'version_id': draft}).json()['item']['text'] != 'Updated invoice reimbursement evidence.'
            assert call('GET', f"{doc_path}/items/{chunks[0]['id']}", params={'version_id': draft}).json()['item']['knowledge_id'] == knowledge
            modified = call('PATCH', item_path, json={'base_version_id': saved,
                'topic': 'Invoice evidence triangulation', 'text': 'Final invoice reimbursement evidence.', 'enabled': False}).json()
            assert modified['requires_publish'] and modified['item']['knowledge_id'] == knowledge
            assert modified['item']['topic'] == 'Invoice evidence triangulation' and not modified['item']['enabled']
            assert search('invoice reimbursement')[0]['text'] == 'Updated invoice reimbursement evidence.'
            call('PATCH', item_path, 409, json={'base_version_id': saved, 'enabled': True})
            added = call('POST', doc_path + '/items', 201, json={'base_version_id': modified['version_id'],
                'source_knowledge_id': knowledge, 'text': 'Keep the invoice with approval.'}).json()
            added_id = added['item']['knowledge_id']
            assert added_id != knowledge and added['requires_publish']
            deleted = call('DELETE', f'{doc_path}/items/{added_id}', params={'base_version_id': added['version_id']}).json()
            assert deleted['knowledge_id'] == added_id and deleted['requires_publish']
            call('GET', f'{doc_path}/items/{added_id}', 404)
            assert call('GET', f'{doc_path}/items/{added_id}', params={'version_id': added['version_id']}).json()['item']['text']
            enabled = call('PATCH', item_path, json={'base_version_id': deleted['version_id'], 'enabled': True}).json()
            call('POST', doc_path + '/publish', json={'version_id': enabled['version_id']})
            assert search('invoice reimbursement')[0]['knowledge_id'] == knowledge
            assert search('invoice reimbursement')[0]['text'] == 'Final invoice reimbursement evidence.'
            hit = search('triangulation')[0]
            assert 'triangulation' in hit['semantic']
            assert hit['original_paragraph'] == 'Replacement invoice reimbursement rules.'

            read_only = token(client, key(owner, workspace, access='read', all_resources=True))
            call('PATCH', item_path, 404, headers={'Authorization': f'Bearer {read_only}'},
                 json={'base_version_id': enabled['version_id'], 'enabled': False})
            call('PATCH', doc_path, 404, headers={'Authorization': f'Bearer {read_only}'}, json={'name': 'Denied'})
            assert call('GET', ext, headers={'Authorization': f'Bearer {read_only}'}).json()['id'] == doc
            client_token = token(client, key(owner, workspace, access='read', resources=[
                {'kind': 'knowledge_base', 'resource_id': kb, 'access': 'read'}]))
            call('GET', doc_path, 404, headers={'Authorization': f'Bearer {client_token}'})
            call('GET', item_path, 404, headers={'Authorization': f'Bearer {client_token}'})
            scope = {'workspace_id': workspace, 'access': 'write', 'resources': [
                {'kind': 'knowledge_base', 'resource_id': kb, 'access': 'write'},
                {'kind': 'knowledge_document', 'resource_id': doc, 'access': 'write'},
            ]}
            scoped_key = body(post(owner, '/platform/keys', {'name': 'Scoped fixture', 'spaces': [scope]}), 201)
            scope_headers = {'Authorization': 'Bearer ' + token(client, scoped_key['api_key'])}
            latest = call('GET', doc_path, headers=scope_headers)
            call('PATCH', doc_path, headers={**scope_headers, 'If-Match': latest.headers['etag']},
                 json={'name': 'Renamed fixture'})
            csrf = body(owner.get('/api/v1/auth/csrf'), 200)['csrf_token']
            body(owner.put('/api/v1/platform/keys/' + scoped_key['key']['id'],
                headers={'Origin': ORIGIN, 'X-CSRF-Token': csrf}, json={'name': 'Scoped fixture',
                    'expected_revision': scoped_key['key']['revision'],
                    'spaces': [{**scope, 'resources': scope['resources'][:1]}]}), 200)
            call('GET', doc_path, 404, headers=scope_headers)
            assert client.get(f'{PREFIX}/spaces/other-workspace/knowledge-bases', headers=headers).status_code in (403, 404)
            call('DELETE', doc_path)
            assert not search('invoice reimbursement')
            call('POST', doc_path + '/restore')
            assert not search('invoice reimbursement')

            publications = human_publish(owner)
            check_attachment_history(call, owner, workspace, client)
            check_access_preview(owner, workspace, *publications)
            os.environ.update(YAI_EXTENDED_TIMEOUT_PUBLICATION_ID=publications[0]['id'],
                              YAI_EXTENDED_TIMEOUT_MAX_SECONDS='480')
            for index, publication in enumerate(publications):
                invoke = '/publications/' + publication['id'] + '/invoke'
                idem = {'Idempotency-Key': f'fixture-call-{index}'}
                call('GET', '/publications/' + publication['id'])
                run = call('POST', invoke, 202, headers=idem, json={'parameters': {}}).json()['run_id']
                replay = call('POST', invoke, 202, headers=idem, json={'parameters': {}}).json()
                assert replay['run_id'] == run and replay['replayed']
                call('POST', invoke, 409, headers=idem, json={'parameters': {}, 'prompt': 'different'})
                for _ in range(120):
                    status = call('GET', '/runs/' + run).json()
                    if status['status'] not in ('queued', 'running', 'resuming'):
                        break
                    time.sleep(.05)
                assert status['status'] == 'succeeded', status
                assert status['outputs']['text'] == 'synthetic answer'
                from app.db import SessionLocal
                from sqlalchemy import text
                with SessionLocal() as session:
                    seconds = session.scalar(text("""SELECT ROUND((julianday(json_extract(b.payload,'$.budget.deadline'))
                        - julianday(b.created_at))*86400) FROM execution_runs er JOIN execution_blobs b
                        ON b.id=er.initial_ref AND b.run_id=er.run_id WHERE er.run_id=:rid"""), {'rid':run})
                    assert abs(seconds - (480 if index==0 else 120)) <= 1, (index,seconds)
    print('PASS published workflow and Agent, knowledge sync, per-item revisions, history, search, XLSX and token isolation')


def check_attachment_history(call, owner, workspace, client):
    from types import SimpleNamespace
    from sqlalchemy import select
    from app.data_access import bump_policy_version
    from app.db import SessionLocal, Resource
    from app.agents.prompts import validate_output
    from app.errors import AppError
    import json
    from pathlib import Path

    fmt = {'type': 'json_object', 'schema': {'required': ['rows']}}
    assert validate_output('```json\n{"rows":[]}\n```', fmt) == {'rows': []}
    for raw, truncated, reason in [('[]', False, 'object_required'), ('{}', False, 'schema_violation'),
                                   ('{}', True, 'output_limit'), ('{"a":1,"a":2}', False, 'invalid_json'),
                                   ('{} trailing', False, 'invalid_json')]:
        try:
            validate_output(raw, fmt, truncated=truncated)
        except AppError as exc:
            assert exc.code == 'OUTPUT_SCHEMA_MISMATCH' and exc.details == {'reason': reason}
        else:
            raise AssertionError(reason)

    definition = {**WORKFLOW, 'nodes': [{'id': 'start', 'type': 'trigger_mixed'}, WORKFLOW['nodes'][1]]}
    flow = body(post(owner, '/workflows', definition), 201)
    pub = body(post(owner, f"/platform/assets/workflow/{flow['id']}/api/publish", {}), 201)
    file = call('POST', '/attachments', 201, files={'file': ('offer.txt', b'Synthetic offer', 'text/plain')}).json()
    run = call('POST', '/publications/'+pub['id']+'/invoke', 202, headers={'Idempotency-Key': 'historical-attachment'},
               json={'message': {'type': 'mixed', 'text': 'Review', 'attachment_ids': [file['id']]}}).json()
    path = '/runs/'+run['run_id']
    for _ in range(150):
        result = call('GET', path).json()
        if result['status'] == 'succeeded':
            break
        time.sleep(.05)
    assert result['status'] == 'succeeded', result
    with SessionLocal() as session:
        row = session.scalar(select(Resource).where(Resource.resource_id == file['id'], Resource.kind == 'attachment'))
        original = Path(json.loads(row.payload)['path'])
        tenant = row.tenant_id
        bump_policy_version(session, SimpleNamespace(tenant_id=tenant, workspace_id=workspace))
        session.commit()
    assert call('GET', path).json() == result
    check_model_report(call, owner, file['id'], workspace, tenant)
    other = token(client, key(owner, workspace, access='write', execute=True, all_resources=True, allow_create=True))
    call('GET', path, 404, headers={'Authorization': 'Bearer '+other})
    original.write_bytes(b'Synthetic other')
    call('GET', path, 409)


def check_model_report(call, owner, attachment_id, workspace, tenant):
    """Drive both response paths through the published API and the real HTTP adapter."""
    import json
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread
    from types import SimpleNamespace
    from app.data_access import bump_policy_version
    from app.db import SessionLocal

    replies = iter(['[]', '```json\n{"rows":[]}\n```'])

    class Fixture(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            data = json.dumps({'choices': [{'message': {'content': next(replies)}, 'finish_reason':'stop'}]}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    with HTTPServer(('127.0.0.1', 0), Fixture) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            provider = body(post(owner, '/model-providers', {'name':'Report fixture', 'base_url':
                f'http://127.0.0.1:{server.server_port}/v1', 'auth_type':'none', 'allow_private_network':True}),201)
            model = body(post(owner, f"/model-providers/{provider['id']}/models", {'name':'Report model',
                'model_name':'fixture','workspace_use':True,'capabilities':{'json_object':True}}),201)
            flow = body(post(owner, '/workflows', {**WORKFLOW, 'mode':'model', 'nodes':[
                {'id':'start','type':'trigger_mixed'}, {'id':'review','type':'llm','inputs':{'prompt':'Return JSON'},
                 'config':{'model_config_id':model['id'],'model_config_version':model['config_version'],
                           'context_budget':4096,'model_parameters':{'max_tokens':256},'response_format':{'type':'json_object'}}},
                {'id':'answer','type':'answer','inputs':{'text':{'$ref':'nodes.review.text'}}}],
                'edges':[{'source':'start','target':'review'},{'source':'review','target':'answer'}]}),201)
            pub = body(post(owner, f"/platform/assets/workflow/{flow['id']}/api/publish", {'auto_configure':True}),201)
            for status in ('failed', 'succeeded'):
                run = call('POST', '/publications/'+pub['id']+'/invoke', 202, headers={'Idempotency-Key':'model-'+status},
                           json={'message':{'type':'mixed','text':'Return JSON','attachment_ids':[attachment_id]}}).json()
                path = '/runs/'+run['run_id']
                for _ in range(200):
                    result = call('GET', path).json()
                    if result['status'] not in ('queued','resuming','running'):
                        break
                    time.sleep(.05)
                assert result['status'] == status, result
                if status=='failed':
                    assert result['error']['code']=='OUTPUT_SCHEMA_MISMATCH' and result['error']['reason']=='object_required', result
                else:
                    assert json.loads(result['outputs']['text']) == {'rows':[]}
                with SessionLocal() as session:
                    bump_policy_version(session, SimpleNamespace(tenant_id=tenant, workspace_id=workspace))
                    session.commit()
                assert call('GET', path).json() == result
        finally:
            server.shutdown()


if __name__ == '__main__':
    check()
