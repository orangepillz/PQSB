"""Real public Store + threaded WatchApp; explicit local Core model, no chain claim."""
import json
from pathlib import Path
import sys,tempfile,threading,time,unittest
from unittest.mock import patch
APP=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(APP))
from qsb2.coldcard.store import Store
from qsb2.coldcard.web import WatchApp
from qsb2.coldcard import bulk_scan
from test_chain import FakeCore

class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'public.sqlite';self.store=Store(self.path)
        batches=json.loads((Path(__file__).with_name('public-v1-vectors.json')).read_text())
        self.ids=[self.store.import_batch(json.dumps(b),'Recovery',recovery=True)['wallet_id'] for b in batches
                  if b['network']=='regtest' and b['construction']=='segwit-pins' and b['profile'] in (64,72)]
        self.core=FakeCore();self.core.network='regtest'
        self.app=WatchApp(self.store,{'regtest':self.core})
    def wait(self):
        deadline=time.monotonic()+5
        while self.app.bulk_status('regtest')['running'] and time.monotonic()<deadline:time.sleep(.01)
        self.assertFalse(self.app.bulk_status('regtest')['running'])
        return self.app.bulk_status('regtest')
    def test_automatic_rounds_restart_and_small_index(self):
        for _ in range(18):self.core.block()
        self.app.start_bulk('regtest');status=self.wait()
        self.assertEqual(status['status'],'complete');self.assertGreaterEqual(status['rounds'],3)
        self.assertEqual(status['body_fetches'],19)
        for item in self.store.wallet_index():self.assertNotIn('observation',item)
        restarted=WatchApp(Store(self.path),{'regtest':self.core});restarted.start_bulk('regtest')
        self.app=restarted;self.assertEqual(self.wait()['status'],'complete')
        self.assertEqual(self.app.bulk_status('regtest')['body_fetches'],0)
    def test_overlap_idempotency_cancel_and_release(self):
        entered=threading.Event();release=threading.Event();original=bulk_scan.scan_batch;calls=[]
        def held(*a,**kw):calls.append(True);entered.set();release.wait(3);return original(*a,**kw)
        with patch.object(bulk_scan,'scan_batch',held):
            self.app.start_bulk('regtest');self.assertTrue(entered.wait(1))
            self.assertTrue(self.app.start_bulk('regtest')['running']);self.assertEqual(len(calls),1)
            self.assertEqual(self.app.start_scan(self.ids[0]),{'running':True})
            self.app.cancel_bulk('regtest');release.set();self.assertEqual(self.wait()['status'],'canceled')
        self.assertFalse(any(self.app.jobs.values()))
        self.app.start_bulk('regtest');self.assertEqual(self.wait()['status'],'complete')
    def test_existing_single_scan_blocks_bulk(self):
        self.app.jobs[self.ids[0]]=True
        with self.assertRaisesRegex(ValueError,'already running'):self.app.start_bulk('regtest')
        self.assertFalse(self.app.bulk_status('regtest')['running'])
    def test_generation_change_and_exception_release(self):
        original=bulk_scan.scan_batch
        def changed(*a,**kw):
            progress=kw['progress']
            def update(event):
                progress(event);self.store.clear_observation(self.ids[0])
            kw['progress']=update;return original(*a,**kw)
        with patch.object(bulk_scan,'scan_batch',changed):
            self.app.start_bulk('regtest');self.assertEqual(self.wait()['status'],'changed')
        with patch.object(bulk_scan,'scan_batch',side_effect=OSError('private path must not leak')):
            self.app.start_bulk('regtest');status=self.wait();self.assertEqual(status['status'],'unavailable')
            self.assertNotIn('private path',json.dumps(status));self.assertFalse(any(self.app.jobs.values()))
    def test_routes_network_and_empty_selection(self):
        for op in ('scan','scan/status','scan/cancel'):
            with self.assertRaises(ValueError):self.app.route('/api/watch/discovery/'+op,{'network':'test'})
        with self.assertRaises(ValueError):self.app.start_bulk('main')
        with self.assertRaises(ValueError):self.app.route('/api/watch/discovery/scan',{'network':'regtest','extra':1})
        self.assertEqual(self.app.route('/api/watch/discovery/scan/status',{'network':'regtest'})['status'],'idle')

    def test_completed_status_expires_and_tracks_exact_imported_generation_set(self):
        self.app.start_bulk('regtest');status=self.wait()
        self.assertEqual(status['status'],'complete')
        self.assertIn('completed_at',status)
        with patch('qsb2.coldcard.web.time.time',return_value=status['checked_at']+121):
            self.assertEqual(self.app.bulk_status('regtest')['status'],'refresh-required')
        self.store.clear_observation(self.ids[0])
        self.assertEqual(self.app.bulk_status('regtest')['status'],'refresh-required')
        self.app.start_bulk('regtest');self.assertEqual(self.wait()['status'],'complete')
        batches=json.loads((Path(__file__).with_name('public-v1-vectors.json')).read_text())
        extra=next(b for b in batches if b['network']=='regtest' and b['profile']==80)
        self.store.import_batch(json.dumps(extra),'New recovery coverage',recovery=True)
        self.assertEqual(self.app.bulk_status('regtest')['status'],'refresh-required')

if __name__=='__main__':unittest.main()
