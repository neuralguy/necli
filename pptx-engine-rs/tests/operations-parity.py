"""Optional native Rust/Python PPTX editing compatibility test."""
import json,subprocess,tempfile,pathlib,copy,os,sys
from necli.infrastructure.documents.pptx.engine import PptxDocument
from necli.infrastructure.documents.pptx.operations import apply_operations
from necli.infrastructure.documents.pptx.render import render_svg
exe=os.environ.get('PPTX_RUST_BINARY','target/debug/pptx-engine')
def sanit(x):
 if isinstance(x,dict):
  return {k:sanit(v) for k,v in x.items() if k not in ('anchor','body_prefix','body_suffix','structure_dirty','dirty')}
 if isinstance(x,list):return [sanit(v) for v in x]
 return x
def differences(a,b,p=''):
 if type(a)!=type(b):return (p,a,b)
 if isinstance(a,dict):
  for k in sorted(a.keys()|b.keys()):
   if k not in a or k not in b:return (p+'/'+str(k),a.get(k,'MISSING'),b.get(k,'MISSING'))
   x=differences(a[k],b[k],p+'/'+str(k))
   if x:return x
 elif isinstance(a,list):
  if len(a)!=len(b):return (p+'/length',len(a),len(b))
  for i,(x,y) in enumerate(zip(a,b)):
   diff=differences(x,y,p+'/'+str(i))
   if diff:return diff
 elif a!=b:return (p,a,b)
