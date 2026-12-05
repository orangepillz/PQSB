"""Behavioral tests for proposed per-thread persistent Core transport."""
import http.client, json
from pathlib import Path
import sys, tempfile, threading, unittest
from unittest.mock import patch
APP=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(APP))
from qsb2.coldcard.chain import CoreRPC,CoreError,GENESIS

class Connection:
    created=[];fail_method=None
    def __init__(self,*args,**kw):
        self.owner=threading.get_ident();self.requests=[];self.closed=False
        Connection.created.append(self)
    def request(self,verb,path,body,headers):
        assert self.owner==threading.get_ident(), 'connection crossed threads'
        item=json.loads(body);self.requests.append((item['method'],headers['Authorization']))
        if item['method']==Connection.fail_method:
            Connection.fail_method=None
            raise http.client.RemoteDisconnected('PUBLIC TEST restart')
        method=item['method']
        if method=='getblockchaininfo':result=dict(chain='regtest',blocks=0,headers=0,initialblockdownload=False,bestblockhash=GENESIS['regtest'])
        elif method=='getblockhash':result=GENESIS['regtest']
        else:result=[]
        self.body=json.dumps(dict(id='pqsb-watch',result=result,error=None)).encode()
    def getresponse(self):return self
    status=200
    def read(self,*args):return self.body
    def close(self):self.closed=True

class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.cookie=Path(self.temp.name)/'cookie';self.cookie.write_text('PUBLIC:test')
        Connection.created=[];Connection.fail_method=None
        self.patch=patch('http.client.HTTPConnection',Connection);self.patch.start();self.addCleanup(self.patch.stop)
        self.rpc=CoreRPC('regtest',self.cookie)
        self.addCleanup(self.rpc.close)
    def test_reuse_and_cookie_rotation(self):
        self.rpc.call('getblockchaininfo');self.cookie.write_text('PUBLIC:rotated')
        self.rpc.call('getblockchaininfo')
        self.assertEqual(len(Connection.created),1)
        c=Connection.created[0];self.assertFalse(c.closed)
        self.assertNotEqual(c.requests[0][1],c.requests[1][1])
    def test_thread_isolation(self):
        barrier=threading.Barrier(2);errors=[]
        def worker():
            try:
                self.rpc.call('getblockchaininfo');barrier.wait(timeout=5)
                self.rpc.call('getblockchaininfo')
            except Exception as exc:errors.append(exc)
        threads=[threading.Thread(target=worker) for _ in range(2)]
        for t in threads:t.start()
        for t in threads:t.join(timeout=10)
        self.assertFalse(any(t.is_alive() for t in threads));self.assertEqual(errors,[])
        self.assertEqual(len(Connection.created),2)
        self.assertEqual(sorted(len(c.requests) for c in Connection.created),[2,2])
    def test_idle_read_connection_reconnects_once(self):
        self.rpc.call('getblockchaininfo');Connection.fail_method='getblockchaininfo'
        self.rpc.call('getblockchaininfo')
        self.assertTrue(Connection.created[0].closed)
        self.assertEqual(len(Connection.created),2)
    def test_read_reconnection_is_bounded(self):
        with patch.object(Connection,'request',side_effect=http.client.RemoteDisconnected('test offline')) as request:
            with self.assertRaises(CoreError):self.rpc.call('getblockchaininfo')
        self.assertEqual(request.call_count,2)
        self.assertTrue(all(c.closed for c in Connection.created))
    def test_broadcast_transport_failure_never_retries_submission(self):
        Connection.fail_method='sendrawtransaction'
        with self.assertRaises(CoreError):self.rpc.broadcast(bytes(10))
        sends=[method for c in Connection.created for method,_ in c.requests if method=='sendrawtransaction']
        self.assertEqual(sends,['sendrawtransaction'])
        self.assertTrue(Connection.created[-1].closed)
    def test_http_refusal_drops_consumed_connection(self):
        self.rpc.call('getblockchaininfo')
        Connection.created[0].status=401
        with self.assertRaises(CoreError):self.rpc.call('getblockchaininfo')
        self.assertTrue(Connection.created[0].closed)
        self.rpc.call('getblockchaininfo')
        self.assertEqual(len(Connection.created),2)

if __name__=='__main__':unittest.main()
