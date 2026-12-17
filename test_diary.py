"""Diary isolation, provider failures and restart-safe follow-ups, synthetic data only."""
import json
import http.client
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

from glyph_diary import NoteDiary, next_check
from glyph_workspaces import WorkspaceService
from glyph_workspace_records import save
from glyph_workspace_store import WorkspaceError


class DiaryTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        self.api=SimpleNamespace(USERS_ROOT=str(Path(folder.name)/'users'),NOTE_LOCK=threading.RLock(),
          user_vault=lambda user: user,load_users=lambda:{'alice':{},'bob':{}},
          read_note=lambda vault,note:{'title':'Private '+vault,'body':'Secret '+vault} if note in ('one','two') else None)
        self.work=WorkspaceService(self.api)
        self.calls=[]
        self.profile={'models':[{'slug':'fixture'}]}
        self.plan=SimpleNamespace(bound_profile=lambda *args:self.profile,complete=self.complete)
        self.service=SimpleNamespace(api=self.api,work=self.work,plan=self.plan)
        self.diary=NoteDiary(self.service,start_worker=False)
        self.data={'message':'Help with this page','model':'fixture','profile_id':'test','generation':'test-generation'}

    def complete(self,user,model,body,profile,generation):
        self.calls.append(body)
        return {'output':[{'type':'message','content':[{'type':'output_text','text':'A complete answer','annotations':[]}]}]}

    def test_note_and_account_history_are_separate(self):
        self.diary.ask('alice','personal','one',self.data)
        self.assertEqual(len(self.diary.state('alice','personal','one')['entries']),1)
        self.assertEqual(self.diary.state('alice','personal','two')['entries'],[])
        self.assertEqual(self.diary.state('bob','personal','one')['entries'],[])
        self.assertNotIn('Secret bob',json.dumps(self.calls))
        self.assertFalse(self.diary.state('alice','personal','one')['enabled'])
        self.diary.preference('alice','personal','one',True)
        self.assertTrue(self.diary.state('alice','personal','one')['enabled'])
        self.assertFalse(self.diary.state('alice','personal','two')['enabled'])

    def test_workspace_access_revocation_blocks_history_and_inference(self):
        workspace=self.work.store.create('alice','Team')['id']
        self.work.store.join('bob',self.work.store.invite('alice',workspace,'member')['code'])
        doc=save(self.work.store,'alice',workspace,'doc',{'title':'Shared','body':'Team only'})
        self.diary.ask('bob',workspace,doc['id'],self.data)
        self.work.store.membership('alice',workspace,'bob',None)
        for operation in (lambda:self.diary.state('bob',workspace,doc['id']),lambda:self.diary.ask('bob',workspace,doc['id'],self.data)):
            with self.assertRaises(WorkspaceError) as error:operation()
            self.assertEqual(error.exception.status,404)
        self.assertEqual(len(self.calls),1)

    def test_failure_and_uncompleted_research_do_not_save_fake_answers(self):
        with self.assertRaises(WorkspaceError):
            self.diary.ask('alice','personal','one',dict(self.data,message='Research paper packaging'))
        self.assertEqual(self.calls[-1]['tools'],[{'type':'web_search'}])
        self.assertEqual(self.calls[-1]['tool_choice'],'required')
        self.assertEqual(self.diary.state('alice','personal','one')['entries'],[])
        self.plan.complete=lambda *args:{'output':[]}
        with self.assertRaises(WorkspaceError):self.diary.ask('alice','personal','one',self.data)

    def test_research_sources_and_access_recheck(self):
        self.plan.complete=lambda *args:{'output':[{'type':'web_search_call'},{'type':'message','content':[{'type':'output_text','text':'Sourced result','annotations':[{'type':'url_citation','url':'https://example.org/source','title':'Source'},{'type':'url_citation','url':'javascript:alert(1)'}]}]}]}
        result=self.diary.ask('alice','personal','one',dict(self.data,message='Research packaging'))
        self.assertEqual(result['sources'],[{'url':'https://example.org/source','title':'Source'}])
        before=len(self.diary.state('alice','personal','one')['entries'])
        def remove(*args):
            self.api.read_note=lambda *args:None
            return {'output':[{'type':'message','content':[{'type':'output_text','text':'Late answer'}]}]}
        self.plan.complete=remove
        with self.assertRaises(WorkspaceError):self.diary.ask('alice','personal','one',self.data)
        with self.diary.db('alice') as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM entries').fetchone()[0],before)

    def test_followups_survive_restart_and_cancel(self):
        job=self.diary.schedule('alice','personal','one',dict(self.data,frequency='daily',local_time='09:00',timezone='UTC'))
        restarted=NoteDiary(self.service,start_worker=False)
        self.assertEqual(restarted.state('alice','personal','one')['checks'][0]['id'],job['id'])
        restarted.run_due('alice',job['next_run']+1)
        state=restarted.state('alice','personal','one')
        self.assertEqual(len(state['entries']),1)
        self.assertTrue(state['entries'][0]['scheduled'])
        self.assertGreater(state['checks'][0]['next_run'],job['next_run'])
        restarted.run_due('alice',state['checks'][0]['next_run']+1)
        self.assertEqual(len(restarted.state('alice','personal','one')['entries']),1)
        restarted.cancel('alice','personal','one',job['id'])
        restarted.run_due('alice',time.time()+999999)
        self.assertEqual(len(self.calls),2)

    def test_invalid_and_cross_note_schedule_cancellation(self):
        with self.assertRaises(WorkspaceError):self.diary.schedule('alice','personal','one',dict(self.data,frequency='hourly',local_time='09:00',timezone='UTC'))
        with self.assertRaises(WorkspaceError):next_check(time.time(),'Invalid/Timezone','09:00','daily')
        job=self.diary.schedule('alice','personal','one',dict(self.data,frequency='weekly',local_time='09:00',timezone='UTC'))
        with self.assertRaises(WorkspaceError):self.diary.cancel('alice','personal','two',job['id'])

    def test_provider_error_pauses_scheduled_billing(self):
        job=self.diary.schedule('alice','personal','one',dict(self.data,frequency='daily',local_time='09:00',timezone='UTC'))
        def failure(*args):raise WorkspaceError('Reconnect the selected account.',409)
        self.plan.complete=failure
        self.diary.run_due('alice',job['next_run']+1)
        self.assertEqual(self.diary.state('alice','personal','one')['checks'][0]['state'],'needs_attention')
        self.diary.run_due('alice',job['next_run']+999999)
        self.assertEqual(self.diary.state('alice','personal','one')['entries'],[])

    def test_deleted_source_check_can_be_cancelled_and_releases_quota(self):
        job=self.diary.schedule('alice','personal','one',dict(self.data,frequency='daily',local_time='09:00',timezone='UTC'))
        self.api.read_note=lambda *args:None
        self.assertEqual(self.diary.checks('alice')['checks'][0]['title'],'Source no longer available')
        self.diary.cancel('alice','personal','one',job['id'])
        self.assertEqual(self.diary.checks('alice')['checks'],[])
        with self.diary.db('alice') as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM checks WHERE state!='cancelled'").fetchone()[0],0)

    def test_server_starts_checks_without_a_browser_request(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for path in Path(__file__).parent.glob('*.py'):
                if not path.name.startswith('test_'):shutil.copy2(path,root/path.name)
            wrapper=root/'boot_checks.py'
            wrapper.write_text("from pathlib import Path\nimport runpy\nfrom glyph_diary import NoteDiary\nNoteDiary.worker=lambda self:Path(__file__).with_name('worker-started').write_text('started')\nrunpy.run_path(str(Path(__file__).with_name('server.py')),run_name='__main__')\n")
            env={k:v for k,v in os.environ.items() if not k.startswith(('DAKSH_','GLYPH_'))}
            env.update(GLYPH_HOST='127.0.0.1',GLYPH_PORT='0',GLYPH_PUBLIC_URL='http://127.0.0.1:8888')
            proc=subprocess.Popen([sys.executable,str(wrapper)],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                for _ in range(60):
                    if (root/'worker-started').exists() or proc.poll() is not None:break
                    time.sleep(.05)
                self.assertTrue((root/'worker-started').exists(),'Persisted checks must start before the first HTTP request')
            finally:
                proc.terminate();proc.wait(timeout=5)


class DiaryHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_share import start_server
        cls.folder=tempfile.TemporaryDirectory()
        cls.proc,cls.port=start_server(cls.folder.name)
        cls.cookie='';cls.csrf=''
        cls.call('POST','/api/auth/signup',{'username':'diaryowner','password':'fixture-password-long'})
        _,state=cls.call('GET','/api/workspaces');cls.csrf=state['csrf']
        cls.call('PUT','/api/notes/one',{'title':'Private','body':'Private diary fixture'})

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate();cls.proc.wait(timeout=5);cls.folder.cleanup()

    @classmethod
    def call(cls,method,path,data=None,csrf=True,cookie=True):
        conn=http.client.HTTPConnection('127.0.0.1',cls.port,timeout=10)
        headers={'Content-Type':'application/json'}
        if cookie:headers['Cookie']=cls.cookie
        if csrf:headers['X-Glyph-CSRF']=cls.csrf
        conn.request(method,path,json.dumps(data) if data is not None else None,headers)
        response=conn.getresponse()
        if response.getheader('Set-Cookie'):cls.cookie=response.getheader('Set-Cookie').split(';')[0]
        return response.status,json.loads(response.read())

    def test_diary_requires_session_csrf_and_existing_note(self):
        self.assertEqual(self.call('GET','/api/diary?note_id=one',cookie=False)[0],401)
        self.assertEqual(self.call('POST','/api/diary',{'note_id':'one','enabled':True},csrf=False)[0],403)
        self.assertEqual(self.call('GET','/api/diary?note_id=missing')[0],404)
        self.assertEqual(self.call('GET','/api/diary?scope=../../outside&note_id=one')[0],404)
        self.assertEqual(self.call('POST','/api/diary',{'note_id':'one','enabled':True})[0],200)
        code,state=self.call('GET','/api/diary?note_id=one')
        self.assertEqual(code,200);self.assertTrue(state['enabled'])
        self.assertEqual(self.call('GET','/users/diaryowner/.diary/history.sqlite3')[0],404)


if __name__=='__main__':unittest.main()
