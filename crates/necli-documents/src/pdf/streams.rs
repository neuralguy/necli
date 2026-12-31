use super::pages::{inherited, Geometry};
use lopdf::{
    content::{Content, Operation},
    Dictionary, Document, Object, ObjectId, Stream,
};
use std::{
    collections::{BTreeMap, HashSet},
    io::Read,
};

pub(super) const MAX_BYTES: usize = 32 * 1024 * 1024;

fn predict(mut data: Vec<u8>, params: Option<&Dictionary>) -> Result<Vec<u8>, String> {
    let Some(params) = params else {
        return Ok(data);
    };
    let num = |key: &[u8], default| params.get(key).and_then(Object::as_i64).unwrap_or(default);
    let predictor = num(b"Predictor", 1);
    if predictor == 1 {
        return Ok(data);
    }
    let columns = num(b"Columns", 1);
    let colors = num(b"Colors", 1);
    let bits = num(b"BitsPerComponent", 8);
    if !(1..=MAX_BYTES as i64).contains(&columns)
        || !(1..=32).contains(&colors)
        || !matches!(bits, 1 | 2 | 4 | 8 | 16)
    {
        return Err("Invalid predictor dimensions".into());
    }
    let row = ((columns * colors * bits) as u64).div_ceil(8) as usize;
    let pixel = ((colors * bits) as usize).div_ceil(8);
    if row > data.len() {
        return Err("Invalid predictor data size".into());
    }
    match predictor {
        2 if bits == 8 && data.len().is_multiple_of(row) => {
            for line in data.chunks_exact_mut(row) {
                for i in pixel..line.len() {
                    line[i] = line[i].wrapping_add(line[i - pixel]);
                }
            }
            Ok(data)
        }
        10..=15 if data.len().is_multiple_of(row + 1) => {
            let mut previous = vec![0; row];
            let mut offset = 0;
            for start in (0..data.len()).step_by(row + 1) {
                let filter = data[start]
                    .try_into()
                    .map_err(|_| "Invalid PNG predictor")?;
                let line = &mut data[start + 1..=start + row];
                lopdf::filters::png::decode_row(filter, pixel, &previous, line);
                previous.copy_from_slice(line);
                data.copy_within(start + 1..=start + row, offset);
                offset += row;
            }
            data.truncate(offset);
            Ok(data)
        }
        2 | 10..=15 => Err("Invalid or unsupported predictor rows".into()),
        _ => Err(format!("Unsupported predictor {predictor}")),
    }
}

