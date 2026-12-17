"""Workspace behavior and HTTP isolation, exclusively with temporary synthetic data."""
import http.client
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from glyph_workspace_store import WorkspaceError
from glyph_workspace_records import save, archive, formula
from glyph_workspaces import WorkspaceService
from glyph_workspace_ai import WorkspaceAssistant
import glyph_workspace_tools


class WorkspaceBehavior(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="glyph-work-test-")
        self.addCleanup(self.temp.cleanup)
        self.work = WorkspaceService(SimpleNamespace(USERS_ROOT=str(Path(self.temp.name)/'users')))
        self.store = self.work.store
        self.workspace = self.store.create('alice','Test workspace')['id']
        self.invite('bob','member')
        self.invite('eve','viewer')
        self.project = self.create('project', title='Launch')
        self.task_list = self.create('list', title='Tasks', project_id=self.project['id'])

    def invite(self,user,role):
        self.store.join(user,self.store.invite('alice',self.workspace,role)['code'])

    def create(self,kind,**data):
        return save(self.store,'alice',self.workspace,kind,data)

    def test_workspace_isolation_and_roles(self):
        task=self.create('task',title='A task',list_id=self.task_list['id'])
        with self.assertRaises(WorkspaceError) as denied:
            self.work.get('mallory',self.workspace,task['id'])
        self.assertEqual(denied.exception.status,404)
        with self.assertRaises(WorkspaceError) as readonly:
            save(self.store,'eve',self.workspace,'task',{'title':'Wrong','list_id':self.task_list['id']})
        self.assertEqual(readonly.exception.status,403)
        self.assertEqual(self.work.get('bob',self.workspace,task['id'])['title'],'A task')
        self.store.membership('alice',self.workspace,'bob',None)
        with self.assertRaises(WorkspaceError): self.work.get('bob',self.workspace,task['id'])

    def test_owner_can_promote_and_demote_admin_with_persistent_permissions(self):
        self.store.membership('alice',self.workspace,'bob','admin')
        reopened=WorkspaceService(SimpleNamespace(USERS_ROOT=str(Path(self.temp.name)/'users')))
        self.assertEqual(reopened.store.list('bob')[0]['role'],'admin')
        reopened.store.membership('bob',self.workspace,'eve','member')
        self.assertEqual(self.store.list('eve')[0]['role'],'member')
        self.store.membership('alice',self.workspace,'bob','member')
        self.assertEqual(reopened.store.list('bob')[0]['role'],'member')
        with self.assertRaises(WorkspaceError) as denied:
            reopened.store.membership('bob',self.workspace,'eve','viewer')
        self.assertEqual(denied.exception.status,403)
        with self.assertRaises(WorkspaceError):
            reopened.store.membership('bob',self.workspace,'bob','admin')

    def test_single_use_expired_revoked_invites_and_admin_boundary(self):
        invitation=self.store.invite('alice',self.workspace,'member')
        self.store.join('charlie',invitation['code'])
        with self.assertRaises(WorkspaceError): self.store.join('david',invitation['code'])
        invitation=self.store.invite('alice',self.workspace,'viewer')
        with self.store.connection() as db: db.execute('UPDATE invites SET expires=0')
        with self.assertRaises(WorkspaceError): self.store.join('david',invitation['code'])
        invitation=self.store.invite('alice',self.workspace,'viewer')
        invitation_id=self.work.invitations('alice',self.workspace)['invitations'][0]['id']
        self.work.revoke_invitation('alice',self.workspace,invitation_id)
        with self.assertRaises(WorkspaceError): self.store.join('david',invitation['code'])
        self.store.membership('alice',self.workspace,'bob','admin')
        with self.assertRaises(WorkspaceError): self.store.invite('bob',self.workspace,'admin')
        with self.assertRaises(WorkspaceError): self.store.membership('bob',self.workspace,'alice','member')

    def test_revision_conflicts_preserve_documents_and_tasks(self):
        doc=self.create('doc',title='Plan',body='Original')
        saved=self.work.save_document('alice',self.workspace,doc['id'],{'body':'Alice','base_revision':doc['revision']})
        with self.assertRaises(WorkspaceError) as conflict:
            self.work.save_document('bob',self.workspace,doc['id'],{'body':'Bob','base_revision':doc['revision']})
        self.assertEqual(conflict.exception.status,409)
        self.assertEqual(conflict.exception.current['body'],'Alice')
        self.assertEqual(self.work.document('bob',self.workspace,doc['id'])['revision'],saved['revision'])
        self.assertEqual(self.work.document('eve',self.workspace,doc['id'])['role'],'viewer')
        task=self.create('task',title='Task',list_id=self.task_list['id'],assignee='bob',due_date='2027-01-02')
        save(self.store,'bob',self.workspace,'task',{'status':'In progress','base_revision':task['revision']},task['id'])
        with self.assertRaises(WorkspaceError): save(self.store,'alice',self.workspace,'task',{'title':'Stale','base_revision':task['revision']},task['id'])
        self.assertEqual(self.work.get('alice',self.workspace,task['id'])['status'],'In progress')

    def test_private_messages_do_not_leak_to_state_search_activity_notifications_or_export(self):
        channel=self.create('channel',title='Private strategy',participants=['alice','bob'])
        message=self.create('message',channel_id=channel['id'],body='Secret @eve @bob')
        attachment=self.work.upload('alice',self.workspace,'private.txt',b'PRIVATE DATA',message['id'])
        self.assertEqual(self.work.get('bob',self.workspace,message['id'])['body'],'Secret @eve @bob')
        for item in (channel,message,attachment):
            with self.assertRaises(WorkspaceError): self.work.get('eve',self.workspace,item['id'])
        state=json.dumps(self.work.state('eve',self.workspace))
        self.assertNotIn('Private strategy',state)
        self.assertNotIn('Secret @eve',state)
        self.assertNotIn('private.txt',state)
        self.assertFalse(self.work.search('eve',self.workspace,'Secret')['results'])
        self.assertNotIn('Private strategy',json.dumps(self.work.events('eve',self.workspace,0)))
        with self.assertRaises(WorkspaceError):
            self.work.upload('alice',self.workspace,'nested-private.txt',b'PRIVATE',attachment['id'])
        archive(self.store,'alice',self.workspace,attachment['id'],attachment['revision'])
        self.assertNotIn('private.txt',json.dumps(self.work.events('eve',self.workspace,0)))
        self.assertFalse(self.work.notifications('eve',self.workspace)['notifications'])
        self.assertTrue(self.work.notifications('bob',self.workspace)['notifications'])
        with self.work.export('eve',self.workspace) as output,zipfile.ZipFile(output) as exported:
            self.assertNotIn('PRIVATE DATA',str([exported.read(n) for n in exported.namelist()]))
        with self.assertRaises(WorkspaceError):
            save(self.store,'alice',self.workspace,'channel',{'participants':[],'base_revision':channel['revision']},channel['id'])

    def test_tracker_types_formulas_and_atomic_csv(self):
        tracker=self.create('tracker',title='Products',fields=[
            {'id':'Name','label':'Name','type':'text'}, {'id':'Quantity','label':'Quantity','type':'number'},
            {'id':'Price','label':'Price','type':'currency','currency':'INR'},
            {'id':'Total','label':'Total','type':'formula','formula':'[Quantity] * [Price]'}])
        record=self.create('record',title='Tool',tracker_id=tracker['id'],values={'Name':'Tool','Quantity':'2','Price':{'amount':'12.50','currency':'INR'}})
        state=self.work.state('alice',self.workspace)
        self.assertEqual(next(x for x in state['entities'] if x['id']==record['id'])['computed']['Total']['value'],'25.00')
        self.assertEqual(formula('__import__("os").system("false")',{})['error'],'Check formula and field values')
        self.assertIn('error',formula('1 / 0',{}))
        self.assertIn('error',formula('[A]+[B]',{'A':{'amount':'1','currency':'USD'},'B':{'amount':'1','currency':'INR'}}))
        before=len([x for x in state['entities'] if x['kind']=='record'])
        with self.assertRaises(WorkspaceError):
            self.work.csv_import('alice',self.workspace,tracker['id'],'Name,Quantity,Price\nValid,2,10\nInvalid,NOT_NUMBER,10\n')
        self.assertEqual(len([x for x in self.work.state('alice',self.workspace)['entities'] if x['kind']=='record']),before)
        exported=self.work.csv_export('alice',self.workspace,tracker['id']).decode('utf-8-sig')
        self.assertEqual(self.work.csv_import('alice',self.workspace,tracker['id'],exported)['imported'],1)
        with self.assertRaises(WorkspaceError): self.create('record',title='Wrong',tracker_id=tracker['id'],values={'Quantity':float('nan')})

    def test_cross_workspace_references_cycles_and_invalid_types(self):
        other=self.store.create('alice','Other')['id']
        foreign=save(self.store,'alice',other,'list',{'title':'Foreign'})
        with self.assertRaises(WorkspaceError): self.create('task',title='Wrong',list_id=foreign['id'])
        task=self.create('task',title='Parent',list_id=self.task_list['id'])
        child=self.create('task',title='Child',list_id=self.task_list['id'],parent_task=task['id'])
        with self.assertRaises(WorkspaceError): save(self.store,'alice',self.workspace,'task',{'parent_task':child['id'],'base_revision':task['revision']},task['id'])
        with self.assertRaises(WorkspaceError): self.create('task',title='Wrong',list_id=self.task_list['id'],due_date='yesterday')
        with self.assertRaises(WorkspaceError): archive(self.store,'alice',self.workspace,self.task_list['id'],self.task_list['revision'])

    def test_restart_files_export_and_ownership(self):
        doc=self.create('doc',title='Handbook',body='# Welcome\nText')
        attached=self.work.upload('bob',self.workspace,'report.txt',b'hello',doc['id'])
        restarted=WorkspaceService(self.work.api)
        self.assertEqual(restarted.file('alice',self.workspace,attached['id'])[1],b'hello')
        with self.work.export('alice',self.workspace) as output,zipfile.ZipFile(output) as exported:
            self.assertEqual(exported.read('documents/'+doc['id']+'.md').decode(),'# Welcome\nText')
        with self.assertRaises(WorkspaceError): self.store.ensure_account_can_delete('alice')
        current=self.store.list('alice')[0]
        self.store.configure('alice',self.workspace,{'owner':'bob','base_revision':current['revision']})
        self.store.ensure_account_can_delete('alice')
        self.assertEqual(restarted.file('bob',self.workspace,attached['id'])[1],b'hello')
        with self.assertRaises(WorkspaceError): self.work.upload('bob',self.workspace,'../bad',b'bad')

    def test_connector_scopes_selected_workspaces_and_revocation(self):
        connection='synthetic-connection'
        self.assertFalse(glyph_workspace_tools.run(self.work,'alice',connection,'glyph_list_workspaces',{})['workspaces'])
        with self.assertRaises(WorkspaceError): glyph_workspace_tools.run(self.work,'alice',connection,'glyph_workspace_records',{'workspace_id':self.workspace})
        self.work.connector_grants('alice',connection,[self.workspace])
        self.assertEqual(len(glyph_workspace_tools.run(self.work,'alice',connection,'glyph_list_workspaces',{})['workspaces']),1)
        self.work.connector_grants('alice',connection,[])
        with self.assertRaises(WorkspaceError): self.work.check_grant('alice',connection,self.workspace)

    def test_owner_delete_and_account_deletion_barrier(self):
        current=self.store.list('alice')[0]
        with self.assertRaises(WorkspaceError):self.store.delete('bob',self.workspace,current['revision'])
        with self.assertRaises(WorkspaceError):self.store.delete('alice',self.workspace,0)
        self.store.delete('alice',self.workspace,current['revision'])
        self.assertFalse(self.store.list('alice'))
        self.assertFalse((self.store.root/self.workspace).exists())
        self.store.forget_member('alice')
        with self.assertRaises(WorkspaceError):self.store.create('alice','Late authenticated request')
        self.store.signed_in('alice')
        self.assertTrue(self.store.create('alice','Fresh login')['id'])

    def test_workspace_deletion_cleanup_failure_can_be_retried(self):
        current=self.store.list('alice')[0]
        with patch('glyph_workspace_store.shutil.rmtree',side_effect=OSError('fixture cleanup failure')):
            with self.assertRaises(WorkspaceError) as failed:self.store.delete('alice',self.workspace,current['revision'])
        self.assertEqual(failed.exception.status,503)
        pending=self.store.list('alice')[0]
        self.assertEqual(pending['archived'],2)
        with self.assertRaises(WorkspaceError):self.work.state('bob',self.workspace)
        self.store.delete('alice',self.workspace,pending['revision'])
        self.assertFalse(self.store.list('alice'))

    def test_logout_during_key_setup_cannot_restore_credential(self):
        assistant=None
        def provider(*args):
            assistant.clear('session')
            return {'data':[{'id':'fixture'}]}
        assistant=WorkspaceAssistant(self.work,provider)
        with self.assertRaises(WorkspaceError):assistant.configure('alice','session',{'api_key':'fixture-secret-key'})
        self.assertFalse(assistant.status('alice','session')['configured'])

    def test_assistant_drafts_do_not_write_and_keys_are_session_only(self):
        calls=[]
        def provider(key,method,path,body=None):
            calls.append((key,path))
            if path=='models': return {'data':[{'id':'fixture-model'}]}
            result={'answer':'Here is a draft.','proposals':[{'kind':'task','entity_id':None,'data':{'title':'Suggested','list_id':self.task_list['id']}}]}
            return {'output':[{'type':'message','content':[{'type':'output_text','text':json.dumps(result)}]}]}
        assistant=WorkspaceAssistant(self.work,provider)
        assistant.configure('alice','browser-A',{'api_key':'fixture-secret-key','model':'fixture-model'})
        with self.assertRaises(WorkspaceError): assistant.ask('bob','browser-B',self.workspace,'Plan')
        result=assistant.ask('alice','browser-A',self.workspace,'Create a task')
        self.assertFalse(any(x.get('title')=='Suggested' for x in self.work.state('alice',self.workspace)['entities']))
        token=result['proposals'][0]['token']
        with self.assertRaises(WorkspaceError): assistant.apply('bob','browser-B',self.workspace,token)
        saved=assistant.apply('alice','browser-A',self.workspace,token)
        self.assertEqual(saved['title'],'Suggested')
        with self.assertRaises(WorkspaceError): assistant.apply('alice','browser-A',self.workspace,token)
        assistant.clear('browser-A')
        self.assertFalse(assistant.status('alice','browser-A')['configured'])
        self.assertFalse(WorkspaceAssistant(self.work,provider).status('alice','browser-A')['configured'])
        for path in self.store.root.rglob('*'):
            if path.is_file(): self.assertNotIn(b'fixture-secret-key',path.read_bytes())


class WorkspaceHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory(prefix='glyph-work-http-')
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root=Path(cls.temp.name)
        for path in Path(__file__).parent.iterdir():
            if path.is_file() and path.suffix in ('.py','.html','.css','.js','.json') and path.name!='users.json':
                shutil.copy2(path,cls.root/path.name)
        shutil.copytree(Path(__file__).parent/'icons',cls.root/'icons')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));cls.port=sock.getsockname()[1]
        env={k:v for k,v in os.environ.items() if not k.startswith(('DAKSH_','GLYPH_'))}
        env.update(GLYPH_HOST='127.0.0.1',GLYPH_PORT=str(cls.port),GLYPH_PUBLIC_URL='http://127.0.0.1:'+str(cls.port),GLYPH_PUSH_WORKER='0')
        cls.log=(cls.root/'server-test.log').open('w+')
        cls.proc=subprocess.Popen([sys.executable,str(cls.root/'server.py')],env=env,stdout=cls.log,stderr=cls.log)
        cls.addClassCleanup(cls.proc.terminate)
        cls.addClassCleanup(cls.log.close)
        for _ in range(100):
            try:
                with socket.create_connection(('127.0.0.1',cls.port),timeout=.1):break
            except OSError:
                if cls.proc.poll() is not None:raise RuntimeError('Disposable server did not start')
                time.sleep(.05)
        cls.cookies={};cls.csrf={}
        for user in ('owner','member','viewer','outsider'):
            status,_,headers=cls.request('POST','/api/auth/signup',data={'username':user,'password':'synthetic-password-long'})
            if status!=200: raise AssertionError('Disposable signup failed')
            cls.cookies[user]=headers['set-cookie'].split(';',1)[0]
            status,result,_=cls.request('GET','/api/workspaces',user=user)
            cls.csrf[user]=result['csrf']

    @classmethod
    def request(cls,method,path,user=None,data=None,csrf=True,bearer=None):
        headers={'Content-Type':'application/json'}
        if bearer:headers['Authorization']='Bearer '+bearer
        if user:
            headers['Cookie']=cls.cookies[user]
            if csrf and method!='GET' and user in cls.csrf:headers['X-Glyph-CSRF']=cls.csrf[user]
        conn=http.client.HTTPConnection('127.0.0.1',cls.port,timeout=20)
        conn.request(method,path,json.dumps(data) if data is not None else None,headers)
        response=conn.getresponse();raw=response.read();meta={k.lower():v for k,v in response.getheaders()};status=response.status;conn.close()
        try:result=json.loads(raw)
        except ValueError:result=raw
        return status,result,meta

    def test_mcp_real_http_scopes_selection_and_revocation(self):
        _,workspace,_=self.request('POST','/api/workspaces','owner',{'title':'MCP allowed'})
        _,other,_=self.request('POST','/api/workspaces','owner',{'title':'MCP excluded'})
        def call(token,name,args):
            return self.request('POST','/mcp',data={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args}},bearer=token)
        _,notes,_=self.request('POST','/api/codex/token','owner',{'name':'Notes only','csrf':self.csrf['owner']})
        self.assertEqual(call(notes['token'],'glyph_list_workspaces',{})[0],403)
        _,read,_=self.request('POST','/api/workspaces/connections/token','owner',{'name':'Read','workspaces':[workspace['id']]})
        status,result,_=call(read['token'],'glyph_list_workspaces',{})
        self.assertEqual(status,200)
        self.assertEqual([w['id'] for w in result['result']['structuredContent']['workspaces']],[workspace['id']])
        args={'workspace_id':workspace['id'],'kind':'doc','data':{'title':'MCP doc','body':'Saved by MCP'}}
        self.assertEqual(call(read['token'],'glyph_workspace_create',args)[0],403)
        self.assertTrue(call(read['token'],'glyph_workspace_records',{'workspace_id':other['id']})[1]['result']['isError'])
        _,write,_=self.request('POST','/api/workspaces/connections/token','owner',{'name':'Write','write':True,'workspaces':[workspace['id']]})
        result=call(write['token'],'glyph_workspace_create',args)[1]['result']
        self.assertFalse(result['isError']);self.assertEqual(result['structuredContent']['body'],'Saved by MCP')
        self.request('POST','/api/workspaces/connections','owner',{'connection':write['id'],'workspaces':[]})
        self.assertTrue(call(write['token'],'glyph_workspace_create',args)[1]['result']['isError'])
        self.request('POST','/api/codex/revoke','owner',{'id':read['id'],'csrf':self.csrf['owner']})
        self.assertEqual(call(read['token'],'glyph_list_workspaces',{})[0],401)

    def test_global_notification_routes_require_auth_csrf_and_current_membership(self):
        self.assertEqual(self.request('GET','/api/notifications')[0],401)
        _,workspace,_=self.request('POST','/api/workspaces','owner',{'title':'Notification HTTP team'})
        base='/api/workspaces/'+workspace['id']
        _,invite,_=self.request('POST',base+'/invites','owner',{'role':'member'})
        self.request('POST','/api/workspaces/join','member',{'code':invite['code']})
        _,task_list,_=self.request('POST',base+'/entities','owner',{'kind':'list','data':{'title':'Tasks'}})
        _,task,_=self.request('POST',base+'/entities','owner',{'kind':'task','data':{'title':'Review together','list_id':task_list['id'],'assignee':'member'}})
        status,feed,headers=self.request('GET','/api/notifications','member')
        self.assertEqual(status,200);self.assertEqual(headers['cache-control'],'no-store')
        item=next(row for row in feed['notifications'] if row['entity']==task['id'])
        update={'workspace':workspace['id'],'id':item['id']}
        self.assertEqual(self.request('POST','/api/notifications/read','member',update,False)[0],403)
        self.assertEqual(self.request('POST','/api/notifications/read','outsider',update)[0],404)
        self.assertEqual(self.request('POST','/api/notifications/read','member',update)[0],200)
        self.assertEqual(self.request('GET','/api/notifications/read','member')[0],405)
        self.request('PUT',base+'/members/member','owner',{'role':None})
        feed=self.request('GET','/api/notifications','member')[1]
        self.assertNotIn(workspace['id'],{row['workspace'] for row in feed['notifications']})
        self.assertEqual(self.request('POST','/api/notifications/read','member',update)[0],404)

    def test_phone_alert_routes_require_opt_in_and_logout_removes_this_device(self):
        self.assertEqual(self.request('GET','/api/push')[0],401)
        _,config,headers=self.request('GET','/api/push','outsider')
        self.assertEqual(headers['cache-control'],'no-store')
        if not config['available']:self.skipTest('Optional cryptography dependency unavailable')
        data={'endpoint':'https://fcm.googleapis.com/fcm/send/http-test-only'}
        self.assertEqual(self.request('POST','/api/push','outsider',data,False)[0],403)
        self.assertEqual(self.request('POST','/api/push','outsider',{'endpoint':'https://127.0.0.1/private'})[0],400)
        self.assertEqual(self.request('POST','/api/push','outsider',data)[0],200)
        self.assertTrue(self.request('POST','/api/push/state','outsider',data)[1]['enabled'])
        self.assertFalse(self.request('POST','/api/push/state','member',data)[1]['enabled'])
        self.request('DELETE','/api/push','member',data)
        self.assertTrue(self.request('POST','/api/push/state','outsider',data)[1]['enabled'])
        self.request('POST','/api/auth/logout','outsider',{})
        status,_,meta=self.request('POST','/api/auth/login',data={'username':'outsider','password':'synthetic-password-long'})
        self.assertEqual(status,200);self.cookies['outsider']=meta['set-cookie'].split(';',1)[0]
        self.csrf['outsider']=self.request('GET','/api/workspaces','outsider')[1]['csrf']
        self.assertFalse(self.request('POST','/api/push/state','outsider',data)[1]['enabled'])

    def test_http_auth_csrf_role_enforcement_and_account_deletion_guard(self):
        self.assertEqual(self.request('GET','/api/workspaces')[0],401)
        self.assertEqual(self.request('POST','/api/workspaces','owner',{'title':'Wrong'},False)[0],403)
        status,workspace,headers=self.request('POST','/api/workspaces','owner',{'title':'HTTP workspace'})
        self.assertEqual(status,201);self.assertEqual(headers['cache-control'],'no-store')
        base='/api/workspaces/'+workspace['id']
        self.assertEqual(self.request('GET',base+'/state','outsider')[0],404)
        for user,role in (('member','member'),('viewer','viewer')):
            status,invite,_=self.request('POST',base+'/invites','owner',{'role':role});self.assertEqual(status,200)
            self.assertEqual(self.request('POST','/api/workspaces/join',user,{'code':invite['code']})[0],200)
        self.assertEqual(self.request('POST',base+'/entities','viewer',{'kind':'project','data':{'title':'Forbidden'}})[0],403)
        status,doc,_=self.request('POST',base+'/entities','member',{'kind':'doc','data':{'title':'Doc','body':'Original'}})
        self.assertEqual(status,200)
        self.assertEqual(self.request('PUT',base+'/documents/'+doc['id'],'member',{'body':'Saved','base_revision':doc['revision']})[0],200)
        status,conflict,_=self.request('PUT',base+'/documents/'+doc['id'],'owner',{'body':'Stale','base_revision':doc['revision']})
        self.assertEqual(status,409);self.assertEqual(conflict['note']['body'],'Saved')
        self.assertEqual(self.request('DELETE','/api/auth/account','owner',{'password':'synthetic-password-long'})[0],409)
        self.assertEqual(self.request('PUT',base+'/members/member','owner',{'role':None})[0],200)
        self.assertEqual(self.request('GET',base+'/documents/'+doc['id'],'member')[0],404)
        self.assertEqual(self.request('GET','/users/.glyph-work/registry.sqlite3','owner')[0],404)


if __name__=='__main__':
    unittest.main(verbosity=2)
