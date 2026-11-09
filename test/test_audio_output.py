import asyncio
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import numpy

ROOT=Path(__file__).resolve().parents[1]/'overlay/opt/car-jarvis'
from dbus_fast import Variant, DBusError

def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path);mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod);return mod

bt=load('bluetooth_audio',ROOT/'carjarvis/bluetooth_audio.py')

class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.mac='AA:BB:CC:DD:EE:FF'
        self.snapshot={'available':True,'devices':[{'mac':self.mac,'name':'Mazda','connected':True,'paired':True,'audio':True}]}
    def test_connected_does_not_mean_selected_output(self):
        result=bt.identity(self.snapshot,self.mac,'plughw:CARD=X,DEV=0')
        self.assertTrue(result['connected']);self.assertIsNone(result['active'])
    def test_active_output_uses_exact_address(self):
        result=bt.identity(self.snapshot,self.mac,'bluealsa:DEV='+self.mac+',PROFILE=a2dp')
        self.assertEqual(result['active']['name'],'Mazda');self.assertTrue(result['devices'][0]['active_output'])
        self.assertIsNone(bt.identity(self.snapshot,self.mac,'bluealsa:DEV=00:11:22:33:44:55,PROFILE=a2dp')['active'])
    def test_lost_link_clears_active_badge(self):
        self.snapshot['devices'][0]['connected']=False
        result=bt.identity(self.snapshot,self.mac,'bluealsa:DEV='+self.mac+',PROFILE=a2dp')
        self.assertFalse(result['connected']);self.assertIsNone(result['active'])
    def test_unavailable_snapshot_never_invents_connection(self):
        result=bt.identity({'available':False,'devices':[]},self.mac,'jarvis_bt')
        self.assertFalse(result['available']);self.assertFalse(result['connected']);self.assertIsNone(result['active'])

class OutputTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.settings={'AUDIO_OUTPUT':'usb','USB_SPEAKER':'X','VOLUME':'40','BT_DEVICE':''}
        common=types.ModuleType('carjarvis.common');common.STATE_DIR=self.temp.name
        class Api:
            def get(self,p):return lambda f:f
            post=get
        common.Api=Api;common.setting=lambda k:self.settings.get(k,'')
        common.read_json=lambda p,d=None:json.loads(Path(p).read_text()) if Path(p).exists() else d
        common.write_json_atomic=lambda p,d:Path(p).write_text(json.dumps(d))
        common.get_logger=lambda name:types.SimpleNamespace(warning=lambda *a:None)
        pkg=types.ModuleType('carjarvis');pkg.__path__=[]
        self.modules=patch.dict(sys.modules,{'carjarvis':pkg,'carjarvis.common':common});self.modules.start();self.addCleanup(self.modules.stop)
        self.out=load('carjarvis.output',ROOT/'carjarvis/output.py')
        self.out.usb_cards=lambda _: [(2,'X','Razer speaker'),(3,'USB','USB PnP headset')]
        self.out.mic_card=lambda:'USB'
        self.out.bt_connected=lambda mac='':False
    def request(self,**body):return types.SimpleNamespace(body=body)
    def test_existing_output_and_volume_preserved(self):
        self.assertEqual(self.out.choose_target()[0],'plughw:CARD=X,DEV=0')
        self.assertEqual(self.out.state(None)['volume'],40)
    def test_selection_persists_and_does_not_change_mic_or_volume(self):
        result=self.out.select_output(self.request(mode='usb',usb_card='USB'))
        self.assertTrue(result['ok']);self.assertEqual(self.out.choose_target()[0],'plughw:CARD=USB,DEV=0')
        self.out.S=self.out.State();self.assertEqual(self.out.S.selection['usb_card'],'USB')
        self.assertEqual(self.settings['USB_SPEAKER'],'X');self.assertEqual(self.out.S.volume,40)
    def test_reject_arbitrary_alsa_and_missing_card(self):
        self.assertEqual(self.out.select_output(self.request(mode='alsa:malicious'))[0],400)
        self.assertEqual(self.out.select_output(self.request(mode='usb',usb_card='missing'))[0],400)
    def test_explicit_bluetooth_waits_auto_falls_back(self):
        self.out.S.selection={'mode':'bluetooth'};self.assertIsNone(self.out.choose_target()[0])
        self.out.S.selection={'mode':'auto'};self.assertIn('CARD=X',self.out.choose_target()[0])
    def test_selected_unplugged_speaker_is_not_silently_changed(self):
        self.out.S.selection={'mode':'usb','usb_card':'missing'};self.assertIsNone(self.out.choose_target()[0])
    def test_automatic_falls_back_when_preferred_speaker_is_swapped(self):
        self.out.usb_cards=lambda _: [(2,'NEW','New USB speaker')]
        self.out.bt_connected=lambda mac='': False
        self.out.S.selection={'mode':'auto','usb_card':'missing'}
        self.assertEqual(self.out.choose_target()[0],'plughw:CARD=NEW,DEV=0')
    def test_selected_car_mac_routes_to_that_device(self):
        Path(self.temp.name,'bt_device').write_text('AA:BB:CC:DD:EE:FF\n')
        self.out.S.selection={'mode':'bluetooth'};self.out.bt_connected=lambda mac:mac=='AA:BB:CC:DD:EE:FF'
        self.assertEqual(self.out.choose_target()[0],'bluealsa:DEV=AA:BB:CC:DD:EE:FF,PROFILE=a2dp')

class BluetoothTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.saved=[];self.p=bt.Pairing(self.saved.append);self.p.job.update(id='test',status='pairing')
        self.mac='AA:BB:CC:DD:EE:FF';self.path='/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF'
        self.paired=False;self.kind='confirm';self.accept=True;self.fail=False;self.pair_calls=0;self.profile=None;self.trusted=False;self.disconnected=False
        outer=self
        class Bus:
            def __init__(self,**kw):pass
            async def connect(self):return self
            async def introspect(self,*args):return None
            def get_proxy_object(self,service,path,node):return types.SimpleNamespace(get_interface=lambda name:outer.interface(path,name))
            def export(self,path,agent):outer.agent=agent
            def disconnect(self):outer.disconnected=True
        aio=types.ModuleType('dbus_fast.aio');aio.MessageBus=Bus
        self.buspatch=patch.dict(sys.modules,{'dbus_fast.aio':aio});self.buspatch.start();self.addCleanup(self.buspatch.stop)
    def values(self):return {'Address':Variant('s',self.mac),'Alias':Variant('s','Mazda'),'UUIDs':Variant('as',[bt.AUDIO_SINK]),'Paired':Variant('b',self.paired)}
    def interface(self,path,name):
        if name=='org.freedesktop.DBus.ObjectManager':return types.SimpleNamespace(call_get_managed_objects=self.objects)
        if name=='org.freedesktop.DBus.Properties':return types.SimpleNamespace(call_set=self.setprop,call_get_all=self.getall)
        if name=='org.bluez.Adapter1':return types.SimpleNamespace(call_start_discovery=self.noop,call_stop_discovery=self.noop)
        if name=='org.bluez.AgentManager1':return types.SimpleNamespace(call_register_agent=self.register,call_unregister_agent=self.noop)
        if name=='org.bluez.Device1':return types.SimpleNamespace(call_pair=self.pair,call_cancel_pairing=self.noop,call_connect_profile=self.connect)
        raise AssertionError(name)
    async def noop(self,*args):pass
    async def objects(self):return {'/org/bluez/hci0':{'org.bluez.Adapter1':{}},self.path:{'org.bluez.Device1':self.values()}}
    async def setprop(self,interface,key,value):
        if key=='Trusted':self.trusted=value.value
    async def getall(self,*args):return self.values()
    async def register(self,path,capability):
        self.assertEqual(capability,'KeyboardDisplay')
        # Real dbus-fast validates exported signatures and async methods.
        self.assertEqual(self.agent.RequestConfirmation.__dict__['__DBUS_METHOD'].in_signature,'ou')
    async def pair(self):
        self.pair_calls+=1
        method={'confirm':'RequestConfirmation','pin':'RequestPinCode','passkey':'RequestPasskey'}[self.kind]
        fn=getattr(self.agent,method).__dict__['__DBUS_METHOD'].fn
        async def answer():
            while self.p.state()['status']!='confirm':await asyncio.sleep(.001)
            if self.kind=='confirm':self.assertEqual(self.p.state()['prompt']['code'],'001234')
            self.p.answer('test',self.accept,'1234')
        task=asyncio.create_task(answer())
        try:
            result=await fn(self.agent,self.path,*([1234] if self.kind=='confirm' else []))
            if self.kind=='pin':self.assertEqual(result,'1234')
            if self.kind=='passkey':self.assertEqual(result,1234)
        finally:await task
    async def connect(self,profile):
        self.profile=profile
        if self.fail:raise DBusError('org.bluez.Error.Failed','Car refused audio')
    async def test_numeric_confirmation_and_audio_only(self):
        await self.p._run('connect',self.mac)
        self.assertEqual(self.saved,[self.mac]);self.assertEqual(self.profile,bt.AUDIO_SINK);self.assertTrue(self.trusted);self.assertTrue(self.disconnected)
    async def test_pin_and_passkey(self):
        for kind in ['pin','passkey']:
            self.kind=kind;await self.p._run('connect',self.mac)
    async def test_existing_bond_is_not_repaired(self):
        self.paired=True;await self.p._run('connect',self.mac);self.assertEqual(self.pair_calls,0)
    async def test_reject_and_failure_do_not_replace_saved_car(self):
        self.accept=False
        with self.assertRaises(DBusError):await self.p._run('connect',self.mac)
        self.assertEqual(self.saved,[]);self.assertFalse(self.trusted)
        self.accept=True;self.fail=True
        with self.assertRaises(DBusError):await self.p._run('connect',self.mac)
        self.assertEqual(self.saved,[])
    async def test_bad_address_busy_and_expired_prompt(self):
        with self.assertRaises(ValueError):self.p.start('connect','bad;command')
        with self.assertRaises(RuntimeError):self.p.start('scan')
        with self.assertRaises(ValueError):self.p.answer('old',True)
    async def test_scan_excludes_known_obd_device(self):
        original=self.objects
        async def devices():
            result=await original()
            result['/org/bluez/hci0/dev_00_11_22_33_44_55']={'org.bluez.Device1':{'Address':Variant('s','00:11:22:33:44:55'),'Alias':Variant('s','Vgate iCar Pro'),'UUIDs':Variant('as',['0000fff0-0000-1000-8000-00805f9b34fb'])}}
            return result
        self.objects=devices
        async def skip_wait(seconds):pass
        with patch.object(bt.asyncio,'sleep',skip_wait):await self.p._run('scan','')
        self.assertEqual([d['name'] for d in self.p.state()['devices']],['Mazda'])
        self.assertEqual(self.saved,[])
    async def test_agent_rejects_other_device_and_non_audio_service(self):
        self.paired=True;await self.p._run('connect',self.mac)
        fn=self.agent.AuthorizeService.__dict__['__DBUS_METHOD'].fn
        with self.assertRaises(DBusError):fn(self.agent,'/another/device',bt.AUDIO_SINK)
        with self.assertRaises(DBusError):fn(self.agent,self.path,'0000111e-0000-1000-8000-00805f9b34fb')

if __name__=='__main__':unittest.main(verbosity=2)
