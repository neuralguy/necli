use crate::core::models::primitives::JsonMap;
use serde_json::{json, Value};
use std::sync::LazyLock;

fn object(properties: Value, required: &[&str]) -> Value {
    json!({"type":"object","properties":properties,"required":required,"additionalProperties":false})
}
fn array(items: Value) -> Value {
    json!({"type":"array","minItems":1,"items":items})
}
fn combine(mut props: Value, extra: Value) -> Value {
    if let Value::Object(extra) = extra {
        props.as_object_mut().unwrap().extend(extra)
    }
    props
}
fn variant(key: &str, names: &[&str], mut props: Value, required: &[&str]) -> Value {
    props[key] = json!({"enum":names});
    let mut fields = vec![key];
    fields.extend_from_slice(required);
    object(props, &fields)
}
fn content(mut schema: Value) -> Value {
    schema["oneOf"] = json!([{"required":["text"]},{"required":["runs"]}]);
    schema
}
fn definitions() -> Value {
    let path = json!({"type":"string","minLength":1});
    let string = json!({"type":"string"});
    let flag = json!({"type":"boolean"});
    let number = json!({"type":"integer","minimum":1,"maximum":4294967295u32});
    let coord = json!({"type":"number","minimum":-14400,"maximum":14400});
    let length = json!({"type":"number","minimum":0.01,"maximum":14400});
    let spacing = json!({"type":"number","minimum":0,"maximum":14400});
    let color = json!({"type":"string","pattern":"^#?[0-9a-fA-F]{6}$"});
    let opacity = json!({"type":"number","minimum":0,"maximum":1});
    let region = object(
        json!({"x":coord,"y":coord,"width":length,"height":length}),
        &["x", "y", "width", "height"],
    );
    let uri = json!({"type":"string","pattern":"^(https?://|mailto:|tel:)[^\\s]+$"});
    let style = json!({"font":path,"fontPath":path,"bold":flag,"italic":flag,"underline":flag,"strike":flag,"script":{"enum":["super","sub"]},"color":color,"opacity":opacity,"size":length,"link":uri,"target":number});
    let run = object(combine(style.clone(), json!({"text":string})), &["text"]);
    let layout = combine(
        style,
        json!({"indent":spacing,"lineSpacing":{"type":"number","minimum":0.1,"maximum":20},"paragraphSpacing":spacing,"tabWidth":length,"align":{"enum":["left","right","center","justify"]},"valign":{"enum":["top","middle","bottom"]}}),
    );
    let words = json!({"text":string,"runs":array(json!({"$ref":"#/$defs/run"}))});
    let text = combine(
        combine(layout.clone(), words.clone()),
        json!({"width":length}),
    );
    let position = json!({"x":coord,"y":coord,"angle":coord,"opacity":opacity,"clip":region});
    let line = combine(
        position.clone(),
        json!({"color":color,"thickness":length,"dash":array(length.clone())}),
    );
    let shape = combine(
        line.clone(),
        json!({"stroke":color,"fill":flag,"gradient":{"type":"array","minItems":2,"maxItems":256,"items":color}}),
    );
    let extents = json!({"width":length,"height":length});
    let items = array(json!({"$ref":"#/$defs/item"}));
    let pixel = json!({"type":"integer","minimum":0,"maximum":4294967295u32});
    let picture = combine(
        extents.clone(),
        json!({"path":path,"alt":string,"fit":{"enum":["stretch","cover","contain"]},"quality":{"type":"integer","minimum":1,"maximum":100},"maxPixels":{"type":"integer","minimum":1,"maximum":32000000},"crop":object(json!({"x":pixel,"y":pixel,"width":number,"height":number}),&["x","y","width","height"])}),
    );
    let scale = json!({"type":"number","minimum":0.01,"maximum":100});
    let item = json!({"oneOf":[
        content(variant("type",&["text"],combine(combine(position.clone(),text.clone()),json!({"top":flag,"height":length,"overflow":{"enum":["warn","error","clip"]}})),&["x","y"])),
        variant("type",&["rect"],combine(combine(shape.clone(),extents.clone()),json!({"radius":spacing})),&["x","y","width","height"]),
        variant("type",&["ellipse","circle"],combine(shape.clone(),extents.clone()),&["x","y","width","height"]),
        variant("type",&["line"],combine(line,json!({"x2":coord,"y2":coord})),&["x","y","x2","y2"]),
        variant("type",&["path"],combine(shape.clone(),json!({"d":path})),&["d"]),
        variant("type",&["polygon"],combine(shape,json!({"points":{"type":"array","minItems":3,"items":{"type":"array","minItems":2,"maxItems":2,"items":coord}}})),&["points"]),
        variant("type",&["image"],combine(position.clone(),picture.clone()),&["x","y","width","height","path"]),
        variant("type",&["group"],combine(position,json!({"items":items,"scaleX":scale,"scaleY":scale})),&["items"])
    ]});
    let sheet = combine(
        extents.clone(),
        json!({"size":{"enum":["A3","A4","A5","Letter","Legal"]},"orientation":{"enum":["portrait","landscape"]},"items":items}),
    );
    let setup = combine(
        sheet.clone(),
        json!({"margin":spacing,"margins":object(json!({"left":spacing,"top":spacing,"right":spacing,"bottom":spacing}),&[]),"pageNumbers":flag,"header":items,"footer":items}),
    );
    let paragraph = combine(
        layout.clone(),
        json!({"width":length,"spaceBefore":spacing,"spaceAfter":spacing,"keepTogether":flag,"keepWithNext":flag}),
    );
    let para = combine(paragraph.clone(), json!({"style":path}));
    let level = json!({"type":"integer","minimum":1,"maximum":6});
    let cell_style = combine(layout, json!({"background":color}));
    let cell = content(object(
        combine(
            combine(cell_style.clone(), words.clone()),
            json!({"rowSpan":{"type":"integer","minimum":1,"maximum":10000},"colSpan":{"type":"integer","minimum":1,"maximum":256}}),
        ),
        &[],
    ));
    let block = json!({"oneOf":[
        content(variant("type",&["heading"],combine(combine(para.clone(),words.clone()),json!({"level":level})),&[])),
        content(variant("type",&["paragraph"],combine(para.clone(),words),&[])),
        variant("type",&["list"],combine(para,json!({"items":array(string.clone()),"ordered":flag})),&["items"]),
        variant("type",&["image"],combine(picture,json!({"spaceAfter":spacing})),&["path","height"]),
        variant("type",&["formula"],json!({"latex":path,"size":length}),&["latex"]),
        variant("type",&["chart"],json!({"kind":{"enum":["bar","line"]},"values":array(json!({"type":"number","minimum":0,"maximum":1e30})),"labels":array(string.clone()),"alt":string,"color":color,"height":{"type":"number","minimum":40,"maximum":14400}}),&["values"]),
        variant("type",&["table"],json!({"rows":array(array(json!({"anyOf":[string,cell]}))),"columns":{"type":"array","minItems":1,"maxItems":256,"items":length},"headerRows":{"type":"integer","minimum":0,"maximum":10000},"cellStyle":object(cell_style.clone(),&[]),"headerStyle":object(cell_style,&[]),"padding":spacing,"border":color,"spaceAfter":spacing}),&["rows"]),
        variant("type",&["toc","page_break"],json!({}),&[])
    ]});
    let pages =
        json!({"type":"array","items":number,"minItems":1,"maxItems":100000,"uniqueItems":true});
    let mut link = variant(
        "op",
        &["link"],
        json!({"page":number,"region":region,"uri":uri,"target":number}),
        &["page", "region"],
    );
    link["oneOf"] = json!([{"required":["uri"]},{"required":["target"]}]);
    let dpi = json!({"type":"integer","minimum":36,"maximum":600});
    let mut redact = region.clone();
    redact["properties"]["page"] = number.clone();
    redact["required"]
        .as_array_mut()
        .unwrap()
        .push("page".into());
    let op = json!({"oneOf":[
        variant("op",&["rotate"],json!({"pages":pages,"degrees":{"type":"integer","enum":[-270,-180,-90,90,180,270]}}),&["degrees"]),
        variant("op",&["overlay"],json!({"pages":pages,"items":items}),&["items"]),
        variant("op",&["crop"],json!({"pages":pages,"region":region}),&["region"]),
        variant("op",&["resize"],combine(extents,json!({"pages":pages})),&["width","height"]),
        variant("op",&["insert","replace"],json!({"path":path,"page":number}),&["path","page"]),
        variant("op",&["bookmark"],json!({"page":number,"level":level,"title":path}),&["page","title"]),link,
        variant("op",&["highlight","underline"],json!({"page":number,"region":region,"text":string}),&["page","region"]),
        variant("op",&["comment"],json!({"page":number,"region":region,"text":path}),&["page","region","text"]),
        variant("op",&["remove_annotation"],json!({"page":number,"annotation":number}),&["page","annotation"]),
        variant("op",&["attach"],json!({"path":path,"name":path}),&["path","name"]),variant("op",&["detach"],json!({"name":path}),&["name"]),
        variant("op",&["replace_text"],json!({"pages":pages,"find":path,"text":{"type":"string","maxLength":4096}}),&["find","text"]),
        variant("op",&["replace_image"],json!({"path":path,"object":{"type":"array","minItems":2,"maxItems":2,"prefixItems":[number,{"type":"integer","minimum":0,"maximum":65535}]}}),&["object","path"]),
        variant("op",&["sanitize"],json!({"dpi":dpi}),&[]),variant("op",&["redact"],json!({"regions":array(redact),"dpi":dpi}),&["regions"])
    ]});
    json!({"run":run,"item":item,"sheet":object(sheet,&[]),"block":block,"op":op,"style":object(paragraph,&[]),"setup":object(setup,&[]),"text":content(object(text,&[])),"pages":pages,"region":region})
}
fn recipe() -> Value {
    let string = json!({"type":"string"});
    json!({"sheets":array(json!({"$ref":"#/$defs/sheet"})),"blocks":array(json!({"$ref":"#/$defs/block"})),"pageSetup":{"$ref":"#/$defs/setup"},"styles":{"type":"object","additionalProperties":{"$ref":"#/$defs/style"}},"tagged":{"type":"boolean"},"language":{"type":"string","minLength":1},"metadata":object(json!({"title":string,"author":string,"subject":string,"keywords":string,"creator":string}),&[])})
}
fn create_modes() -> Value {
    json!([{"required":["blocks"],"properties":{"sheets":false}},{"properties":{"blocks":false,"pageSetup":false,"styles":false}}])
}
pub(super) static RECIPE: LazyLock<JsonMap> = LazyLock::new(|| {
    let mut input = object(recipe(), &[]);
    input["oneOf"] = create_modes();
    let archive = object(
        json!({"format":{"const":"pdf"},"base64":{"type":"string","minLength":1,"maxLength":357913944}}),
        &["format", "base64"],
    );
    std::mem::take(
        json!({"$defs":definitions(),"oneOf":[input,archive]})
            .as_object_mut()
            .unwrap(),
    )
});

