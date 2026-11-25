use crate::xml::escape_text;

const DRAWING_NS: &str = "http://schemas.openxmlformats.org/drawingml/2006/main";
const SHAPE_NS: &str = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape";
const WP_NS: &str = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing";
const MC_NS: &str = "http://schemas.openxmlformats.org/markup-compatibility/2006";
const EMU_PER_PT: f64 = 12700.0;

/// Wrap a DrawingML wordprocessing shape in Word's VML-compatible fallback.
fn alternate_shape(
    name: &str,
    width: i64,
    height: i64,
    id: i64,
    shape_props: &str,
    content: &str,
    filled: bool,
) -> String {
    let wsp = format!(
        "<wps:wsp xmlns:wps=\"{SHAPE_NS}\"><wps:cNvSpPr txBox=\"1\"/>{shape_props}<wps:txbx>{content}</wps:txbx><wps:bodyPr/></wps:wsp>"
    );
    let graphic = format!(
        "<a:graphic xmlns:a=\"{DRAWING_NS}\"><a:graphicData xmlns:a=\"{DRAWING_NS}\" uri=\"{SHAPE_NS}\">{wsp}</a:graphicData></a:graphic>"
    );
    let anchor = format!(
        "<wp:anchor xmlns:wp=\"{WP_NS}\" distT=\"0\" distB=\"0\" distL=\"114300\" distR=\"114300\" simplePos=\"0\" relativeHeight=\"251658240\" behindDoc=\"0\" locked=\"0\" layoutInCell=\"1\" allowOverlap=\"1\"><wp:simplePos x=\"0\" y=\"0\"/><wp:positionH relativeFrom=\"column\"><wp:align>center</wp:align></wp:positionH><wp:positionV relativeFrom=\"paragraph\"><wp:posOffset>0</wp:posOffset></wp:positionV><wp:extent cx=\"{width}\" cy=\"{height}\"/><wp:effectExtent l=\"0\" t=\"0\" r=\"0\" b=\"0\"/><wp:wrapSquare wrapText=\"bothSides\"/><wp:docPr id=\"{id}\" name=\"{name} {id}\"/>{graphic}</wp:anchor>"
    );
    let choice = format!("<mc:Choice Requires=\"wps\"><w:drawing>{anchor}</w:drawing></mc:Choice>");
    let fill = if filled { "t" } else { "f" };
    let fallback = format!(
        "<mc:Fallback><w:pict><v:rect xmlns:v=\"urn:schemas-microsoft-com:vml\" style=\"position:absolute;width:{}pt;height:{}pt\" filled=\"{fill}\" stroked=\"{fill}\"><v:textbox>{content}</v:textbox></v:rect></w:pict></mc:Fallback>",
        width as f64 / EMU_PER_PT, height as f64 / EMU_PER_PT
    );
    format!(
        "<w:p><w:r><mc:AlternateContent xmlns:mc=\"{MC_NS}\" xmlns:wps=\"{SHAPE_NS}\">{choice}{fallback}</mc:AlternateContent></w:r></w:p>"
    )
}

/// Generate an editable textbox with both DrawingML and VML representations.
pub fn textbox_xml() -> String {
    let width = 1_800_000;
    let height = 1_080_000;
    let shape_props = format!(
        "<wps:spPr><a:xfrm><a:off x=\"0\" y=\"0\"/><a:ext cx=\"{width}\" cy=\"{height}\"/></a:xfrm><a:prstGeom prst=\"rect\"><a:avLst/></a:prstGeom><a:solidFill><a:srgbClr val=\"FFFFFF\"/></a:solidFill><a:ln><a:solidFill><a:srgbClr val=\"000000\"/></a:solidFill></a:ln></wps:spPr>"
    );
    let content =
        "<w:txbxContent><w:p><w:r><w:t xml:space=\"preserve\"> </w:t></w:r></w:p></w:txbxContent>";
    alternate_shape("TextBox", width, height, 1, &shape_props, content, true)
}

/// Render the same preset-driven WordArt content as the original JSON CLI.
pub fn wordart_xml(text: &str, preset: Option<&str>) -> String {
    let width = 2_700_000;
    let height = 720_000;
    let color = match preset {
        Some("wordArt-2") => "7B2FBE",
        Some("wordArt-3") => "4472C4",
        Some("wordArt-4") => "1F3864",
        Some("wordArt-5") => "ED7D31",
        Some("wordArt-6") => "C00000",
        _ => "4472C4",
    };
    let text = escape_text(text);
    let content = format!(
        "<w:txbxContent><w:p><w:pPr><w:jc w:val=\"center\"/></w:pPr><w:r><w:rPr><w:b/><w:color w:val=\"{color}\"/><w:sz w:val=\"72\"/><w:szCs w:val=\"72\"/></w:rPr><w:t xml:space=\"preserve\">{text}</w:t></w:r></w:p></w:txbxContent>"
    );
    let props = format!(
        "<wps:spPr><a:xfrm><a:off x=\"0\" y=\"0\"/><a:ext cx=\"{width}\" cy=\"{height}\"/></a:xfrm><a:prstGeom prst=\"rect\"><a:avLst/></a:prstGeom><a:noFill/><a:ln><a:noFill/></a:ln></wps:spPr>"
    );
    alternate_shape("WordArt", width, height, 1, &props, &content, false)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn both_shapes_have_drawingml_and_vml_fallbacks() {
        for shape in [textbox_xml(), wordart_xml("Hello", None)] {
            assert!(shape.contains("<mc:Choice Requires=\"wps\">"));
            assert!(shape.contains("<mc:Fallback>"));
            assert!(shape.contains("<wps:txbx>"));
        }
    }
}