pub(super) fn decode(stream: &Stream) -> Result<Vec<u8>, String> {
    if stream.content.len() > MAX_BYTES {
        return Err("Content exceeds 32 MiB".into());
    }
    let mut data = stream.content.clone();
    let filters = if stream.dict.has(b"Filter") {
        stream.filters().map_err(|e| e.to_string())?
    } else {
        vec![]
    };
    for (index, filter) in filters.into_iter().enumerate() {
        let params = match stream.dict.get(b"DecodeParms") {
            Ok(Object::Array(a)) => a.get(index).and_then(|o| o.as_dict().ok()),
            Ok(Object::Dictionary(d)) => Some(d),
            _ => None,
        };
        let mut next = Vec::new();
        match filter {
            b"ASCIIHexDecode" | b"AHx" => {
                let mut high = None;
                for b in data {
                    if b == b'>' {
                        break;
                    }
                    if b.is_ascii_whitespace() || b == 0 {
                        continue;
                    }
                    let digit = char::from(b).to_digit(16).ok_or("Invalid ASCIIHex digit")? as u8;
                    if let Some(h) = high.take() {
                        next.push(h | digit)
                    } else {
                        high = Some(digit << 4)
                    }
                }
                if let Some(h) = high {
                    next.push(h)
                }
            }
            b"RunLengthDecode" | b"RL" => {
                let mut input = data.as_slice();
                while let Some((&n, rest)) = input.split_first() {
                    match n {
                        128 => break,
                        0..=127 => {
                            let len = n as usize + 1;
                            next.extend_from_slice(
                                rest.get(..len).ok_or("Short RunLength literal")?,
                            );
                            input = &rest[len..];
                        }
                        _ => {
                            let (&value, tail) =
                                rest.split_first().ok_or("Short RunLength repeat")?;
                            next.extend(std::iter::repeat_n(value, 257 - n as usize));
                            input = tail;
                        }
                    }
                    if next.len() > MAX_BYTES {
                        return Err("Content exceeds 32 MiB".into());
                    }
                }
            }
            b"FlateDecode" | b"Fl" => {
                flate2::read::ZlibDecoder::new(data.as_slice())
                    .take(MAX_BYTES as u64 + 1)
                    .read_to_end(&mut next)
                    .map_err(|e| e.to_string())?;
            }
            b"LZWDecode" | b"LZW" => {
                use weezl::{decode::Decoder, BitOrder, LzwStatus};
                let early = params
                    .and_then(|d| d.get(b"EarlyChange").and_then(Object::as_i64).ok())
                    != Some(0);
                let mut decoder = if early {
                    Decoder::with_tiff_size_switch(BitOrder::Msb, 8)
                } else {
                    Decoder::new(BitOrder::Msb, 8)
                };
                let mut input = data.as_slice();
                let mut buf = [0; 8192];
                loop {
                    let result = decoder.decode_bytes(input, &mut buf);
                    if next.len() + result.consumed_out > MAX_BYTES {
                        return Err("Content exceeds 32 MiB".into());
                    }
                    next.extend_from_slice(&buf[..result.consumed_out]);
                    input = &input[result.consumed_in..];
                    match result.status.map_err(|e| e.to_string())? {
                        LzwStatus::Ok => {}
                        LzwStatus::Done => break,
                        LzwStatus::NoProgress => return Err("Incomplete LZW data".into()),
                    }
                }
            }
            b"ASCII85Decode" | b"A85" => {
                let mut value = 0u64;
                let mut count = 0;
                let mut input = data.into_iter();
                while let Some(b) = input.next() {
                    match b {
                        b'~' if input.next() == Some(b'>') => break,
                        0 | 9 | 10 | 12 | 13 | 32 => continue,
                        b'z' if count == 0 => next.extend_from_slice(&[0; 4]),
                        b'!'..=b'u' => {
                            value = value * 85 + u64::from(b - b'!');
                            count += 1;
                            if count == 5 {
                                next.extend_from_slice(
                                    &u32::try_from(value)
                                        .map_err(|_| "ASCII85 overflow")?
                                        .to_be_bytes(),
                                );
                                count = 0;
                                value = 0;
                            }
                        }
                        _ => return Err("Invalid ASCII85 data".into()),
                    }
                    if next.len() > MAX_BYTES {
                        return Err("Content exceeds 32 MiB".into());
                    }
                }
                if count == 1 {
                    return Err("Incomplete ASCII85 group".into());
                }
                if count > 1 {
                    for _ in count..5 {
                        value = value * 85 + 84;
                    }
                    let bytes = u32::try_from(value)
                        .map_err(|_| "ASCII85 overflow")?
                        .to_be_bytes();
                    next.extend_from_slice(&bytes[..count - 1]);
                }
            }
            _ => {
                return Err(format!(
                    "Unsupported content filter {}",
                    String::from_utf8_lossy(filter)
                ))
            }
        }
        if next.len() > MAX_BYTES {
            return Err("Content exceeds 32 MiB".into());
        }
        data = match filter {
            b"FlateDecode" | b"Fl" | b"LZWDecode" | b"LZW" => predict(next, params)?,
            _ => next,
        };
    }
    Ok(data)
}

pub(super) fn page_data(doc: &Document, id: ObjectId) -> Result<Vec<u8>, String> {
    let page = doc.get_dictionary(id).map_err(|e| e.to_string())?;
    if !page.has(b"Contents") {
        return Ok(Vec::new());
    }
    let value = page
        .get_deref(b"Contents", doc)
        .map_err(|e| e.to_string())?;
    let streams = match value {
        Object::Array(a) => a.as_slice(),
        Object::Null => &[],
        o => std::slice::from_ref(o),
    };
    let mut data = Vec::new();
    for o in streams {
        let s = doc
            .dereference(o)
            .and_then(|(_, v)| v.as_stream())
            .map_err(|e| e.to_string())?;
        data.extend(decode(s)?);
        data.push(b'\n');
        if data.len() > MAX_BYTES {
            return Err("Page streams exceed 32 MiB".into());
        }
    }
    Ok(data)
}

pub(super) fn resources(doc: &Document, id: ObjectId) -> Result<Dictionary, String> {
    let obj = if let Ok(s) = doc.get_object(id).and_then(Object::as_stream) {
        s.dict.get(b"Resources").ok()
    } else {
        inherited(doc, id, b"Resources")?
    };
    match obj {
        Some(o) => doc
            .dereference(o)
            .and_then(|(_, o)| o.as_dict())
            .cloned()
            .map_err(|e| e.to_string()),
        None => Ok(Dictionary::new()),
    }
}

