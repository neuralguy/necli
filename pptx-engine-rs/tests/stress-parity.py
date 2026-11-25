"""Reproducible differential stress test for independent PPTX operation chains."""
import base64
import json
import os
import pathlib
import random
import subprocess
import tempfile

from necli.infrastructure.documents.pptx.engine import PptxDocument
from necli.infrastructure.documents.pptx.operations import apply_operation
from necli.infrastructure.documents.pptx.render import render_svg

SEED = int(os.environ.get("PPTX_STRESS_SEED", "241017"))
CASES = int(os.environ.get('PPTX_STRESS_CASES', '50'))
STEPS = 9
RNG = random.Random(SEED)
PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg=='
BIN = os.environ.get('PPTX_RUST_BINARY', 'target/debug/pptx-engine')


def run(cmd):
    out = subprocess.run([BIN], input=json.dumps(cmd, ensure_ascii=False) + '\n',
                         capture_output=True, text=True, check=True)
    result = json.loads(out.stdout)
    assert result['ok'], (cmd, result)
    return result


def clean(value):
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()
                if k not in ('anchor', 'body_prefix', 'body_suffix', 'dirty', 'structure_dirty')}
    if isinstance(value, list):
        return [clean(v) for v in value]
    return value


def first_difference(a, b, prefix=''):
    if type(a) != type(b):
        return (prefix, a, b)
    if isinstance(a, dict):
        for k in a.keys() | b.keys():
            if k not in a or k not in b:
                return (prefix + '/' + k, a.get(k, 'MISSING'), b.get(k, 'MISSING'))
            diff = first_difference(a[k], b[k], prefix + '/' + k)
            if diff:
                return diff
    elif isinstance(a, list):
        if len(a) != len(b):
            return (prefix + '/length', len(a), len(b))
        for i, (x, y) in enumerate(zip(a, b)):
            diff = first_difference(x, y, prefix + '/' + str(i))
            if diff:
                return diff
    elif a != b:
        return (prefix, a, b)
    return None


