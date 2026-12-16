from collections.abc import Callable

from necli.infrastructure.documents.docx.generate import (
    PPR_CHILD_ORDER,
    paragraph_format_children,
    split_xml_children,
    table_cell_paragraphs_xml,
    table_width_xml,
)
from necli.infrastructure.documents.docx.scan import TAG_RE
from necli.infrastructure.documents.docx.serialization import paragraph_format_from_json
from necli.infrastructure.documents.docx.table_format import (
    BORDER_SIDES,
    border_model,
    border_xml,
    row_properties_xml,
    shading_xml,
    table_look_model,
    table_look_xml,
    table_width_properties,
    width_model,
)
from necli.infrastructure.documents.docx.table_structure import reshape_table
from necli.infrastructure.documents.docx.text_patch import patch_paragraph_texts
from necli.infrastructure.documents.docx.xml_utils import (
    attrs_of,
    escape_xml_attr,
    find_child,
    find_children,
    parse,
)


def _element_parts(*, xml: str, tag: str) -> tuple[str, list[tuple[str, str]], str]:
    """Split an element and expand a self-closing opener when needed"""
    opening = TAG_RE.match(xml)
    assert opening is not None
    opener = opening.group()

    if opener.endswith("/>"):
        return f"{opener[:-2]}>", [], f"</{tag}>"

    end = xml.rindex("</")
    return opener, split_xml_children(xml=xml[opening.end():end]), xml[end:]


def _replace_child(
    *, children: list[tuple[str, str]], tag: str, xml: str, before: tuple[str, ...] | None,
) -> None:
    """Replace a direct child or insert it before the next ordered property"""
    for index, (name, _) in enumerate(children):
        if name == tag:
            children[index] = (tag, xml)
            return

    index = next((i for i, (name, _) in enumerate(children) if name and (before is None or name in before)), len(children))
    children.insert(index, (tag, xml))


def _patch_child(
    *, xml: str, tag: str, child: str, patch: Callable[[str], str], before: tuple[str, ...] | None = None,
) -> str:
    """Patch one direct child without changing its siblings"""
    opening, children, closing = _element_parts(xml=xml, tag=tag)
    existing = next((part for name, part in children if name == child), f"<{child}/>")
    _replace_child(children=children, tag=child, xml=patch(existing), before=before)
    return f"{opening}{''.join(part for _, part in children)}{closing}"


def _patch_margins(*, xml: str, tag: str, values: dict[str, int]) -> str:
    """Update only the named sides, including logical-side spellings from Word"""
    opening, children, closing = _element_parts(xml=xml, tag=tag)
    sides = (("w:top",), ("w:left", "w:start"), ("w:bottom",), ("w:right", "w:end"))

    for index, names in enumerate(sides):
        side = names[0].removeprefix("w:")

        if side not in values:
            continue

        name = next((alias for alias in reversed(names) if any(n == alias for n, _ in children)), names[0])
        children = [(n, part) for n, part in children if n == name or n not in names]
        _replace_child(
            children=children,
            tag=name,
            xml=table_width_xml(tag=name, twips=values[side]),
            before=tuple(alias for group in sides[index + 1:] for alias in group),
        )

    return f"{opening}{''.join(part for _, part in children)}{closing}"