fn resource(op: &Operation) -> Option<(&'static str, &[u8])> {
    let kind = match op.operator.as_str() {
        "Do" => "XObject",
        "Tf" => "Font",
        "gs" => "ExtGState",
        "sh" => "Shading",
        "CS" | "cs" => "ColorSpace",
        "SCN" | "scn" => "Pattern",
        "BDC" | "DP" => "Properties",
        _ => return None,
    };
    let key = if kind == "Font" {
        op.operands.first()
    } else {
        op.operands.last()
    }?
    .as_name()
    .ok()?;
    if kind == "ColorSpace"
        && matches!(
            key,
            b"DeviceRGB" | b"DeviceCMYK" | b"DeviceGray" | b"Pattern"
        )
    {
        return None;
    }
    Some((kind, key))
}

fn arity(op: &str) -> Option<usize> {
    Some(match op {
        "q" | "Q" | "BT" | "ET" | "h" | "S" | "s" | "f" | "F" | "f*" | "B" | "B*" | "b" | "b*"
        | "n" | "W" | "W*" | "T*" | "EMC" | "BX" | "EX" => 0,
        "w" | "J" | "j" | "M" | "ri" | "i" | "gs" | "Tc" | "Tw" | "Tz" | "TL" | "Tr" | "Ts"
        | "Tj" | "TJ" | "'" | "CS" | "cs" | "G" | "g" | "sh" | "Do" | "MP" | "BMC" => 1,
        "d" | "m" | "l" | "Tf" | "Td" | "TD" | "d0" | "DP" | "BDC" => 2,
        "\"" | "RG" | "rg" => 3,
        "v" | "y" | "re" | "K" | "k" => 4,
        "cm" | "c" | "Tm" | "d1" => 6,
        _ => return None,
    })
}

