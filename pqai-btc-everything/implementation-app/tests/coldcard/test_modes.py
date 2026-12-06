"""Integrated UI navigation must not merge software and watch capabilities."""
import http.client
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from qsb2.coldcard.web import WatchApp
from qsb2.coldcard.store import Store

ROOT = Path(__file__).resolve().parents[2]

class ModeTests(unittest.TestCase):
    def test_navigation_and_cross_mode_capabilities(self):
        spec=importlib.util.spec_from_file_location('mode_app',ROOT/'tools/pqsb_app.py')
        demo=importlib.util.module_from_spec(spec);spec.loader.exec_module(demo)
        with tempfile.TemporaryDirectory() as directory:
            watch=WatchApp(Store(Path(directory)/'public.sqlite'),{},token='hardware-test')
            demo.HARDWARE_TOKEN=watch.token;watch.software_token=demo.TOKEN
            server=ThreadingHTTPServer(('127.0.0.1',0),demo.integrated_handler(watch))
            worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
            def request(path,token=None,body=None):
                c=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
                try:
                    c.request('POST' if body is not None else 'GET',path,body=json.dumps(body) if body is not None else None,headers={'X-Token':token or ''})
                    r=c.getresponse();return r.status,r.read().decode()
                finally:c.close()
            try:
                with patch.object(demo,'open_latest') as load,patch.object(demo,'saved',return_value={}),patch.dict(demo.ROUTES,{'/api/new':lambda _: (_ for _ in ()).throw(AssertionError('secret route'))}):
                    status,page=request('/hardware?t='+watch.token)
                    self.assertEqual(status,200)
                    self.assertIn('Software wallet',page);self.assertIn('Hardware wallet',page)
                    self.assertNotRegex(page,r'\b(?:COLDCARD|Coldcard|Q)\b')
                    self.assertIn('/app.css',page)
                    with patch.object(demo, 'explorer_page', return_value='<html>Public explorer</html>') as explorer:
                        self.assertEqual(request('/hardware/explorer?t='+watch.token)[0],200)
                        explorer.assert_called_once()
                        self.assertEqual(request('/hardware/explorer?t='+demo.TOKEN)[0],403)
                        self.assertEqual(request('/hardware/explainer?t='+watch.token)[0],200)
                        self.assertEqual(request('/hardware/explainer?t='+demo.TOKEN)[0],403)
                    load.assert_not_called()
                    self.assertEqual(request('/api/new',watch.token,{})[0],403)
                    self.assertEqual(request('/api/state',watch.token)[0],403)
                    self.assertEqual(request('/software?t='+watch.token)[0],403)
                    self.assertEqual(request('/api/watch/wallets',demo.TOKEN)[0],403)
                    self.assertEqual(request('/api/watch/import',demo.TOKEN,{})[0],403)
                    self.assertEqual(request('/api/watch/wallets',watch.token)[0],200)
                    status,page=request('/software?t='+demo.TOKEN)
                    self.assertEqual(status,200);load.assert_called_once()
                    self.assertIn('Hardware wallet',page);self.assertIn('/app.css',page)
                    self.assertNotIn('__APP_HEADER__',page)
                    self.assertEqual(request('/hardware?t='+watch.token)[0],200)
                    self.assertEqual(request('/software?t='+demo.TOKEN)[0],200)
                    load.assert_called_once()
                    self.assertEqual(request('/app.css')[0],200)
            finally:
                server.shutdown();worker.join(5);server.server_close()

if __name__=='__main__':unittest.main()