def _patch_paragraph_properties(xml: str, *, values: dict) -> str:
    """Merge explicit layout attributes without changing untreated properties"""
    opening, children, closing = _element_parts(xml=xml, tag="w:pPr")

    for tag, fragment in paragraph_format_children(fmt=paragraph_format_from_json(values=values)):
        if tag in ("w:spacing", "w:ind"):
            incoming = attrs_of(node=parse(xml=fragment)[0])
            original = next((part for name, part in children if name == tag), None)

            if original is not None:
                attrs = attrs_of(node=parse(xml=original)[0])

                for group in (
                    ("w:before", "w:beforeLines", "w:beforeAutospacing"),
                    ("w:after", "w:afterLines", "w:afterAutospacing"),
                    ("w:line", "w:lineRule"),
                    ("w:left", "w:start", "w:leftChars", "w:startChars"),
                    ("w:right", "w:end", "w:rightChars", "w:endChars"),
                    ("w:firstLine", "w:hanging", "w:firstLineChars", "w:hangingChars"),
                ):
                    if incoming.keys() & set(group):
                        for key in group:
                            attrs.pop(key, None)

                attrs.update(incoming)
                attributes = "".join(f' {key}="{escape_xml_attr(text=value)}"' for key, value in attrs.items())
                fragment = f"<{tag}{attributes}/>"

        _replace_child(
            children=children, tag=tag, xml=fragment,
            before=tuple(PPR_CHILD_ORDER[PPR_CHILD_ORDER.index(tag) + 1:]),
        )

    return f"{opening}{''.join(part for _, part in children)}{closing}"


def _map_children(*, xml: str, parent: str, child: str, patch: Callable[[str], str]) -> str:
    """Visit direct children and those inside content controls, but not nested tables"""
    opening, children, closing = _element_parts(xml=xml, tag=parent)

    for index, (name, part) in enumerate(children):
        if name == child:
            children[index] = (name, patch(part))
        elif name == "w:sdt":
            children[index] = (name, _map_children(xml=part, parent=name, child="w:sdtContent", patch=lambda content: _map_children(
                xml=content, parent="w:sdtContent", child=child, patch=patch,
            )))

    if not children:
        return xml

    return f"{opening}{''.join(part for _, part in children)}{closing}"


def _patch_cell_text(*, xml: str, text: str) -> str:
    """Replace plain text without discarding the paragraph or character formatting"""
    opening, children, closing = _element_parts(xml=xml, tag="w:p")
    styles = set()
    empty_run = None
    has_text_nodes = False
    error = "cell text requires one paragraph with uniform, unstructured text. Use paras to replace the cell paragraphs"

    for index, (name, run) in enumerate(children):
        if name == "w:r":
            run_open, parts, run_close = _element_parts(xml=run, tag=name)

            if any(tag not in ("", "w:rPr", "w:t", "w:tab", "w:br", "w:cr") for tag, _ in parts):
                raise ValueError(error)

            styles.add(next((part for tag, part in parts if tag == "w:rPr"), None))

            if any(tag in ("w:t", "w:tab", "w:br", "w:cr") for tag, _ in parts):
                has_text_nodes = True
            else:
                empty_run = (index, f"{run_open}{''.join(part for _, part in parts)}<w:t/>{run_close}")
        elif name not in ("", "w:pPr"):
            raise ValueError(error)

    if len(styles) > 1:
        raise ValueError(error)

    if text and not has_text_nodes and empty_run is not None:
        index, run = empty_run
        children[index] = ("w:r", run)
        xml = f"{opening}{''.join(part for _, part in children)}{closing}"

    patched = patch_paragraph_texts(entry_xml=xml, new_text=text)

    if patched is None:
        raise ValueError(error)

    return patched


def _patch_cell_content(*, xml: str, changes: dict) -> str:
    """Edit paragraphs without rewriting the cell properties or neighboring cells"""
    opening, children, closing = _element_parts(xml=xml, tag="w:tc")
    paragraph_indexes = []

    for index, (tag, _) in enumerate(children):
        if tag == "w:p":
            paragraph_indexes.append(index)
        elif tag not in ("", "w:tcPr"):
            raise ValueError("cannot replace paragraphs in a cell with nested tables or block-level controls")

    if "text" in changes:
        if len(paragraph_indexes) != 1:
            raise ValueError("cell text requires one paragraph. Use paras to replace the cell paragraphs")

        index = paragraph_indexes[0]
        children[index] = ("w:p", _patch_cell_text(xml=children[index][1], text=changes["text"]))
    else:
        paragraphs = table_cell_paragraphs_xml(cell=changes, paragraphs=changes["paras"])

        if paragraph_indexes:
            children[paragraph_indexes[0]] = ("w:p", paragraphs)

            for index in reversed(paragraph_indexes[1:]):
                del children[index]
        else:
            children.append(("w:p", paragraphs))

    return f"{opening}{''.join(part for _, part in children)}{closing}"


