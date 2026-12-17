"""Web Push persistence, authorization and signing. No real push endpoints are contacted."""
import base64
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from glyph_push import PushService, endpoint, ec, utils, hashes
from glyph_workspace_records import save
from glyph_workspaces import WorkspaceService
from glyph_workspace_store import WorkspaceError

ADDRESS='https://fcm.googleapis.com/fcm/send/synthetic-browser-token'
decode=lambda value:base64.urlsafe_b64decode(value+'='*(-len(value)%4))


@unittest.skipUnless(ec, 'Optional cryptography dependency is unavailable')
class PushTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        self.accounts={'alice':{},'bob':{}}
        api=SimpleNamespace(USERS_ROOT=str(Path(folder.name)/'users'),load_users=lambda:self.accounts)
        self.work=WorkspaceService(api)
        self.service=SimpleNamespace(api=api,work=self.work,origin='https://glyph.example.test')
        self.sent=[];self.code=201
        self.push=PushService(self.service,start_worker=False,sender=self.sender)
        self.team=self.work.store.create('alice','Push team')['id']
        self.work.store.join('bob',self.work.store.invite('alice',self.team,'member')['code'])
        self.task_list=save(self.work.store,'alice',self.team,'list',{'title':'Tasks'})

    def sender(self,address):
        self.sent.append(address);return self.code

    def subscribe(self,user='bob'):
        self.push.subscribe(user,'glyph_session=synthetic-'+user,{'endpoint':ADDRESS})

    def task(self):
        return save(self.work.store,'alice',self.team,'task',{'title':'Review samples','list_id':self.task_list['id'],'assignee':'bob'})

    def due(self):
        with self.push.db() as db:db.execute('UPDATE subscriptions SET retry=0')

    def test_opt_in_survives_restart_without_replaying_delivered_updates(self):
        self.subscribe();self.task();self.push.deliver()
        self.assertEqual(self.sent,[ADDRESS])
        restarted=PushService(self.service,start_worker=False,sender=self.sender)
        self.assertEqual(restarted.public_key,self.push.public_key)
        self.due();restarted.deliver();self.assertEqual(self.sent,[ADDRESS])
        self.assertTrue(restarted.state('bob','glyph_session=synthetic-bob',{'endpoint':ADDRESS})['enabled'])

    def test_removed_members_and_read_updates_do_not_trigger_phone_alerts(self):
        self.subscribe();self.task();self.work.read_all_notifications('bob');self.push.deliver()
        self.assertEqual(self.sent,[])
        self.task();self.work.store.membership('alice',self.team,'bob',None)
        self.due();self.push.deliver();self.assertEqual(self.sent,[])

    def test_expired_provider_subscriptions_are_removed_and_transient_errors_retry(self):
        self.subscribe();self.task();self.code=503;self.push.deliver()
        with self.push.db() as db:self.assertGreater(db.execute('SELECT retry FROM subscriptions').fetchone()[0],int(time.time()*1000))
        self.due();self.code=410;self.push.deliver()
        self.assertFalse(self.push.state('bob','glyph_session=synthetic-bob',{'endpoint':ADDRESS})['enabled'])

    def test_one_browser_has_one_owner_and_logout_disables_only_its_binding(self):
        self.subscribe();self.subscribe('alice')
        self.assertFalse(self.push.state('bob','',{'endpoint':ADDRESS})['enabled'])
        self.push.remove('bob',{'endpoint':ADDRESS})
        self.assertTrue(self.push.state('alice','glyph_session=synthetic-alice',{'endpoint':ADDRESS})['enabled'])
        self.push.logout('bob','glyph_session=synthetic-bob')
        self.push.logout('alice','glyph_session=synthetic-alice')
        self.assertFalse(self.push.state('alice','',{'endpoint':ADDRESS})['enabled'])

    def test_test_alert_needs_own_opt_in_and_signing_sends_no_private_payload(self):
        with self.assertRaises(WorkspaceError):self.push.test('bob',{'endpoint':ADDRESS})
        self.subscribe();self.assertTrue(self.push.test('bob',{'endpoint':ADDRESS})['accepted'])
        captured=[]
        class Opener:
            def open(inner,request,timeout):captured.append(request);return SimpleNamespaceContext()
        class SimpleNamespaceContext:
            status=201
            def __enter__(inner):return inner
            def __exit__(inner,*args):pass
        with patch('glyph_push.build_opener',return_value=Opener()):self.assertEqual(self.push.send(ADDRESS),201)
        request=captured[0];self.assertEqual(request.data,b'')
        auth=request.get_header('Authorization');token=auth.split('t=',1)[1].split(',',1)[0]
        head,claims,sig=token.split('.')
        self.assertEqual(json.loads(decode(claims))['aud'],'https://fcm.googleapis.com')
        raw=decode(sig);der=utils.encode_dss_signature(int.from_bytes(raw[:32],'big'),int.from_bytes(raw[32:],'big'))
        self.push.key.public_key().verify(der,(head+'.'+claims).encode(),ec.ECDSA(hashes.SHA256()))
        self.assertEqual(request.get_header('Ttl'),'300')

    def test_endpoint_validation_blocks_private_networks_redirect_targets_and_credentials(self):
        for value in [None,'http://fcm.googleapis.com/path','https://127.0.0.1/secret','https://fcm.googleapis.com.evil.test/path',
                      'https://user:pass@fcm.googleapis.com/path','https://fcm.googleapis.com:444/path','https://fcm.googleapis.com/path\r\nInjected:yes']:
            with self.subTest(value=value),self.assertRaises(WorkspaceError):endpoint(value)
        self.assertEqual(endpoint(ADDRESS),ADDRESS)


if __name__=='__main__':unittest.main()
