"""Bounded public discovery requests and exact imported coverage, never authority."""
import json
import re
from . import public

FORMAT = 'coldcard-pqsb-discovery-request'
MAX_REQUEST_BYTES = 2048
MAX_COUNT = 64
ORDINARY_ACCOUNTS = 8
ORDINARY_INDEXES = 16
FIELDS = frozenset(('format','version','network','construction','profile','account_index','role','start','count'))


def decimal(value, bits):
    if type(value) is not str or len(value)>20 or not re.fullmatch('0|[1-9][0-9]*', value) or int(value)>=1<<bits:
        raise ValueError('canonical unsigned decimal coordinate required')
    return int(value)


def validate_request(value):
    public._exact(value,FIELDS,'discovery request')
    if value['format'] != FORMAT or type(value['version']) is not int or value['version']!=2:
        raise ValueError('unsupported discovery request')
    public._profile(value['network'],value['construction'],value['profile'])
    account=decimal(value['account_index'],32); start=decimal(value['start'],64)
    if type(value['role']) is not str or value['role'] not in ('receive','change'):
        raise ValueError('unsupported discovery role')
    count=value['count']
    if type(count) is not int or not 1<=count<=MAX_COUNT or start+count>1<<64:
        raise ValueError('discovery request requires 1..64 nonoverflowing indexes')
    return dict(value)


def parse_request(raw):
    if type(raw) not in (bytes,str) or len(raw)>MAX_REQUEST_BYTES:
        raise ValueError('discovery request exceeds 2048 bytes')
    if type(raw) is str: raw=raw.encode('utf8')
    if len(raw)>MAX_REQUEST_BYTES: raise ValueError('discovery request exceeds 2048 bytes')
    try: return validate_request(json.loads(raw.decode('utf8'),object_pairs_hook=public._pairs,parse_constant=public._constant))
    except (UnicodeError,RecursionError): raise ValueError('invalid discovery JSON') from None


def encode_request(value):
    return json.dumps(validate_request(value),sort_keys=True,separators=(',',':')).encode('ascii')


def plan(network, account_start='0', account_count=1, start='0', count=4):
    """Explicit finite rectangle, all profiles and both roles. No gap-based proof."""
    first=decimal(account_start,32)
    if type(account_count) is not int or not 1<=account_count<=8 or first+account_count>1<<32:
        raise ValueError('plan requires 1..8 consecutive accounts')
    result=[]
    for account in range(first,first+account_count):
        for construction,profiles in (('segwit-pins',public.SEGWIT),('legacy',public.LEGACY)):
            for profile in profiles:
                for role in ('receive','change'):
                    result.append(validate_request(dict(format=FORMAT,version=2,network=network,
                        construction=construction,profile=profile,account_index=str(account),role=role,start=start,count=count)))
    return result


def coverage(wallet):
    """Only imported exact ranges; chain coverage independently tied to generation."""
    if wallet['derivation_version']!=2: return None
    ranges={}
    for role in ('receive','change'):
        intervals=[]
        for index in sorted(int(v['index']) for v in wallet['vaults'] if v['role']==role):
            if intervals and index==intervals[-1][1]+1: intervals[-1][1]=index
            else: intervals.append([index,index])
        ranges[role]=[[str(a),str(b)] for a,b in intervals]
    from .chain import effective_view
    view=(wallet['observation_view'] if 'observation_view' in wallet
          else effective_view(wallet.get('observation'))) or {}
    return dict(account_index=str(public.account_index(wallet['account'])),ranges=ranges,
        imported_vaults=len(wallet['vaults']),generation=wallet['generation'],
        chain_status=view.get('status','not-scanned'),scanned_height=view.get('scanned_height'),
        tip_height=view.get('tip_height'),complete_history=view.get('complete_history',False),
        outside_coverage='Unknown; finite coverage never proves no funds outside these ranges',
        authority='Public metadata grants no authority; trusted device one-time history is required to sign')


def import_stream(store, stream, label='Recovered Q wallet', max_batches=4096):
    """UTF8 NDJSON, independently atomic/idempotent batches; resumable after errors.

    Uses bounded readline. Never calls read() on the complete bulk export. Already
    committed lines remain after a later error; the caller must report that fact.
    """
    if type(max_batches) is not int or not 1<=max_batches<=4096: raise ValueError('invalid bulk batch limit')
    count=0; wallets=set()
    while True:
        raw=stream.readline(public.MAX_BYTES+2)
        if not raw: break
        if count>=max_batches or len(raw)>public.MAX_BYTES+1:
            raise ValueError('bulk line/count limit; earlier batches remain imported')
        if raw.endswith(b'\n'): raw=raw[:-1]
        batch=public.parse_public(raw)
        if batch['derivation_version']!=2: raise ValueError('bulk discovery requires v2 batches')
        result=store.import_batch(public.encode_public(batch),label,recovery=True)
        wallets.add(result['wallet_id']); count+=1
    if not count: raise ValueError('empty discovery export')
    return dict(batches=count,wallet_ids=sorted(wallets),discovery_only=True)