def _set_property(*, xml: str, parent: str, tag: str, fragment: str, order: tuple) -> str:
    """Set one property in its schema order without replacing siblings"""
    opening, children, closing = _element_parts(xml=xml, tag=parent)
    _replace_child(children=children, tag=tag, xml=fragment, before=order[order.index(tag) + 1:])
    return f'{opening}{"".join(text for _, text in children)}{closing}'


def _patch_borders(*, xml: str, tag: str, spec: dict) -> str:
    """Merge only the specified border attributes and preserve untouched edges"""
    qualified = f'w:{tag}'
    opening, children, closing = _element_parts(xml=xml, tag=qualified)
    props = border_model(node=parse(xml=xml)[0])

    for side, settings in spec.items():
        fragment = border_xml(tag=tag, borders={side: {**props.get(side, {}), **settings}})
        fragment = fragment[len(qualified) + 2:-(len(qualified) + 3)]
        name = f'w:{side}'
        alias = {'left': 'w:start', 'right': 'w:end'}.get(side)

        if alias and any(key == alias for key, _ in children):
            children = [(key, part) for key, part in children if key != name]
            fragment = fragment.replace(f'<{name} ', f'<{alias} ', 1)
            name = alias

        _replace_child(children=children, tag=name, xml=fragment, before=(*(f'w:{s}' for s in BORDER_SIDES[BORDER_SIDES.index(side) + 1:]), 'w:end', 'w:tl2br', 'w:tr2bl'))

    return f'{opening}{"".join(text for _, text in children)}{closing}'


def _resize(*, xml: str, layout: dict, available_width: int) -> str:
    """Set matching table, grid and spanned-cell widths"""
    node = parse(xml=xml)[0]
    grid = find_child(node=node, name='w:tblGrid') or {}
    columns = [int(attrs_of(node=column).get('w:w', '0')) for column in find_children(node=grid, name='w:gridCol')]

    if not columns:
        raise ValueError('table width changes require an explicit grid')

    properties = find_child(node=node, name='w:tblPr') or {}
    model = {k: v for k, v in width_model(properties=properties).items() if k in ('layout', 'width')}
    preferred = attrs_of(node=find_child(node=properties, name='w:tblW') or {})

    if preferred.get('w:type') == 'auto':
        model.setdefault('layout', 'autoFit')
    model.update(layout)

    if 'colWidthsTwips' in layout and 'width' not in layout:
        model.pop('width', None)

    if layout.get('layout') == 'autoFit' and 'width' not in layout:
        model.pop('width', None)

    preferred, mode, widths = table_width_properties(model=model, available=available_width, columns=columns)
    order = ('w:tblStyle', 'w:tblpPr', 'w:tblOverlap', 'w:bidiVisual', 'w:tblStyleRowBandSize', 'w:tblStyleColBandSize', 'w:tblW', 'w:jc', 'w:tblCellSpacing', 'w:tblInd', 'w:tblBorders', 'w:shd', 'w:tblLayout', 'w:tblCellMar', 'w:tblLook', 'w:tblCaption', 'w:tblDescription', 'w:tblPrChange')

    def properties(props: str) -> str:
        """Update the preferred width and layout without losing style properties"""
        props = _set_property(xml=props, parent='w:tblPr', tag='w:tblW', fragment=preferred, order=order)
        return _set_property(xml=props, parent='w:tblPr', tag='w:tblLayout', fragment=mode, order=order)

    def grid_widths(grid_xml: str) -> str:
        """Update the grid while retaining revision and other metadata"""
        opening, children, closing = _element_parts(xml=grid_xml, tag='w:tblGrid')
        values = iter(widths)
        updated = []

        for tag, fragment in children:
            if tag == 'w:gridCol':
                fragment = f'<w:gridCol w:w="{next(values)}"/>'

            updated.append(fragment)

        return f'{opening}{"".join(updated)}{closing}'

    def row_sizes(row: str) -> str:
        """Recalculate widths in one row using the current grid spans"""
        pr = find_child(node=parse(xml=row)[0], name='w:trPr') or {}
        i = int(attrs_of(node=find_child(node=pr, name='w:gridBefore') or {}).get('w:val', '0'))

        def cell_size(cell: str) -> str:
            """Set the cell width from the covered grid columns"""
            nonlocal i
            props = find_child(node=parse(xml=cell)[0], name='w:tcPr') or {}
            span = int(attrs_of(node=find_child(node=props, name='w:gridSpan') or {}).get('w:val', '1'))
            width = sum(widths[i:i + span])
            i += span
            return _patch_child(xml=cell, tag='w:tc', child='w:tcPr', patch=lambda properties_xml: _set_property(xml=properties_xml, parent='w:tcPr', tag='w:tcW', fragment=table_width_xml(tag='w:tcW', twips=width), order=('w:tcW', 'w:gridSpan', 'w:hMerge', 'w:vMerge', 'w:tcBorders', 'w:shd', 'w:noWrap', 'w:tcMar', 'w:textDirection', 'w:tcFitText', 'w:vAlign', 'w:hideMark', 'w:tcPrChange')))

        return _map_children(xml=row, parent='w:tr', child='w:tc', patch=cell_size)

    xml = _patch_child(xml=xml, tag='w:tbl', child='w:tblPr', patch=properties)
    xml = _patch_child(xml=xml, tag='w:tbl', child='w:tblGrid', patch=grid_widths)
    return _map_children(xml=xml, parent='w:tbl', child='w:tr', patch=row_sizes)


