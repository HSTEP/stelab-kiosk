import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
from tempfile import TemporaryDirectory
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"stelab-kiosk"))
from agy_status import read_status, write_status
import ai_agents_monitor as monitor

class StatusTest(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/'state'
        self.row=dict(id='one',title='test',detail='ok',status='waiting',raw_status='WAITING',
                      updated_at='2026',age_sec=1,token='omit')
        self.limits=dict(gemini_5h=dict(remaining_percent=17,resets_at='15:00',extra='omit'))
    def test_roundtrip(self):
        write_status(self.path,[self.row],self.limits)
        items,q,ok=read_status(self.path)
        self.assertTrue(ok)
        self.assertEqual(items[0]['status'],'waiting')
        self.assertEqual(q['gemini_5h']['remaining_percent'],17)
        self.assertNotIn('omit',str((items,q)))
    def test_stale(self):
        with patch('time.time',return_value=time.time()-70):
            write_status(self.path,[self.row],{})
        self.assertFalse(read_status(self.path)[2])
    def test_missing_corrupt_link(self):
        self.assertFalse(read_status(self.path)[2])
        self.path.write_text('{')
        self.assertFalse(read_status(self.path)[2])
        path=self.path.with_name('link')
        path.symlink_to(self.path)
        self.assertFalse(read_status(path)[2])
    def test_publish(self):
        with patch.dict(os.environ,STELAB_AGY_STATUS=str(self.path)), patch.object(monitor,'TOKEN_FILE',MagicMock()), patch.object(monitor.urllib.request,'urlopen'), patch.object(monitor,'read_antigravity',side_effect=AssertionError), patch.object(monitor,'read_agy_limits',side_effect=AssertionError), patch.object(monitor,'read_codex',return_value=[]), patch.object(monitor,'read_codex_limits',return_value={}), patch.object(monitor,'read_handoff',return_value=dict(tasks=[],locks=[],questions=[])):
            self.assertEqual(monitor.publish_once()['attributes']['antigravity_state'],'unavailable')
            write_status(self.path,[self.row],self.limits)
            self.assertEqual(monitor.publish_once()['attributes']['antigravity_state'],'waiting')
    def test_guest_opt_in(self):
        import json
        root = Path(__file__).resolve().parents[1] / "stelab-kiosk"
        config = json.loads((root / "config.yaml").read_text())
        self.assertFalse(config["options"]["agy_guest"])
        self.assertNotIn("/dev/kvm", config["devices"])
        self.assertNotIn("virtualization_device", config["options"])
        self.assertEqual(config["schema"]["virtualization_device"], "device(subsystem=misc)?")
    def test_default_native(self):
        with patch.dict(os.environ,STELAB_AGY_STATUS=""), patch.object(monitor,'TOKEN_FILE',MagicMock()), patch.object(monitor.urllib.request,'urlopen'), patch.object(monitor,'read_antigravity',return_value=[self.row | dict(agent='Antigravity')]) as native, patch.object(monitor,'read_agy_limits',return_value=self.limits), patch.object(monitor,'read_codex',return_value=[]), patch.object(monitor,'read_codex_limits',return_value={}), patch.object(monitor,'read_handoff',return_value=dict(tasks=[],locks=[],questions=[])):
            self.assertEqual(monitor.publish_once()['attributes']['antigravity_state'],'waiting')
            native.assert_called_once()