#[derive(Default)]
struct Walk {
    visited: HashSet<ObjectId>,
    errors: Vec<String>,
    warnings: Vec<String>,
    clean: BTreeMap<ObjectId, Dictionary>,
    prune: bool,
    work: usize,
}
impl Walk {
    fn stream(
        &mut self,
        doc: &Document,
        id: ObjectId,
        parent: Option<&Dictionary>,
        depth: usize,
    ) -> Result<(), String> {
        if depth > 40 || self.work > 2_000_000 {
            return Err("Content nesting or operation limit reached".into());
        }
        if !self.visited.insert(id) {
            return Ok(());
        }
        let (data, own) = if let Ok(s) = doc.get_object(id).and_then(Object::as_stream) {
            (decode(s)?, s.dict.has(b"Resources"))
        } else {
            (page_data(doc, id)?, true)
        };
        let mut res = if own {
            resources(doc, id)?
        } else {
            parent.cloned().unwrap_or_default()
        };
        let content = Content::decode_strict(&data)
            .map_err(|e| format!("Cannot parse content of object {}: {e}", id.0))?;
        self.work += content.operations.len();
        let mut used = HashSet::new();
        let mut state = 0usize;
        let mut text = false;
        let mut marked = 0usize;
        let mut compatibility = 0usize;
        let mut can_prune = own;
        for (index, op) in content.operations.iter().enumerate() {
            let name = op.operator.as_str();
            let loc = || format!("object {}, operator {} ({name})", id.0, index + 1);
            if self.errors.len() > 128 {
                return Err("Too many errors".into());
            }
            if let Some(n) = arity(name) {
                if n != op.operands.len() {
                    self.errors.push(format!(
                        "{}: expected {n} operands, found {}",
                        loc(),
                        op.operands.len()
                    ));
                    continue;
                }
            } else if compatibility == 0 && !matches!(name, "BI" | "SC" | "sc" | "SCN" | "scn") {
                self.errors.push(format!("{}: unknown operator", loc()));
                can_prune = false;
                continue;
            }
            match name {
                "BX" => compatibility += 1,
                "EX" if compatibility == 0 => self.errors.push(format!("{}: unmatched EX", loc())),
                "EX" => compatibility -= 1,
                "q" => state += 1,
                "Q" if state == 0 => self.errors.push(format!("{}: unbalanced Q", loc())),
                "Q" => state -= 1,
                "BT" if text => self.errors.push(format!("{}: nested BT", loc())),
                "BT" => text = true,
                "ET" if !text => self.errors.push(format!("{}: unmatched ET", loc())),
                "ET" => text = false,
                "Tj" | "TJ" | "'" | "\"" if !text => {
                    self.errors.push(format!("{}: text outside BT/ET", loc()))
                }
                "BMC" | "BDC" => marked += 1,
                "EMC" if marked == 0 => self.errors.push(format!("{}: unmatched EMC", loc())),
                "EMC" => marked -= 1,
                "Do" | "Tf" | "gs" | "sh" if op.operands[0].as_name().is_err() => self
                    .errors
                    .push(format!("{}: expected resource name", loc())),
                "cm" | "Tm" | "Td" | "TD" | "re" | "m" | "l" | "c"
                    if op.operands.iter().any(|o| o.as_float().is_err()) =>
                {
                    self.errors
                        .push(format!("{}: expected numeric operands", loc()))
                }
                _ => {}
            }
            let Some((kind, key)) = resource(op) else {
                continue;
            };
            let object = res
                .get_deref(kind.as_bytes(), doc)
                .and_then(Object::as_dict)
                .and_then(|d| d.get(key))
                .and_then(|o| doc.dereference(o));
            let Ok((child, value)) = object else {
                self.errors.push(format!(
                    "{}: missing {kind} /{}",
                    loc(),
                    String::from_utf8_lossy(key)
                ));
                continue;
            };
            if kind == "XObject" {
                used.insert(key.to_vec());
                if let (Some(k), Object::Stream(s)) = (child, value) {
                    if s.dict.get(b"Subtype").and_then(Object::as_name).ok() == Some(b"Form") {
                        if !s.dict.has(b"Resources") {
                            can_prune = false;
                        }
                        self.stream(doc, k, Some(&res), depth + 1)?;
                    }
                } else {
                    self.errors.push(format!("{}: invalid XObject", loc()))
                }
            }
        }
        if compatibility > 0 {
            self.errors.push(format!("object {}: unclosed BX", id.0));
        }
        if state > 0 || text || marked > 0 {
            self.errors.push(format!("object {}: unclosed graphics, text or marked content (q={state}, BT={text}, BMC={marked})",id.0));
        }
        if self.prune && own {
            if let Ok(objects) = res.get_deref(b"XObject", doc).and_then(Object::as_dict) {
                if !can_prune {
                    self.warnings.push(format!(
                        "Object {} has a form using parent resources, retained shared XObjects",
                        id.0
                    ));
                } else if used.len() < objects.len() {
                    let mut subset = Dictionary::new();
                    for (name, o) in objects.iter().filter(|(k, _)| used.contains(*k)) {
                        subset.set(name.clone(), o.clone());
                    }
                    res.set("XObject", subset);
                    self.clean.insert(id, res);
                }
            }
        }
        Ok(())
    }
}

pub(super) fn clean(
    doc: &mut Document,
    ids: &[ObjectId],
    warnings: &mut Vec<String>,
) -> Result<(), String> {
    let mut walk = Walk {
        prune: true,
        ..Default::default()
    };
    for (i, &id) in ids.iter().enumerate() {
        walk.work = 0;
        if let Err(e) = walk.stream(doc, id, None, 0) {
            warnings.push(format!(
                "Page {}: could not safely prune all shared resources: {e}",
                i + 1
            ));
        }
    }
    warnings.extend(walk.warnings);
    warnings.extend(walk.errors);
    for (id, res) in walk.clean {
        let dict = match doc.get_object_mut(id).map_err(|e| e.to_string())? {
            Object::Stream(s) => &mut s.dict,
            Object::Dictionary(d) => d,
            _ => continue,
        };
        dict.set("Resources", res);
    }
    Ok(())
}

pub(super) fn check(
    doc: &Document,
    id: ObjectId,
    number: usize,
    errors: &mut Vec<String>,
    warnings: &mut Vec<String>,
) {
    let mut walk = Walk::default();
    if let Err(e) = Geometry::new(doc, id).and_then(|_| walk.stream(doc, id, None, 0)) {
        if e.starts_with("Unsupported") || e.contains("limit reached") {
            walk.warnings.push(e)
        } else {
            walk.errors.push(e)
        }
    }
    errors.extend(
        walk.errors
            .into_iter()
            .map(|e| format!("Page {number}: {e}")),
    );
    warnings.extend(
        walk.warnings
            .into_iter()
            .map(|e| format!("Page {number}: {e}")),
    );
}
