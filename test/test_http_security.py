"""Regression tests for the public dashboard HTTP boundary. No Pi hardware needed."""
import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
import os
import concurrent.futures
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'overlay/opt/car-jarvis'))
from carjarvis import common, security, jellyfin, player

class HttpTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  api=common.Api()
  api.get('/api/test')(lambda req:{'ok':True})
  api.post('/api/test')(lambda req:req.body)
  def boom(req):raise RuntimeError('test-secret-never-returned')
  api.get('/api/boom')(boom)
  def asset(req,rest):
   req.send_response(200);req.send_header('Content-Type','text/plain');req.end_headers();req.wfile.write(b'asset')
  api.files('/vendor/')(asset)
  cls.hosts=patch.object(security,'allowed_hosts',lambda:{'127.0.0.1','localhost','::1','car-jarvis.local'});cls.hosts.start()
  cls.server=api.make_server(0,before=security.request_allowed,strict=True)
  cls.port=cls.server.server_address[1];cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
 @classmethod
 def tearDownClass(cls):cls.server.shutdown();cls.server.server_close();cls.hosts.stop()
 def request(self,method='GET',path='/api/test',body=None,headers=None):
  c=http.client.HTTPConnection('127.0.0.1',self.port,timeout=3)
  try:
   c.request(method,path,body=body,headers=headers or {});r=c.getresponse();return r.status,dict(r.headers),r.read()
  finally:c.close()
 def test_normal_get_and_same_origin_post(self):
  self.assertEqual(self.request()[0],200)
  code,_,body=self.request('POST',body=b'{"ok":true}',headers={'Content-Type':'application/json','Origin':f'http://127.0.0.1:{self.port}'})
  self.assertEqual(code,200);self.assertEqual(json.loads(body),{'ok':True})
 def test_cli_json_without_origin_is_supported(self):
  self.assertEqual(self.request('POST',body=b'{}',headers={'Content-Type':'application/json'})[0],200)
 def test_cross_origin_and_opaque_origins_are_blocked(self):
  for origin in ['https://evil.example','http://127.0.0.1:1','null','http://user@localhost']:
   self.assertEqual(self.request('POST',body=b'{}',headers={'Content-Type':'application/json','Origin':origin})[0],403)
 def test_cross_site_reads_are_blocked(self):
  self.assertEqual(self.request(headers={'Sec-Fetch-Site':'cross-site'})[0],403)
 def test_rebinding_host_is_blocked(self):
  self.assertEqual(self.request(headers={'Host':'attacker.example'})[0],421)
 def test_browser_navigation_to_dashboard_is_not_blocked(self):
  self.assertEqual(self.request(path='/vendor/test',headers={'Sec-Fetch-Site':'cross-site'})[0],200)
 def test_simple_post_content_types_are_blocked(self):
  for kind in ['text/plain','application/x-www-form-urlencoded','multipart/form-data']:
   self.assertEqual(self.request('POST',body=b'{}',headers={'Content-Type':kind})[0],415)
 def test_json_must_be_valid_object(self):
  for body in [b'[]',b'null',b'1',b'"text"',b'{invalid}',b'\xff',b'{"x":NaN}',b'{"x":Infinity}',b'{"x":1,"x":2}']:
   self.assertEqual(self.request('POST',body=body,headers={'Content-Type':'application/json'})[0],400)
 def test_body_length_limits_and_bad_framing(self):
  self.assertEqual(self.request('POST',body=b'',headers={'Content-Length':'65537','Content-Type':'application/json'})[0],413)
  for length in ['-1','bad','+2']:
   self.assertEqual(self.request('POST',body=b'',headers={'Content-Length':length})[0],400)
  self.assertEqual(self.request('POST',body=b'',headers={'Transfer-Encoding':'chunked'})[0],400)
 def test_duplicate_lengths_and_host_are_rejected(self):
  for name,value in [('Content-Length','0'),('Host',f'127.0.0.1:{self.port}')]:
   c=http.client.HTTPConnection('127.0.0.1',self.port,timeout=3)
   try:
    c.putrequest('POST','/api/test',skip_host=True);c.putheader('Host',f'127.0.0.1:{self.port}');c.putheader(name,value);c.putheader(name,value);c.endheaders();self.assertEqual(c.getresponse().status,400)
   finally:c.close()
 def test_security_headers_and_no_runtime_banner(self):
  for path in ['/api/test','/vendor/test']:
   code,headers,_=self.request(path=path);self.assertEqual(code,200)
   for key,value in security.HEADERS.items():self.assertEqual(headers.get(key),value)
   self.assertEqual(headers['Server'],'CarJarvis');self.assertNotIn('Python',headers['Server'])
 def test_unhandled_errors_do_not_leak_details(self):
  with patch.object(common.logging,'getLogger'):
   code,_,body=self.request(path='/api/boom')
  self.assertEqual(code,500);self.assertNotIn(b'test-secret',body)
 def test_concurrent_connections_are_bounded(self):
  self.assertTrue(hasattr(self.server,'slots'))
  for _ in range(100):
   if self.server.slots._value==32:break
   time.sleep(.01)
  acquired=0
  try:
   while self.server.slots.acquire(blocking=False):acquired+=1
   self.assertEqual(acquired,32)
   with self.assertRaises((http.client.RemoteDisconnected,ConnectionError)):
    self.request()
  finally:
   for _ in range(acquired):self.server.slots.release()

class CredentialTests(unittest.TestCase):
 @unittest.skipUnless(os.name=='posix','Concurrent atomic replacement is validated on Linux')
 def test_atomic_json_writes_are_private_and_concurrent(self):
  with tempfile.TemporaryDirectory() as temp:
   target=Path(temp,'state.json')
   with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    list(pool.map(lambda n:common.write_json_atomic(str(target),{'n':n}),range(40)))
   self.assertIn(json.loads(target.read_text())['n'],range(40));self.assertEqual(list(Path(temp).glob('*.tmp')),[])
   if os.name=='posix':self.assertEqual(target.stat().st_mode&0o777,0o600)
 def test_atomic_json_failure_cleans_private_temporary_file(self):
  with tempfile.TemporaryDirectory() as temp,patch.object(common.json,'dump',side_effect=ValueError('fixture')):
   with self.assertRaises(ValueError):common.write_json_atomic(str(Path(temp,'state.json')),object())
   self.assertEqual(list(Path(temp).iterdir()),[])
 def test_jellyfin_stream_url_does_not_contain_api_key(self):
  j=jellyfin.Jellyfin();j.url='http://localhost:8096';j.key='fixture-secret'
  url=j.stream_url('a'*32);self.assertNotIn('fixture-secret',url);self.assertNotIn('ApiKey',url);self.assertIn('fixture-secret',j.auth_header()['Authorization'])
 def test_queue_permissions_are_explicit(self):
  with tempfile.TemporaryDirectory() as temp,patch.object(player,'RUN_DIR',temp),patch.object(player,'command'),patch.object(player,'set_'),patch.object(player.os,'fchmod',create=True) as chmod:
   player.play(['http://localhost/song'])
   self.assertEqual(chmod.call_args.args[1],0o600)
   self.assertTrue(Path(temp,'queue.m3u').is_file())

if __name__=='__main__':unittest.main(verbosity=2)
