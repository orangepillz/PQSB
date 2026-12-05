"""Externally signed Legacy funding PSBTs, restricted to P2PKH/P2WPKH inputs.

The configured verifier supports pre-Taproot consensus flags. P2TR, P2SH,
P2WSH and unknown input envelopes are rejected, rather than marked verified
under insufficient flags. This limitation does not restrict change addresses.
"""
from . import payment as pay
from .psbt import PSBT, compact, key_type, proprietary_parts


def _ordinary_input(script):
    kind=pay.recipient_kind(script)
    if kind not in ('p2pkh','p2wpkh'):
        raise ValueError('external funding inputs must be P2PKH or P2WPKH; this verifier does not authorize other input types')


def build_funding(template_psbt, previous_txs, wallet, role, index, amount, fee, external_change_address):
    if wallet['construction'] != 'legacy': raise ValueError('ordinary funding builder is for bare Legacy vaults')
    target=pay.vault(wallet,role,index); amount=pay.sats(amount,positive=True); fee=pay.sats(fee)
    template=PSBT.parse(template_psbt); tx=pay.parse_tx(template.global_map[b'\0'])
    if not isinstance(previous_txs,(list,tuple)): raise ValueError('full previous transactions required')
    previous={}
    embedded=[m[b'\0'] for m in template.inputs if b'\0' in m]
    for raw in list(previous_txs)+embedded:
        parsed=pay.parse_transaction(raw)
        if parsed['txid'] in previous and previous[parsed['txid']][0]!=raw: raise ValueError('ambiguous previous transaction')
        previous[parsed['txid']]=(raw,parsed)
    maps=[]; total=0
    for item,mapping in zip(tx['inputs'],template.inputs):
        for key in mapping:
            kind,_=key_type(key)
            if kind in (2,7,8,19,20): raise ValueError('presigned funding templates are not accepted')
            if kind==252 and proprietary_parts(key)[0]==b'COLDCARD-PQSB': raise ValueError('PQSB spend metadata in ordinary funding template')
        if mapping.get(b'\x03',b'\1\0\0\0')!=b'\1\0\0\0': raise ValueError('funding requires SIGHASH_ALL')
        ident=item['prevout'][:32][::-1].hex(); vout=int.from_bytes(item['prevout'][32:],'little')
        if ident not in previous or vout>=len(previous[ident][1]['outputs']): raise ValueError('missing independently hashed funding input')
        raw,prev=previous[ident]; value,script=prev['outputs'][vout]
        _ordinary_input(script)
        total+=value; pay.sats(total)
        if script==bytes.fromhex(target['script_pubkey']): raise ValueError('PQSB input is not ordinary external funding')
        if b'\0' in mapping and mapping[b'\0']!=raw: raise ValueError('template previous transaction mismatch')
        utxo=value.to_bytes(8,'little')+compact(len(script))+script
        if b'\1' in mapping and mapping[b'\1']!=utxo: raise ValueError('template witness UTXO mismatch')
        maps.append(dict(mapping)); maps[-1][b'\0']=raw
    change=total-amount-fee; pay.sats(change)
    tx['outputs']=[(amount,bytes.fromhex(target['script_pubkey']))]
    if change:
        script=pay.address_script(external_change_address,wallet['network'])
        if script==tx['outputs'][0][1]: raise ValueError('external change cannot reuse bare vault')
        tx['outputs'].append((change,script))
    elif external_change_address is not None:
        pay.address_script(external_change_address,wallet['network'])
    globals_=dict(template.global_map)
    for key in globals_:
        if key_type(key)[0]==252 and proprietary_parts(key)[0]==b'COLDCARD-PQSB': raise ValueError('PQSB request metadata in external funding')
    globals_[b'\0']=pay.serialize_tx(tx,unsigned=True)
    return PSBT(globals_,maps,[{} for _ in tx['outputs']]).serialize()


def reconcile(original,payload,kind,*,verifier=None):
    p=PSBT.parse(original); tx=pay.parse_tx(p.global_map[b'\0'])
    if kind=='P':
        finalp=PSBT.parse(payload)
        if finalp.global_map!=p.global_map or len(finalp.inputs)!=len(p.inputs) or finalp.outputs!=p.outputs:
            raise ValueError('funding result changed approved transaction or maps')
        for i,(before,after) in enumerate(zip(p.inputs,finalp.inputs)):
            for key,value in before.items():
                # Ordinary finalization may remove signer metadata, but unknown
                # records and full funding evidence must survive.
                if key_type(key)[0] not in (2,3,4,5,6,19,20,21,22,23,24) and after.get(key)!=value:
                    raise ValueError('funding result omitted original evidence or unknown field')
            if b'\x07' not in after and b'\x08' not in after: raise ValueError('funding input is not finalized')
            tx['inputs'][i]['script_sig']=after.get(b'\x07',b'')
            tx['inputs'][i]['witness']=pay._witness(after[b'\x08']) if b'\x08' in after else []
        raw=pay.serialize_tx(tx)
    elif kind=='T':
        final=pay.parse_tx(payload)
        if pay.serialize_tx(final,unsigned=True)!=p.global_map[b'\0']: raise ValueError('funding result changed approved transaction')
        tx=final; raw=payload
        finalp=PSBT(dict(p.global_map),[dict(m) for m in p.inputs],[dict(m) for m in p.outputs])
        for item,mapping in zip(tx['inputs'],finalp.inputs):
            if item['script_sig']: mapping[b'\x07']=item['script_sig']
            if item['witness']: mapping[b'\x08']=compact(len(item['witness']))+b''.join(compact(len(v))+v for v in item['witness'])
    else: raise ValueError('funding results must have type P or T')
    verified=verifier is not None
    for number,(item,mapping) in enumerate(zip(tx['inputs'],p.inputs)):
        prev=pay.parse_tx(mapping[b'\0']); index=int.from_bytes(item['prevout'][32:],'little')
        if pay.dsha(pay.serialize_tx(prev,no_witness=True))!=item['prevout'][:32] or index>=len(prev['outputs']):
            raise ValueError('funding input evidence mismatch')
        amount,script=prev['outputs'][index]
        _ordinary_input(script)
        if verifier is not None:
            valid=verifier(script,amount,raw,number) if callable(verifier) else pay.verify_consensus(verifier,script,amount,raw,number)
            if valid is not True: raise ValueError('independent consensus verifier rejected funding')
    return dict(raw=raw,psbt=finalp.serialize(),txid=pay.dsha(pay.serialize_tx(tx,no_witness=True))[::-1].hex(),verified=verified)
