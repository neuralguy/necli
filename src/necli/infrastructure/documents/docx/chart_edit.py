import base64
import io
import posixpath
import re
from xml.dom import Node, minidom
from zipfile import ZipFile

from necli.infrastructure.documents.docx.chart import (
    CHART_WORKBOOK_REL_TYPE,
    build_chart_part_xml,
    chart_data_columns,
    parse_chart_part_xml,
    patch_chart_part_xml,
)
from necli.infrastructure.documents.docx.xml_utils import EMU_PER_PX


def _elements(node):
    """Return the direct element children"""
    return [child for child in node.childNodes if child.nodeType == Node.ELEMENT_NODE]


def _child(node, name):
    """Find one direct child by qualified name"""
    return next((child for child in _elements(node=node) if child.tagName == name), None)


def _set_child(node, name, source, before=()):
    """Replace or insert a chart property while keeping unrelated siblings"""
    old = _child(node=node, name=name)

    if source is not None:
        source = node.ownerDocument.importNode(source, True)

        if old is not None:
            node.replaceChild(source, old)
        else:
            anchor = next((child for child in _elements(node=node) if child.tagName in before), None)
            node.insertBefore(source, anchor)
    elif old is not None:
        node.removeChild(old)


def _merge(target, changes):
    """Apply a partial nested style specification"""
    result = dict(target)

    for key, setting in changes.items():
        if isinstance(setting, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(target=result[key], changes=setting)
        else:
            result[key] = setting

    return result


def _chart_series(dom):
    """Return series in the order used by the chart data model"""
    series = list(dom.getElementsByTagName('c:ser'))
    indexes = [_child(node=node, name='c:idx') for node in series]

    if all(index is not None and index.getAttribute('val').isdigit() for index in indexes):
        return [node for _, node in sorted(zip((int(index.getAttribute('val')) for index in indexes), series, strict=True), key=lambda pair: pair[0])]

    return series


def _patch_style(*, dom, template, changes: dict, series_changes: list) -> None:
    """Patch requested formatting only, retaining custom siblings and extensions"""
    chart = dom.getElementsByTagName('c:chart')[0]
    new_chart = template.getElementsByTagName('c:chart')[0]

    for key, tag, before in (
        ('legend', 'c:legend', ('c:plotVisOnly', 'c:dispBlanksAs', 'c:showDLblsOverMax', 'c:extLst')),
        ('blanks', 'c:dispBlanksAs', ('c:showDLblsOverMax', 'c:extLst')),
        ('title', 'c:autoTitleDeleted', ('c:view3D', 'c:floor', 'c:sideWall', 'c:backWall', 'c:plotArea')),
    ):
        if key not in changes:
            continue

        source = _child(node=new_chart, name=tag)
        old = _child(node=chart, name=tag)

        if key == 'legend' and source is not None and old is not None:
            subchanges = changes[key]

            for prop, subtag, subsequent in (
                ('position', 'c:legendPos', ('c:legendEntry', 'c:layout', 'c:overlay', 'c:spPr', 'c:txPr', 'c:extLst')),
                ('overlay', 'c:overlay', ('c:spPr', 'c:txPr', 'c:extLst')),
            ):
                if isinstance(subchanges, bool) or prop in subchanges:
                    _set_child(node=old, name=subtag, source=_child(node=source, name=subtag), before=subsequent)
        else:
            _set_child(node=chart, name=tag, source=source, before=before)

    if changes.get('title') == '':
        _set_child(node=chart, name='c:title', source=None)

    plot = _child(node=chart, name='c:plotArea')
    new_plot = _child(node=new_chart, name='c:plotArea')
    groups = [node for node in _elements(node=plot) if node.tagName.endswith('Chart')]
    new_groups = [node for node in _elements(node=new_plot) if node.tagName.endswith('Chart')]

    if 'labels' in changes:
        for group, source in zip(groups, new_groups, strict=True):
            label = _child(node=source, name='c:dLbls')
            old = _child(node=group, name='c:dLbls')

            if old is None:
                _set_child(node=group, name='c:dLbls', source=label, before=('c:gapWidth', 'c:overlap', 'c:dropLines', 'c:hiLowLines', 'c:upDownBars', 'c:marker', 'c:smooth', 'c:axId', 'c:firstSliceAng', 'c:holeSize', 'c:extLst'))
            else:
                for key, tag in dict(value='showVal', category='showCatName', series='showSerName', percent='showPercent', position='dLblPos', numberFormat='numFmt').items():
                    if key in changes['labels']:
                        name = f'c:{tag}'
                        source_child = _child(node=label, name=name)
                        template_order = [node.tagName for node in _elements(node=label)]
                        after = (*template_order[template_order.index(name) + 1:], 'c:separator', 'c:showLeaderLines', 'c:leaderLines', 'c:extLst')
                        _set_child(node=old, name=name, source=source_child, before=after)

    if changes.get('axes'):
        axes = [node for node in _elements(node=plot) if node.tagName in ('c:catAx', 'c:valAx', 'c:dateAx')]
        new_axes = [node for node in _elements(node=new_plot) if node.tagName in ('c:catAx', 'c:valAx')]
        primary_ids = [child.getAttribute('val') for child in _elements(node=groups[0]) if child.tagName == 'c:axId']
        axes_by_id = {_child(node=axis, name='c:axId').getAttribute('val'): axis for axis in axes}

        for key, settings in changes['axes'].items():
            index = ('x', 'y', 'secondaryY').index(key)
            axis = None

            if index < len(primary_ids) and index < 2:
                axis = axes_by_id.get(primary_ids[index])
            elif index == 2:
                axis = next((candidate for axis_id, candidate in axes_by_id.items() if axis_id not in primary_ids and candidate.tagName == 'c:valAx'), None)
                index = 3

            if axis is None or index >= len(new_axes):
                raise ValueError(f'chart has no {key} axis')

            source = new_axes[index]
            for prop, tag in dict(title='title', numberFormat='numFmt', gridlines='majorGridlines', majorUnit='majorUnit').items():
                if prop in settings:
                    name = f'c:{tag}'
                    axis_order = ('c:axId', 'c:scaling', 'c:delete', 'c:axPos', 'c:majorGridlines', 'c:minorGridlines', 'c:title', 'c:numFmt', 'c:majorTickMark', 'c:minorTickMark', 'c:tickLblPos', 'c:spPr', 'c:txPr', 'c:crossAx', 'c:crosses', 'c:crossesAt', 'c:crossBetween', 'c:majorUnit', 'c:minorUnit', 'c:dispUnits', 'c:extLst')
                    _set_child(node=axis, name=name, source=_child(node=source, name=name), before=axis_order[axis_order.index(name) + 1:])

            for prop, later in (('max', ('c:min', 'c:extLst')), ('min', ('c:extLst',))):
                if prop in settings:
                    _set_child(node=_child(node=axis, name='c:scaling'), name=f'c:{prop}', source=_child(node=_child(node=source, name='c:scaling'), name=f'c:{prop}'), before=later)

    for old, new, settings in zip(_chart_series(dom=dom), _chart_series(dom=template), series_changes, strict=False):
        shape = _child(node=new, name='c:spPr')

        if settings.keys() & {'color', 'lineWidth'}:
            existing = _child(node=old, name='c:spPr')

            if existing is None:
                _set_child(node=old, name='c:spPr', source=shape, before=('c:invertIfNegative', 'c:marker', 'c:dPt', 'c:dLbls', 'c:trendline', 'c:errBars', 'c:cat', 'c:val', 'c:xVal', 'c:yVal'))
            else:
                if 'color' in settings:
                    for fill in ('a:noFill', 'a:gradFill', 'a:blipFill', 'a:pattFill', 'a:grpFill'):
                        _set_child(node=existing, name=fill, source=None)

                    _set_child(node=existing, name='a:solidFill', source=_child(node=shape, name='a:solidFill'), before=('a:ln', 'a:effectLst', 'a:effectDag', 'a:scene3d', 'a:sp3d', 'a:extLst'))

                line = _child(node=existing, name='a:ln')
                new_line = _child(node=shape, name='a:ln')

                if line is None:
                    _set_child(node=existing, name='a:ln', source=new_line, before=('a:effectLst', 'a:effectDag', 'a:scene3d', 'a:sp3d', 'a:extLst'))
                else:
                    if 'lineWidth' in settings:
                        line.setAttribute('w', new_line.getAttribute('w'))

                    if 'color' in settings:
                        for fill in ('a:noFill', 'a:gradFill', 'a:pattFill'):
                            _set_child(node=line, name=fill, source=None)

                        _set_child(node=line, name='a:solidFill', source=_child(node=new_line, name='a:solidFill'), before=tuple(child.tagName for child in _elements(node=line)))

        if 'marker' in settings:
            marker = _child(node=new, name='c:marker')

            if marker is None:
                raise ValueError('markers require line or scatter series')

            _set_child(node=old, name='c:marker', source=marker, before=('c:dPt', 'c:dLbls', 'c:trendline', 'c:errBars', 'c:cat', 'c:val', 'c:xVal', 'c:yVal'))

        if 'pointColors' in settings:
            for node in _elements(node=old):
                if node.tagName == 'c:dPt' and _child(node=node, name='c:idx').getAttribute('val') in settings['pointColors']:
                    old.removeChild(node)

            anchor = next((child for child in _elements(node=old) if child.tagName in ('c:dLbls', 'c:trendline', 'c:errBars', 'c:cat', 'c:val', 'c:xVal', 'c:yVal', 'c:extLst')), None)

            for point in _elements(node=new):
                if point.tagName == 'c:dPt' and _child(node=point, name='c:idx').getAttribute('val') in settings['pointColors']:
                    old.insertBefore(old.ownerDocument.importNode(point, True), anchor)


def _workbook_updates(*, package: ZipFile, path: str, dom, updated, patch: dict, series_changes: list) -> tuple[str, str]:
    """Write new chart values to the same workbook cells its formulas reference"""
    external = dom.getElementsByTagName('c:externalData')

    if len(external) != 1:
        raise ValueError('chart data edits require an embedded XLSX workbook')

    folder, file_name = posixpath.split(path)
    rels_path = posixpath.join(folder, '_rels', f'{file_name}.rels')

    if rels_path not in package.namelist():
        raise ValueError('chart data edits require an embedded XLSX workbook')

    relationships = minidom.parseString(package.read(rels_path))
    ref = external[0].getAttribute('r:id')
    rel = next((node for node in _elements(node=relationships.documentElement) if node.getAttribute('Id') == ref), None)

    if rel is None or rel.getAttribute('TargetMode') == 'External' or rel.getAttribute('Type') != CHART_WORKBOOK_REL_TYPE:
        raise ValueError('chart data edits require an embedded XLSX workbook')

    target = rel.getAttribute('Target')
    name = posixpath.normpath(posixpath.join(folder, target)).lstrip('/')

    if not name.lower().endswith('.xlsx') or name not in package.namelist():
        raise ValueError('chart data edits require an embedded XLSX workbook')

    from openpyxl import load_workbook

    workbook = load_workbook(filename=io.BytesIO(package.read(name)))
    writes = {}

    for old, new, settings in zip(_chart_series(dom=dom), _chart_series(dom=updated), series_changes, strict=True):
        for key, tags in dict(name=('c:tx',), categories=('c:cat',), xValues=('c:xVal',), values=('c:val', 'c:yVal')).items():
            if key not in settings and not (key == 'categories' and key in patch):
                continue

            source = next(iter(child for child in _elements(node=old) if child.tagName in tags), None)
            changed = next(iter(child for child in _elements(node=new) if child.tagName in tags), None)

            if source is None or changed is None:
                raise ValueError(f'chart does not have a supported {key} reference')

            formulas = source.getElementsByTagName('c:f')

            if not formulas:
                raise ValueError(f'chart {key} data has no workbook reference')

            formula = formulas[0].firstChild.data
            # Match a worksheet name and an absolute cell or a one-column absolute Excel range
            match = re.fullmatch(r"(?:'((?:[^']|'')+)'|([^!]+))!\$([A-Z]+)\$([1-9]\d*)(?::\$\3\$([1-9]\d*))?", formula)

            if match is None:
                raise ValueError(f'unsupported chart workbook reference: {formula}')

            sheet_name = (match[1] or match[2]).replace("''", "'")

            if sheet_name not in workbook.sheetnames:
                raise ValueError(f'chart references unknown sheet {sheet_name}')

            start, end = int(match[4]), int(match[5] or match[4])
            cells = settings.get(key)

            if key == 'categories':
                cells = patch[key]
            elif key == 'name':
                cells = [cells]

            for offset in range(max(end - start + 1, len(cells))):
                cell = workbook[sheet_name][f'{match[3]}{start + offset}']
                identity = (sheet_name, cell.coordinate)
                cell_value = None

                if offset < len(cells):
                    cell_value = cells[offset]

                if (identity in writes and writes[identity] != cell_value) or (start + offset > end and cell.value is not None and cell.value != cell_value):
                    raise ValueError(f'chart data edit would overwrite unrelated data at {sheet_name}!{cell.coordinate}')

                writes[identity] = cell_value

    for (sheet, coordinate), cell_value in writes.items():
        cell = workbook[sheet][coordinate]
        cell.value = cell_value

        if isinstance(cell_value, str):
            cell.data_type = 's'

    output = io.BytesIO()
    workbook.save(filename=output)
    return name, base64.b64encode(output.getvalue()).decode('ascii')


def edit_chart_parts(*, package: ZipFile, path: str, changes: dict) -> tuple[str, dict]:
    """Patch one existing chart and stage its workbook update with the chart XML"""
    xml = package.read(path).decode('utf-8')
    current = parse_chart_part_xml(xml=xml, part_path=path)
    original = minidom.parseString(xml)
    patch = {key: changes[key] for key in ('title', 'categories') if key in changes}
    requested = changes.get('series', [])

    if len(requested) > len(current['series']):
        raise ValueError('too many series patches')

    ordered = _chart_series(dom=original)
    xml_order = list(original.getElementsByTagName('c:ser'))
    format_keys = {'color', 'lineWidth', 'marker', 'pointColors'}
    data_keys = {'name', 'values', 'xValues'}
    series_changes = requested + [{} for _ in range(len(ordered) - len(requested))]
    patch['series'] = [{k: v for k, v in series_changes[ordered.index(node)].items() if k in data_keys} for node in xml_order]
    patch['resizeReferences'] = True
    updated_xml = patch_chart_part_xml(xml=xml, patch=patch)
    data_changed = 'categories' in changes or any(item.keys() & data_keys for item in requested)
    style_changes = {key: changes[key] for key in ('title', 'legend', 'labels', 'axes', 'blanks') if key in changes}
    result = {}

    if data_changed or style_changes or any(item.keys() & format_keys for item in requested):
        model = parse_chart_part_xml(xml=updated_xml, part_path=path)
        model.pop('originalXml', None)
        model = _merge(target=model, changes={key: setting for key, setting in style_changes.items() if key != 'title'})

        if 'labels' in changes and model['kind'] == 'combo':
            for item in model['series']:
                if 'labels' in item:
                    item['labels'] = _merge(target=item['labels'], changes=changes['labels'])
        model['series'] = [_merge(target=item, changes={key: value for key, value in settings.items() if key in format_keys}) for item, settings in zip(model['series'], series_changes, strict=True)]
        dom = minidom.parseString(updated_xml)

        if data_changed:
            chart_data_columns(chart=model)
            name, payload = _workbook_updates(package=package, path=path, dom=original, updated=dom, patch=patch, series_changes=series_changes)
            result[name] = payload

        if style_changes or any(item.keys() & format_keys for item in requested):
            template_model = model

            if model['kind'] == 'other' and not (style_changes.keys() - {'title', 'legend', 'blanks'}) and not any(item.keys() & format_keys for item in requested):
                template_model = {**model, 'kind': 'line', 'series': [{'values': [0]}], 'categories': [''], 'axes': {}}

            template = minidom.parseString(build_chart_part_xml(chart=template_model))
            _patch_style(dom=dom, template=template, changes=style_changes, series_changes=series_changes)
            updated_xml = dom.toxml()

    return updated_xml, result


def patch_chart_drawing(*, xml: str, changes: dict) -> str:
    """Change drawing dimensions and paragraph alignment in place"""
    for key, attr in (('widthPx', 'cx'), ('heightPx', 'cy')):
        if key in changes:
            size = max(1, round(changes[key] * EMU_PER_PX))
            # Match the requested size attribute inside a Word drawing extent
            xml = re.sub(rf'(<wp:extent\b[^>]*\b{attr}=)["\']\d+["\']', lambda match, size=size: f'{match[1]}"{size}"', xml, count=1)

    if 'align' in changes:
        alignment = f'<w:jc w:val="{changes["align"]}"/>'
        # Match an explicit paragraph justification or an opening paragraph property tag
        if re.search(r'<w:jc\b[^>]*/>', xml):
            xml = re.sub(r'<w:jc\b[^>]*/>', alignment, xml, count=1)
        elif '<w:pPr/>' in xml:
            xml = xml.replace('<w:pPr/>', f'<w:pPr>{alignment}</w:pPr>', 1)
        elif '</w:pPr>' in xml:
            # Match the properties ordered after justification in a paragraph
            xml = re.sub(r'<w:(?:textDirection|textAlignment|textboxTightWrap|outlineLvl|divId|cnfStyle|rPr|sectPr|pPrChange)\b|</w:pPr>', lambda match: alignment + match[0], xml, count=1)
        else:
            # Match the opening paragraph that contains the chart drawing
            xml = re.sub(r'<w:p(?=[\s>])[^>]*>', lambda match: f'{match[0]}<w:pPr>{alignment}</w:pPr>', xml, count=1)

    return xml