with tempfile.TemporaryDirectory() as t:
 t=pathlib.Path(t);orig=PptxDocument.create_blank();b=t/'base.pptx';b.write_bytes(orig.to_bytes());o=t/'out.pptx'
 cases=[
  [{'op':'add_text','slide_index':0,'text':'Hello World','style':{'bold':True,'font_size':22,'align':'center','color':'#BC00BA'}}],
  [{'op':'add_shape','slide_index':0,'shape':'ellipse','text':'a circle','fill':{'type':'solid','color':'#FF5500'},'stroke':{'fill':{'type':'solid','color':'#123456'},'width':25400}}],
  [{'op':'add_shape','slide_index':0,'shape':'rect','fill':{'type':'gradient','stops':[{'pos':0,'color':'#112233'},{'pos':1,'color':'#FFFFFF'}],'angle':45}}],
  [{'op':'add_table','slide_index':0,'rows':[['one','two'],['three','four']]}],
  [{'op':'add_text','slide_index':0,'text':'Welcome world'},{'op':'replace_all','search':'world','replacement':'Earth'}],
  [{'op':'add_text','slide_index':0,'text':'Welcome WORLD'},{'op':'replace_all','search':'world','replacement':'Earth','case_sensitive':False}],
  [{'op':'add_text','slide_index':0,'text':'title'},{'op':'set_text','slide_index':0,'element_id':'2','text':'Second title'}],
  [{'op':'add_text','slide_index':0,'text':'title'},{'op':'set_font','slide_index':0,'element_id':'2','patch':{'italic':True,'font_size':18}}],
  [{'op':'add_text','slide_index':0,'text':'title'},{'op':'set_paragraph_format','slide_index':0,'element_id':'2','patch':{'align':'right','space_before':12}}],
  [{'op':'add_text','slide_index':0,'text':'title'},{'op':'set_transform','slide_index':0,'element_id':'2','patch':{'x':40000,'cy':20000}}],
  [{'op':'add_text','slide_index':0,'text':'title'},{'op':'set_stroke','slide_index':0,'element_id':'2','stroke':{'fill':{'type':'solid','color':'#224466'},'width':12400}}],
  [{'op':'add_text','slide_index':0,'text':'title'},{'op':'set_fill','slide_index':0,'element_id':'2','fill':{'type':'pattern','preset':'pct10','fg':'#FFFFFF','bg':'#333333'}}],
  [{'op':'add_text','slide_index':0,'text':'title'},{'op':'set_slide_hidden','slide_index':0}],
  [{'op':'add_text','slide_index':0,'text':'title'},{'op':'set_slide_background','slide_index':0,'color':'#AA22DD'}],
  [{'op':'add_table','slide_index':0,'rows':[['one','two'],['three','four']]},{'op':'edit_table_cell','slide_index':0,'element_id':'2','row':0,'column':1,'text':'New'}],
  [{'op':'add_shape','slide_index':0,'text':'A'},{'op':'add_shape','slide_index':0,'text':'B'},{'op':'group','slide_index':0,'element_ids':['2','3']}],
  [{'op':'add_shape','slide_index':0,'text':'A'},{'op':'add_shape','slide_index':0,'text':'B'},{'op':'group','slide_index':0,'element_ids':['2','3']},{'op':'ungroup','slide_index':0,'element_id':'4'}],
  [{'op':'add_text','slide_index':0,'text':'x'},{'op':'duplicate_slide','slide_index':0,'clear_text':True}],
  [{'op':'insert_blank_slide','slide_index':0}],
 ]
 cases.extend([
  [{'op':'add_table','slide_index':0,'rows':[['one','two'],['three','four']]}, {'op':'duplicate_slide','slide_index':0,'clear_text':True}],
  [{'op':'add_text','slide_index':0,'text':'m'}, {'op':'add_shape','slide_index':0,'text':'n'}, {'op':'group','slide_index':0,'element_ids':['2','3']}, {'op':'duplicate_slide','slide_index':0}],
  [{'op':'add_text','slide_index':0,'text':'T'}, {'op':'set_slide_size','cx':14500000,'cy':8000000}],
 ])
 cases.extend([
  [{'op':'set_slide_background','slide_index':0,'color':'#11223388'}],
  [{'op':'add_shape','slide_index':0,'shape':'diamond','fill':{'type':'solid','color':'#11223344'},'transform':{'x':10000,'y':20000,'cx':3000000,'cy':4000000,'rot':1800000,'flip_h':True,'flip_v':True}}],
  [{'op':'add_shape','slide_index':0,'shape':'roundRect','fill':{'type':'gradient','stops':[{'pos':0,'color':'#FF0000'},{'pos':1,'color':'#0000FF'}],'angle':60},'transform':{'x':2000000,'y':1000000,'cx':3000000,'cy':2000000}}],
  [{'op':'add_text','slide_index':0,'text':'world WORLD'},
   {'op':'replace_all','search':'world','replacement':'\g<0>!','case_sensitive':False}],
  [{'op':'add_text','slide_index':0,'text':'Hello world'},
   {'op':'replace_all','search':'world','replacement':'line\nnext'}],
  [{'op':'add_text','slide_index':0,'text':'Hello world'},
   {'op':'replace_all','search':'world','replacement':r'path\\dir'}],
  [{'op':'add_text','slide_index':0,'text':'Hello world'},
   {'op':'replace_all','search':'world','replacement':r'\101!'}],
  [{'op':'add_table','slide_index':0,'rows':[['a','b'],['c','d']], 'col_widths': [], 'row_heights': []}],
  [{'op':'add_table','slide_index':0,'rows':[[True,False,None],[8,3.5,-2]]}],
  [{'op':'add_table','slide_index':0,'rows':[[['yes', 1], {'a': 2, 'b': False}]]}],
  # Editing a nested child must invalidate every ancestor group and its slide.
  [{'op':'add_text','slide_index':0,'text':'before'}, {'op':'add_shape','slide_index':0,'text':'buddy'},
   {'op':'group','slide_index':0,'element_ids':['2','3']},
   {'op':'set_text','slide_index':0,'element_id':'2','text':'after'}],
  [{'op':'add_text','slide_index':0,'text':'before'}, {'op':'add_shape','slide_index':0,'text':'buddy'},
   {'op':'group','slide_index':0,'element_ids':['2','3']},
   {'op':'set_font','slide_index':0,'element_id':'2','patch':{'italic':True,'color':'#AA22BB'}}],
  [{'op':'add_text','slide_index':0,'text':'before'}, {'op':'add_shape','slide_index':0,'text':'buddy'},
   {'op':'group','slide_index':0,'element_ids':['2','3']},
   {'op':'set_fill','slide_index':0,'element_id':'3','fill':{'type':'solid','color':'#987654'}}],
  [{'op':'add_text','slide_index':0,'text':'before'}, {'op':'add_shape','slide_index':0,'text':'buddy'},
   {'op':'group','slide_index':0,'element_ids':['2','3']},
   {'op':'set_paragraph_format','slide_index':0,'element_id':'2','patch':{'align':'center','bullet':{'type':'char','char':'!'}}}],
  [{'op':'add_text','slide_index':0,'text':'before'}, {'op':'add_shape','slide_index':0,'text':'buddy'},
   {'op':'group','slide_index':0,'element_ids':['2','3']},
   {'op':'add_shape','slide_index':0,'text':'other'},
   {'op':'group','slide_index':0,'element_ids':['4','5']},
   {'op':'set_text','slide_index':0,'element_id':'2','text':'after nested'}],
  [{'op':'add_text','slide_index':0,'text':'before'}, {'op':'add_shape','slide_index':0,'text':'buddy'},
   {'op':'group','slide_index':0,'element_ids':['2','3']},
   {'op':'add_shape','slide_index':0,'text':'other'},
   {'op':'group','slide_index':0,'element_ids':['4','5']},
   {'op':'delete_element','slide_index':0,'element_id':'2'}],
  [{'op':'add_table','slide_index':0,'rows':[['a','b'],['c','d']]},
   {'op':'add_shape','slide_index':0,'text':'buddy'},
   {'op':'group','slide_index':0,'element_ids':['2','3']},
   {'op':'edit_table_cell','slide_index':0,'element_id':'2','row':1,'column':1,'text':'edited'}],
  [{'op':'add_picture','slide_index':0,'extension':'png','data_base64':
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg=='},
   {'op':'set_picture_crop','slide_index':0,'element_id':'2','src_rect':{'l':0.2,'r':0.3,'t':0.1,'b':0.4}},
   {'op':'set_picture_opacity','slide_index':0,'element_id':'2','opacity':0.6}],
  [{'op':'add_text','slide_index':0,'text':'hello &<> \"test\"','name':'A & B'},
   {'op':'set_text','slide_index':0,'element_id':'2','text':'Changed <text> & more','replace_all':False}],
  [{'op':'insert_blank_slide','slide_index':0}, {'op':'add_text','slide_index':0,'text':'new'},
   {'op':'duplicate_slide','slide_index':0,'clear_text':True},
   {'op':'move_slide','from_index':2,'to_index':0}, {'op':'delete_slide','slide_index':1}],
 ])
 failures=0
 for i,ops in enumerate(cases):
  py=PptxDocument.open_bytes(b.read_bytes())
  try: py_res=apply_operations(py,copy.deepcopy(ops)); py_parse=PptxDocument.open_bytes(py.to_bytes()).to_model()
  except Exception as e:print(i,'PYTHON FAIL',str(e)[:150]);failures+=1;continue
  rus=subprocess.run([exe],input=json.dumps({'cmd':'apply','path':str(b),'out':str(o),'operations':ops})+'\n',text=True,capture_output=True)
  try:ru=json.loads(rus.stdout)
  except Exception as e:print(i,'RUST FAIL',str(e));failures+=1;continue
  if ru.get('ok')!=True:print(i,'RUST ERROR',ru);failures+=1;continue
  rs_parse=PptxDocument.open_bytes(o.read_bytes()).to_model()
  diff=differences(sanit(py_parse),sanit(rs_parse))
  if diff is None:
   expected_svg=render_svg(PptxDocument.open_bytes(py.to_bytes()),0,960)
   svg_raw=subprocess.run([exe],input=json.dumps({'cmd':'renderSvg','path':str(o),'slideIndex':0,'fitWidthPx':960})+'\n',text=True,capture_output=True)
   actual_svg=json.loads(svg_raw.stdout).get('svg')
   if expected_svg!=actual_svg:
    diff=('SVG mismatch',expected_svg[:300],str(actual_svg)[:300])
  print(i,'PASS' if diff is None else 'DIFF',str(diff)[:270]);failures+=(diff is not None)

 if failures:
  raise SystemExit(f"{failures} operation parity cases failed")
 print(f"Validated {len(cases)} Python vs Rust PPTX operation batches")
