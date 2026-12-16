from necli.infrastructure.documents.docx.xml_utils import (
    attrs_of,
    escape_xml_attr,
    find_child,
    find_children,
)

BORDER_SIDES = ('top', 'left', 'bottom', 'right', 'insideH', 'insideV')


def border_xml(*, tag: str, borders: dict) -> str:
    """Write borders for named edges, with widths in eighths of a point"""
    sides = []

    for side in BORDER_SIDES:
        if side not in borders:
            continue

        spec = borders[side]
        style = spec.get('style', 'single')
        width = spec.get('width', 4)
        color = spec.get('color', 'auto')
        sides.append(f'<w:{side} w:val="{style}" w:sz="{width}" w:color="{color}"/>')

    return f'<w:{tag}>{"".join(sides)}</w:{tag}>'


def border_model(*, node: dict) -> dict:
    """Read explicit edge style, width and color without resolving theme colors"""
    result = {}

    for side in BORDER_SIDES:
        element = find_child(node=node, name=f'w:{side}')

        if element is None:
            alias = {'left': 'start', 'right': 'end'}.get(side)

            if alias is not None:
                element = find_child(node=node, name=f'w:{alias}')

        if element is None:
            continue

        attrs = attrs_of(node=element)
        result[side] = {}

        for key, name in (('style', 'w:val'), ('width', 'w:sz'), ('color', 'w:color')):
            if name in attrs:
                value = attrs[name]

                if key == 'width':
                    if not value.isdecimal():
                        continue

                    value = int(value)

                result[side][key] = value

    return result


def shading_xml(*, color: str | None) -> str:
    """Write an explicit fill or clear an inherited fill"""
    if color in (None, 'none'):
        return '<w:shd w:val="nil"/>'

    return f'<w:shd w:val="clear" w:color="auto" w:fill="{escape_xml_attr(text=color)}"/>'


def table_look_xml(*, look: dict) -> str:
    """Write the conditional Word table style switches"""
    flags = {'header': True, 'total': False, 'firstColumn': False, 'lastColumn': False, 'bandRows': True, 'bandColumns': False, **look}
    attributes = []

    for key, tag in dict(header='firstRow', total='lastRow', firstColumn='firstColumn', lastColumn='lastColumn', bandRows='noHBand', bandColumns='noVBand').items():
        enabled = flags[key]

        if key in ('bandRows', 'bandColumns'):
            enabled = not enabled

        attributes.append(f'w:{tag}="{int(enabled)}"')

    return f'<w:tblLook {" ".join(attributes)}/>'


def table_look_model(*, node: dict) -> dict:
    """Read explicitly enabled Word table style regions"""
    attrs = attrs_of(node=node)
    result = {}
    bitmask = attrs.get('w:val', '')

    for key, tag, mask in (
        ('header', 'firstRow', 0x20), ('total', 'lastRow', 0x40),
        ('firstColumn', 'firstColumn', 0x80), ('lastColumn', 'lastColumn', 0x100),
        ('bandRows', 'noHBand', 0x200), ('bandColumns', 'noVBand', 0x400),
    ):
        setting = attrs.get(f'w:{tag}')

        if setting is not None:
            enabled = setting in ('1', 'true', 'on')
        elif bitmask and all(char in '0123456789abcdefABCDEF' for char in bitmask):
            enabled = bool(int(bitmask, 16) & mask)
        else:
            continue

        if key in ('bandRows', 'bandColumns'):
            enabled = not enabled

        result[key] = enabled

    return result


def table_width_properties(*, model: dict, available: int, columns: list[int]) -> tuple[str, str, list[int]]:
    """Calculate preferred table width and consistent column widths for a section"""
    width = model.get('width')
    total = available
    layout = model.get('layout', 'fixed')

    if width and width['unit'] == 'twips':
        total = width['value']
        preference = f'<w:tblW w:w="{total}" w:type="dxa"/>'
    elif width:
        total = round(available * width['value'] / 100)
        preference = f'<w:tblW w:w="{round(width["value"] * 50)}" w:type="pct"/>'
    elif 'colWidthsTwips' in model:
        widths = model['colWidthsTwips']

        if len(widths) != len(columns):
            raise ValueError('table column widths must match the column count')

        preference = f'<w:tblW w:w="{sum(widths)}" w:type="dxa"/>'
        return preference, f'<w:tblLayout w:type="{layout.lower()}"/>', widths
    elif layout == 'autoFit':
        preference = '<w:tblW w:w="0" w:type="auto"/>'
    else:
        preference = '<w:tblW w:w="5000" w:type="pct"/>'

    if total < len(columns):
        raise ValueError('table width is too small for its column count')

    ratios = model.get('colWidthsTwips', model.get('colWidthsPct', columns))

    if len(ratios) != len(columns) or sum(ratios) <= 0:
        raise ValueError('table column widths must match the column count and have a positive sum')

    widths = []
    previous = 0
    cumulative = 0
    ratio_sum = sum(ratios)

    for index, ratio in enumerate(ratios):
        cumulative += ratio
        end = round(total * cumulative / ratio_sum)
        end = max(previous + 1, min(end, total - len(ratios) + index + 1))
        widths.append(end - previous)
        previous = end

    return preference, f'<w:tblLayout w:type="{layout.lower()}"/>', widths


