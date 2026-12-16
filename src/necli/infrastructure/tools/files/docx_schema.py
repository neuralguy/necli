NONNEGATIVE_TWIPS = {'type': 'integer', 'minimum': 0}
POSITIVE_TWIPS = {'type': 'integer', 'minimum': 1}
# Match exactly six hexadecimal digits for an RGB color
RGB = {'type': 'string', 'pattern': '^[0-9A-Fa-f]{6}$'}
BOOLEAN = {'type': 'boolean'}
TEXT = {'type': 'string'}
ALIGN = {'enum': ['left', 'center', 'right']}
POSITIVE_NUMBER = {'type': 'number', 'exclusiveMinimum': 0}


def object_schema(*, properties: dict, **constraints) -> dict:
    """Define an object whose supported keys are explicit"""
    return {'type': 'object', 'properties': properties, 'additionalProperties': False, **constraints}


def indexed_schema(*, entry: dict) -> dict:
    """Define a mapping keyed by canonical zero-based index strings"""
    # Match zero or a decimal index without a leading zero
    return {'type': 'object', 'patternProperties': {'^(0|[1-9][0-9]*)$': entry}, 'additionalProperties': False}


def array_schema(*, items: dict, min_items: int = 0) -> dict:
    """Define an array and its minimum element count"""
    return {'type': 'array', 'items': items, 'minItems': min_items}


