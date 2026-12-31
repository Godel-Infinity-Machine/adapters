"""Sanitized response events and conservative one-trial budget. No request body logging."""
from collections import Counter
import hashlib
import json
import re

LIMIT = 300_000_000  # 1e-8 CNY, peak prices including during off-peak.
WINDOW = 1048576
CALLS = ('function_call','custom_tool_call','local_shell_call','tool_search_call')
TOOLS = ('exec','wait','exec_command','shell_command','write_stdin','apply_patch','request_user_input')
KINDS = CALLS + ('message','reasoning','web_search_call','computer_call','mcp_call')
TERMS = ('response.completed','response.failed','response.incomplete','error')


def bill(usage):
    i = usage['input_tokens']
    o = usage['output_tokens']
    c = (usage.get('input_tokens_details') or {}).get('cached_tokens',0)
    if not (all(type(v) is int for v in (i,c,o)) and 0 <= c <= i and o >= 0):
        raise ValueError('Invalid token accounting')
    return 200*(i-c)+4*c+800*o


def reserve(raw,obj,spent):
    # No binary media. Reserve every prompt byte at twice the uncached token
    # rate plus 32k framing tokens, bounded by Flash's entire context.
    for m in obj.get('input',[]):
        if m.get('type') in ('input_image','input_file'):
            raise ValueError('Text-only run')
        for p in (m.get('content'),m.get('output')):
            if isinstance(p,list) and any(isinstance(q,dict) and q.get('type') in ('input_image','input_file') for q in p):
                raise ValueError('Text-only run')
    reserve_in = min(WINDOW,2*len(raw)+32768)
    cap = min(32768,obj.get('max_output_tokens') or 32768,(LIMIT-spent-200*reserve_in)//800)
    if cap < 4096:
        raise ValueError('Budget stop before request')
    obj['max_output_tokens']=cap
    return json.dumps(obj,ensure_ascii=False,separators=(',',':')).encode(),cap,reserve_in


def tag(s):
    return hashlib.sha256(s.encode()).hexdigest()[:16] if isinstance(s,str) and s else None


def present(x):
    return isinstance(x,str) and bool(x.strip())


def shape(item):
    if not isinstance(item,dict):
        return {'type':'invalid'}
    k=item.get('type')
    d={'type':k if k in KINDS else 'other'}
    if k=='message':
        phase=item.get('phase','absent')
        d['phase']=phase if phase in ('commentary','final_answer','partial_answer','absent',None) else 'other'
        d['text']=any(isinstance(p,dict) and p.get('type')=='output_text' and present(p.get('text')) for p in item.get('content') or [])
    if k in CALLS:
        name=item.get('name')
        args=item.get('input' if k=='custom_tool_call' else 'arguments')
        d.update(name=name if name in TOOLS else ('other' if present(name) else None),
                 tag=tag(item.get('call_id')),args=present(args),body_tag=tag(args))
        if k=='function_call':
            try:
                d['json_object']=isinstance(json.loads(args),dict)
            except (TypeError,ValueError):
                d['json_object']=False
    return d


def request(call,obj):
    call['tool_names']=[(t.get('type'),t.get('name') if t.get('name') in TOOLS else 'other') for t in obj.get('tools',[]) if isinstance(t,dict)]
    call['returned']=[tag(x.get('call_id')) for x in obj.get('input',[]) if isinstance(x,dict) and x.get('type') in ('function_call_output','custom_tool_call_output')][-32:]
    call['effort']=(obj.get('reasoning') or {}).get('effort')


def observe(call,event):
    s=call.setdefault('events',dict(added=[],done=[],counts={},gaps=0))
    k=event.get('type','')
    if not isinstance(k,str) or not re.fullmatch(r'[a-z_.]{1,72}',k):
        k='other'
    counts=s['counts']
    if len(counts)<64 or k in counts:
        counts[k]=counts.get(k,0)+1
    n=event.get('sequence_number')
    if type(n) is int:
        if 'seq' in s and n!=s['seq']+1:
            s['gaps']+=1
        s['seq']=n
    if k in ('response.output_item.added','response.output_item.done'):
        a=s[k.rsplit('.',1)[1]]
        if len(a)<64:
            a.append(shape(event.get('item')))
    if k in TERMS:
        r=event.get('response') or {}
        end=r.get('end_turn','absent')
        s.update(terminal=k,end_turn=end if end in (True,False,None,'absent') else 'other')
        out=r.get('output')
        if isinstance(out,list):
            s['output']=[shape(x) for x in out[:64]]
            s['count']=len(out)
        if k=='response.incomplete':
            s['reason']=(r.get('incomplete_details') or {}).get('reason')

