"""Synthetic SIWC credentials only; never reads real account or Codex profiles."""
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from urllib.parse import parse_qs, urlparse

from glyph_plan_oauth import PlanOAuth, IdentityVerifier, SCOPES, ISSUER, auth_available
from glyph_plan_accounts import PlanAccounts, atomic_json
from glyph_workspace_store import WorkspaceError


@unittest.skipUnless(auth_available(), 'Optional PyJWT and cryptography are not installed')
class PlanTests(unittest.TestCase):
    def setUp(self):
        import jwt
        from cryptography.hazmat.primitives.asymmetric import rsa
        self.jwt = jwt
        self.private = rsa.generate_private_key(public_exponent=65537,key_size=2048)
        public = self.private.public_key()
        class Keys:
            def get_signing_key_from_jwt(self, token):
                from types import SimpleNamespace
                return SimpleNamespace(key=public)
        verifier = IdentityVerifier();verifier.keys = Keys()
        self.verify = verifier
        self.auth = PlanOAuth(verifier=verifier)
        self.calls = []
        self.refreshes = 0
        def request(url, data=None, token=None, form=False):
            self.calls.append((url,data))
            if url.endswith('/models'): return {'models':[{'slug':'fixture-model','display_name':'Fixture','visibility':'list'}]}
            if data and data.get('grant_type') == 'refresh_token':
                self.refreshes += 1
                return {'access_token':'renewed-fixture-access','refresh_token':'rotated-fixture-refresh','expires_in':3600}
            return {}
        self.auth.json = request
        self.auth.complete = lambda token,body:{'output':[{'type':'message','content':[{'type':'output_text','text':'Fixture answer'}]}]}
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.accounts = PlanAccounts(Path(self.temp.name)/'users',oauth=self.auth,enabled=True)

    def token(self, nonce_value, **updates):
        claims={'iss':ISSUER,'aud':'oaiapp_fixture','sub':'fixture-subject','iat':int(time.time()),'exp':int(time.time())+3600,
                'nonce':nonce_value,'email':'fixture@example.test','name':'Fixture'}
        claims.update(updates)
        return self.jwt.encode(claims,self.private,algorithm='RS256')

    def credentials(self, nonce):
        return {'client_id':'oaiapp_fixture','id_token':self.token(nonce),'access_token':'fixture-access-token',
                'refresh_token':'fixture-refresh-token','token_type':'Bearer','scope':SCOPES,'expires_in':3600}

    def link(self, user='alice'):
        code=self.accounts.begin_pair(user)['code'];metadata=self.accounts.pair_metadata(code)
        result=self.accounts.finish_pair(code,self.credentials(metadata['nonce']))
        return result['profile_id']

    def complete(self, body):
        status=self.accounts.status('alice')
        return self.accounts.complete('alice','fixture-model',body,status['active'],status['generation'])

    def test_account_switch_and_reauthorization_rejected_before_provider(self):
        first=self.link();status=self.accounts.status('alice');second=self.link()
        calls=[];self.auth.complete=lambda *args:calls.append(args)
        with self.assertRaises(WorkspaceError):
            self.accounts.complete('alice','fixture-model',{'input':'private'},first,status['generation'])
        self.assertFalse(calls)
        self.accounts.select('alice',first)
        code=self.accounts.begin_pair('alice',first)['code'];meta=self.accounts.pair_metadata(code)
        self.accounts.finish_pair(code,self.credentials(meta['nonce']))
        with self.assertRaises(WorkspaceError):
            self.accounts.complete('alice','fixture-model',{'input':'private'},first,status['generation'])
        self.assertFalse(calls)

    def test_refresh_scope_loss_blocks_inference(self):
        profile=self.link();record=self.accounts.profile('alice',profile)
        record['expires_at']=1;atomic_json(self.accounts.folder('alice')/(profile+'.json'),record)
        self.auth.json=lambda *args,**kwargs:{'access_token':'renewed','refresh_token':'rotated','expires_in':3600,'scope':'openid profile'}
        calls=[];self.auth.complete=lambda *args:calls.append(args)
        with self.assertRaises(WorkspaceError):self.complete({'input':'private'})
        self.assertFalse(calls)

    def test_logout_during_assistant_configuration_does_not_restore_session(self):
        from glyph_workspace_ai import WorkspaceAssistant
        self.link();status=self.accounts.status('alice');assistant=WorkspaceAssistant(None,plan=self.accounts)
        original=self.accounts.status
        def delayed(user):
            value=original(user);assistant.clear('session');return value
        self.accounts.status=delayed
        with self.assertRaises(WorkspaceError):
            assistant.configure('alice','session',{'provider':'chatgpt','model':'fixture-model',
                'profile_id':status['active'],'generation':status['generation']})
        self.assertFalse(assistant.status('alice','session')['configured'])

    def test_workspace_configure_answer_and_explicit_apply(self):
        from types import SimpleNamespace
        from glyph_workspaces import WorkspaceService
        from glyph_workspace_records import save
        from glyph_workspace_ai import WorkspaceAssistant
        work=WorkspaceService(SimpleNamespace(USERS_ROOT=str(Path(self.temp.name)/'workspace-users')))
        workspace=work.store.create('alice','Synthetic workspace')['id']
        project=save(work.store,'alice',workspace,'project',{'title':'Test'})
        task_list=save(work.store,'alice',workspace,'list',{'title':'Tasks','project_id':project['id']})
        payload={'answer':'Draft ready','proposals':[{'kind':'task','entity_id':None,
            'data':{'title':'Synthetic task','list_id':task_list['id']}}]}
        self.auth.complete=lambda token,body:{'output':[{'type':'message','content':[
            {'type':'output_text','text':json.dumps(payload)}]}]}
        self.link();status=self.accounts.status('alice');assistant=WorkspaceAssistant(work,plan=self.accounts)
        assistant.configure('alice','session',{'provider':'chatgpt','model':'fixture-model',
            'profile_id':status['active'],'generation':status['generation']})
        result=assistant.ask('alice','session',workspace,'Create a synthetic task')
        self.assertEqual(result['answer'],'Draft ready')
        self.assertFalse(any(x['kind']=='task' for x in work.state('alice',workspace)['entities']))
        saved=assistant.apply('alice','session',workspace,result['proposals'][0]['token'])
        self.assertEqual(saved['title'],'Synthetic task')
        with self.assertRaises(WorkspaceError):assistant.apply('alice','session',workspace,result['proposals'][0]['token'])

    def test_workspace_greeting_satisfies_provider_json_input_requirement(self):
        from types import SimpleNamespace
        from glyph_workspaces import WorkspaceService
        from glyph_workspace_ai import WorkspaceAssistant
        work=WorkspaceService(SimpleNamespace(USERS_ROOT=str(Path(self.temp.name)/'workspace-users')))
        workspace=work.store.create('alice','Workshop')['id']
        before=work.state('alice',workspace)['entities']
        def provider(token,body):
            # Reproduce the provider's input-only validation, ignoring instructions.
            if 'json' not in json.dumps(body['input']).lower():
                raise WorkspaceError('Response input must mention JSON for json_object mode.',400)
            self.assertEqual(body['text']['format']['type'],'json_object')
            return {'output':[{'type':'message','content':[{'type':'output_text',
                'text':json.dumps({'answer':'Hello!','proposals':[]})}]}]}
        self.auth.complete=provider
        self.link();status=self.accounts.status('alice');assistant=WorkspaceAssistant(work,plan=self.accounts)
        assistant.configure('alice','session',{'provider':'chatgpt','model':'fixture-model',
            'profile_id':status['active'],'generation':status['generation']})
        result=assistant.ask('alice','session',workspace,'hey')
        self.assertEqual(result['answer'],'Hello!')
        self.assertEqual(result['proposals'],[])
        self.assertEqual(work.state('alice',workspace)['entities'],before)

    def test_pkce_dynamic_registration_and_returning_client(self):
        url,txn=self.auth.authorization('urn:uuid:fixture','http://127.0.0.1:54321/auth/callback','nonce')
        q=parse_qs(urlparse(url).query)
        self.assertEqual(q['client_id'],['dynamic_agent_client'])
        self.assertEqual(q['agent_name_hint'],['Glyph'])
        self.assertEqual(q['resource'],['https://api.openai.com/v1'])
        self.assertEqual(q['code_challenge_method'],['S256'])
        self.assertNotIn('verifier',q)
        url,_=self.auth.authorization('urn:uuid:fixture',txn['redirect_uri'],'nonce','oaiapp_fixture')
        self.assertNotIn('agent_name_hint',parse_qs(urlparse(url).query))

    def test_signature_nonce_issuer_audience_expiry_enforced(self):
        self.assertEqual(self.verify(self.token('ok'),'oaiapp_fixture','ok')['sub'],'fixture-subject')
        for updates in ({'nonce':'wrong'},{'iss':'https://invalid.test'},{'aud':'another-client'},{'exp':1}):
            with self.subTest(updates=updates),self.assertRaises(WorkspaceError):
                self.verify(self.token('ok',**updates),'oaiapp_fixture','ok')
        bad=self.token('ok').split('.');bad[2]='A'*len(bad[2])
        with self.assertRaises(WorkspaceError):self.verify('.'.join(bad),'oaiapp_fixture','ok')

    def test_callback_state_duplicates_and_client_binding(self):
        _,txn=self.auth.authorization('urn:uuid:fixture','http://127.0.0.1:54321/auth/callback','nonce','oaiapp_fixture')
        for query in ({'state':['wrong'],'code':['x']},{'state':[txn['state'],txn['state']]},
                      {'state':[txn['state']],'client_id':['different'],'code':['x']}):
            with self.assertRaises(WorkspaceError):self.auth.exchange(txn,query)
        self.assertFalse(self.calls)

    def test_pairing_single_use_nonce_and_user_isolation(self):
        code=self.accounts.begin_pair('alice')['code'];meta=self.accounts.pair_metadata(code)
        profile=self.accounts.finish_pair(code,self.credentials(meta['nonce']))['profile_id']
        with self.assertRaises(WorkspaceError):self.accounts.finish_pair(code,self.credentials(meta['nonce']))
        with self.assertRaises(WorkspaceError):self.accounts.profile('bob',profile)
        with self.assertRaises(WorkspaceError):self.accounts.select('bob',profile)
        self.assertNotIn('access_token',json.dumps(self.accounts.status('alice')))
        self.assertNotIn('fixture-access-token',json.dumps(self.accounts.status('alice')))
        wrong=self.accounts.begin_pair('bob')['code']
        with self.assertRaises(WorkspaceError):self.accounts.finish_pair(wrong,self.credentials('wrong'))

    def test_persistence_distinct_hosts_and_rotating_refresh(self):
        profile=self.link();record=self.accounts.profile('alice',profile)
        self.assertEqual(record['ext_agent_host_id'],self.accounts.host_id)
        self.assertNotIn('nonce',record)
        record['expires_at']=1;atomic_json(self.accounts.folder('alice')/(profile+'.json'),record)
        self.complete({'input':'hello'})
        self.complete({'input':'again'})
        self.assertEqual(self.refreshes,1)
        self.assertEqual(self.accounts.profile('alice',profile)['refresh_token'],'rotated-fixture-refresh')
        restarted=PlanAccounts(Path(self.temp.name)/'users',oauth=self.auth,enabled=True)
        self.assertEqual(restarted.host_id,self.accounts.host_id)
        self.assertTrue(restarted.status('alice')['connected'])

    def test_disconnect_revokes_only_selected_user_and_clears_tokens(self):
        alice=self.link();bob=self.link('bob')
        self.assertTrue(self.accounts.disconnect('alice',alice)['remote_revocation_confirmed'])
        self.assertFalse(self.accounts.status('alice')['connected'])
        self.assertTrue(self.accounts.status('bob')['connected'])
        self.assertTrue(any(v[0].endswith('/revoke') for v in self.calls))
        saved=self.accounts.profile('alice',alice)
        self.assertNotIn('access_token',saved);self.assertNotIn('refresh_token',saved);self.assertNotIn('id_token',saved)
        code=self.accounts.begin_pair('alice',alice)['code']
        self.assertEqual(self.accounts.pair_metadata(code)['client_id'],'oaiapp_fixture')

    def test_account_deletion_during_validation_cannot_resurrect_credentials(self):
        code=self.accounts.begin_pair('alice')['code'];meta=self.accounts.pair_metadata(code)
        validate=self.auth.validate_credentials
        def delayed(*args):
            result=validate(*args);self.accounts.forget_user('alice');return result
        self.auth.validate_credentials=delayed
        with self.assertRaises(WorkspaceError):self.accounts.finish_pair(code,self.credentials(meta['nonce']))
        self.assertFalse(self.accounts.status('alice')['profiles'])

    def test_missing_plan_scope_never_permits_inference(self):
        code=self.accounts.begin_pair('alice')['code'];meta=self.accounts.pair_metadata(code)
        credentials=self.credentials(meta['nonce']);credentials['scope']='openid profile email'
        self.accounts.finish_pair(code,credentials)
        self.assertFalse(self.accounts.status('alice')['plan_enabled'])
        with self.assertRaises(WorkspaceError):self.complete({'input':'hello'})

    def test_stream_requires_terminal_completion_and_correct_request_contract(self):
        sent=[]
        def opener(request,timeout):
            sent.append(json.loads(request.data))
            return io.BytesIO(b'data: {"type":"response.output_text.delta","delta":"unfinished"}\n\n')
        protocol=PlanOAuth(verifier=self.verify,opener=opener)
        with self.assertRaises(WorkspaceError):protocol.complete('fixture',{'model':'fixture-model','input':'Hello','temperature':1})
        self.assertTrue(sent[0]['stream']);self.assertFalse(sent[0]['store'])
        self.assertIsInstance(sent[0]['input'],list);self.assertNotIn('temperature',sent[0])
        protocol.opener=lambda *args,**kwargs:io.BytesIO(b'data: {"type":"response.completed","response":{"output":[]}}\n\n')
        self.assertEqual(protocol.complete('fixture',{'input':[]})['output'],[])

    def stream(self, events):
        data=b''.join(b'data: '+json.dumps(event).encode()+b'\n\n' for event in events)
        return PlanOAuth(verifier=self.verify,opener=lambda *args,**kwargs:io.BytesIO(data))

    def test_stream_preserves_completed_items_when_terminal_output_is_empty(self):
        item={'type':'message','role':'assistant','content':[{'type':'output_text','text':'Glyph connected.'}]}
        events=[{'type':'response.output_text.delta','output_index':0,'content_index':0,'delta':'Glyph connected.'},
                {'type':'response.output_text.done','output_index':0,'content_index':0,'text':'Glyph connected.'},
                {'type':'response.output_item.done','output_index':0,'item':item},
                {'type':'response.completed','response':{'status':'completed','output':[]}}]
        self.assertEqual(self.stream(events).complete('fixture',{'input':[]})['output'],[item])

    def test_delta_only_stream_combines_parts_without_duplicating_done_text(self):
        events=[{'type':'response.output_text.delta','delta':'Glyph '},
                {'type':'response.output_text.delta','delta':'connected.'},
                {'type':'response.output_text.done','text':'Glyph connected.'},
                {'type':'response.completed','response':{'output':[]}}]
        result=self.stream(events).complete('fixture',{'input':[]})
        self.assertEqual(result['output'][0]['content'][0]['text'],'Glyph connected.')

    def test_streamed_text_is_discarded_on_failure_or_interruption(self):
        prefix=[{'type':'response.output_text.delta','delta':'Unconfirmed text'}]
        for terminal in ([],[{'type':'response.failed','response':{'error':{'code':'subscription_sharing_usage_limit_exceeded'}}}],
                         [{'type':'response.incomplete','response':{}}]):
            with self.subTest(terminal=terminal),self.assertRaises(WorkspaceError):
                self.stream(prefix+terminal).complete('fixture',{'input':[]})

    def test_reasoning_item_does_not_hide_text_from_another_output_index(self):
        reasoning={'type':'reasoning','summary':[]}
        events=[{'type':'response.output_item.done','output_index':0,'item':reasoning},
                {'type':'response.output_text.delta','output_index':1,'content_index':0,'delta':'Visible answer'},
                {'type':'response.completed','response':{'output':[]}}]
        result=self.stream(events).complete('fixture',{'input':[]})
        self.assertEqual(result['output'][0],reasoning)
        self.assertEqual(result['output'][1]['content'][0]['text'],'Visible answer')


if __name__=='__main__':unittest.main(verbosity=2)
