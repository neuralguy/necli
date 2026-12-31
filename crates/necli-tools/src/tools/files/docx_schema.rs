use serde_json::{json, Value};
use std::sync::LazyLock;
pub static NONNEGATIVE_TWIPS: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"type":"integer","minimum":0}"###).expect("static schema")
});
pub static POSITIVE_TWIPS: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"type":"integer","minimum":1}"###).expect("static schema")
});
pub static RGB: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"}"###)
        .expect("static schema")
});
pub static BOOLEAN: LazyLock<Value> =
    LazyLock::new(|| serde_json::from_str(r###"{"type":"boolean"}"###).expect("static schema"));
pub static TEXT: LazyLock<Value> =
    LazyLock::new(|| serde_json::from_str(r###"{"type":"string"}"###).expect("static schema"));
pub static ALIGN: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"enum":["left","center","right"]}"###).expect("static schema")
});
pub static POSITIVE_NUMBER: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"type":"number","exclusiveMinimum":0}"###).expect("static schema")
});
pub static TABLE_PROPERTIES: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"width":{"oneOf":[{"type":"object","properties":{"unit":{"const":"twips"},"value":{"type":"integer","minimum":1}},"additionalProperties":false,"required":["unit","value"]},{"type":"object","properties":{"unit":{"const":"percent"},"value":{"type":"number","exclusiveMinimum":0,"maximum":100}},"additionalProperties":false,"required":["unit","value"]}]},"layout":{"enum":["fixed","autoFit"]},"align":{"enum":["left","center","right"]},"style":{"enum":["grid","striped","minimal","academic"]},"styleId":{"type":"string","minLength":1},"look":{"type":"object","properties":{"header":{"type":"boolean"},"total":{"type":"boolean"},"firstColumn":{"type":"boolean"},"lastColumn":{"type":"boolean"},"bandRows":{"type":"boolean"},"bandColumns":{"type":"boolean"}},"additionalProperties":false},"borders":{"type":"object","properties":{"top":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"left":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"bottom":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"right":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideH":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideV":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false}},"additionalProperties":false},"headerRows":{"type":"integer","minimum":0},"rowProperties":{"type":"object","patternProperties":{"^(0|[1-9][0-9]*)$":{"type":"object","properties":{"height":{"type":"integer","minimum":1},"heightRule":{"enum":["atLeast","exact"]},"cantSplit":{"type":"boolean"},"repeatHeader":{"type":"boolean"}},"additionalProperties":false,"dependentRequired":{"heightRule":["height"]}}},"additionalProperties":false},"colWidthsTwips":{"type":"array","items":{"type":"integer","minimum":1},"minItems":1},"colWidthsPct":{"type":"array","items":{"type":"number","exclusiveMinimum":0},"minItems":1}}"###).expect("static schema")
});
pub static TABLE_CONFLICTS: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"not":{"anyOf":[{"required":["style","styleId"]},{"required":["colWidthsTwips","colWidthsPct"]}]}}"###).expect("static schema")
});
pub static CELL_STYLE: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"vAlign":{"enum":["top","center","bottom"]},"fill":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"none"}]},"borders":{"type":"object","properties":{"top":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"left":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"bottom":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"right":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideH":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideV":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false}},"additionalProperties":false}}"###).expect("static schema")
});
pub static CHART_PATCH_SCHEMA: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"type":"object","properties":{"title":{"type":"string"},"categories":{"type":"array","items":{"type":"string"},"minItems":1},"legend":{"anyOf":[{"type":"boolean"},{"type":"object","properties":{"position":{"enum":["top","bottom","left","right","topRight"]},"overlay":{"type":"boolean"}},"additionalProperties":false}]},"labels":{"type":"object","properties":{"value":{"type":"boolean"},"percent":{"type":"boolean"},"category":{"type":"boolean"},"series":{"type":"boolean"},"numberFormat":{"type":"string"},"position":{"enum":["center","insideEnd","insideBase","outsideEnd","bestFit","top","bottom","left","right"]}},"additionalProperties":false},"axes":{"type":"object","properties":{"x":{"type":"object","properties":{"title":{"type":"string"},"numberFormat":{"type":"string"},"majorUnit":{"type":"number","exclusiveMinimum":0},"gridlines":{"type":"boolean"},"min":{"type":"number"},"max":{"type":"number"}},"additionalProperties":false},"y":{"type":"object","properties":{"title":{"type":"string"},"numberFormat":{"type":"string"},"majorUnit":{"type":"number","exclusiveMinimum":0},"gridlines":{"type":"boolean"},"min":{"type":"number"},"max":{"type":"number"}},"additionalProperties":false},"secondaryY":{"type":"object","properties":{"title":{"type":"string"},"numberFormat":{"type":"string"},"majorUnit":{"type":"number","exclusiveMinimum":0},"gridlines":{"type":"boolean"},"min":{"type":"number"},"max":{"type":"number"}},"additionalProperties":false}},"additionalProperties":false},"widthPx":{"type":"number","exclusiveMinimum":0,"maximum":100000},"heightPx":{"type":"number","exclusiveMinimum":0,"maximum":100000},"align":{"enum":["left","center","right"]},"blanks":{"enum":["gap","span","zero"]},"series":{"type":"array","items":{"type":"object","properties":{"name":{"type":"string"},"values":{"type":"array","items":{"type":["number","null"]},"minItems":1},"xValues":{"type":"array","items":{"type":["number","null"]},"minItems":1},"color":{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},"pointColors":{"type":"object","patternProperties":{"^(0|[1-9][0-9]*)$":{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"}},"additionalProperties":false},"lineWidth":{"type":"number","exclusiveMinimum":0,"maximum":158},"marker":{"type":"object","properties":{"symbol":{"enum":["auto","none","circle","dash","diamond","dot","plus","square","star","triangle","x"]},"color":{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},"size":{"type":"integer","minimum":2,"maximum":72}},"additionalProperties":false}},"additionalProperties":false},"minItems":0}},"additionalProperties":false}"###).expect("static schema")
});
pub static CHART_CREATE_SCHEMA: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"oneOf":[{"type":"object","properties":{"type":{"const":"chart"},"chart":{"type":"object","properties":{"title":{"type":"string"},"categories":{"type":"array","items":{"type":"string"},"minItems":1},"legend":{"anyOf":[{"type":"boolean"},{"type":"object","properties":{"position":{"enum":["top","bottom","left","right","topRight"]},"overlay":{"type":"boolean"}},"additionalProperties":false}]},"labels":{"type":"object","properties":{"value":{"type":"boolean"},"percent":{"type":"boolean"},"category":{"type":"boolean"},"series":{"type":"boolean"},"numberFormat":{"type":"string"},"position":{"enum":["center","insideEnd","insideBase","outsideEnd","bestFit","top","bottom","left","right"]}},"additionalProperties":false},"axes":{"type":"object","properties":{"x":{"type":"object","properties":{"title":{"type":"string"},"numberFormat":{"type":"string"},"majorUnit":{"type":"number","exclusiveMinimum":0},"gridlines":{"type":"boolean"},"min":{"type":"number"},"max":{"type":"number"}},"additionalProperties":false},"y":{"type":"object","properties":{"title":{"type":"string"},"numberFormat":{"type":"string"},"majorUnit":{"type":"number","exclusiveMinimum":0},"gridlines":{"type":"boolean"},"min":{"type":"number"},"max":{"type":"number"}},"additionalProperties":false},"secondaryY":{"type":"object","properties":{"title":{"type":"string"},"numberFormat":{"type":"string"},"majorUnit":{"type":"number","exclusiveMinimum":0},"gridlines":{"type":"boolean"},"min":{"type":"number"},"max":{"type":"number"}},"additionalProperties":false}},"additionalProperties":false},"widthPx":{"type":"number","exclusiveMinimum":0,"maximum":100000},"heightPx":{"type":"number","exclusiveMinimum":0,"maximum":100000},"align":{"enum":["left","center","right"]},"blanks":{"enum":["gap","span","zero"]},"kind":{"enum":["line","bar","area","pie","doughnut","scatter","combo"]},"series":{"type":"array","items":{"type":"object","properties":{"name":{"type":"string"},"values":{"type":"array","items":{"type":["number","null"]},"minItems":1},"xValues":{"type":"array","items":{"type":["number","null"]},"minItems":1},"color":{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},"pointColors":{"type":"object","patternProperties":{"^(0|[1-9][0-9]*)$":{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"}},"additionalProperties":false},"lineWidth":{"type":"number","exclusiveMinimum":0,"maximum":158},"marker":{"type":"object","properties":{"symbol":{"enum":["auto","none","circle","dash","diamond","dot","plus","square","star","triangle","x"]},"color":{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},"size":{"type":"integer","minimum":2,"maximum":72}},"additionalProperties":false},"kind":{"enum":["bar","line"]},"axis":{"enum":["primary","secondary"]}},"additionalProperties":false,"required":["values"]},"minItems":1},"direction":{"enum":["vertical","horizontal"]},"grouping":{"enum":["standard","clustered","stacked","percentStacked"]},"scatterStyle":{"enum":["marker","line","lineMarker","smooth","smoothMarker"]},"firstSliceAngle":{"type":"integer","minimum":0,"maximum":360},"holeSize":{"type":"integer","minimum":10,"maximum":90},"palette":{"type":"array","items":{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},"minItems":1}},"additionalProperties":false,"required":["series"],"if":{"required":["kind"],"properties":{"kind":{"const":"scatter"}}},"then":{"properties":{"series":{"items":{"required":["xValues"]}}}},"else":{"required":["categories"]}}},"additionalProperties":false,"required":["type","chart"]},{"type":"object","properties":{"type":{"const":"chart"},"title":{"type":"string"},"categories":{"type":"array","items":{"type":"string"},"minItems":1},"legend":{"anyOf":[{"type":"boolean"},{"type":"object","properties":{"position":{"enum":["top","bottom","left","right","topRight"]},"overlay":{"type":"boolean"}},"additionalProperties":false}]},"labels":{"type":"object","properties":{"value":{"type":"boolean"},"percent":{"type":"boolean"},"category":{"type":"boolean"},"series":{"type":"boolean"},"numberFormat":{"type":"string"},"position":{"enum":["center","insideEnd","insideBase","outsideEnd","bestFit","top","bottom","left","right"]}},"additionalProperties":false},"axes":{"type":"object","properties":{"x":{"type":"object","properties":{"title":{"type":"string"},"numberFormat":{"type":"string"},"majorUnit":{"type":"number","exclusiveMinimum":0},"gridlines":{"type":"boolean"},"min":{"type":"number"},"max":{"type":"number"}},"additionalProperties":false},"y":{"type":"object","properties":{"title":{"type":"string"},"numberFormat":{"type":"string"},"majorUnit":{"type":"number","exclusiveMinimum":0},"gridlines":{"type":"boolean"},"min":{"type":"number"},"max":{"type":"number"}},"additionalProperties":false},"secondaryY":{"type":"object","properties":{"title":{"type":"string"},"numberFormat":{"type":"string"},"majorUnit":{"type":"number","exclusiveMinimum":0},"gridlines":{"type":"boolean"},"min":{"type":"number"},"max":{"type":"number"}},"additionalProperties":false}},"additionalProperties":false},"widthPx":{"type":"number","exclusiveMinimum":0,"maximum":100000},"heightPx":{"type":"number","exclusiveMinimum":0,"maximum":100000},"align":{"enum":["left","center","right"]},"blanks":{"enum":["gap","span","zero"]},"kind":{"enum":["line","bar","area","pie","doughnut","scatter","combo"]},"series":{"type":"array","items":{"type":"object","properties":{"name":{"type":"string"},"values":{"type":"array","items":{"type":["number","null"]},"minItems":1},"xValues":{"type":"array","items":{"type":["number","null"]},"minItems":1},"color":{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},"pointColors":{"type":"object","patternProperties":{"^(0|[1-9][0-9]*)$":{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"}},"additionalProperties":false},"lineWidth":{"type":"number","exclusiveMinimum":0,"maximum":158},"marker":{"type":"object","properties":{"symbol":{"enum":["auto","none","circle","dash","diamond","dot","plus","square","star","triangle","x"]},"color":{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},"size":{"type":"integer","minimum":2,"maximum":72}},"additionalProperties":false},"kind":{"enum":["bar","line"]},"axis":{"enum":["primary","secondary"]}},"additionalProperties":false,"required":["values"]},"minItems":1},"direction":{"enum":["vertical","horizontal"]},"grouping":{"enum":["standard","clustered","stacked","percentStacked"]},"scatterStyle":{"enum":["marker","line","lineMarker","smooth","smoothMarker"]},"firstSliceAngle":{"type":"integer","minimum":0,"maximum":360},"holeSize":{"type":"integer","minimum":10,"maximum":90},"palette":{"type":"array","items":{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},"minItems":1}},"additionalProperties":false,"required":["series"],"if":{"required":["kind"],"properties":{"kind":{"const":"scatter"}}},"then":{"properties":{"series":{"items":{"required":["xValues"]}}}},"else":{"required":["categories"]}}]}"###).expect("static schema")
});
pub fn object_schema(properties: Value, constraints: Value) -> Value {
    let mut out =
        serde_json::json!({"type":"object","properties":properties,"additionalProperties":false});
    if let Some(extra) = constraints.as_object() {
        out.as_object_mut().unwrap().extend(extra.clone());
    }
    out
}
pub fn indexed_schema(entry: Value) -> Value {
    serde_json::json!({"type":"object","patternProperties":{"^(0|[1-9][0-9]*)$":entry},"additionalProperties":false})
}
pub fn array_schema(items: Value, min_items: usize) -> Value {
    serde_json::json!({"type":"array","items":items,"minItems":min_items})
}
pub fn structure_schema(cell: Value) -> Value {
    let n = NONNEGATIVE_TWIPS.clone();
    let p = POSITIVE_TWIPS.clone();
    let an = serde_json::json!({"anyOf":[cell,{"type":"null"}]});
    array_schema(
        serde_json::json!({"oneOf":[
            object_schema(serde_json::json!({"op":{"enum":["insertRow","insertColumn"]},"index":n,"cells":array_schema(an,0)}),serde_json::json!({"required":["op","index"]})),
            object_schema(serde_json::json!({"op":{"enum":["deleteRow","deleteColumn"]},"index":n}),serde_json::json!({"required":["op","index"]})),
            object_schema(serde_json::json!({"op":{"const":"merge"},"row":n,"column":n,"rowSpan":p,"colSpan":p}),serde_json::json!({"required":["op","row","column","rowSpan","colSpan"]})),
            object_schema(serde_json::json!({"op":{"const":"split"},"row":n,"column":n}),serde_json::json!({"required":["op","row","column"]}))
        ]}),
        0,
    )
}
pub static _DOCX_BLOCKS_SCHEMA: LazyLock<Value> = LazyLock::new(|| {
    expand(
        r###"{"type":"array","items":{"anyOf":[{"type":"object"},{"type":"string"}],"properties":{"path":{"type":"string"}},"allOf":[{"if":{"type":"object","required":["type"],"properties":{"type":{"const":"table"}}},"then":{"required":["rows"],"not":{"anyOf":[{"required":["style","styleId"]},{"required":["colWidthsTwips","colWidthsPct"]}]},"properties":{"width":{"oneOf":[{"type":"object","properties":{"unit":{"const":"twips"},"value":{"type":"integer","minimum":1}},"additionalProperties":false,"required":["unit","value"]},{"type":"object","properties":{"unit":{"const":"percent"},"value":{"type":"number","exclusiveMinimum":0,"maximum":100}},"additionalProperties":false,"required":["unit","value"]}]},"layout":{"enum":["fixed","autoFit"]},"align":{"enum":["left","center","right"]},"style":{"enum":["grid","striped","minimal","academic"]},"styleId":{"type":"string","minLength":1},"look":{"type":"object","properties":{"header":{"type":"boolean"},"total":{"type":"boolean"},"firstColumn":{"type":"boolean"},"lastColumn":{"type":"boolean"},"bandRows":{"type":"boolean"},"bandColumns":{"type":"boolean"}},"additionalProperties":false},"borders":{"type":"object","properties":{"top":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"left":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"bottom":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"right":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideH":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideV":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false}},"additionalProperties":false},"headerRows":{"type":"integer","minimum":0},"rowProperties":{"type":"object","patternProperties":{"^(0|[1-9][0-9]*)$":{"type":"object","properties":{"height":{"type":"integer","minimum":1},"heightRule":{"enum":["atLeast","exact"]},"cantSplit":{"type":"boolean"},"repeatHeader":{"type":"boolean"}},"additionalProperties":false,"dependentRequired":{"heightRule":["height"]}}},"additionalProperties":false},"colWidthsTwips":{"type":"array","items":{"type":"integer","minimum":1},"minItems":1},"colWidthsPct":{"type":"array","items":{"type":"number","exclusiveMinimum":0},"minItems":1},"cellMargins":{"type":"object","properties":{"top":{"type":"integer","minimum":0},"left":{"type":"integer","minimum":0},"bottom":{"type":"integer","minimum":0},"right":{"type":"integer","minimum":0}},"additionalProperties":false},"cellSpacing":{"type":"integer","minimum":0},"header":{"type":"boolean"},"rows":{"type":"array","minItems":1,"items":{"type":"array","minItems":1,"items":{"anyOf":[{"type":"string"},{"type":"object","properties":{"vAlign":{"enum":["top","center","bottom"]},"fill":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"none"}]},"borders":{"type":"object","properties":{"top":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"left":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"bottom":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"right":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideH":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideV":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false}},"additionalProperties":false},"margins":{"type":"object","properties":{"top":{"type":"integer","minimum":0},"left":{"type":"integer","minimum":0},"bottom":{"type":"integer","minimum":0},"right":{"type":"integer","minimum":0}},"additionalProperties":false},"format":{"type":"object","properties":{"align":{"type":"string","enum":["left","center","right","justify","both"]},"spaceBefore":{"type":"integer","minimum":0},"spaceAfter":{"type":"integer","minimum":0},"lineSpacing":{"type":"number","exclusiveMinimum":0},"lineRawTwips":{"type":"integer","minimum":1},"lineRule":{"type":"string","enum":["auto","exact","atLeast"]},"indentLeft":{"type":"integer"},"indentRight":{"type":"integer"},"indentFirstLine":{"type":"integer"}},"additionalProperties":false,"if":{"required":["lineRule"],"properties":{"lineRule":{"enum":["exact","atLeast"]}}},"then":{"required":["lineRawTwips"]}},"text":{"type":"string"},"paras":{"type":"array","items":{"anyOf":[{"type":"object"},{"type":"string"}],"properties":{"text":{"type":"string"},"runs":{"type":"array","items":{"anyOf":[{"type":"object"},{"type":"string"}]}},"format":{"type":"object","properties":{"align":{"type":"string","enum":["left","center","right","justify","both"]},"spaceBefore":{"type":"integer","minimum":0},"spaceAfter":{"type":"integer","minimum":0},"lineSpacing":{"type":"number","exclusiveMinimum":0},"lineRawTwips":{"type":"integer","minimum":1},"lineRule":{"type":"string","enum":["auto","exact","atLeast"]},"indentLeft":{"type":"integer"},"indentRight":{"type":"integer"},"indentFirstLine":{"type":"integer"}},"additionalProperties":false,"if":{"required":["lineRule"],"properties":{"lineRule":{"enum":["exact","atLeast"]}}},"then":{"required":["lineRawTwips"]}}},"if":{"type":"object"},"then":{"oneOf":[{"required":["text"]},{"required":["runs"]}]}}},"colSpan":{"type":"integer","minimum":1},"vMerge":{"enum":["restart","continue"]}},"oneOf":[{"required":["text"]},{"required":["paras"]},{"required":["vMerge"],"properties":{"vMerge":{"const":"continue"}},"not":{"anyOf":[{"required":["text"]},{"required":["paras"]}]}}]}]}}}}}},{"if":{"type":"object","required":["type"],"properties":{"type":{"const":"chart"}}},"then":{"$source":"CHART_CREATE_SCHEMA"}}]}}"###,
    )
});
/// Expand shared schema fragments only at initialization; no references or private markers enter model input.
pub(super) fn expand(source: &str) -> Value {
    fn visit(node: &mut Value) {
        if let Some(name) = node.get("$source").and_then(Value::as_str) {
            let mut original = match name {
                "NONNEGATIVE_TWIPS" => NONNEGATIVE_TWIPS.clone(),
                "POSITIVE_TWIPS" => POSITIVE_TWIPS.clone(),
                "RGB" => RGB.clone(),
                "BOOLEAN" => BOOLEAN.clone(),
                "TEXT" => TEXT.clone(),
                "ALIGN" => ALIGN.clone(),
                "POSITIVE_NUMBER" => POSITIVE_NUMBER.clone(),
                "TABLE_PROPERTIES" => TABLE_PROPERTIES.clone(),
                "TABLE_CONFLICTS" => TABLE_CONFLICTS.clone(),
                "CELL_STYLE" => CELL_STYLE.clone(),
                "CHART_PATCH_SCHEMA" => CHART_PATCH_SCHEMA.clone(),
                "CHART_CREATE_SCHEMA" => CHART_CREATE_SCHEMA.clone(),
                "_DOCX_BLOCKS_SCHEMA" => _DOCX_BLOCKS_SCHEMA.clone(),

                _ => unreachable!("unknown schema fragment"),
            };
            if let Some(description) = node.get("description") {
                original["description"] = description.clone();
            }
            *node = original;
            return;
        }
        match node {
            Value::Array(a) => a.iter_mut().for_each(visit),
            Value::Object(o) => o.values_mut().for_each(visit),
            _ => {}
        }
    }
    let mut out: Value = serde_json::from_str(source).expect("static DOCX schema");
    visit(&mut out);
    if out["items"]["allOf"].is_array() {
        block_constraints(&mut out["items"]);
    } else if out["properties"]["ops"]["items"]["properties"]["table"]["properties"].is_object() {
        op_constraints(&mut out["properties"]["ops"]["items"]);
        option_constraints(&mut out["properties"]["options"]);
        out["properties"]["overwrite"]["default"] = json!(false);
        out["additionalProperties"] = json!(false);
        out["properties"]["targets"] = out["properties"]["target"].clone();
        let rules = json!([
            {"if":{"properties":{"action":{"const":"edit"}}},"then":{"required":["ops"]}},
            {"if":{"required":["jsonPath"]},"then":{"properties":{"action":{"const":"create"},"blocks":false,"options":false,"eastAsiaFont":false}}}
        ]);
        if !out["allOf"].is_array() {
            out["allOf"] = json!([]);
        }
        out["allOf"]
            .as_array_mut()
            .unwrap()
            .extend(rules.as_array().unwrap().iter().cloned());
    } else if out["blocks"].is_object() && out["options"].is_object() {
        option_constraints(&mut out["options"]);
    }
    out
}

fn run_schema() -> Value {
    let boolean = json!({"enum":[true,false]});
    let revision = json!({"type":"object","properties":{"id":{"type":["string","integer"]},"author":{"type":"string"},"date":{"type":"string"}},"additionalProperties":false});
    let props = json!({
        "text":{"type":"string"},"styleId":*TEXT,"bold":boolean,"italic":boolean,"underline":boolean,"strike":boolean,"hidden":boolean,
        "size":*POSITIVE_NUMBER,"sizeHalfPoints":*POSITIVE_TWIPS,"size_half_points":*POSITIVE_TWIPS,"font":*TEXT,"color":*TEXT,
        "charSpacingTwips":{"type":"integer"},"charScalePct":*POSITIVE_TWIPS,"highlight":*TEXT,"vertAlign":{"enum":["superscript","subscript","baseline"]},"em":*TEXT,
        "superscript":boolean,"subscript":boolean,"latex":*TEXT,"link":{"anyOf":[{"type":"string","minLength":1},{"type":"object","required":["href"],"properties":{"href":{"type":"string","minLength":1},"tooltip":*TEXT,"rId":*TEXT},"additionalProperties":false}]},
        "noteRef":{"type":"object","required":["kind","id"],"properties":{"kind":{"enum":["footnote","endnote"]},"id":{"type":["string","integer"]}},"additionalProperties":false},
        "commentIds":{"type":"array","items":{"type":["string","integer"]},"uniqueItems":true},"kind":{"enum":["footnote","endnote"]},"id":{"type":["string","integer"]},
        "ins":revision,"del":revision,"refField":*TEXT,"instrField":*TEXT,"xeTerm":*TEXT,"math":{"type":"object"},"ruby":{"type":"object"},"rawRPr":*TEXT,"rPrChange":{"type":"object"}
    });
    json!({"type":["object","string"],"properties":props,"additionalProperties":false,"minProperties":1,
    "allOf":[
        {"if":{"type":"object","required":["kind"]},"then":{"required":["id"]}},
        {"if":{"type":"object","required":["id"]},"then":{"required":["kind"]}},
        {"not":{"type":"object","required":["ins","del"]}},
        {"not":{"type":"object","required":["superscript","subscript"],"properties":{"superscript":{"const":true},"subscript":{"const":true}}}}
    ]})
}
fn format_schema() -> Value {
    let boolean = json!({"enum":[true,false]});
    let integer = json!({"type":"integer"});
    object_schema(
        json!({
            "align":{"enum":["left","center","right","justify","both"]},"lineSpacing":*POSITIVE_NUMBER,
            "lineRule":{"enum":["auto","exact","atLeast"]},"lineRawTwips":*POSITIVE_TWIPS,
            "indentLeft":integer,"indentRight":integer,"indentFirstLine":integer,"spaceBefore":*NONNEGATIVE_TWIPS,"spaceAfter":*NONNEGATIVE_TWIPS,
            "pageBreakBefore":boolean,"keepNext":boolean,"keepLines":boolean,"widowControl":boolean,"contextualSpacing":boolean,
            "shadingFill":*TEXT,"borders":*TEXT,"tabStops":{"type":"array"},"dropCap":{"type":"object"},"bidi":boolean
        }),
        json!({"minProperties":1,"not":{"required":["lineSpacing","lineRawTwips"]}}),
    )
}
fn paragraph_props() -> Value {
    let kind = json!({"enum":["bullet","ordered","unordered"]});
    json!({"text":*TEXT,"runs":array_schema(run_schema(),0),"styleId":{"type":"string","minLength":1},"format":format_schema(),
        "level":{"type":"integer","minimum":0,"maximum":9},
        "list":{"anyOf":[kind,object_schema(json!({"kind":kind,"ilvl":{"type":"integer","minimum":0,"maximum":8},"numId":{"type":["string","integer"]}}),json!({"minProperties":1}))]}})
}
fn block_constraints(item: &mut Value) {
    let props = paragraph_props();
    item["properties"]
        .as_object_mut()
        .unwrap()
        .extend(props.as_object().unwrap().clone());
    let rules = json!([
        {"not":{"type":"object","required":["text","runs"]}},
        {"if":{"type":"object","required":["type"],"properties":{"type":{"enum":["li","list","listItem","listitem"]}}},"then":{"properties":{"level":{"maximum":8},"kind":{"enum":["bullet","ordered","unordered"]}}}},
        {"if":{"type":"object","required":["type"],"properties":{"type":{"pattern":"^([hH]([1-9])?|heading)$"}}},"then":{"properties":{"level":{"minimum":1}}}},
        {"if":{"type":"object","required":["type"],"properties":{"type":{"const":"image"}}},"then":{"required":["path"],"properties":{"align":*ALIGN,"widthPx":*POSITIVE_NUMBER,"heightPx":*POSITIVE_NUMBER,"wrap":{"enum":["inline","front","behind","topBottom","square","square-left","square-right","tight","tight-left","tight-right","through","through-left","through-right"]}}}},
        {"if":{"type":"object","required":["type"],"properties":{"type":{"const":"caption"}}},"then":{"properties":{"number":*POSITIVE_TWIPS,"bold":{"enum":[true,false]},"italic":{"enum":[true,false]},"keepNext":{"enum":[true,false]}}}},
        {"if":{"type":"object","required":["type"],"properties":{"type":{"const":"toc"}}},"then":{"properties":{"entries":{"type":"array","items":{"type":"object","required":["level","text"],"properties":{"level":{"type":"integer","minimum":1,"maximum":9},"text":*TEXT,"pageNo":{"type":["integer","string"]}},"additionalProperties":false}}}}},
        {"if":{"type":"object","properties":{"type":{"enum":["p","paragraph"]}}},"then":{"properties":{"list":false,"level":false,"kind":false}}},
        {"if":{"type":"object","properties":{"type":{"enum":["p","paragraph","h","heading","h1","h2","h3","h4","h5","h6","h7","h8","h9","li","list","listItem","listitem"]}}},
         "then":{"properties":{"type":true,"level":true,"text":true,"runs":true,"styleId":true,"format":true,"list":true,"kind":true},"additionalProperties":false}}
    ]);
    item["allOf"]
        .as_array_mut()
        .unwrap()
        .extend(rules.as_array().unwrap().iter().cloned());
    cell_runs(item);
}
fn cell_runs(node: &mut Value) {
    match node {
        Value::Array(a) => a.iter_mut().for_each(cell_runs),
        Value::Object(o) => {
            if let Some(paras) = o.get_mut("paras").filter(|p| p["type"] == "array") {
                let item = &mut paras["items"];
                if item.is_object() {
                    item["properties"]["runs"] = array_schema(run_schema(), 0);
                    item["not"] = json!({"type":"object","required":["text","runs"]});
                }
            }
            o.values_mut().for_each(cell_runs);
        }
        _ => (),
    }
}
fn option_constraints(options: &mut Value) {
    let para = json!({"type":["string","object"],"properties":{"text":*TEXT,"align":{"enum":["left","center","right","justify"]},"runs":array_schema(run_schema(),0)},"additionalProperties":false,"not":{"type":"object","required":["text","runs"]}});
    let hf = object_schema(
        json!({"text":*TEXT,"paras":array_schema(para,0),"pageNumber":*BOOLEAN,"page_number":*BOOLEAN}),
        json!({"not":{"required":["text","paras"]}}),
    );
    for key in [
        "header",
        "footer",
        "headerFirst",
        "footerFirst",
        "headerEven",
        "footerEven",
    ] {
        options["properties"][key] = hf.clone();
    }
    for key in ["comments", "footnotes", "endnotes"] {
        options["properties"][key] = json!({"type":"array","items":{"type":"object","required":["id"],"properties":{"id":{"anyOf":[{"type":"integer"},{"type":"string","pattern":"^-?[0-9]+$"}]},"text":*TEXT,"author":*TEXT}}});
    }
}
fn op_constraints(item: &mut Value) {
    let props = &mut item["properties"];
    props
        .as_object_mut()
        .unwrap()
        .extend(paragraph_props().as_object().unwrap().clone());
    props["op"] = json!({"enum":["set","replace","insert","delete"]});
    props["where"] = json!({"enum":["before","after","start","begin","end","append"]});
    props["wholeParagraph"] = json!({"enum":[true,false]});
    props["target"] =
        json!({"type":["string","integer","array","object"],"minItems":1,"minLength":1});
    props["blocks"]["minItems"] = json!(1);
    props["table"]["minProperties"] = json!(1);
    props["chart"]["minProperties"] = json!(1);
    cell_runs(&mut props["table"]);
    item["required"] = json!(["op"]);
    item["additionalProperties"] = json!(false);
    item["allOf"] = json!([
        {"if":{"properties":{"op":{"enum":["insert","replace"]}}},"then":{"required":["blocks"]},"else":{"properties":{"blocks":false}}},
        {"if":{"properties":{"op":{"const":"insert"}}},"then":{"if":{"properties":{"where":{"enum":["before","after"]}}},"then":{"required":["target"]}},"else":{"required":["target"],"properties":{"where":false}}},
        {"if":{"properties":{"op":{"const":"set"}}},"then":{"oneOf":[{"required":["table"]},{"required":["chart"]},{"anyOf":[{"required":["text"]},{"required":["runs"]},{"required":["format"]},{"required":["styleId"]},{"required":["level"]},{"required":["list"]}]}],"not":{"required":["text","runs"]}},
        "else":{"properties":{"table":false,"chart":false,"text":false,"runs":false,"format":false,"styleId":false,"level":false,"list":false}}},
        {"if":{"properties":{"op":{"enum":["insert","set"]}}},"then":{"properties":{"wholeParagraph":false}}},
        {"if":{"required":["list"]},"then":{"properties":{"level":{"maximum":8}}}},
        {"if":{"required":["where"],"properties":{"where":{"enum":["start","begin","end","append"]}}},"then":{"properties":{"target":false}}}
    ]);
}
