"""Cross-workspace notifications and privacy, using temporary synthetic data only."""
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from glyph_workspaces import WorkspaceService
from glyph_workspace_records import save, archive
from glyph_workspace_store import WorkspaceError


class NotificationTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        self.work=WorkspaceService(SimpleNamespace(USERS_ROOT=str(Path(folder.name)/'users')))
        self.store=self.work.store
        self.first=self.workspace('First team')
        self.second=self.workspace('Second team')

    def workspace(self, title):
        workspace=self.store.create('alice',title)['id']
        for user,role in [('bob','member'),('eve','viewer')]:
            self.store.join(user,self.store.invite('alice',workspace,role)['code'])
        return workspace

    def task(self, workspace, recipient='bob'):
        task_list=save(self.store,'alice',workspace,'list',{'title':'Tasks'})
        return save(self.store,'alice',workspace,'task',{'title':'Review samples','list_id':task_list['id'],'assignee':recipient})

    def test_one_inbox_contains_only_the_signed_in_users_workspaces_and_updates(self):
        a=self.task(self.first);b=self.task(self.second)
        self.task(self.first,'eve')
        feed=self.work.notification_feed('bob')
        self.assertEqual(feed['username'],'bob')
        self.assertEqual(feed['unread'],2)
        self.assertEqual({row['entity'] for row in feed['notifications']},{a['id'],b['id']})
        self.assertEqual({row['workspace_title'] for row in feed['notifications']},{'First team','Second team'})
        self.assertEqual(self.work.notification_feed('outsider')['notifications'],[])

    def test_reading_one_update_does_not_mark_another_workspace_or_user_read(self):
        self.task(self.first);self.task(self.second);self.task(self.first,'eve')
        item=self.work.notification_feed('bob')['notifications'][0]
        self.work.read_notification('bob',item['workspace'],item['id'])
        self.assertEqual(self.work.notification_feed('bob')['unread'],1)
        self.assertEqual(self.work.notification_feed('eve')['unread'],1)
        with self.assertRaises(WorkspaceError) as denied:
            self.work.read_notification('outsider',item['workspace'],item['id'])
        self.assertEqual(denied.exception.status,404)

    def test_membership_removal_and_archiving_remove_updates_immediately(self):
        self.task(self.first);self.task(self.second)
        item=next(row for row in self.work.notification_feed('bob')['notifications'] if row['workspace']==self.first)
        self.store.membership('alice',self.first,'bob',None)
        feed=self.work.notification_feed('bob')
        self.assertEqual(feed['unread'],1)
        self.assertEqual({row['workspace'] for row in feed['notifications']},{self.second})
        with self.assertRaises(WorkspaceError):self.work.read_notification('bob',self.first,item['id'])
        task=self.task(self.second)
        archive(self.store,'alice',self.second,task['id'],task['revision'])
        self.assertNotIn(task['id'],{row['entity'] for row in self.work.notification_feed('bob')['notifications']})

    def test_inbox_filters_a_legacy_private_update_for_an_ineligible_recipient(self):
        channel=save(self.store,'alice',self.first,'channel',{'title':'Private','participants':['alice','bob']})
        message=save(self.store,'alice',self.first,'message',{'channel_id':channel['id'],'body':'A private sample decision'})
        self.assertEqual(self.work.notification_feed('bob')['notifications'][0]['entity'],message['id'])
        self.assertEqual(self.work.notification_feed('eve')['notifications'],[])
        # Read privacy must hold even if an old or malformed record names a nonparticipant.
        with self.store.access('alice',self.first) as (db,_):
            cursor=db.execute('INSERT INTO ws.notifications(username,entity,message,created) VALUES (?,?,?,?)',('eve',message['id'],'Private decision',1))
            notification=cursor.lastrowid
        self.assertEqual(self.work.notification_feed('eve')['notifications'],[])
        self.assertEqual(self.work.notifications('eve',self.first)['notifications'],[])
        with self.assertRaises(WorkspaceError) as denied:self.work.read_notification('eve',self.first,notification)
        self.assertEqual(denied.exception.status,404)

    def test_viewers_can_read_their_inbox_and_mark_all_their_updates_read(self):
        self.task(self.first,'eve');self.task(self.second,'eve');self.task(self.first)
        self.work.read_all_notifications('eve')
        self.assertEqual(self.work.notification_feed('eve')['unread'],0)
        self.assertEqual(len(self.work.notification_feed('eve')['notifications']),2)
        self.assertEqual(self.work.notification_feed('bob')['unread'],1)

    def test_invalid_notification_identifiers_never_update_any_records(self):
        self.task(self.first)
        for value in [True,False,None,'1',-1,0,2**64]:
            with self.assertRaises(WorkspaceError):self.work.read_notification('bob',self.first,value)
        self.assertEqual(self.work.notification_feed('bob')['unread'],1)


if __name__=='__main__':unittest.main()
