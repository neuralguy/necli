use crate::core::models::primitives::JsonMap;
use serde_json::{json, Value};

fn object(properties: Value, required: &[&str]) -> Value {
    json!({"type":"object","properties":properties,"required":required,"additionalProperties":false})
}

fn array(items: Value) -> Value {
    json!({"type":"array","minItems":1,"items":items})
}

pub(super) fn schemas() -> (JsonMap, JsonMap) {
    let path = json!({"type":"string","minLength":1});
    let number = json!({"type":"integer","minimum":1,"maximum":4294967295u32});
    let mut pages = array(number.clone());
    pages["uniqueItems"] = true.into();
    let coord = json!({"type":"number","minimum":-14400,"maximum":14400});
    let length = json!({"type":"number","exclusiveMinimum":0,"maximum":14400});
    let color = json!({"type":"string","pattern":"^#?[0-9a-fA-F]{6}$"});
    let opacity = json!({"type":"number","minimum":0,"maximum":1});
    let items = array(json!({"oneOf":[
        object(json!({"type":{"const":"text"},"x":coord,"y":coord,"text":{"type":"string"},"font":path,"bold":{"type":"boolean"},"size":length,"color":color,"width":length,"opacity":opacity,"angle":coord}), &["type","x","y","text"]),
        object(json!({"type":{"const":"rect"},"x":coord,"y":coord,"width":length,"height":length,"color":color,"opacity":opacity}), &["type","x","y","width","height"]),
        object(json!({"type":{"const":"line"},"x":coord,"y":coord,"x2":coord,"y2":coord,"thickness":length,"color":color}), &["type","x","y","x2","y2"]),
        object(json!({"type":{"const":"image"},"path":path,"x":coord,"y":coord,"width":length,"height":length}), &["type","path","x","y","width","height"])
    ]}));
    let sheet = object(json!({"width":length,"height":length,"items":items}), &[]);
    let ops = array(json!({"oneOf":[
        object(json!({"op":{"const":"rotate"},"pages":pages,"degrees":{"type":"integer","enum":[-270,-180,-90,90,180,270]}}), &["op","degrees"]),
        object(json!({"op":{"const":"overlay"},"pages":pages,"items":items}), &["op","items"])
    ]}));
    let string = json!({"type":"string"});
    let meta = object(
        json!({"title":string,"author":string,"subject":string,"keywords":string,"creator":string}),
        &[],
    );
    let properties = json!({
        "action":{"type":"string","enum":["create","edit","inspect","extract","merge","split","render","validate","export_json"]},
        "path":path,"out":path,"overwrite":{"type":"boolean"},"metadata":meta,
        "sheets":array(sheet),"pages":pages,"ops":ops,
        "inputs":array(path.clone()),"page":number,"image":number,
        "width":{"type":"integer","minimum":1,"maximum":4096},
        "fields":{"type":"object","minProperties":1,"additionalProperties":{"type":["string","boolean"]}}
    });
    let mut model = object(properties.clone(), &["action", "path"]);
    for key in ["sheets", "ops"] {
        model["properties"][key]["items"] = json!({"type":"object"});
    }
    model["properties"]["fields"] = json!({"type":"object"});
    let mut schema = object(properties, &["action", "path"]);
    let mut rules = Vec::new();
    for (action, allowed, required) in [
        ("create", &["sheets", "metadata", "overwrite"][..], &[][..]),
        (
            "edit",
            &["pages", "ops", "metadata", "fields", "out", "overwrite"],
            &[],
        ),
        ("inspect", &["pages"], &[]),
        (
            "extract",
            &["pages", "page", "image", "out", "overwrite"],
            &[],
        ),
        ("merge", &["inputs", "out", "overwrite"], &["inputs", "out"]),
        ("split", &["pages", "out", "overwrite"], &["pages", "out"]),
        ("render", &["page", "width", "out", "overwrite"], &["out"]),
        ("validate", &[], &[]),
        ("export_json", &["pages", "out", "overwrite"], &[]),
    ] {
        let disabled: JsonMap = schema["properties"]
            .as_object()
            .unwrap()
            .keys()
            .filter(|key| {
                !matches!(key.as_str(), "action" | "path") && !allowed.contains(&key.as_str())
            })
            .map(|key| (key.clone(), Value::Bool(false)))
            .collect();
        let mut then = json!({"properties":disabled,"required":required});
        if action == "edit" {
            then["anyOf"] = json!([{"required":["pages"]},{"required":["ops"]},{"required":["metadata"]},{"required":["fields"]}]);
        } else if action == "extract" {
            then["oneOf"] = json!([
                {"required":["image","page","out"],"properties":{"pages":false}},
                {"properties":{"page":false,"image":false,"out":false,"overwrite":false}}
            ]);
        }
        rules.push(json!({"if":{"properties":{"action":{"const":action}}},"then":then}));
    }
    schema["allOf"] = rules.into();
    (
        std::mem::take(schema.as_object_mut().unwrap()),
        std::mem::take(model.as_object_mut().unwrap()),
    )
}
