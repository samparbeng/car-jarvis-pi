"""API tests with isolated state and stubbed service calls. No live ports or hardware."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'overlay/opt/car-jarvis'))
TEMP=tempfile.TemporaryDirectory()
os.environ.update(JARVIS_STATE=TEMP.name,JARVIS_RUN=TEMP.name,JARVIS_CONF=str(Path(TEMP.name)/'none.conf'))
from carjarvis import web


class Request:
    def __init__(self,body=None,query=None):self.body=body or {};self.query=query or {};self.headers={}


class ApiTests(unittest.TestCase):
    def test_new_preferences_roundtrip(self):
        values={'layout':'drive','appearance':'auto','homeFocus':'music','density':'compact','history':'off'}
        self.assertEqual(web.set_prefs(Request(values)),values)
        saved=web.get_prefs(Request())
        for k,v in values.items():self.assertEqual(saved[k],v)
        self.assertEqual(web.set_prefs(Request({'layout':'madeup'}))[0],400)

    def test_history_inputs_and_empty_state(self):
        self.assertEqual(web.vehicle_history(Request(query={'trip':'bad'}))[0],400)
        self.assertEqual(web.vehicle_history(Request(query={'trip':'-1'}))[0],400)
        self.assertEqual(web.vehicle_history(Request(query={'trip':'999'}))[0],404)
        data=web.vehicle_history(Request());self.assertEqual(data['trips'],[]);self.assertEqual(data['points'],[])
        self.assertEqual(data['engine']['redline_rpm'],6500)

    def test_user_requested_fault_scan_recording(self):
        web.set_prefs(Request({'history':'on'}))
        saved=web.try_json;web.try_json=lambda *a,**k:{'codes':[{'code':'P0123','description':'Test fixture'}]}
        try:
            web.car_dtc(Request());data=web.vehicle_history(Request())
            self.assertEqual(data['events'][0]['kind'],'codes')
        finally:web.try_json=saved


if __name__=='__main__':unittest.main(verbosity=2)