def width_model(*, properties: dict) -> dict:
    """Read table width, layout and alignment from explicit properties"""
    result = {}
    width = attrs_of(node=find_child(node=properties, name='w:tblW') or {})
    amount = width.get('w:w', '')

    if amount.isdecimal():
        if width.get('w:type') == 'pct':
            result['width'] = {'unit': 'percent', 'value': int(amount) / 50}
        elif width.get('w:type') == 'dxa':
            result['width'] = {'unit': 'twips', 'value': int(amount)}

    for key, tag in (('layout', 'tblLayout'), ('align', 'jc'), ('styleId', 'tblStyle')):
        attrs = attrs_of(node=find_child(node=properties, name=f'w:{tag}') or {})
        value = attrs.get('w:val', attrs.get('w:type'))

        if value is not None:
            if value == 'autofit':
                value = 'autoFit'

            result[key] = value

    if result.get('styleId') in {'ReportGrid', 'ReportStriped', 'ReportMinimal', 'ReportAcademic'}:
        result['style'] = result['styleId'].removeprefix('Report').lower()

    return result


def table_styles_xml(*, styles_xml: str, presets: set[str]) -> str:
    """Add any requested native table styles without replacing existing definitions"""
    styles = []

    for preset in sorted(presets):
        style_id = f'Report{preset.title()}'

        if f'w:styleId="{style_id}"' in styles_xml:
            continue

        borders = {side: {'style': 'nil'} for side in BORDER_SIDES}
        header, total = '', ''
        band = ''

        if preset == 'grid':
            borders = {side: {'color': '8497B0'} for side in BORDER_SIDES}
            header = shading_xml(color='D9E5F4')
        elif preset == 'striped':
            header = shading_xml(color='CADCF2')
            total = shading_xml(color='E0EAF7')
            band = shading_xml(color='F0F5FB')
        elif preset == 'minimal':
            borders['insideH'] = {'color': 'D0D5DD'}
        else:
            borders['top'] = {'width': 8, 'color': '000000'}
            borders['bottom'] = {'width': 8, 'color': '000000'}
            header = border_xml(tag='tcBorders', borders={'bottom': {'width': 6, 'color': '000000'}})

        regions = (
            f'<w:tblStylePr w:type="firstRow"><w:rPr><w:b/></w:rPr><w:tcPr>{header}</w:tcPr></w:tblStylePr>'
            f'<w:tblStylePr w:type="lastRow"><w:rPr><w:b/></w:rPr><w:tcPr>{total}</w:tcPr></w:tblStylePr>'
        )

        if band:
            regions += ''.join(f'<w:tblStylePr w:type="{region}"><w:tcPr>{band}</w:tcPr></w:tblStylePr>' for region in ('band1Horz', 'band1Vert'))

        styles.append(f'<w:style w:type="table" w:styleId="{style_id}"><w:name w:val="Report {preset.title()}"/><w:tblPr>{border_xml(tag="tblBorders", borders=borders)}</w:tblPr>{regions}</w:style>')

    return styles_xml.replace('</w:styles>', ''.join(styles) + '</w:styles>', 1)


def row_format_model(*, row: dict) -> dict:
    """Read row pagination and height properties"""
    properties = find_child(node=row, name='w:trPr') or {}
    result = {}

    for key, tag in (('repeatHeader', 'tblHeader'), ('cantSplit', 'cantSplit')):
        flag = find_child(node=properties, name=f'w:{tag}')

        if flag is not None:
            result[key] = attrs_of(node=flag).get('w:val') not in ('0', 'false', 'off')

    height = attrs_of(node=find_child(node=properties, name='w:trHeight') or {})

    if height.get('w:val', '').isdecimal():
        result['height'] = int(height['w:val'])
        result['heightRule'] = height.get('w:hRule', 'atLeast')

    return result


def row_properties_xml(*, spec: dict) -> dict:
    """Build the native row property elements represented by the edit model"""
    result = {}

    for key, tag in (('cantSplit', 'cantSplit'), ('repeatHeader', 'tblHeader')):
        if key in spec:
            val = ''

            if not spec[key]:
                val = ' w:val="0"'

            result[f'w:{tag}'] = f'<w:{tag}{val}/>'

    if 'height' in spec:
        result['w:trHeight'] = f'<w:trHeight w:val="{spec["height"]}" w:hRule="{spec.get("heightRule", "atLeast")}"/>'

    order = ('w:cantSplit', 'w:trHeight', 'w:tblHeader')
    return {tag: result[tag] for tag in order if tag in result}


def row_header_count(*, table: dict) -> int:
    """Count the leading row group that repeats at page boundaries"""
    total = 0

    for row in find_children(node=table, name='w:tr'):
        if not row_format_model(row=row).get('repeatHeader'):
            break

        total += 1

    return total
