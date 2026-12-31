import json
import unittest
from events import request,observe,bill,reserve,LIMIT,shape

class Check(unittest.TestCase):
    def test_model_response(self):
        item={'type':'custom_tool_call','call_id':'private','name':'exec','input':'SENSITIVE'}
        x={}
        observe(x,dict(type='response.output_item.done',item=item,sequence_number=0))
        observe(x,dict(type='response.completed',response=dict(output=[item]),sequence_number=1))
        y={}
        request(y,dict(input=[dict(type='custom_tool_call_output',call_id='private')]))
        self.assertEqual(y['returned'][0],x['events']['done'][0]['tag'])
        self.assertEqual(x['events']['done'],x['events']['output'])
        self.assertNotIn('SENSITIVE',str(x))
        self.assertNotIn('private',str((x,y)))
        self.assertEqual(x['events']['end_turn'],'absent')
    def test_contrast(self):
        item={'type':'function_call','arguments':'{}','name':'exec_command','call_id':'private'}
        for k in ('name','arguments','call_id'):
            bad=item.copy()
            del bad[k]
            self.assertNotEqual(shape(bad),shape(item))
        self.assertFalse(shape({'type':'function_call','arguments':'x'})['json_object'])
    def test_missing(self):
        x={}
        observe(x,dict(type='response.created',sequence_number=1))
        observe(x,dict(type='response.completed',sequence_number=3,response=dict(output=[{'type':'custom_tool_call'}],end_turn=False)))
        self.assertIs(x['events']['end_turn'],False)
        self.assertEqual(x['events']['gaps'],1)
        self.assertNotEqual(x['events']['done'],x['events']['output'])
    def test_progress(self):
        it=shape(dict(type='message',phase='commentary',content=[dict(type='output_text',text='private')]))
        self.assertEqual(it,dict(type='message',phase='commentary',text=True))
    def test_billing(self):
        self.assertEqual(bill(dict(input_tokens=1000,output_tokens=1,input_tokens_details={'cached_tokens':900})),24400)
        self.assertEqual(bill(dict(input_tokens=1000,output_tokens=1)),200800)
        with self.assertRaises(ValueError):
            bill(dict(input_tokens=1,output_tokens=0,input_tokens_details={'cached_tokens':3}))
    def test_limits(self):
        for spent in (0,259_000_000,285_000_000):
            raw,cap,size=reserve(b'{}',{},spent)
            self.assertEqual(cap,json.loads(raw)['max_output_tokens'])
            self.assertLessEqual(200*size+800*cap+spent,LIMIT)
        with self.assertRaises(ValueError):
            reserve(b'{}',{},LIMIT-1)
        with self.assertRaises(ValueError):
            reserve(b'{}',dict(input=[{'type':'input_image'}]),0)