def patch_table(*, xml: str, layout: dict, available_width: int = 9360) -> str:
    """Apply table properties and edits to selected cells without rebuilding the table"""
    structure = layout.get('structure', [])

    if structure:
        xml = reshape_table(xml=xml, operations=structure, parts=_element_parts, patch=_patch_child, replace=_replace_child)

    if structure or layout.keys() & {'layout', 'width', 'colWidthsTwips', 'colWidthsPct'}:
        xml = _resize(xml=xml, layout=layout, available_width=available_width)

    def patch_table_properties(properties: str) -> str:
        """Merge table-wide margins and spacing"""
        if "cellSpacing" in layout:
            opening, children, closing = _element_parts(xml=properties, tag="w:tblPr")
            _replace_child(
                children=children, tag="w:tblCellSpacing",
                xml=table_width_xml(tag="w:tblCellSpacing", twips=layout["cellSpacing"]),
                before=("w:tblInd", "w:tblBorders", "w:shd", "w:tblLayout", "w:tblCellMar", "w:tblLook", "w:tblCaption", "w:tblDescription", "w:tblPrChange"),
            )
            properties = f"{opening}{''.join(part for _, part in children)}{closing}"

        if layout.get("cellMargins"):
            properties = _patch_child(
                xml=properties, tag="w:tblPr", child="w:tblCellMar",
                before=("w:tblLook", "w:tblCaption", "w:tblDescription", "w:tblPrChange"),
                patch=lambda fragment: _patch_margins(xml=fragment, tag="w:tblCellMar", values=layout["cellMargins"]),
            )

        order = ('w:tblStyle', 'w:tblpPr', 'w:tblOverlap', 'w:bidiVisual', 'w:tblStyleRowBandSize', 'w:tblStyleColBandSize', 'w:tblW', 'w:jc', 'w:tblCellSpacing', 'w:tblInd', 'w:tblBorders', 'w:shd', 'w:tblLayout', 'w:tblCellMar', 'w:tblLook', 'w:tblCaption', 'w:tblDescription', 'w:tblPrChange')

        if 'align' in layout:
            properties = _set_property(xml=properties, parent='w:tblPr', tag='w:jc', fragment=f'<w:jc w:val="{layout["align"]}"/>', order=order)

        if 'style' in layout or 'styleId' in layout:
            style_id = layout.get('styleId')
            start, children, end = _element_parts(xml=properties, tag='w:tblPr')
            default_grid = border_xml(tag='tblBorders', borders={side: {} for side in BORDER_SIDES})
            children = [(name, fragment) for name, fragment in children if fragment != default_grid]
            properties = f'{start}{"".join(fragment for _, fragment in children)}{end}'

            if 'style' in layout:
                style_id = f'Report{layout["style"].title()}'

            properties = _set_property(xml=properties, parent='w:tblPr', tag='w:tblStyle', fragment=f'<w:tblStyle w:val="{escape_xml_attr(text=style_id)}"/>', order=order)

        if 'look' in layout or 'style' in layout or 'styleId' in layout:
            old = table_look_model(node=find_child(node=parse(xml=properties)[0], name='w:tblLook') or {})
            look = table_look_xml(look={**old, **layout.get('look', {})})
            properties = _set_property(xml=properties, parent='w:tblPr', tag='w:tblLook', fragment=look, order=order)

        if 'borders' in layout:
            properties = _patch_child(xml=properties, tag='w:tblPr', child='w:tblBorders', before=order[order.index('w:tblBorders') + 1:], patch=lambda fragment: _patch_borders(xml=fragment, tag='tblBorders', spec=layout['borders']))

        return properties

    def patch_cell(cell_xml: str, changes: dict) -> str:
        """Edit one cell while keeping its other properties"""
        if "text" in changes or "paras" in changes:
            cell_xml = _patch_cell_content(xml=cell_xml, changes=changes)

        if changes.get("margins"):
            cell_xml = _patch_child(
                xml=cell_xml, tag="w:tc", child="w:tcPr",
                patch=lambda properties: _patch_child(
                    xml=properties, tag="w:tcPr", child="w:tcMar",
                    before=("w:textDirection", "w:tcFitText", "w:vAlign", "w:hideMark", "w:headers", "w:cellIns", "w:cellDel", "w:cellMerge", "w:tcPrChange"),
                    patch=lambda fragment: _patch_margins(xml=fragment, tag="w:tcMar", values=changes["margins"]),
                ),
            )

        if changes.get("format") and "paras" not in changes:
            cell_xml = _map_children(
                xml=cell_xml, parent="w:tc", child="w:p",
                patch=lambda paragraph: _patch_child(
                    xml=paragraph, tag="w:p", child="w:pPr",
                    patch=lambda properties: _patch_paragraph_properties(properties, values=changes["format"]),
                ),
            )

        if changes.keys() & {'fill', 'vAlign', 'borders'}:
            def appearance(props: str) -> str:
                """Apply local shading, vertical alignment and border overrides"""
                order = ('w:cnfStyle', 'w:tcW', 'w:gridSpan', 'w:hMerge', 'w:vMerge', 'w:tcBorders', 'w:shd', 'w:noWrap', 'w:tcMar', 'w:textDirection', 'w:tcFitText', 'w:vAlign', 'w:hideMark', 'w:headers', 'w:cellIns', 'w:cellDel', 'w:cellMerge', 'w:tcPrChange')

                if 'borders' in changes:
                    props = _patch_child(xml=props, tag='w:tcPr', child='w:tcBorders', before=order[order.index('w:tcBorders') + 1:], patch=lambda fragment: _patch_borders(xml=fragment, tag='tcBorders', spec=changes['borders']))

                if 'fill' in changes:
                    props = _set_property(xml=props, parent='w:tcPr', tag='w:shd', fragment=shading_xml(color=changes['fill']), order=order)

                if 'vAlign' in changes:
                    props = _set_property(xml=props, parent='w:tcPr', tag='w:vAlign', fragment=f'<w:vAlign w:val="{changes["vAlign"]}"/>', order=order)

                return props

            cell_xml = _patch_child(xml=cell_xml, tag='w:tc', child='w:tcPr', patch=appearance)

        return cell_xml

    if layout.keys() & {'cellSpacing', 'cellMargins', 'align', 'style', 'styleId', 'look', 'borders'}:
        xml = _patch_child(
            xml=xml, tag="w:tbl", child="w:tblPr",
            patch=patch_table_properties,
        )

    pending = {}

    for cell in layout.get("cells", []):
        coordinate = (cell["row"], cell["column"])

        if coordinate in pending:
            raise ValueError(f"combine changes for table cell at row {coordinate[0]}, column {coordinate[1]}")

        pending[coordinate] = cell

    row_properties = layout.get('rowProperties', {})
    row_formats = layout.get('rowFormats', {})
    columns = layout.get('columnFormats', {})
    header = layout.get('headerRows')
    if not (row_properties or row_formats or columns or pending or header is not None):
        return xml

    unmatched_columns = set(columns)
    row = -1

    def patch_row(row_xml: str) -> str:
        """Apply requested changes by row and cell index as shown in inspection"""
        nonlocal row
        row += 1
        column = -1
        row_spec = row_properties.get(str(row), {})

        if header is not None:
            row_spec = {**row_spec, 'repeatHeader': row < header}

        if row_spec:
            def row_properties_patch(props: str) -> str:
                """Apply only the supplied native row properties"""
                order = ('w:cnfStyle', 'w:divId', 'w:gridBefore', 'w:gridAfter', 'w:wBefore', 'w:wAfter', 'w:cantSplit', 'w:trHeight', 'w:tblHeader', 'w:tblCellSpacing', 'w:jc', 'w:hidden', 'w:ins', 'w:del', 'w:trPrChange')

                for tag, fragment in row_properties_xml(spec=row_spec).items():
                    props = _set_property(xml=props, parent='w:trPr', tag=tag, fragment=fragment, order=order)

                return props

            row_xml = _patch_child(xml=row_xml, tag='w:tr', child='w:trPr', patch=row_properties_patch, before=('w:tc', 'w:sdt'))

        def visit_cell(cell_xml: str) -> str:
            """Leave unselected cells unchanged"""
            nonlocal column

            if column >= 0:
                _, children, _ = _element_parts(xml=cell_xml, tag="w:tc")
                properties = next((part for tag, part in children if tag == "w:tcPr"), None)

                if properties is not None:
                    merge = find_child(node=parse(xml=properties)[0], name="w:hMerge")

                    if merge is not None and attrs_of(node=merge).get("w:val") != "restart":
                        return cell_xml

            column += 1
            index = str(column)
            unmatched_columns.discard(index)
            styles = (columns.get(index, {}), row_formats.get(str(row), {}), pending.pop((row, column), {}))
            changes = {}

            for layer in styles:
                for key, setting in layer.items():
                    if key == 'borders':
                        borders = changes.setdefault(key, {})

                        for side, border in setting.items():
                            borders.setdefault(side, {}).update(border)
                    elif isinstance(setting, dict) and key in ('format', 'margins'):
                        if key == 'format' and 'lineSpacing' in setting and 'lineRawTwips' not in setting:
                            changes.setdefault(key, {}).pop('lineRawTwips', None)
                            changes[key].pop('lineRule', None)

                        changes.setdefault(key, {}).update(setting)
                    else:
                        changes[key] = setting

            if not changes:
                return cell_xml

            return patch_cell(cell_xml=cell_xml, changes=changes)

        return _map_children(xml=row_xml, parent="w:tr", child="w:tc", patch=visit_cell)

    xml = _map_children(xml=xml, parent="w:tbl", child="w:tr", patch=patch_row)

    if (header is not None and header > row + 1) or any(int(i) > row for i in row_properties.keys() | row_formats.keys()):
        raise ValueError('table row properties reference a missing row')

    if unmatched_columns:
        raise ValueError(f'table column format references missing cell position {min(unmatched_columns, key=int)}')

    if pending:
        row_index, column_index = next(iter(pending))
        raise ValueError(f"table cell not found: row {row_index}, column {column_index}")

    return xml
