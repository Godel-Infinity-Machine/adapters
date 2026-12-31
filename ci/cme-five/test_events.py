import json
import unittest
from events import request,observe,shape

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
    def test_optional_cap(self):
        for o in [{},{"max_output_tokens":20000}]:
            body=json.dumps(o)
            log={}
            request(log,o)
            self.assertEqual(body,json.dumps(o))
            self.assertEqual(log["max_output_provided_by_cli"],o.get("max_output_tokens"))
    def test_observe_path_only(self):
        item=shape({"type":"custom_tool_call","name":"exec","call_id":"t","input":"private answer.json"})
        self.assertTrue(item['mentions_answer'])
        self.assertNotIn("private",str(item))
