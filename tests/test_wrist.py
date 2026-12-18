from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from bandlight import events
from bandlight import xiaomi_pb2 as pb
from bandlight.wrist import Wrist, notification

class WristTests(unittest.TestCase):
    def test_hooks_send_fixed_summary_once_and_count_other_sessions(self):
        with TemporaryDirectory() as root, patch.object(events, 'RUNTIME', Path(root)):
            base = {'session_id':'adee312e-366d-4911-b557-80d7a3a6a58f',
                    'turn_id':'turn-a', 'cwd':'C:/work/LabProject'}
            events.handle_hook(dict(base, hook_event_name='UserPromptSubmit'))
            events.report('other-session', 'working')
            done = dict(base, hook_event_name='Stop',
                        last_assistant_message='测试通过。令牌 TOP_SECRET 不应输出。')
            events.handle_hook(done)
            events.handle_hook(done)
            state, counts = events.aggregate(events.sessions())
            self.assertEqual((state,counts['working'],counts['idle']), ('working',1,1))
            item = events.pending_alert()
            self.assertEqual(item['kind'],'complete')
            command = notification(item).notification.notification2.notification3
            self.assertEqual(command.body,'LabProject · 测试通过')
            self.assertNotIn('TOP_SECRET', str(command))
            events.alert_sent(item['event_key'])
            self.assertIsNone(events.pending_alert())

    def test_approval_input_and_failure_have_distinct_results(self):
        with TemporaryDirectory() as root, patch.object(events,'RUNTIME',Path(root)):
            base={'session_id':'session','turn_id':'turn','cwd':'C:/work/Test'}
            events.handle_hook(dict(base, hook_event_name='PermissionRequest'))
            self.assertEqual(events.pending_alert()['kind'],'approval')
            events.alert_sent(events.pending_alert()['event_key'])
            events.handle_hook(dict(base, hook_event_name='PreToolUse',tool_name='request_user_input'))
            self.assertEqual(events.pending_alert()['kind'],'input')
            events.alert_sent(events.pending_alert()['event_key'])
            events.handle_hook(dict(base, hook_event_name='Stop',last_assistant_message='构建失败'))
            self.assertEqual(events.pending_alert()['detail'],'构建失败')
            self.assertEqual(events.aggregate(events.sessions())[1]['failed'],1)
            self.assertEqual(events.desired(),'attention')

    def test_model_error_is_cancelled_by_retry(self):
        with TemporaryDirectory() as root, patch.object(events,'RUNTIME',Path(root)):
            base = {'session_id':'s','turn_id':'t'}
            with patch('bandlight.events.time.time',return_value=100):
                events.handle_hook(dict(base,hook_event_name='PostModelRequest',status='failed'))
                self.assertIsNone(events.pending_alert())
            with patch('bandlight.events.time.time',return_value=110):
                events.handle_hook(dict(base,hook_event_name='PreModelRequest'))
            with patch('bandlight.events.time.time',return_value=150):
                self.assertIsNone(events.pending_alert())

    def test_music_controls_select_pause_and_open(self):
        opened = []
        wrist = Wrist(opener=opened.append)
        sessions = [{'thread_id':'a','state':'attention','project':'One'},
                    {'thread_id':'b','state':'working','project':'Two'}]
        def press(key):
            command = pb.Command(type=18,subtype=2)
            command.music.mediaKey.key = key
            self.assertTrue(wrist.handle(command,sessions))
        press(4)
        self.assertEqual(wrist.current(sessions)['thread_id'],'b')
        press(1)
        self.assertTrue(wrist.muted)
        press(0)
        self.assertFalse(wrist.muted)
        self.assertEqual(opened,['b'])
        self.assertIn('Two',wrist.music_state(sessions).music.musicInfo.track)

if __name__=='__main__':
    unittest.main()