pub(super) fn schemas() -> (JsonMap, JsonMap) {
    let path = json!({"type":"string","minLength":1});
    let flag = json!({"type":"boolean"});
    let number = json!({"type":"integer","minimum":1,"maximum":4294967295u32});
    let defs = definitions();
    let props = combine(
        recipe(),
        json!({
            "action":{"type":"string","enum":["create","edit","inspect","extract","search","measure","merge","split","render","validate","export_json"]},
            "path":path,"out":path,"overwrite":flag,"jsonPath":path,"mode":{"enum":["archive","extract"]},"flatten":flag,
            "pages":defs["pages"],"page":number,"ops":array(json!({"$ref":"#/$defs/op"})),"inputs":array(path.clone()),"image":number,"attachment":path,
            "details":flag,"strict":flag,"includeHidden":flag,"order":{"enum":["physical","logical"]},"query":path,"ocr":{"type":"string","pattern":"^[a-zA-Z][a-zA-Z0-9_]*(\\+[a-zA-Z][a-zA-Z0-9_]*)*$","maxLength":100},
            "textBox":{"$ref":"#/$defs/text"},"width":{"type":"integer","minimum":1,"maximum":4096},"columns":{"type":"integer","minimum":1,"maximum":16},"region":defs["region"],
            "fields":{"type":"object","minProperties":1,"additionalProperties":{"anyOf":[{"type":["string","boolean"]},array(json!({"type":"string"}))]}}
        }),
    );
    let mut model = object(props.clone(), &["action"]);
    for key in ["sheets", "blocks", "ops"] {
        model["properties"][key]["items"] = json!({"type":"object"})
    }
    for key in ["styles", "pageSetup", "textBox", "fields"] {
        model["properties"][key] = json!({"type":"object"})
    }
    let mut schema = object(props, &["action"]);
    schema["$defs"] = defs;
    let mut rules = Vec::new();
    for (action, allowed, required) in [
        (
            "create",
            &[
                "sheets",
                "metadata",
                "overwrite",
                "tagged",
                "language",
                "blocks",
                "styles",
                "pageSetup",
                "jsonPath",
            ][..],
            &[][..],
        ),
        (
            "edit",
            &[
                "pages",
                "ops",
                "metadata",
                "fields",
                "out",
                "overwrite",
                "flatten",
            ],
            &[],
        ),
        ("inspect", &["pages", "details", "strict"], &[]),
        (
            "extract",
            &[
                "pages",
                "page",
                "image",
                "attachment",
                "out",
                "overwrite",
                "details",
                "includeHidden",
                "order",
                "ocr",
                "query",
                "strict",
            ],
            &[],
        ),
        (
            "search",
            &["pages", "query", "ocr", "strict", "order"],
            &["query"],
        ),
        ("measure", &["textBox"], &["textBox"]),
        (
            "merge",
            &["inputs", "out", "overwrite", "flatten"],
            &["inputs", "out"],
        ),
        (
            "split",
            &["pages", "out", "overwrite", "flatten"],
            &["pages", "out"],
        ),
        (
            "render",
            &[
                "page",
                "pages",
                "width",
                "columns",
                "region",
                "out",
                "overwrite",
            ],
            &["out"],
        ),
        ("validate", &[], &[]),
        (
            "export_json",
            &[
                "mode",
                "pages",
                "out",
                "overwrite",
                "details",
                "includeHidden",
                "order",
                "ocr",
                "query",
                "strict",
            ],
            &[],
        ),
    ] {
        let disabled: JsonMap = schema["properties"]
            .as_object()
            .unwrap()
            .keys()
            .filter(|k| {
                k.as_str() != "action"
                    && !(k.as_str() == "path" && action != "measure")
                    && !allowed.contains(&k.as_str())
            })
            .map(|k| (k.clone(), false.into()))
            .collect();
        let mut req = required.to_vec();
        if action != "measure" {
            req.push("path")
        }
        let mut then = json!({"properties":disabled,"required":req});
        match action {
            "create" => {
                let disabled: JsonMap = recipe()
                    .as_object()
                    .unwrap()
                    .keys()
                    .map(|k| (k.clone(), false.into()))
                    .collect();
                then["if"] = json!({"required":["jsonPath"]});
                then["then"] = json!({"properties":disabled});
                then["else"] = json!({"oneOf":create_modes()});
            }
            "edit" => {
                then["anyOf"] = json!([{"required":["pages"]},{"required":["ops"]},{"required":["metadata"]},{"required":["fields"]},{"required":["flatten"],"properties":{"flatten":{"const":true}}}])
            }
            "render" => then["not"] = json!({"required":["page","pages"]}),
            "extract" | "export_json" => {
                let mut other = json!({"pages":false,"details":false,"includeHidden":false,"order":false,"ocr":false,"query":false,"strict":false});
                if action == "extract" {
                    other["attachment"] = false.into();
                    let mut file = other.clone();
                    file.as_object_mut().unwrap().remove("attachment");
                    file["image"] = false.into();
                    file["page"] = false.into();
                    then["oneOf"] = json!([{"required":["image","page","out"],"properties":other},{"required":["attachment","out"],"properties":file},{"properties":{"page":false,"image":false,"attachment":false,"out":false,"overwrite":false}}]);
                } else {
                    then["if"] =
                        json!({"required":["mode"],"properties":{"mode":{"const":"archive"}}});
                    then["then"] = json!({"properties":other});
                }
            }
            _ => {}
        }
        rules.push(json!({"if":{"properties":{"action":{"const":action}}},"then":then}));
    }
    schema["allOf"] = rules.into();
    (
        std::mem::take(schema.as_object_mut().unwrap()),
        std::mem::take(model.as_object_mut().unwrap()),
    )
}
