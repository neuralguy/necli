use super::super::docx::xml_utils::XNode;
use super::{
    archive::{relative_target, PackageArchive},
    constants::{A_NS, P_NS, R_NS},
    xmlutil::{close_start, parse_xml, xml_escape_text},
};
fn notes_body(n: &XNode) -> Option<&XNode> {
    n.path("p:cSld/p:spTree")?
        .named("p:sp")
        .find(|s| s.path("p:nvSpPr/p:nvPr/p:ph").and_then(|p| p.attr("type")) == Some("body"))
}
pub fn read_notes(archive: &PackageArchive, slide_path: &str) -> Result<Option<String>, String> {
    let Some(path) = archive.related_part(slide_path, "notesSlide")? else {
        return Ok(None);
    };
    let n = parse_xml(
        archive
            .read_text(&path)?
            .ok_or("speaker notes part is missing")?,
    )?;
    let Some(body) = notes_body(&n).and_then(|s| s.child("p:txBody")) else {
        return Ok(Some(String::new()));
    };
    Ok(Some(
        body.named("a:p")
            .map(|p| {
                p.tags()
                    .map(|c| {
                        if c.name == "a:br" {
                            "\n".to_owned()
                        } else {
                            c.child("a:t").map(XNode::text).unwrap_or_default()
                        }
                    })
                    .collect::<String>()
            })
            .collect::<Vec<_>>()
            .join("\n"),
    ))
}
fn notes_shell(kind: &str, presentation: &XNode) -> Result<String, String> {
    let size = |n: &XNode, k: &str| {
        n.num(k)
            .filter(|v| *v > 0)
            .map(|v| v as i128)
            .ok_or("speaker notes require positive presentation dimensions")
    };
    let page = presentation
        .child("p:notesSz")
        .ok_or("speaker notes require a notes page size")?;
    let (w, h) = (size(page, "cx")?, size(page, "cy")?);
    let (sw, sh) = if let Some(s) = presentation.child("p:sldSz") {
        (size(s, "cx")?, size(s, "cy")?)
    } else {
        (4, 3)
    };
    let margin = w.min(h) / 12;
    let thumb_w = (w - 2 * margin).min((h / 2 - margin) * sw / sh);
    let thumb_h = thumb_w * sh / sw;
    let top = margin * 2 + thumb_h;
    let mut tree=r#"<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>"#.to_owned();
    for (id, ph, label, x, y, cx, cy) in [
        (
            2,
            "sldImg",
            "Slide image",
            (w - thumb_w) / 2,
            margin,
            thumb_w,
            thumb_h,
        ),
        (
            3,
            "body",
            "Speaker notes",
            margin,
            top,
            w - 2 * margin,
            h - top - margin,
        ),
    ] {
        let text = if ph == "body" {
            "<p:txBody><a:bodyPr/><a:lstStyle/><a:p/></p:txBody>"
        } else {
            ""
        };
        tree.push_str(&format!(r#"<p:sp><p:nvSpPr><p:cNvPr id="{id}" name="{label}"/><p:cNvSpPr/><p:nvPr><p:ph type="{ph}" idx="{id}"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm></p:spPr>{text}</p:sp>"#));
    }
    let colors = if kind == "notesMaster" {
        r#"<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/><p:notesStyle><a:lvl1pPr><a:defRPr sz="1400"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill></a:defRPr></a:lvl1pPr></p:notesStyle>"#
    } else {
        "<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>"
    };
    Ok(format!(
        r#"<p:{kind} xmlns:p="{P_NS}" xmlns:a="{A_NS}"><p:cSld><p:spTree>{tree}</p:spTree></p:cSld>{colors}</p:{kind}>"#
    ))
}
fn notes_master(
    archive: &mut PackageArchive,
    slide: &str,
    xml: &str,
    root: &XNode,
) -> Result<String, String> {
    let presentation = "ppt/presentation.xml";
    if let Some(path) = archive.related_part(presentation, "notesMaster")? {
        return Ok(path);
    }
    let theme = archive
        .resolve_slide_chain(slide)?
        .theme_path
        .ok_or("speaker notes require a presentation and theme")?;
    let path = archive.next_part("ppt/notesMasters/notesMaster", "xml");
    archive.set_content_type(
        &path,
        "application/vnd.openxmlformats-officedocument.presentationml.notesMaster+xml",
    )?;
    archive.write_text(&path, notes_shell("notesMaster", root)?);
    archive.relate(&path, "theme", &theme, false)?;
    let relation = archive.relate(presentation, "notesMaster", &path, false)?;
    let pos = root
        .tags()
        .find(|c| {
            matches!(
                c.name.as_str(),
                "p:handoutMasterIdLst" | "p:sldIdLst" | "p:sldSz" | "p:notesSz"
            )
        })
        .map_or_else(|| close_start(xml, root), |c| c.start);
    let listing = format!(
        r#"<p:notesMasterIdLst xmlns:p="{P_NS}" xmlns:r="{R_NS}"><p:notesMasterId r:id="{}"/></p:notesMasterIdLst>"#,
        relation.id
    );
    let mut next = xml.to_owned();
    next.insert_str(pos, &listing);
    archive.write_text(presentation, next);
    Ok(path)
}
pub fn write_notes(archive: &mut PackageArchive, slide: &str, text: &str) -> Result<(), String> {
    let (path, mut xml) = if let Some(path) = archive.related_part(slide, "notesSlide")? {
        let xml = archive
            .read_text(&path)?
            .ok_or("speaker notes part is missing")?
            .to_owned();
        (path, xml)
    } else {
        let xml = archive
            .read_text("ppt/presentation.xml")?
            .ok_or("speaker notes require a presentation")?
            .to_owned();
        let presentation = parse_xml(&xml)?;
        let master = notes_master(archive, slide, &xml, &presentation)?;
        let path = archive.next_part("ppt/notesSlides/notesSlide", "xml");
        archive.set_content_type(
            &path,
            "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml",
        )?;
        archive.relate(slide, "notesSlide", &path, false)?;
        archive.relate(&path, "notesMaster", &master, false)?;
        archive.relate(&path, "slide", slide, false)?;
        (path, notes_shell("notes", &presentation)?)
    };
    let n = parse_xml(&xml)?;
    let shape = notes_body(&n).ok_or("notes slide does not have a speaker notes placeholder")?;
    let paragraphs = text
        .replace("\r\n", "\n")
        .replace('\r', "\n")
        .split('\n')
        .map(|s| format!("<a:p><a:r><a:t>{}</a:t></a:r></a:p>", xml_escape_text(s)))
        .collect::<String>();
    if let Some(body) = shape.child("p:txBody") {
        if body.end == body.open_end {
            xml.replace_range(body.end - 2..body.end, &format!(">{paragraphs}</p:txBody>"))
        } else {
            xml.insert_str(close_start(&xml, body), &paragraphs);
            for p in body.named("a:p").collect::<Vec<_>>().into_iter().rev() {
                xml.replace_range(p.start..p.end, "")
            }
        }
    } else {
        xml.insert_str(
            close_start(&xml, shape),
            &format!("<p:txBody><a:bodyPr/>{paragraphs}</p:txBody>"),
        )
    }
    archive.write_text(&path, xml);
    Ok(())
}
pub fn duplicate_notes(
    archive: &mut PackageArchive,
    source: &str,
    destination: &str,
) -> Result<(), String> {
    let Some(path) = archive.related_part(source, "notesSlide")? else {
        return Ok(());
    };
    let new_path = archive.next_part("ppt/notesSlides/notesSlide", "xml");
    archive.set_content_type(
        &new_path,
        "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml",
    )?;
    let bytes = archive
        .entries
        .get(&path)
        .ok_or("speaker notes part is missing")?
        .clone();
    archive.entries.insert(new_path.clone(), bytes);
    let mut rels = archive.read_rels(&path)?;
    for r in rels
        .values_mut()
        .filter(|r| !r.external() && r.r#type.ends_with("/slide"))
    {
        r.target = relative_target(&new_path, destination)
    }
    archive.write_rels(&new_path, &rels);
    archive.relate(destination, "notesSlide", &new_path, false)?;
    Ok(())
}
