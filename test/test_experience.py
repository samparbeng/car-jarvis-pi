import importlib
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'overlay/opt/car-jarvis'))
STATE = tempfile.TemporaryDirectory()
os.environ.update(JARVIS_STATE=STATE.name, JARVIS_RUN=STATE.name, JARVIS_CONF=str(Path(STATE.name)/'none.conf'))
from carjarvis.history_store import Store
from carjarvis.history import Recorder
from carjarvis.release import Manager


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.store=Store(self.root)
    def tearDown(self):self.temp.cleanup()

    def test_only_fresh_running_engine_samples(self):
        recorder=Recorder(self.store);t=time.time()
        car={'status':'connected','age_s':0,'data':{'rpm':800,'speed_kmh':0,'battery_v':14.1}}
        self.assertTrue(recorder.process(car,{},t));self.assertTrue(recorder.process(car,{},t+2))
        self.assertEqual(self.store.overview()['sample_count'],1)
        car['age_s']=6;self.assertFalse(recorder.process(car,{},t+11))
        car['age_s']=0;car['data']['rpm']=0;self.assertFalse(recorder.process(car,{},t+12))
        car['data']['rpm']=800;car['status']='not connected';self.assertFalse(recorder.process(car,{},t+13))

    def test_pause_missing_numbers_and_gps_freshness(self):
        t=time.time();self.store.sample({'rpm':float('nan'),'battery_v':14},{'lat':40,'lon':-75,'time':t-30},t)
        point=self.store.overview()['points'][0]
        self.assertIsNone(point['rpm']);self.assertIsNone(point['lat']);self.assertEqual(point['battery_v'],14)
        (self.root/'dash.json').write_text('{"history":"off"}')
        self.assertFalse(self.store.sample({'rpm':1000}));self.assertFalse(self.store.event('test','disabled'))
        self.assertEqual(self.store.overview()['sample_count'],1)

    def test_bounded_downsampling_and_retention(self):
        t=time.time()
        with self.store.connect() as con:
            con.executemany('INSERT INTO samples(time,rpm) VALUES(?,?)',[(t-1000+i,800+i) for i in range(1001)])
            con.execute('INSERT INTO samples(time,rpm) VALUES(?,?)',(t-91*86400,900))
        self.store.prune(t)
        data=self.store.overview();self.assertEqual(data['sample_count'],1001);self.assertEqual(len(data['points']),600)
        self.assertEqual(data['points'][0]['rpm'],800);self.assertEqual(data['points'][-1]['rpm'],1800)

    def test_warning_deduplication(self):
        t=time.time();r=Recorder(self.store)
        car={'status':'connected','age_s':0,'data':{'rpm':900,'coolant_c':112,'battery_v':11.9}}
        r.process(car,{},t);r.process(car,{},t+30)
        self.assertEqual(len(self.store.overview()['events']),2)

    def test_existing_trip_read_and_missing_id(self):
        with sqlite3.connect(self.root/'trips.db') as con:
            con.execute('CREATE TABLE trips(id INTEGER PRIMARY KEY,start REAL,end REAL,distance_km REAL,fuel_l REAL,max_coolant_c REAL,max_rpm INTEGER,max_speed_kmh INTEGER)')
            con.execute('INSERT INTO trips VALUES(1,?,?,?,?,?,?,?)',(time.time()-100,time.time(),1.5,.15,90,2200,60))
        con.close()
        self.assertEqual(self.store.overview(1)['trip']['distance_km'],1.5)
        with self.assertRaises(KeyError):self.store.overview(2)

    def test_service_backfill_and_unique_event(self):
        stamp=time.time()-50
        with sqlite3.connect(self.root/'memory.db') as con:
            con.execute('CREATE TABLE kv(key TEXT PRIMARY KEY,value TEXT)')
            con.execute('INSERT INTO kv VALUES(?,?)',('service',json.dumps({'done':{'oil':{'time':stamp,'km':12345}}})))
        con.close()
        self.store.service_events();self.store.service_events()
        events=self.store.overview()['events'];self.assertEqual(len(events),1);self.assertEqual(events[0]['time'],stamp)

    def test_arrival_capture_is_quiet_and_optional(self):
        from carjarvis import nav
        old_speak=nav.speak;nav.speak=lambda *a,**k:None
        try:
            nav.Trip.begin({'shape':[(40,-75),(40.001,-75)],'steps':[{'at':0,'text':'Start'},{'at':1,'text':'Arrive'}]}, {'name':'Test destination','lat':40.001,'lon':-75})
            nav.Trip.on_fix({'lat':40.001,'lon':-75,'speed':0,'time':time.time()})
            result=Store(STATE.name).overview();self.assertEqual(result['arrival']['title'],'Test destination')
            self.assertIsNone(nav.Trip.route)
        finally:nav.speak=old_speak


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.app=self.root/'app';self.source=self.root/'source';self.backups=self.root/'backups';self.state=self.root/'state';self.state.mkdir()
        for root,version in [(self.app,'old'),(self.source,'new')]:
            (root/'carjarvis').mkdir(parents=True);(root/'web').mkdir();(root/'VERSION').write_text(version);(root/'BUILD').write_text('modified=yes')
            (root/'carjarvis/web.py').write_text('VERSION='+repr(version));(root/'web/dash.html').write_text(version)
        (self.app/'models').mkdir();(self.app/'models/keep').write_text('model')
        (self.app/'venv').mkdir();(self.app/'venv/keep').write_text('environment')
        self.config=self.root/'config';self.config.write_text('MIC_DEVICE=USB PnP Sound Device')
        (self.state/'dash.json').write_text('{"theme":"glass"}')
        self.calls=[]
        self.manager=Manager(self.app,self.backups,self.state,self.config,control=lambda a,u:self.calls.append((a,u)),health=lambda u:True)
    def tearDown(self):self.temp.cleanup()

    def test_success_and_manual_rollback_preserve_settings_models(self):
        result=self.manager.install(self.source)
        self.assertTrue(result['backup']);self.assertEqual((self.app/'VERSION').read_text(),'new')
        self.config.write_text('MIC_DEVICE=changed-after-update')
        self.manager.rollback(health_seconds=0)
        self.assertEqual((self.app/'VERSION').read_text(),'old')
        self.assertEqual(self.config.read_text(),'MIC_DEVICE=changed-after-update')
        self.assertEqual((self.app/'models/keep').read_text(),'model')
        self.assertEqual((self.app/'venv/keep').read_text(),'environment')
        self.assertEqual((self.state/'dash.json').read_text(),'{"theme":"glass"}')

    def test_failed_health_restores_previous_code(self):
        states=iter([False,True]);self.manager.health=lambda u:next(states)
        with self.assertRaisesRegex(RuntimeError,'previous code restored'):self.manager.install(self.source,health_seconds=0)
        self.assertEqual((self.app/'VERSION').read_text(),'old')
        self.assertEqual(self.calls[0][0],'stop');self.assertEqual(self.calls[-1][0],'start')

    def test_invalid_source_does_not_touch_running_release(self):
        (self.source/'carjarvis/web.py').write_text('invalid syntax @@@')
        with self.assertRaises(SyntaxError):self.manager.install(self.source)
        self.assertEqual(self.calls,[]);self.assertFalse(self.backups.exists())

    def test_snapshot_sqlite_is_consistent(self):
        with sqlite3.connect(self.state/'test.db') as con:
            con.execute('CREATE TABLE sample(value TEXT)');con.execute('INSERT INTO sample VALUES("kept")')
        con.close()
        backup=self.manager.snapshot()
        with sqlite3.connect(backup/'recovery-data/test.db') as con:self.assertEqual(con.execute('SELECT value FROM sample').fetchone()[0],'kept')
        con.close()

    def test_second_rollback_does_not_restore_broken_code(self):
        self.manager.install(self.source)
        self.manager.rollback(health_seconds=0)
        self.assertEqual((self.app/'VERSION').read_text(),'old')
        self.manager.rollback(health_seconds=0)
        self.assertEqual((self.app/'VERSION').read_text(),'old')

    def test_any_python_change_restarts_every_service(self):
        from carjarvis.release import SERVICES, affected
        self.assertEqual(affected(['carjarvis/music_library.py']),sorted(SERVICES))
        self.assertEqual(affected(['carjarvis/headlights.py']),sorted(SERVICES))
        self.assertEqual(affected(['web/dash.html']),['jarvis-web'])

    def test_health_must_hold_after_settling(self):
        states=iter([True,False,True,True]);self.manager.health=lambda u:next(states);self.manager.settle=0.01
        with self.assertRaisesRegex(RuntimeError,'previous code restored'):self.manager.install(self.source,health_seconds=0)
        self.assertEqual((self.app/'VERSION').read_text(),'old')

    def test_no_changes_no_restart(self):
        self.manager.install(self.app);self.assertEqual(self.calls,[])

    def test_symlink_is_rejected(self):
        try:(self.source/'web/link').symlink_to(self.config)
        except OSError:self.skipTest('OS does not allow unprivileged symlink creation')
        with self.assertRaises(ValueError):self.manager.validate(self.source)


if __name__=='__main__':unittest.main(verbosity=2)
