import importlib.util,sys,types,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]/'overlay/opt/car-jarvis'
ID='a'*32;ARTIST='b'*32
class Jellyfin:
    url='http://localhost:8096';user='user';key='secret'
    def __init__(self):self.calls=[]
    def ready(self):return True
    def get(self,path,**params):
        self.calls.append((path,params));item={'Id':ID,'Name':'Song <one>','Type':'Audio','Artists':['Artist'],'RunTimeTicks':1250000000,'ImageTags':{'Primary':'tag'}}
        return item if path.endswith(ID) else {'Items':[item],'TotalRecordCount':81}
    def auth_header(self):return {'Authorization':'secret'}
pkg=types.ModuleType('carjarvis');pkg.__path__=[]
jf=types.ModuleType('carjarvis.jellyfin');jf.Jellyfin=Jellyfin
player=types.ModuleType('carjarvis.player');player.current_path=lambda:None;player.is_playing=lambda:True
sys.modules.update({'carjarvis':pkg,'carjarvis.jellyfin':jf,'carjarvis.player':player})
spec=importlib.util.spec_from_file_location('carjarvis.music_library',ROOT/'carjarvis/music_library.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class Tests(unittest.TestCase):
 def setUp(self):self.l=m.Library()
 def test_artists_and_artist_filter(self):
  self.l.browse({'kind':'artists'});self.assertEqual(self.l.jf.calls[-1][0],'/Artists')
  self.l.browse({'kind':'songs','artist':ARTIST});self.assertEqual(self.l.jf.calls[-1][1]['ArtistIds'],ARTIST)
 def test_album_order_and_pagination(self):
  result=self.l.browse({'kind':'songs','album':ID,'start':'40'});p=self.l.jf.calls[-1][1];self.assertEqual(p['ParentId'],ID);self.assertEqual(p['SortBy'],'ParentIndexNumber,IndexNumber,SortName');self.assertEqual(result['next'],41)
 def test_invalid_inputs(self):
  for q in [{'kind':'movie'},{'artist':'../bad'},{'album':'http://bad'},{'start':'invalid'}]:
   with self.assertRaises(ValueError):self.l.browse(q)
 def test_normalized_items_have_no_secrets(self):
  item=self.l.browse({'kind':'songs'})['items'][0];self.assertEqual(item['duration'],125);self.assertEqual(item['art'],'/api/music/art?id='+ID);self.assertNotIn('secret',str(item));self.assertNotIn('http:',str(item))
 def test_external_playback_does_not_fetch_metadata(self):
  with patch.object(player,'current_path',lambda:'https://youtube.com/Audio/'+ID+'/stream'):self.assertIsNone(self.l.now()['item'])
  self.assertEqual(self.l.jf.calls,[])
 def test_now_caches_metadata_and_strips_stream_key(self):
  with patch.object(player,'current_path',lambda:'http://localhost:8096/Audio/'+ID+'/stream?ApiKey=secret'):
   a=self.l.now();self.l.now()
  self.assertEqual(len(self.l.jf.calls),1);self.assertEqual(a['item']['artist'],'Artist');self.assertNotIn('secret',str(a))
 def test_not_ready_has_clear_message(self):
  self.l.jf.ready=lambda:False;result=self.l.browse({});self.assertFalse(result['ready']);self.assertTrue(result['message'])
if __name__=='__main__':unittest.main(verbosity=2)
