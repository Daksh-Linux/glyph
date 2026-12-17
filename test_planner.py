"""Planner algorithms, private persistence, approval races, and HTTP boundaries."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from glyph_planner import PlannerService
from glyph_planner_schedule import local_stamp, occurrences, period, preferences, place
from glyph_workspace_records import save
from glyph_workspace_store import WorkspaceError
from glyph_workspaces import WorkspaceService


class PlannerTests(unittest.TestCase):
    def setUp(self, personal=False):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.api = SimpleNamespace(USERS_ROOT=str(Path(self.folder.name).resolve() / 'users'), load_users=lambda: {'alice': {}, 'bob': {}})
        self.work = WorkspaceService(self.api)
        if not personal:
            self.workspace = self.work.store.create('alice', 'Launch goals')['id']
            self.work.store.join('bob', self.work.store.invite('alice', self.workspace, 'member')['code'])
            self.project = save(self.work.store, 'alice', self.workspace, 'project', {'title': 'Launch website'})
            self.task_list = save(self.work.store, 'alice', self.workspace, 'list', {'title': 'Work', 'project_id': self.project['id']})
        self.calls = []
        self.response = {'status': 'completed', 'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': '{"tasks":[]}'}]}]}
        def provider(key, method, path, body):
            self.calls.append(body)
            if isinstance(self.response, Exception):
                raise self.response
            return self.response
        self.assistant = SimpleNamespace(lock=threading.RLock(), sessions={'session': {'user': 'alice', 'key': 'fixture', 'model': 'fixture', 'models': ['fixture']}},
                                         credential_epoch=0, provider=provider, status=lambda *args: {'configured': True, 'model': 'fixture'})
        self.service = SimpleNamespace(api=self.api, work=self.work, assistant=self.assistant)
        self.now = local_stamp('2030-01-07T08:00', 'UTC')
        self.planner = PlannerService(self.service, clock=lambda: self.now)
        self.options = {'date': '2030-01-07', 'view': 'week'}

    def task(self, title='Review launch', **data):
        return save(self.work.store, 'alice', self.workspace, 'task', {'title': title, 'list_id': self.task_list['id'], 'assignee': 'alice', **data})

    def state(self, user='alice', **options):
        values = dict(self.options, **options)
        return self.planner.state(user, 'session', self.workspace, values['date'], values['view'])

    def generate(self, **options):
        return self.planner.generate('alice', 'session', self.workspace, dict(self.options, **options))

    def approve(self, draft, planner=None):
        return (planner or self.planner).approve('alice', 'session', self.workspace, {'id': draft['id'], 'revision': draft['revision']})

    def fixed(self, start='2030-01-07T09:00', end='2030-01-07T10:00', **values):
        data = {'title': 'Fixed meeting', 'start': start, 'end': end, 'timezone': 'UTC', 'base_version': self.state()['calendar_version'],
                'request_id': 'fixture-' + str(self.now) + '-' + start + '-' + end, **values}
        return self.planner.commitment('alice', self.workspace, data)

    def settings(self, **values):
        state = self.state()
        self.planner.save_preferences('alice', self.workspace, {'base_version': state['calendar_version'], 'preferences': dict(state['preferences'], **values)})

    def test_daily_and_weekly_plans_use_real_tasks_with_no_early_event_writes(self):
        self.task(priority='high', due_date='2030-01-09')
        for view in ['day', 'week']:
            draft = self.generate(view=view)
            self.assertEqual(draft['counts'], {'add': 1, 'move': 0, 'remove': 0})
            self.assertEqual(draft['changes'][0]['project'], 'Launch website')
            self.assertEqual(self.state()['events'], [])
        self.assertEqual(self.calls, [])

    def test_fixed_commitments_buffers_and_task_deadlines_are_protected(self):
        meeting = self.fixed()
        self.task(priority='urgent', due_date='2030-01-07')
        draft = self.generate(view='day')
        event = draft['changes'][0]['event']
        self.assertGreaterEqual(event['start'], meeting['event']['end'] + 5 * 60)
        self.approve(draft)
        saved = next(event for event in self.state()['events'] if event['kind'] == 'fixed')
        self.assertEqual(saved['start'], meeting['event']['start'])

    def test_overlapping_fixed_events_and_all_day_occupancy(self):
        self.fixed('2030-01-07T00:00', '2030-01-08T00:00', all_day=True)
        self.fixed('2030-01-07T09:30', '2030-01-07T11:00')
        self.task(due_date='2030-01-07')
        draft = self.generate(view='day')
        self.assertFalse(draft['changes'])
        self.assertEqual(len(draft['unscheduled']), 1)

    def test_work_capacity_and_breaks_limit_realistic_load(self):
        self.settings(daily_minutes=60, default_minutes=30, break_minutes=15, buffer_minutes=5)
        for number in range(4):
            self.task(str(number))
        draft = self.generate(view='day')
        self.assertEqual(len(draft['changes']), 2)
        events = sorted([change['event'] for change in draft['changes']], key=lambda event: event['start'])
        self.assertGreaterEqual(events[1]['start'] - events[0]['end'], 20 * 60)
        self.assertEqual(len(draft['unscheduled']), 2)

    def test_oversized_and_expired_tasks_explain_why_they_did_not_fit(self):
        self.settings(default_minutes=480, daily_minutes=60)
        self.task('Too large')
        self.task('Expired', due_date='2030-01-01')
        draft = self.generate()
        self.assertFalse(draft['changes'])
        self.assertEqual({task['title'] for task in draft['unscheduled']}, {'Too large', 'Expired'})
        self.assertTrue(all(task['reason'] for task in draft['unscheduled']))

    def test_reject_and_discard_only_change_the_draft(self):
        self.task()
        draft = self.generate()
        edited = self.planner.edit('alice', 'session', self.workspace, {'id': draft['id'], 'revision': draft['revision'], 'change_id': draft['changes'][0]['id'], 'discard': True})
        self.assertEqual(edited['counts']['add'], 0)
        self.assertEqual(self.state()['events'], [])
        self.planner.reject('alice', 'session', self.workspace, edited)
        self.assertEqual(self.state()['events'], [])

    def test_approval_retries_and_restart_do_not_duplicate_events(self):
        self.task()
        draft = self.generate()
        first = self.approve(draft)
        self.assertEqual(first, self.approve(draft))
        restarted = PlannerService(self.service, clock=lambda: self.now)
        self.assertEqual(first, self.approve(draft, restarted))
        self.assertEqual(len(self.state()['events']), 1)
        with self.assertRaises(WorkspaceError):
            self.planner.reject('alice', 'session', self.workspace, draft)

    def test_concurrent_approvals_share_one_receipt(self):
        self.task()
        draft = self.generate()
        answers, errors = [], []
        def approve():
            try:
                answers.append(self.approve(draft))
            except Exception as error:
                errors.append(error)
        threads = [threading.Thread(target=approve) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertFalse(errors)
        self.assertEqual(len(answers), 2)
        self.assertEqual(answers[0], answers[1])
        self.assertEqual(len(self.state()['events']), 1)

    def test_concurrent_calendar_and_task_changes_invalidate_drafts(self):
        task = self.task()
        draft = self.generate()
        self.fixed('2030-01-07T15:00', '2030-01-07T16:00')
        with self.assertRaises(WorkspaceError) as error:
            self.approve(draft)
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(len(self.state()['events']), 1)
        fresh = self.generate()
        save(self.work.store, 'alice', self.workspace, 'task', {'title': 'Changed', 'base_revision': task['revision']}, task['id'])
        with self.assertRaises(WorkspaceError):
            self.approve(fresh)

    def test_membership_revocation_and_other_users_cannot_access_a_draft(self):
        self.task()
        draft = self.generate()
        with self.assertRaises(WorkspaceError):
            self.planner.approve('bob', 'session', self.workspace, draft)
        self.work.store.membership('alice', self.workspace, 'bob', None)
        with self.assertRaises(WorkspaceError):
            self.state(user='bob')
        self.assertEqual(self.state()['events'], [])

    def test_failed_second_insert_rolls_back_the_entire_plan(self):
        self.fixed('2030-01-07T15:00', '2030-01-07T16:00')
        self.task('First')
        self.task('Second')
        draft = self.generate()
        bad = draft['changes'][-1]['event']['id']
        with self.planner.calendar('alice') as db:
            db.execute("CREATE TRIGGER reject_one BEFORE INSERT ON events WHEN NEW.id='" + bad + "' BEGIN SELECT RAISE(ABORT,'fixture write failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.approve(draft)
        self.assertEqual([event['kind'] for event in self.state()['events']], ['fixed'])
        with self.planner.calendar('alice') as db:
            db.execute('DROP TRIGGER reject_one')
        self.approve(draft)
        self.assertEqual(len(self.state()['events']), 3)

    def test_edit_duration_and_reject_conflicts_without_mutating_original(self):
        self.fixed()
        self.task()
        draft = self.generate(view='day')
        item = draft['changes'][0]
        edited = self.planner.edit('alice', 'session', self.workspace, {'id': draft['id'], 'revision': 1,
            'change_id': item['id'], 'start': '2030-01-07T11:00', 'duration_minutes': 45})
        self.assertEqual(edited['changes'][0]['event']['end'] - edited['changes'][0]['event']['start'], 2700)
        with self.assertRaises(WorkspaceError):
            self.planner.edit('alice', 'session', self.workspace, {'id': edited['id'], 'revision': edited['revision'],
                'change_id': item['id'], 'start': '2030-01-07T09:30', 'end': '2030-01-07T10:30'})
        self.assertEqual(self.planner.drafts[edited['id']]['revision'], 2)
        self.assertEqual(self.state()['events'][0]['kind'], 'fixed')

    def test_explicit_removal_counts_and_fixed_commitment_protection(self):
        self.task()
        self.approve(self.generate())
        event = self.state()['events'][0]
        removed = self.planner.remove('alice', 'session', self.workspace, dict(self.options, event_id=event['id']))
        self.assertEqual(removed['counts'], {'add': 0, 'move': 0, 'remove': 1})
        self.assertEqual(len(self.state()['events']), 1)
        self.approve(removed)
        self.assertFalse(self.state()['events'])
        fixed = self.fixed()['event']
        with self.assertRaises(WorkspaceError):
            self.planner.remove('alice', 'session', self.workspace, dict(self.options, event_id=fixed['id']))

    def test_reschedule_moves_missed_work_and_preserves_completed_and_fixed_blocks(self):
        first = self.task('Still incomplete')
        second = self.task('Now complete')
        draft = self.generate(view='day')
        self.approve(draft)
        completed = save(self.work.store, 'alice', self.workspace, 'task', {'status': 'Done', 'base_revision': second['revision']}, second['id'])
        self.now = local_stamp('2030-01-08T08:00', 'UTC')
        self.fixed('2030-01-08T10:00', '2030-01-08T11:00')
        plan = self.generate(date='2030-01-08', reschedule=True)
        self.assertEqual(plan['counts']['move'], 1)
        self.assertEqual(plan['changes'][0]['event']['task_id'], first['id'])
        self.approve(plan)
        with self.planner.calendar('alice') as db:
            events = [json.loads(row[0]) for row in db.execute('SELECT data FROM events')]
        old_completed = next(event for event in events if event['task_id'] == completed['id'])
        self.assertEqual(old_completed['start'], next(change['event']['start'] for change in draft['changes'] if change['event']['task_id'] == second['id']))

    def test_commitment_retry_is_idempotent_and_user_calendars_are_private(self):
        first = self.fixed()
        self.assertEqual(first, self.fixed())
        self.assertEqual(len(self.state()['events']), 1)
        self.assertFalse(self.state(user='bob')['events'])

    def test_reschedule_preserves_a_user_approved_duration(self):
        self.task()
        draft = self.generate(view='day')
        edited = self.planner.edit('alice', 'session', self.workspace, {'id': draft['id'], 'revision': draft['revision'],
            'change_id': draft['changes'][0]['id'], 'start': '2030-01-07T11:00', 'duration_minutes': 45})
        self.approve(edited)
        self.now = local_stamp('2030-01-08T08:00', 'UTC')
        moved = self.generate(date='2030-01-08', reschedule=True)
        self.assertEqual(moved['changes'][0]['event']['end']-moved['changes'][0]['event']['start'], 2700)

    def test_ai_schema_failures_fall_back_without_calendar_writes(self):
        self.task()
        for response in [[], {'status': 'completed', 'output': [None]},
                         {'status': 'completed', 'output': [{'type': 'message', 'content': [None]}]},
                         {'status': 'incomplete', 'output': []}, RuntimeError('fixture provider failed')]:
            with self.subTest(response=response):
                self.response = response
                draft = self.generate(use_ai=True)
                self.assertIn('safe default', draft['ai_status'])
                self.assertEqual(draft['counts']['add'], 1)
                self.assertFalse(self.state()['events'])
                self.planner.reject('alice', 'session', self.workspace, draft)

    def test_ai_estimates_are_bounded_and_context_excludes_calendar_and_note_text(self):
        task = self.task()
        self.fixed(title='Private appointment')
        estimates = {'tasks': [{'id': task['id'], 'minutes': 45, 'rank': 1}]}
        self.response['output'][0]['content'][0]['text'] = json.dumps(estimates)
        draft = self.generate(use_ai=True)
        self.assertEqual(draft['changes'][0]['event']['end'] - draft['changes'][0]['event']['start'], 2700)
        self.assertNotIn('Private appointment', json.dumps(self.calls))
        self.assertNotIn('body', json.loads(self.calls[-1]['input'])['tasks'][0])
        estimates['tasks'][0]['minutes'] = True
        self.response['output'][0]['content'][0]['text'] = json.dumps(estimates)
        self.assertIn('safe default', self.generate(use_ai=True)['ai_status'])


class PlannerTimezoneTests(unittest.TestCase):
    def test_dst_days_and_midnight_transitions_have_correct_bounds(self):
        for selected, timezone_name, hours in [('2030-03-10', 'America/Los_Angeles', 23),
                                              ('2030-11-03', 'America/Los_Angeles', 25),
                                              ('2026-09-06', 'America/Santiago', 23)]:
            info = period(selected, 'day', preferences({'timezone': timezone_name}))[0]
            self.assertEqual(info['end'] - info['start'], hours * 3600)

    def test_invalid_and_ambiguous_wall_times_need_explicit_offsets(self):
        for value in ['2030-03-10T02:30', '2030-11-03T01:30']:
            with self.assertRaises(WorkspaceError):
                local_stamp(value, 'America/Los_Angeles')
        self.assertEqual(local_stamp('2030-11-03T01:30-08:00', 'America/Los_Angeles') - local_stamp('2030-11-03T01:30-07:00', 'America/Los_Angeles'), 3600)

    def test_multiday_recurrence_lookback_does_not_lose_occupied_time(self):
        event = {'id': 'fixed', 'start': local_stamp('2030-01-01T00:00', 'UTC'), 'end': local_stamp('2030-01-08T00:00', 'UTC'),
                 'timezone': 'UTC', 'all_day': True, 'recurrence': {'frequency': 'daily', 'count': 1}}
        self.assertEqual(len(occurrences([event], period('2030-01-07', 'day', preferences({})))), 1)

    def test_recurring_fold_uses_original_offset_and_spring_gap_is_reserved(self):
        event = {'id': 'fixed', 'start': local_stamp('2030-11-03T01:30-07:00', 'America/Los_Angeles'),
                 'end': local_stamp('2030-11-03T02:30-08:00', 'America/Los_Angeles'), 'timezone': 'America/Los_Angeles',
                 'all_day': False, 'recurrence': {'frequency': 'weekly', 'count': 1}}
        result = occurrences([event], period('2030-11-03', 'day', preferences({'timezone': event['timezone']})))
        self.assertEqual(result[0]['start'], event['start'])
        event.update(start=local_stamp('2030-03-03T02:30', event['timezone']), end=local_stamp('2030-03-03T03:30', event['timezone']), recurrence={'frequency': 'weekly', 'count': 2})
        result = occurrences([event], period('2030-03-10', 'day', preferences({'timezone': event['timezone']})))
        self.assertGreater(result[0]['end'], result[0]['start'])

    def test_fold_one_recurrences_do_not_shift_backward_in_spring_gaps(self):
        tz = 'Europe/Berlin'
        event = {'id': 'fixed', 'start': local_stamp('2029-10-28T02:30+01:00', tz), 'end': local_stamp('2029-10-28T03:30+01:00', tz),
                 'timezone': tz, 'all_day': False, 'recurrence': {'frequency': 'weekly'}}
        result = occurrences([event], period('2030-03-31', 'day', preferences({'timezone': tz})))
        self.assertEqual(datetime.fromtimestamp(result[0]['start'], ZoneInfo(tz)).strftime('%H:%M'), '03:30')

    def test_working_hours_do_not_expand_past_a_missing_end_time(self):
        prefs = preferences({'timezone': 'America/Los_Angeles', 'workdays': [6], 'work_start': '01:00', 'work_end': '02:30',
                             'focus_start': '01:00', 'focus_end': '02:00', 'buffer_minutes': 0, 'break_minutes': 0})
        tasks = [{'id': str(i), 'title': str(i)} for i in range(4)]
        changes, _ = place(tasks, [], period('2030-03-10', 'day', prefs), prefs, 'team')
        self.assertEqual(len(changes), 2)
        self.assertTrue(all(change['event']['end'] <= local_stamp('2030-03-10T03:00', prefs['timezone']) for change in changes))

    def test_buffers_are_respected_across_the_selected_day_boundary(self):
        prefs = preferences({'work_start': '00:00', 'work_end': '01:00', 'focus_start': '00:00', 'focus_end': '01:00'})
        event = {'id': 'night', 'kind': 'fixed', 'start': local_stamp('2030-01-06T23:30', 'UTC'), 'end': local_stamp('2030-01-07T00:00', 'UTC')}
        changes, _ = place([{'id': 'task', 'title': 'Task'}], [event], period('2030-01-07', 'day', prefs), prefs, 'team')
        self.assertGreaterEqual(changes[0]['event']['start'], event['end'] + 300)


class PersonalPlannerTests(unittest.TestCase):
    state = PlannerTests.state
    generate = PlannerTests.generate
    approve = PlannerTests.approve
    fixed = PlannerTests.fixed
    settings = PlannerTests.settings
    # Reuse the fixture helpers against a personal scope, with zero workspace memberships.
    def setUp(self):
        PlannerTests.setUp(self, personal=True)
        self.workspace = "personal"
        def no_workspace(*args, **kwargs):
            raise AssertionError("Personal planning must not open workspace storage")
        self.work.store.access = no_workspace

    def task(self, title='Review launch', **data):
        import secrets
        return self.planner.save_task('alice', 'personal', {'id': secrets.token_hex(16), 'base_revision': 0, 'title': title, **data})

    def test_account_deletion_serializes_personal_calendar_writes(self):
        import shutil
        entered, release, deleted = threading.Event(), threading.Event(), threading.Event()
        original = self.api.load_users
        errors = []
        def users():
            entered.set()
            if not release.wait(3):
                raise AssertionError('Writer fixture did not resume')
            return original()
        self.api.load_users = users
        def write():
            try:
                self.task('Concurrent personal task')
            except Exception as error:
                errors.append(error)
        def delete():
            with self.work.store.lock:
                self.work.store.forget_member('alice')
                shutil.rmtree(Path(self.api.USERS_ROOT)/'alice', ignore_errors=True)
            deleted.set()
        writer = threading.Thread(target=write);writer.start()
        self.assertTrue(entered.wait(3))
        deleter = threading.Thread(target=delete);deleter.start()
        try:
            self.assertFalse(deleted.wait(.05), 'Deletion must wait for the active personal transaction')
        finally:
            release.set();writer.join(3);deleter.join(3)
        self.assertFalse(errors)
        self.assertTrue(deleted.is_set())
        self.assertFalse((Path(self.api.USERS_ROOT)/'alice').exists())
        with self.assertRaises(WorkspaceError):
            self.task('Deleted account must stay deleted')

    def test_weekend_defaults_support_daily_and_weekly_scheduling(self):
        self.task('Personal weekend task')
        prefs = self.state()['preferences']
        self.assertEqual(prefs['workdays'], list(range(7)))
        self.assertEqual(prefs['visible_days'], list(range(7)))
        for date_value in ['2030-01-12', '2030-01-13']:
            draft = self.generate(date=date_value, view='day')
            self.assertEqual(draft['counts']['add'], 1)
            self.assertEqual(datetime.fromtimestamp(draft['changes'][0]['event']['start'], ZoneInfo('UTC')).date().isoformat(), date_value)
        self.fixed(start='2030-01-07T00:00',end='2030-01-12T00:00',all_day=True)
        draft = self.generate()
        self.assertEqual(datetime.fromtimestamp(draft['changes'][0]['event']['start'], ZoneInfo('UTC')).weekday(),5)

    def test_saved_weekday_settings_gain_weekends_once_and_preserve_later_choices(self):
        fixed = self.fixed()['event']
        prefs = dict(self.state()['preferences'], workdays=[0,2,4],visible_days=[0,1,2,3,4],work_start='10:00',focus_start='10:00')
        with self.planner.calendar('alice') as db:
            db.execute('UPDATE settings SET preferences=? WHERE id=1',(json.dumps(prefs),))
            before_version = db.execute('SELECT version FROM settings').fetchone()[0]
            db.execute('PRAGMA user_version=0')
        state = self.state()
        self.assertEqual(state['preferences']['workdays'], [0,2,4,5,6])
        self.assertEqual(state['preferences']['visible_days'], list(range(7)))
        self.assertEqual(state['preferences']['work_start'], '10:00')
        self.assertEqual(state['calendar_version'], before_version+1)
        self.assertEqual(state['events'][0]['id'],fixed['id'])
        self.assertEqual(state['events'][0]['start'],fixed['start'])
        self.settings(workdays=[0,1,2,3,4],visible_days=[0,1,2,3,4])
        self.planner = PlannerService(self.service, clock=lambda: self.now)
        self.assertEqual(self.state()['preferences']['workdays'],[0,1,2,3,4])
        self.assertEqual(self.state()['preferences']['visible_days'],[0,1,2,3,4])

    def test_timezone_state_distinguishes_an_unset_default_from_saved_utc(self):
        self.assertFalse(self.state()['timezone_saved'])
        self.settings(timezone='UTC')
        self.assertTrue(self.state()['timezone_saved'])
        self.assertEqual(self.state()['preferences']['timezone'],'UTC')
        self.settings(timezone='Asia/Kolkata')
        self.assertEqual(self.state()['preferences']['timezone'],'Asia/Kolkata')

    def test_personal_planner_create_approve_and_retry_without_workspace(self):
        task = self.task('Write my notes', priority='high')
        draft = self.generate()
        self.assertEqual(draft['counts']['add'], 1)
        self.assertEqual(self.state()['events'], [])
        first = self.approve(draft)
        self.assertEqual(self.approve(draft), first)
        self.assertEqual(self.state()['events'][0]['task_id'], task['id'])
        self.assertEqual(self.state('bob')['tasks'], [])
        self.assertEqual(self.state('bob')['events'], [])

    def test_unscheduled_task_can_be_added_manually_then_approved_once(self):
        task = self.task('Choose a time', duration_minutes=30)
        draft = self.generate()
        draft = self.planner.edit('alice', 'session', 'personal', {**draft, 'change_id': draft['changes'][0]['id'], 'discard': True})
        self.assertEqual(draft['unscheduled'][0]['id'], task['id'])
        edited = self.planner.edit('alice', 'session', 'personal', {**draft, 'task_id': task['id'], 'start': '2030-01-07T11:00', 'duration_minutes': 30})
        self.assertEqual(edited['unscheduled'], [])
        self.assertEqual(edited['counts']['add'], 1)
        self.assertEqual(self.state()['events'], [])
        first = self.approve(edited)
        self.assertEqual(self.approve(edited), first)
        self.assertEqual(len(self.state()['events']), 1)
        self.assertEqual(self.state()['events'][0]['start'], local_stamp('2030-01-07T11:00', 'UTC'))

    def test_manual_task_conflicts_and_invalid_ids_leave_the_draft_unchanged(self):
        task = self.task('Choose a time', duration_minutes=30)
        self.fixed('2030-01-07T10:00', '2030-01-07T11:00')
        draft = self.generate()
        draft = self.planner.edit('alice', 'session', 'personal', {**draft, 'change_id': draft['changes'][0]['id'], 'discard': True})
        for extra in [{'start': '2030-01-07T10:15', 'duration_minutes': 30},
                      {'start': '2030-01-07T23:00', 'duration_minutes': 30},
                      {'start': '2030-01-07T11:00', 'duration_minutes': 4},
                      {'start': '2030-01-07T11:00', 'duration_minutes': 30, 'discard': True},
                      {'start': '2030-01-07T11:00', 'duration_minutes': 30, 'task_id': 'unknown'}]:
            with self.assertRaises(WorkspaceError):
                self.planner.edit('alice', 'session', 'personal', {**draft, 'task_id': task['id'], **extra})
            self.assertEqual(self.planner.public_draft(self.planner.drafts[draft['id']]), draft)
        self.assertEqual(len(self.state()['events']), 1)

    def test_manual_scheduling_checks_stale_drafts_and_duplicate_task_requests(self):
        task = self.task('Choose a time', duration_minutes=30)
        draft = self.generate()
        draft = self.planner.edit('alice', 'session', 'personal', {**draft, 'change_id': draft['changes'][0]['id'], 'discard': True})
        data = {**draft, 'task_id': task['id'], 'start': '2030-01-07T11:00', 'duration_minutes': 30}
        edited = self.planner.edit('alice', 'session', 'personal', data)
        with self.assertRaises(WorkspaceError):
            self.planner.edit('alice', 'session', 'personal', data)
        with self.assertRaises(WorkspaceError):
            self.planner.edit('alice', 'session', 'personal', {**data, 'revision': edited['revision']})
        self.task('Changed task list')
        with self.assertRaises(WorkspaceError):
            self.approve(edited)
        self.assertEqual(self.state()['events'], [])

    def test_failed_commit_preserves_edit_undo_and_reject_for_retry(self):
        self.task('Edit safely')
        draft = self.generate()
        real_connect = sqlite3.connect
        class FailingCommit(sqlite3.Connection):
            def commit(self):
                raise sqlite3.OperationalError('fixture commit failure')
        def fail_commit():
            return patch('glyph_planner.sqlite3.connect', side_effect=lambda *args, **kwargs: real_connect(*args, factory=FailingCommit, **kwargs))
        data = {'id': draft['id'], 'revision': draft['revision'], 'change_id': draft['changes'][0]['id'], 'start': '2030-01-07T11:00', 'duration_minutes': 45}
        with fail_commit(), self.assertRaises(sqlite3.OperationalError):
            self.planner.edit('alice', 'session', 'personal', data)
        self.assertEqual(self.planner.public_draft(self.planner.drafts[draft['id']]), draft)
        edited = self.planner.edit('alice', 'session', 'personal', data)
        with fail_commit(), self.assertRaises(sqlite3.OperationalError):
            self.planner.undo('alice', 'session', 'personal', edited)
        self.assertEqual(self.planner.public_draft(self.planner.drafts[draft['id']]), edited)
        restored = self.planner.undo('alice', 'session', 'personal', edited)
        self.assertEqual(restored['changes'], draft['changes'])
        with fail_commit(), self.assertRaises(sqlite3.OperationalError):
            self.planner.reject('alice', 'session', 'personal', restored)
        self.assertEqual(self.planner.public_draft(self.planner.drafts[draft['id']]), restored)
        self.planner.reject('alice', 'session', 'personal', restored)
        self.assertEqual(self.state()['events'], [])

    def test_failed_generation_commit_does_not_publish_an_orphan_draft(self):
        self.task('Publish only after commit')
        real_connect = sqlite3.connect
        commits = []
        class FailingSecondCommit(sqlite3.Connection):
            def commit(self):
                commits.append(True)
                if len(commits) == 2:
                    raise sqlite3.OperationalError('fixture final commit failure')
                super().commit()
        with patch('glyph_planner.sqlite3.connect', side_effect=lambda *args, **kwargs: real_connect(*args, factory=FailingSecondCommit, **kwargs)):
            with self.assertRaises(sqlite3.OperationalError):
                self.generate()
        self.assertEqual(self.planner.drafts, {})
        self.assertEqual(self.generate()['counts']['add'], 1)

    def test_undo_restores_discarded_and_manually_scheduled_tasks_without_writes(self):
        task = self.task('Undo schedule')
        initial = self.generate()
        discarded = self.planner.edit('alice', 'session', 'personal', {**initial, 'change_id': initial['changes'][0]['id'], 'discard': True})
        self.assertTrue(discarded['can_undo']);self.assertNotIn('history', discarded)
        manual = self.planner.edit('alice', 'session', 'personal', {**discarded, 'task_id': task['id'], 'start': '2030-01-07T11:00', 'duration_minutes': 45})
        previous = self.planner.undo('alice', 'session', 'personal', manual)
        self.assertEqual(previous['changes'], discarded['changes']);self.assertEqual(previous['unscheduled'], discarded['unscheduled'])
        with self.assertRaises(WorkspaceError):
            self.planner.undo('alice', 'session', 'personal', manual)
        restored = self.planner.undo('alice', 'session', 'personal', previous)
        self.assertEqual(restored['changes'], initial['changes']);self.assertFalse(restored['can_undo'])
        self.assertEqual(self.state()['events'], [])
        self.approve(restored)
        self.assertEqual(len(self.state()['events']), 1)

    def test_undo_revalidates_tasks_calendar_identity_and_past_times(self):
        self.task('Protected undo')
        draft = self.generate()
        edited = self.planner.edit('alice', 'session', 'personal', {**draft, 'change_id': draft['changes'][0]['id'], 'start': '2030-01-07T11:00', 'duration_minutes': 45})
        for user, session in [('bob', 'session'), ('alice', 'other-session')]:
            with self.assertRaises(WorkspaceError):
                self.planner.undo(user, session, 'personal', edited)
        self.now = local_stamp('2030-01-07T09:15', 'UTC')
        with self.assertRaises(WorkspaceError):
            self.planner.undo('alice', 'session', 'personal', edited)
        self.now = local_stamp('2030-01-07T08:00', 'UTC')
        self.fixed('2030-01-07T15:00', '2030-01-07T16:00')
        with self.assertRaises(WorkspaceError):
            self.planner.undo('alice', 'session', 'personal', edited)
        self.assertEqual(self.planner.public_draft(self.planner.drafts[draft['id']]), edited)

    def test_undo_history_is_bounded_and_edited_reasons_do_not_claim_old_focus(self):
        self.task('Focus edit', priority='high')
        draft = self.generate()
        for index in range(24):
            draft = self.planner.edit('alice', 'session', 'personal', {**draft, 'change_id': draft['changes'][0]['id'], 'start': '2030-01-07T14:00', 'duration_minutes': 30 + index})
        self.assertEqual(len(self.planner.drafts[draft['id']]['history']), 20)
        self.assertTrue(draft['changes'][0]['edited'])
        self.assertNotIn('configured focus period', draft['coach'])
        self.assertNotIn('configured focus period', draft['changes'][0]['reason'])

    def test_snap_preferences_validate_and_survive_older_clients(self):
        self.assertEqual(self.state()['preferences']['snap_minutes'], 15)
        self.settings(snap_minutes=10)
        prefs = dict(self.state()['preferences']);prefs.pop('snap_minutes')
        self.planner.save_preferences('alice', 'personal', {'base_version': self.state()['calendar_version'], 'preferences': prefs})
        self.assertEqual(self.state()['preferences']['snap_minutes'], 10)
        for value in [True, 0, 7, 60, '15']:
            with self.assertRaises(WorkspaceError):
                self.settings(snap_minutes=value)
        self.assertEqual(self.state()['preferences']['snap_minutes'], 10)

    def test_current_future_dates_and_goal_task_event_reload_use_real_saved_records(self):
        now = datetime.now(ZoneInfo('UTC'));self.now = int(now.timestamp())
        today = now.date().isoformat();future = (now.date() + timedelta(days=7)).isoformat()
        self.assertEqual(self.state(date=today)['events'], [])
        self.assertEqual(self.state(date=today)['tasks'], [])
        goal = {'id': 'd'*32, 'title': 'Current goal', 'priority': 'high', 'due_date': future, 'active': True}
        self.settings(goal_priorities=[goal]);task = self.task('Current task', goal_id=goal['id'], description='Actual authorized details')
        current = self.generate(date=today, view='day')
        self.assertTrue(all(change['event']['start'] >= self.now for change in current['changes']))
        future_plan = self.generate(date=future, view='day');self.approve(future_plan)
        self.planner = PlannerService(self.service, clock=lambda: self.now)
        reloaded = self.state(date=future, view='day')
        self.assertEqual(reloaded['preferences']['goal_priorities'], [goal])
        self.assertEqual(reloaded['tasks'][0]['id'], task['id'])
        self.assertEqual(reloaded['events'][0]['task_id'], task['id'])
        self.assertEqual(self.approve(future_plan)['counts']['add'], 1)

    def test_task_create_retry_completion_and_conflict(self):
        task = self.task('Private task')
        retry = {**task, 'base_revision': 0}
        self.assertEqual(self.planner.save_task('alice', 'personal', retry), task)
        draft = self.generate()
        changed = self.planner.save_task('alice', 'personal', {**task, 'base_revision': task['revision'], 'completed': True})
        self.assertEqual(changed['revision'], 2)
        with self.assertRaises(WorkspaceError):
            self.approve(draft)
        with self.assertRaises(WorkspaceError):
            self.planner.save_task('alice', 'personal', {**task, 'base_revision': task['revision']})
        self.assertEqual(self.generate()['changes'], [])

    def test_personal_task_boundaries(self):
        for data in [{'priority': []}, {'completed': 'false'}, {'due_date': 'nonsense'}, {'start_date':'2030-01-09','due_date':'2030-01-07'}, {'title':' '}]:
            with self.subTest(data=data), self.assertRaises(WorkspaceError):
                self.task(**data)
        with self.assertRaises(WorkspaceError):
            self.planner.save_task('missing', 'personal', {'id':'a'*32,'base_revision':0,'title':'No account'})


    def test_personal_commitments_rejection_and_changed_tasks(self):
        self.task('My writing')
        fixed = self.fixed()['event']
        draft = self.generate(view='day')
        self.assertGreaterEqual(draft['changes'][0]['event']['start'], fixed['end'])
        self.planner.reject('alice', 'session', 'personal', draft)
        self.assertEqual([e['kind'] for e in self.state()['events']], ['fixed'])
        self.assertEqual(self.state('bob')['events'], [])
        with self.assertRaises(WorkspaceError):
            self.planner.remove('alice', 'session', 'personal', dict(self.options, event_id=fixed['id']))

    def test_previous_workspace_blocks_remain_busy_and_protected(self):
        self.task('Personal task')
        fixed = self.fixed()['event']
        fixed.update(workspace='legacy-workspace', task_id='old-task', kind='planner')
        with self.planner.calendar('alice') as db:
            db.execute('UPDATE events SET workspace=?,task_id=?,data=? WHERE id=?', ('legacy-workspace','old-task',json.dumps(fixed),fixed['id']))
        event = self.state()['events'][0]
        self.assertEqual(event['title'], 'Busy in another workspace')
        self.assertFalse(event['editable'])
        with self.assertRaises(WorkspaceError):
            self.planner.remove('alice', 'session', 'personal', dict(self.options, event_id=event['id']))
        draft = self.generate(view='day')
        self.assertGreaterEqual(draft['changes'][0]['event']['start'], fixed['end'])

    def test_goals_raise_priority_and_apply_the_earlier_deadline_without_changing_task_fields(self):
        goal = {'id':'g'*32,'title':'Finish my course','priority':'urgent','due_date':None,'active':True}
        self.settings(goal_priorities=[goal],daily_minutes=30)
        ordinary=self.task('Ordinary task',duration_minutes=30)
        linked=self.task('Course work',goal_id=goal['id'],priority='low',duration_minutes=30,due_date='2030-01-11')
        draft=self.generate()
        self.assertEqual(draft['changes'][0]['event']['task_id'],linked['id'])
        self.assertEqual(draft['changes'][0]['project'],goal['title'])
        state=self.state();task=next(task for task in state['tasks'] if task['id']==linked['id'])
        self.assertEqual(task['priority'],'low');self.assertEqual(task['effective_priority'],'urgent')
        self.settings(goal_priorities=[dict(goal,due_date='2030-01-07')])
        task=next(task for task in self.state()['tasks'] if task['id']==linked['id'])
        self.assertEqual(task['due_date'],'2030-01-11');self.assertEqual(task['effective_due_date'],'2030-01-07')
        with self.assertRaises(WorkspaceError):self.approve(draft)
        self.settings(goal_priorities=[dict(goal,active=False)])
        task=next(task for task in self.state()['tasks'] if task['id']==linked['id'])
        self.assertEqual(task['effective_priority'],'low')
        self.assertEqual(self.state('bob')['preferences']['goal_priorities'],[])

    def test_legacy_task_edits_preserve_new_fields_unless_explicitly_cleared(self):
        goal={'id':'g'*32,'title':'Study','priority':'high','due_date':None,'active':True}
        self.settings(goal_priorities=[goal]);task=self.task(description='Keep these details',duration_minutes=60,goal_id=goal['id'])
        legacy={key:task[key] for key in ['id','title','priority','start_date','due_date','completed']}
        updated=self.planner.save_task('alice','personal',{**legacy,'base_revision':task['revision'],'completed':True})
        self.assertEqual(updated['description'],task['description']);self.assertEqual(updated['duration_minutes'],60);self.assertEqual(updated['goal_id'],goal['id'])
        cleared=self.planner.save_task('alice','personal',{**updated,'base_revision':updated['revision'],'description':'','duration_minutes':None,'goal_id':None})
        self.assertEqual(cleared['description'],'');self.assertIsNone(cleared['duration_minutes']);self.assertIsNone(cleared['goal_id'])

    def test_legacy_preferences_update_preserves_structured_goals(self):
        goal={'id':'g'*32,'title':'Keep this goal','priority':'high','due_date':None,'active':True}
        self.settings(goal_priorities=[goal]);state=self.state()
        legacy={key:value for key,value in state['preferences'].items() if key!='goal_priorities'}
        legacy['daily_minutes']=120
        self.planner.save_preferences('alice','personal',{'preferences':legacy,'base_version':state['calendar_version']})
        self.assertEqual(self.state()['preferences']['goal_priorities'],[goal])
        self.assertEqual(self.state()['preferences']['daily_minutes'],120)

    def test_goal_and_duration_boundaries_and_conflicting_dates(self):
        goal={'id':'g'*32,'title':'Reading','priority':'high','due_date':'2030-01-08','active':True}
        for value in [dict(goal,priority=[]),dict(goal,active='yes'),dict(goal,due_date='invalid'),dict(goal,title=' ')]:
            with self.subTest(value=value),self.assertRaises(WorkspaceError):self.settings(goal_priorities=[value])
        self.settings(goal_priorities=[goal])
        for data in [{'duration_minutes':True},{'duration_minutes':0},{'duration_minutes':481},{'description':[]},{'goal_id':'missing-goal-0000'}]:
            with self.subTest(data=data),self.assertRaises(WorkspaceError):self.task(**data)
        self.task(goal_id=goal['id'],start_date='2030-01-09')
        draft=self.generate()
        self.assertEqual(draft['changes'],[]);self.assertIn('start date is after',draft['unscheduled'][0]['reason'])

    def test_api_key_model_selection_and_ai_analysis_use_real_task_and_goal_context(self):
        from glyph_workspace_ai import WorkspaceAssistant
        goal={'id':'g'*32,'title':'Language practice','priority':'high','due_date':'2030-01-11','active':True}
        self.settings(goal_priorities=[goal]);task=self.task('Prepare lesson',description='Read two pages and write five sentences',goal_id=goal['id'])
        calls=[]
        def provider(key,method,path,body=None):
            calls.append((method,path,body))
            if path=='models':return {'data':[{'id':'fixture-model'}]}
            result={'tasks':[{'id':task['id'],'minutes':45,'rank':1,'reasons':['goal','description','deadline']}]}
            return {'status':'completed','output':[{'type':'message','content':[{'type':'output_text','text':json.dumps(result)}]}]}
        assistant=WorkspaceAssistant(self.work,provider=provider);self.service.assistant=assistant
        assistant.configure('alice','session',{'api_key':'fixture-key-only'})
        assistant.configure('alice','session',{'model':'fixture-model'})
        draft=self.generate(use_ai=True);event=draft['changes'][0]['event']
        self.assertEqual((event['end']-event['start'])/60,45);self.assertIn(task['id'],draft['analysis'])
        self.assertIn('Connected AI',draft['ai_status']);self.assertEqual(self.state()['events'],[])
        context=json.loads(calls[-1][2]['input']);self.assertEqual(context['tasks'][0]['description'],task['description']);self.assertEqual(context['tasks'][0]['goal']['title'],goal['title'])
        self.approve(draft);before=len(calls);self.generate(use_ai=True);self.assertEqual(len(calls),before)

    def test_user_duration_wins_over_ai_and_bad_reason_codes_fall_back(self):
        task=self.task(description='Task details',duration_minutes=45)
        result={'tasks':[{'id':task['id'],'minutes':10,'rank':1,'reasons':['description']}]}
        self.response['output'][0]['content'][0]['text']=json.dumps(result)
        draft=self.generate(use_ai=True);event=draft['changes'][0]['event']
        self.assertEqual((event['end']-event['start'])/60,45)
        result['tasks'][0]['reasons']=['goal'];self.response['output'][0]['content'][0]['text']=json.dumps(result)
        draft=self.generate(use_ai=True);self.assertIn('safe default',draft['ai_status']);self.assertEqual(self.state()['events'],[])
        self.response['output'][0]['content'][0]['text']='{"tasks":[]}'
        self.assertIn('safe default',self.generate(use_ai=True)['ai_status'])

    def test_saved_blocks_move_only_through_a_validated_draft_and_idempotent_approval(self):
        self.task(duration_minutes=30);draft=self.generate(view='day');self.approve(draft);before=self.state();event=before['events'][0]
        request={**self.options,'event_id':event['id'],'base_revision':before['revision'],'start':'2030-01-07T14:00','end':'2030-01-07T14:30'}
        moved=self.planner.move('alice','session','personal',request)
        self.assertEqual(moved['counts'],{'add':0,'move':1,'remove':0});self.assertEqual(self.state()['events'][0]['start'],event['start'])
        result=self.approve(moved);self.assertEqual(self.approve(moved),result)
        self.assertEqual(self.state()['events'][0]['start'],local_stamp(request['start'],'UTC'))
        with self.assertRaises(WorkspaceError):self.planner.move('alice','session','personal',request)
        fixed=self.fixed(start='2030-01-07T15:00',end='2030-01-07T16:00')['event'];request.update(base_revision=self.state()['revision'],event_id=fixed['id'])
        with self.assertRaises(WorkspaceError):self.planner.move('alice','session','personal',request)
        request.update(base_revision=self.state()['revision'],event_id=event['id'],start='2030-01-07T15:00',end='2030-01-07T15:30')
        with self.assertRaises(WorkspaceError):self.planner.move('alice','session','personal',request)



class PlannerHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_share import start_server, Client
        cls.temp = tempfile.TemporaryDirectory()
        cls.proc, cls.port = start_server(cls.temp.name)
        cls.client = Client(cls.port, 'plannerowner').signup()
        cls.csrf = cls.client.call('GET', '/api/workspaces')['csrf']
        import http.client
        connection = http.client.HTTPConnection('127.0.0.1', cls.port)
        connection.request('POST', '/api/workspaces', json.dumps({'title': 'HTTP planner'}),
                           {'Content-Type': 'application/json', 'Cookie': cls.client.cookie, 'X-Glyph-CSRF': cls.csrf})
        response = connection.getresponse()
        cls.workspace = json.loads(response.read())['id']
        connection.close()

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate();cls.proc.wait(timeout=5);cls.temp.cleanup()

    def test_auth_csrf_private_storage_and_safe_headers(self):
        import http.client
        for path, cookie, status in [('/api/planner?workspace='+self.workspace+'&date=2030-01-07&view=week', self.client.cookie, 200),
                                     ('/api/planner?workspace='+self.workspace+'&date=2030-01-07&view=week', '', 401),
                                     ('/users/plannerowner/.planner/calendar.sqlite3', self.client.cookie, 404)]:
            connection = http.client.HTTPConnection('127.0.0.1', self.port)
            connection.request('GET', path, headers={'Cookie': cookie})
            response = connection.getresponse();response.read()
            self.assertEqual(response.status, status)
            if status == 200:
                self.assertEqual(response.getheader('Cache-Control'), 'no-store')
            connection.close()
        status, _ = self.client.raw('POST', '/api/planner/generate', {'workspace': self.workspace, 'date': '2030-01-07', 'view': 'week'})
        self.assertEqual(status, 403)

    def test_personal_http_user_without_workspaces(self):
        from test_share import Client
        import http.client
        client = Client(self.port, 'personalonly').signup()
        session = client.call('GET', '/api/workspaces')
        self.assertEqual(session['workspaces'], [])
        def request(path, data=None):
            connection = http.client.HTTPConnection('127.0.0.1', self.port)
            connection.request('GET' if data is None else 'POST', path, json.dumps(data) if data is not None else None,
                               {'Content-Type':'application/json','Cookie':client.cookie,'X-Glyph-CSRF':session['csrf']})
            response = connection.getresponse();status=response.status;result=json.loads(response.read());connection.close()
            self.assertEqual(status,200,result)
            return result
        state = request('/api/planner?date=2030-01-07&view=week')
        self.assertEqual(state['workspace'], 'personal')
        self.assertEqual(state['tasks'], [])
        task = request('/api/planner/tasks', {'id':'a'*32,'base_revision':0,'title':'My private task'})
        draft = request('/api/planner/generate', {'date':'2030-01-07','view':'week'})
        self.assertEqual(draft['counts']['add'],1)
        self.assertEqual(draft['changes'][0]['event']['task_id'],task['id'])
        edited = request('/api/planner/draft', {'id':draft['id'],'revision':draft['revision'],'change_id':draft['changes'][0]['id'],'start':'2030-01-07T11:00','duration_minutes':45})
        self.assertTrue(edited['can_undo'])
        status,_=client.raw('POST','/api/planner/undo',{'id':edited['id'],'revision':edited['revision']})
        self.assertEqual(status,403)
        restored = request('/api/planner/undo', {'id':edited['id'],'revision':edited['revision']})
        self.assertEqual(restored['changes'],draft['changes'])
        saved = request('/api/planner/approve', {'id':restored['id'],'revision':restored['revision']})
        self.assertEqual(saved['counts']['add'],1)
        self.assertEqual(len(request('/api/planner?date=2030-01-07&view=week')['events']),1)
        self.assertEqual(client.call('GET','/api/workspaces')['workspaces'],[])
        status,_=client.raw('POST','/api/planner/tasks',{'id':'b'*32,'base_revision':0,'title':'No CSRF'})
        self.assertEqual(status,403)


if __name__ == '__main__':
    unittest.main()
