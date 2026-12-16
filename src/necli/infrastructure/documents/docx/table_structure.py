from collections.abc import Callable

from necli.infrastructure.documents.docx.generate import table_cell_xml
from necli.infrastructure.documents.docx.xml_utils import attrs_of, find_child, parse


def reshape_table(*, xml: str, operations: list, parts: Callable, patch: Callable, replace: Callable) -> str:
    """Change the grid while retaining the XML of unaffected rows and cells"""
    opening, children, closing = parts(xml=xml, tag='w:tbl')
    grid = next((part for tag, part in children if tag == 'w:tblGrid'), None)

    if not grid:
        raise ValueError('table structure edits require an explicit grid')

    grid_open, grid_children, grid_close = parts(xml=grid, tag='w:tblGrid')
    widths = [int(attrs_of(node=parse(xml=part)[0]).get('w:w', '0')) for tag, part in grid_children if tag == 'w:gridCol']
    rows = []
    rectangles = []
    active = {}

    for tag, part in children:
        if tag in ('', 'w:tblPr', 'w:tblGrid'):
            continue

        if tag != 'w:tr':
            raise ValueError('table structure edits do not support wrapped rows')

        start, row_parts, end = parts(xml=part, tag='w:tr')
        rows.append((start, [(tag, part) for tag, part in row_parts if tag != 'w:tc'], end))
        row_index = len(rows) - 1
        column = 0
        continuing = {}

        for name, cell in row_parts:
            if name in ('', 'w:trPr', 'w:tblPrEx'):
                continue

            if name != 'w:tc':
                raise ValueError('table structure edits do not support wrapped cells')

            properties = find_child(node=parse(xml=cell)[0], name='w:tcPr') or {}

            if find_child(node=properties, name='w:hMerge') is not None:
                raise ValueError('table structure edits require gridSpan instead of legacy hMerge')

            span = int(attrs_of(node=find_child(node=properties, name='w:gridSpan') or {}).get('w:val', '1'))
            merge = find_child(node=properties, name='w:vMerge')
            end_column = column + span

            if merge is not None and attrs_of(node=merge).get('w:val') != 'restart':
                rectangle = active.get((column, end_column))

                if rectangle is None:
                    raise ValueError('invalid vertical merge in table grid')

                rectangle['bottom'] += 1
                rectangle['continuations'].append(cell)
                continuing[(column, end_column)] = rectangle
            else:
                rectangle = dict(top=row_index, bottom=row_index + 1, left=column, right=end_column, xml=cell, continuations=[])
                rectangles.append(rectangle)

                if merge is not None:
                    continuing[(column, end_column)] = rectangle

            column = end_column

        if column != len(widths):
            raise ValueError('table structure edits require rows spanning the complete grid')

        active = continuing

    def blank(*, row: int, column: int, cell: dict | None = None) -> dict:
        """Create a grid cell with supplied content or an empty paragraph"""
        return dict(top=row, bottom=row + 1, left=column, right=column + 1, xml=table_cell_xml(cell=cell or {'paras': ['']}, width=widths[column]), continuations=[])

    for operation in operations:
        kind = operation['op']

        if kind in ('insertRow', 'deleteRow', 'insertColumn', 'deleteColumn'):
            row_axis = kind.endswith('Row')
            insert = kind.startswith('insert')
            sequence, start_key, end_key = widths, 'left', 'right'

            if row_axis:
                sequence, start_key, end_key = rows, 'top', 'bottom'

            index = operation['index']

            if index > len(sequence) or (not insert and index >= len(sequence)):
                raise ValueError(f'{kind} index is outside the table: {index}')

            if not insert and len(sequence) == 1:
                raise ValueError('cannot delete the last row or column')

            if insert:
                if row_axis:
                    item = ('<w:tr>', [], '</w:tr>')
                else:
                    item = widths[max(0, index - 1)]
                sequence.insert(index, item)
            else:
                del sequence[index]

            for rectangle in list(rectangles):
                start, end = rectangle[start_key], rectangle[end_key]

                if insert:
                    if start >= index:
                        rectangle[start_key] += 1
                        rectangle[end_key] += 1
                    elif end > index:
                        rectangle[end_key] += 1

                        if row_axis:
                            rectangle['continuations'].insert(index - start - 1, None)
                elif start <= index < end:
                    if end - start == 1:
                        rectangles.remove(rectangle)
                    else:
                        rectangle[end_key] -= 1

                        if row_axis:
                            rectangle['continuations'].pop(max(0, index - start - 1))
                elif start > index:
                    rectangle[start_key] -= 1
                    rectangle[end_key] -= 1

            if insert:
                count = len(rows)

                if row_axis:
                    count = len(widths)

                contents = operation.get('cells', [])

                if contents and len(contents) != count:
                    raise ValueError(f'{kind} requires one supplied cell per intersecting grid position')

                for offset in range(count):
                    row, col = offset, index

                    if row_axis:
                        row, col = index, offset

                    if any(rect['top'] <= row < rect['bottom'] and rect['left'] <= col < rect['right'] for rect in rectangles):
                        if contents and contents[offset] is not None:
                            raise ValueError('cannot insert content into a position covered by a merge')

                        continue

                    content = None

                    if contents:
                        content = contents[offset]

                    rectangles.append(blank(row=row, column=col, cell=content))

            continue

        top, left = operation['row'], operation['column']

        if not (top < len(rows) and left < len(widths)):
            raise ValueError(f'{kind} coordinates are outside the table')

        if kind == 'merge':
            bottom, right = top + operation['rowSpan'], left + operation['colSpan']

            if bottom > len(rows) or right > len(widths):
                raise ValueError('merge extends beyond the table')

            selected = sorted((rect for rect in rectangles if rect['top'] < bottom and rect['bottom'] > top and rect['left'] < right and rect['right'] > left), key=lambda rect: (rect['top'], rect['left']))

            if any(rect['top'] < top or rect['left'] < left or rect['bottom'] > bottom or rect['right'] > right for rect in selected):
                raise ValueError('merge intersects part of an existing merged cell')

            leading = selected[0]
            content = []

            for rect in selected:
                fragments = rect['continuations']

                if rect is not leading:
                    fragments = [rect['xml'], *fragments]
                    rectangles.remove(rect)

                for fragment in fragments:
                    if fragment is not None:
                        _, cell_parts, _ = parts(xml=fragment, tag='w:tc')
                        content.extend(part for tag, part in cell_parts if tag not in ('', 'w:tcPr') and part not in ('<w:p/>', '<w:p></w:p>'))

            leading['continuations'] = []

            leading.update(bottom=bottom, right=right)
            leading['xml'] = leading['xml'].removesuffix('</w:tc>') + ''.join(content) + '</w:tc>'
        else:
            selected = next(rect for rect in rectangles if rect['top'] <= top < rect['bottom'] and rect['left'] <= left < rect['right'])
            start_row, start_column = selected['top'], selected['left']

            for row in range(start_row, selected['bottom']):
                for col in range(start_column, selected['right']):
                    if (row, col) != (start_row, start_column):
                        rectangles.append(blank(row=row, column=col))

            selected.update(bottom=start_row + 1, right=start_column + 1, continuations=[])

    new_columns = ''.join(f'<w:gridCol w:w="{width}"/>' for width in widths)
    grid_metadata = ''.join(part for tag, part in grid_children if tag != 'w:gridCol')
    new_grid = f'{grid_open}{new_columns}{grid_metadata}{grid_close}'
    replace(children=children, tag='w:tblGrid', xml=new_grid, before=('w:tr',))
    output = [part for tag, part in children if tag != 'w:tr']

    for row_index, (start, row_parts, end) in enumerate(rows):
        cells = []

        for rectangle in sorted((rect for rect in rectangles if rect['top'] <= row_index < rect['bottom']), key=lambda rect: rect['left']):
            col, right = rectangle['left'], rectangle['right']
            width = sum(widths[col:right])
            master = row_index == rectangle['top']
            cell = rectangle['xml']

            if not master:
                index = row_index - rectangle['top'] - 1
                cell = None

                if index < len(rectangle['continuations']):
                    cell = rectangle['continuations'][index]

                if cell is None:
                    cell = table_cell_xml(cell={'paras': ['']}, width=width)

            def properties(props: str, *, width=width, span=right - col, vertical=rectangle['bottom'] - rectangle['top'] > 1, master=master) -> str:
                """Keep cell properties while updating width and merge flags"""
                prop_start, prop_parts, prop_end = parts(xml=props, tag='w:tcPr')
                prop_parts = [(tag, text) for tag, text in prop_parts if tag not in ('w:tcW', 'w:gridSpan', 'w:vMerge')]
                prefix = f'<w:tcW w:w="{width}" w:type="dxa"/>'

                if span > 1:
                    prefix += f'<w:gridSpan w:val="{span}"/>'

                if vertical:
                    if master:
                        prefix += '<w:vMerge w:val="restart"/>'
                    else:
                        prefix += '<w:vMerge/>'

                return f'{prop_start}{prefix}{"".join(text for _, text in prop_parts)}{prop_end}'

            cells.append(patch(xml=cell, tag='w:tc', child='w:tcPr', patch=properties))

        output.append(f'{start}{"".join(part for _, part in row_parts)}{"".join(cells)}{end}')

    return f'{opening}{"".join(output)}{closing}'