def generate_op(doc):
    slides = doc.deck.slides
    idx = RNG.randrange(len(slides))
    slide = slides[idx]
    top = slide.elements
    all_elements = list(slide.elements)
    for e in list(slide.elements):
        all_elements.extend(e.children)
        for child in e.children:
            all_elements.extend(child.children)
    with_text = [e for e in all_elements if e.text]
    shape = [e for e in all_elements if e.type in ('shape', 'text', 'picture')]
    tables = [e for e in all_elements if e.type == 'table']
    pictures = [e for e in all_elements if e.type == 'picture']
    transformable = [e for e in all_elements if e.type in ('shape','text','picture','group','table')]
    actions = ['add_shape', 'add_text', 'add_table', 'add_picture', 'replace_all',
               'insert_blank_slide', 'duplicate_slide', 'move_slide', 'set_slide_background',
               'set_slide_hidden', 'set_slide_size']
    if len(slides) >= 4:
        actions.remove('insert_blank_slide')
        actions.remove('duplicate_slide')
    if len(slides) > 1:
        actions.append('delete_slide')
    if all_elements:
        actions += ['delete_element']
    if transformable:
        actions.append('transform')
    if shape:
        actions += ['set_fill', 'set_stroke']
    if with_text:
        actions += ['set_text', 'set_font', 'set_paragraph_format']
    if tables:
        actions.append('edit_table_cell')
    if pictures:
        actions += ['set_picture_crop', 'set_picture_opacity']
    if len(top) >= 2:
        actions.append('group')
    if any(e.type == 'group' for e in top):
        actions.append('ungroup')
    action = RNG.choice(actions)
    op = {'op': action, 'slide_index': idx}
    if action == 'add_shape':
        op['shape'] = RNG.choice(['rect','ellipse','roundRect','triangle','diamond','chevron'])
        op['text'] = RNG.choice(['A & B','title','Hello','🐈'])
        op['transform'] = {'x': RNG.randint(0,1000000), 'y':RNG.randint(0,1000000),
                           'cx':RNG.randint(500000,4500000), 'cy':RNG.randint(350000,1500000)}
        op['fill'] = {'type':'solid','color':RNG.choice(['#FFFFFF','#336699','#CC220099'])}
    elif action == 'add_text':
        op['text'] = RNG.choice(['Alpha BETA','abc abc','Hello & world','Quote: \'text\'','🐈\n猫'])
        op['style'] = {'font_size': RNG.choice([12,18,24,32]), 'color': '#123456'}
        op['transform'] = {'x':RNG.randint(0,2000000),'y':0,'cx':2500000,'cy':950000}
    elif action == 'add_table':
        op['rows'] = RNG.choice([[['a','b'],['c','d']],[[True,None],[14,8.5]], [['Hi', ['a',1]]]])
        if RNG.getrandbits(1):
            op['col_widths'] = []
            op['row_heights'] = []
    elif action == 'add_picture':
        op.update(extension='png',data_base64=PNG,transform={'x':10000,'y':25000,'cx':1200000,'cy':1400000})
    elif action == 'replace_all':
        op.update(search=RNG.choice(['a','Hello','abc','title']),replacement=RNG.choice(['X','Done','🐈']),case_sensitive=bool(RNG.getrandbits(1)))
    elif action in ('duplicate_slide',):
        op['clear_text'] = bool(RNG.getrandbits(1))
    elif action == 'insert_blank_slide':
        op['slide_index'] = RNG.randint(0,len(slides))
    elif action == 'move_slide':
        op = {'op':action,'from_index': idx, 'to_index': RNG.randrange(len(slides))}
    elif action == 'delete_slide':
        pass
    elif action == 'set_slide_background':
        op['color'] = RNG.choice(['#336699','#FFFFCC','#AABBCC44'])
    elif action == 'set_slide_hidden':
        op['hidden'] = bool(RNG.getrandbits(1))
    elif action == 'set_slide_size':
        op = {'op':action,'cx':RNG.randint(9000000,16000000),'cy':RNG.randint(6000000,12000000)}
    elif action == 'group':
        op['element_ids'] = [e.id for e in RNG.sample(top, 2)]
    elif action == 'ungroup':
        op['element_id'] = RNG.choice([e for e in top if e.type == 'group']).id
    elif action == 'delete_element':
        op['element_id'] = RNG.choice(all_elements).id
    elif action == 'transform':
        op['element_id'] = RNG.choice(transformable).id
        op['patch'] = {RNG.choice(['x','y','rot','flip_h']): RNG.randint(0,750000)}
    elif action in ('set_fill','set_stroke'):
        op['element_id'] = RNG.choice(shape).id
        if action == 'set_fill':
            op['fill'] = {'type':'solid','color':'#5599AB'}
        else:
            op['stroke'] = {'fill':{'type':'solid','color':'#332211'},'width':19050}
    elif action in ('set_text','set_font','set_paragraph_format'):
        op['element_id'] = RNG.choice(with_text).id
        if action == 'set_text':
            op.update(text=RNG.choice(['C++','Python','abc &def']),replace_all=bool(RNG.getrandbits(1)))
        elif action == 'set_font':
            op['patch'] = {'bold':bool(RNG.getrandbits(1)), 'color':'#998877', 'font_size':12}
        else:
            op['patch'] = {'align':RNG.choice(['center','left','right']),'space_after':5}
    elif action == 'edit_table_cell':
        e = RNG.choice(tables)
        op.update(element_id=e.id,row=0,column=0,text='Edited')
    elif action == 'set_picture_crop':
        op.update(element_id=RNG.choice(pictures).id,src_rect={'l':0.1,'r':0.05})
    elif action == 'set_picture_opacity':
        op.update(element_id=RNG.choice(pictures).id,opacity=0.65)
    return op


with tempfile.TemporaryDirectory(prefix='pptx-stress-') as dirname:
    folder = pathlib.Path(dirname)
    fixture = os.environ.get('PPTX_STRESS_FIXTURE')
    if fixture:
        subprocess.run(['python3', 'tests/fixtures-generator.py', str(folder)], check=True)
        original = (folder / f'{fixture}.pptx').read_bytes()
    else:
        original = PptxDocument.create_blank().to_bytes()
    base = folder / 'original.pptx'
    base.write_bytes(original)
    for case in range(CASES):
        doc = PptxDocument.open_bytes(original)
        ops, expected_results = [], []
        for step in range(STEPS):
            op = generate_op(doc)
            try:
                result = apply_operation(doc, op)
            except Exception as exc:
                raise AssertionError((case, step, ops, op, str(exc))) from exc
            result['index'] = step
            ops.append(op)
            expected_results.append(result)
        python_doc = PptxDocument.open_bytes(doc.to_bytes())
        output = folder / 'rust.pptx'
        actual = run({'cmd':'apply','path':str(base),'out':str(output),'operations':ops})
        assert actual['results'] == expected_results, (case, ops, actual['results'], expected_results)
        rust_doc = PptxDocument.open_bytes(output.read_bytes())
        diff = first_difference(clean(python_doc.to_model()),clean(rust_doc.to_model()))
        assert diff is None, (case, ops, diff)
        for i in range(len(python_doc.deck.slides)):
            svg = run({'cmd':'renderSvg','path':str(output),'slideIndex':i,'fitWidthPx':720})['svg']
            assert svg == render_svg(python_doc,i,720), (case, ops, i, 'SVG mismatch')
        print('PASS', case, 'slides', len(python_doc.deck.slides), 'operations', len(ops))
    print('Validated', CASES, 'seeded chains of', STEPS, 'operations with seed', SEED)
