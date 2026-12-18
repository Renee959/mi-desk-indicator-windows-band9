import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from bandlight import events

class EventTests(unittest.TestCase):
    def test_multi_session_priority_and_clear(self):
        with TemporaryDirectory() as root, patch.object(events,'RUNTIME',Path(root)):
            self.assertIsNone(events.desired())
            events.report('a','idle')
            events.report('b','working')
            self.assertEqual(events.desired(),'working')
            events.report('c','attention')
            self.assertEqual(events.desired(),'attention')
            events.report('c','clear')
            self.assertEqual(events.desired(),'working')
    def test_expiry_does_not_claim_idle(self):
        with TemporaryDirectory() as root, patch.object(events,'RUNTIME',Path(root)):
            with patch('bandlight.events.time.time',return_value=0):
                events.report('a','working')
            with patch('bandlight.events.time.time',return_value=3601):
                self.assertIsNone(events.desired())
    def test_hooks_observe_without_approving(self):
        values=events.hook_config()
        self.assertIn('PermissionRequest',values['hooks'])
        self.assertNotIn('permissionDecision',json.dumps(values))

if __name__=='__main__':
    unittest.main()
