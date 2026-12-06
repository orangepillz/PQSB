"""Disposable public fixtures and explicit Core model for browser controls."""
import json,sys,time
from pathlib import Path
from http.server import ThreadingHTTPServer
APP=Path(__file__).resolve().parents[2];sys.path.insert(0,str(APP))
from qsb2.coldcard.store import Store
from qsb2.coldcard.web import WatchApp,handler_for
from test_chain import FakeCore
class SlowCore(FakeCore):
    network='regtest'
    def call(self,*args):time.sleep(.01);return super().call(*args)
store=Store(sys.argv[1])
for batch in json.loads(Path(__file__).with_name('public-v1-vectors.json').read_text()):
    if batch['network']=='regtest' and batch['construction']=='segwit-pins' and batch['profile'] in (64,72):
        store.import_batch(json.dumps(batch),'Public recovery '+str(batch['profile']),recovery=True)
core=SlowCore()
for _ in range(24):core.block()
app=WatchApp(store,{'regtest':core})
server=ThreadingHTTPServer(('127.0.0.1',0),handler_for(app))
print('http://127.0.0.1:%d/?t=%s'%(server.server_port,app.token),flush=True)
server.serve_forever()
