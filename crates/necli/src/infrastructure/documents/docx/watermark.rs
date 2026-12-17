use super::xml_utils::{escape_xml_attr, root};
pub const WATERMARK_NS: &str = r#" xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w10="urn:schemas-microsoft-com:office:word""#;
pub fn read_watermark_text(xml: &str) -> Option<String> {
    if !xml.contains("<v:textpath") {
        return None;
    }
    let root = root(xml).ok()?;
    let shapes = root.all("v:shape");
    let shape = shapes
        .iter()
        .find(|c| c.attr("id") == Some("NecliWatermark"))
        .or_else(|| {
            shapes.iter().find(|c| {
                c.attr("id")
                    .and_then(|s| s.strip_prefix("PowerPlusWaterMarkObject"))
                    .is_some_and(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()))
            })
        })?;
    shape
        .deep("v:textpath")?
        .attr("string")
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
}
pub fn watermark_paragraph_xml(
    text: &str,
    shape_id: &str,
    type_id: &str,
) -> Result<String, String> {
    let text = escape_xml_attr(text)?;
    let shape_id = escape_xml_attr(shape_id)?;
    let type_id = escape_xml_attr(type_id)?;
    let shape = format!(
        r###"<v:shape id="NecliWatermark" o:spid="{shape_id}" type="#{type_id}" style="position:absolute;left:0;text-align:left;margin-left:0;margin-top:0;width:412.4pt;height:247.45pt;rotation:315;z-index:-251656192;mso-position-horizontal:center;mso-position-horizontal-relative:margin;mso-position-vertical:center;mso-position-vertical-relative:margin" o:allowincell="f" fillcolor="silver" stroked="f"><v:fill opacity=".5"/><v:textpath style="font-family:&quot;DengXian&quot;;font-size:1pt" string="{text}"/></v:shape>"###
    );
    let shapetype = format!(
        r###"<v:shapetype id="{type_id}" coordsize="21600,21600" o:spt="136" adj="10800" path="m@7,l@8,m@5,21600l@6,21600e"><v:formulas><v:f eqn="sum #0 0 10800"/><v:f eqn="prod #0 2 1"/><v:f eqn="sum 21600 0 @1"/><v:f eqn="sum 0 0 @2"/><v:f eqn="sum 21600 0 @3"/><v:f eqn="if @0 @3 0"/><v:f eqn="if @0 21600 @1"/><v:f eqn="if @0 0 @2"/><v:f eqn="if @0 @4 21600"/><v:f eqn="mid @5 @6"/><v:f eqn="mid @8 @5"/><v:f eqn="mid @7 @8"/><v:f eqn="mid @6 @7"/><v:f eqn="sum @6 0 @5"/></v:formulas><v:path textpathok="t" o:connecttype="custom" o:connectlocs="@9,0;@10,10800;@11,21600;@12,10800" o:connectangles="270,180,90,0"/><v:textpath on="t" fitshape="t"/><v:handles><v:h position="#0,bottomRight" xrange="6629,14971"/></v:handles><o:lock v:ext="edit" text="t" shapetype="t"/></v:shapetype>"###
    );
    Ok(format!(
        r###"<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:pict>{shapetype}{shape}</w:pict></w:r></w:p>"###
    ))
}