_BORDER = object_schema(properties={
    'style': {'enum': ['single', 'double', 'dotted', 'dashed', 'thick', 'nil', 'none']},
    'width': {'type': 'integer', 'minimum': 2, 'maximum': 96},
    'color': {'anyOf': [RGB, {'const': 'auto'}]},
})
_BORDERS = object_schema(properties={key: _BORDER for key in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV')})
_ROW = object_schema(properties={
    'height': POSITIVE_TWIPS,
    'heightRule': {'enum': ['atLeast', 'exact']},
    'cantSplit': BOOLEAN,
    'repeatHeader': BOOLEAN,
}, dependentRequired={'heightRule': ['height']})
_WIDTH = {
    'oneOf': [
        object_schema(properties={'unit': {'const': 'twips'}, 'value': POSITIVE_TWIPS}, required=['unit', 'value']),
        object_schema(properties={'unit': {'const': 'percent'}, 'value': {**POSITIVE_NUMBER, 'maximum': 100}}, required=['unit', 'value']),
    ],
}
TABLE_PROPERTIES = {
    'width': _WIDTH,
    'layout': {'enum': ['fixed', 'autoFit']},
    'align': ALIGN,
    'style': {'enum': ['grid', 'striped', 'minimal', 'academic']},
    'styleId': {'type': 'string', 'minLength': 1},
    'look': object_schema(properties={key: BOOLEAN for key in ('header', 'total', 'firstColumn', 'lastColumn', 'bandRows', 'bandColumns')}),
    'borders': _BORDERS,
    'headerRows': NONNEGATIVE_TWIPS,
    'rowProperties': indexed_schema(entry=_ROW),
    'colWidthsTwips': array_schema(items=POSITIVE_TWIPS, min_items=1),
    'colWidthsPct': array_schema(items=POSITIVE_NUMBER, min_items=1),
}
TABLE_CONFLICTS = {'not': {'anyOf': [{'required': ['style', 'styleId']}, {'required': ['colWidthsTwips', 'colWidthsPct']}]}}
CELL_STYLE = {
    'vAlign': {'enum': ['top', 'center', 'bottom']},
    'fill': {'anyOf': [RGB, {'const': 'none'}]},
    'borders': _BORDERS,
}


def structure_schema(*, cell: dict) -> dict:
    """Define table grid operations with an explicit argument shape per action"""
    return array_schema(items={'oneOf': [
        object_schema(properties={
            'op': {'enum': ['insertRow', 'insertColumn']},
            'index': NONNEGATIVE_TWIPS,
            'cells': array_schema(items={'anyOf': [cell, {'type': 'null'}]}),
        }, required=['op', 'index']),
        object_schema(properties={'op': {'enum': ['deleteRow', 'deleteColumn']}, 'index': NONNEGATIVE_TWIPS}, required=['op', 'index']),
        object_schema(properties={
            'op': {'const': 'merge'}, 'row': NONNEGATIVE_TWIPS, 'column': NONNEGATIVE_TWIPS,
            'rowSpan': POSITIVE_TWIPS, 'colSpan': POSITIVE_TWIPS,
        }, required=['op', 'row', 'column', 'rowSpan', 'colSpan']),
        object_schema(properties={'op': {'const': 'split'}, 'row': NONNEGATIVE_TWIPS, 'column': NONNEGATIVE_TWIPS}, required=['op', 'row', 'column']),
    ]})


_CHART_VALUES = array_schema(items={'type': ['number', 'null']}, min_items=1)
_CHART_CATEGORIES = array_schema(items=TEXT, min_items=1)
_CHART_LABELS = object_schema(properties={
    **{key: BOOLEAN for key in ('value', 'percent', 'category', 'series')},
    'numberFormat': TEXT,
    'position': {'enum': ['center', 'insideEnd', 'insideBase', 'outsideEnd', 'bestFit', 'top', 'bottom', 'left', 'right']},
})
_CHART_AXIS = object_schema(properties={
    'title': TEXT, 'numberFormat': TEXT, 'majorUnit': POSITIVE_NUMBER,
    'gridlines': BOOLEAN, 'min': {'type': 'number'}, 'max': {'type': 'number'},
})
_CHART_SERIES = {
    'name': TEXT,
    'values': _CHART_VALUES,
    'xValues': _CHART_VALUES,
    'color': RGB,
    'pointColors': indexed_schema(entry=RGB),
    'lineWidth': {**POSITIVE_NUMBER, 'maximum': 158},
    'marker': object_schema(properties={
        'symbol': {'enum': ['auto', 'none', 'circle', 'dash', 'diamond', 'dot', 'plus', 'square', 'star', 'triangle', 'x']},
        'color': RGB,
        'size': {'type': 'integer', 'minimum': 2, 'maximum': 72},
    }),
}
_CHART_STYLE = {
    'title': TEXT,
    'categories': _CHART_CATEGORIES,
    'legend': {'anyOf': [BOOLEAN, object_schema(properties={
        'position': {'enum': ['top', 'bottom', 'left', 'right', 'topRight']}, 'overlay': BOOLEAN,
    })]},
    'labels': _CHART_LABELS,
    'axes': object_schema(properties={key: _CHART_AXIS for key in ('x', 'y', 'secondaryY')}),
    'widthPx': {**POSITIVE_NUMBER, 'maximum': 100000},
    'heightPx': {**POSITIVE_NUMBER, 'maximum': 100000},
    'align': ALIGN,
    'blanks': {'enum': ['gap', 'span', 'zero']},
}
CHART_PATCH_SCHEMA = object_schema(properties={
    **_CHART_STYLE, 'series': array_schema(items=object_schema(properties=_CHART_SERIES)),
})
_CHART_CREATE = {
    **_CHART_STYLE,
    'kind': {'enum': ['line', 'bar', 'area', 'pie', 'doughnut', 'scatter', 'combo']},
    'series': array_schema(items=object_schema(properties={
        **_CHART_SERIES, 'kind': {'enum': ['bar', 'line']}, 'axis': {'enum': ['primary', 'secondary']},
    }, required=['values']), min_items=1),
    'direction': {'enum': ['vertical', 'horizontal']},
    'grouping': {'enum': ['standard', 'clustered', 'stacked', 'percentStacked']},
    'scatterStyle': {'enum': ['marker', 'line', 'lineMarker', 'smooth', 'smoothMarker']},
    'firstSliceAngle': {'type': 'integer', 'minimum': 0, 'maximum': 360},
    'holeSize': {'type': 'integer', 'minimum': 10, 'maximum': 90},
    'palette': array_schema(items=RGB, min_items=1),
}
_CHART_REQUIREMENTS = {
    'required': ['series'],
    'if': {'required': ['kind'], 'properties': {'kind': {'const': 'scatter'}}},
    'then': {'properties': {'series': {'items': {'required': ['xValues']}}}},
    'else': {'required': ['categories']},
}
CHART_CREATE_SCHEMA = {'oneOf': [
    object_schema(properties={'type': {'const': 'chart'}, 'chart': object_schema(properties=_CHART_CREATE, **_CHART_REQUIREMENTS)}, required=['type', 'chart']),
    object_schema(properties={'type': {'const': 'chart'}, **_CHART_CREATE}, **_CHART_REQUIREMENTS),
]}
