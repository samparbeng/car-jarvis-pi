"""Headlight readings must come from a verified decoder, never inferred values."""
import importlib.util
from pathlib import Path
import unittest
path=Path(__file__).resolve().parents[1]/'overlay/opt/car-jarvis/carjarvis/headlights.py'
spec=importlib.util.spec_from_file_location('headlights',path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class Tests(unittest.TestCase):
 def reading(self,**changes):return dict(on=True,verified=True,source='obd',timestamp=100,**changes)
 def test_unknown_is_off_not_false_telemetry(self):
  state=m.snapshot(None,True,101);self.assertIsNone(state['on']);self.assertFalse(state['verified'])
 def test_verified_true_and_false(self):
  self.assertIs(m.snapshot(self.reading(),True,101)['on'],True)
  r=self.reading();r['on']=False;self.assertIs(m.snapshot(r,True,101)['on'],False)
 def test_unverified_and_non_obd_rejected(self):
  for field,value in [('verified',False),('source','preview'),('on','true'),('on',1)]:
   r=self.reading();r[field]=value;self.assertIsNone(m.snapshot(r,True,101)['on'])
 def test_stale_and_disconnect_remove_on(self):
  self.assertIsNone(m.snapshot(self.reading(),True,106)['on']);self.assertIsNone(m.snapshot(self.reading(),False,101)['on'])
 def test_invalid_timestamp_and_future(self):
  for value in [None,True,'100',float('nan'),float('inf'),102]:
   r=self.reading();r['timestamp']=value;self.assertIsNone(m.snapshot(r,True,101)['on'])
 def test_snapshot_does_not_mutate_decoder_reading(self):
  r=self.reading();m.snapshot(r,False,101);self.assertIs(r['on'],True)
if __name__=='__main__':unittest.main(verbosity=2)
