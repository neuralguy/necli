import shutil
import subprocess
import xml.etree.ElementTree as ET
from io import BytesIO

import pytest
from PIL import Image

from necli.application.workspace_context import use_working_dir
from necli.core.models.tools import ToolCall
from necli.infrastructure.documents.pptx.archive import Relationship
from necli.infrastructure.documents.pptx.engine import PptxDocument, PptxError
from necli.infrastructure.documents.pptx.models import (
    ByteAnchor,
    Element,
    EmuRect,
    Paragraph,
    TextBody,
    TextRun,
    Transform,
)
from necli.infrastructure.documents.pptx.render import build_render_slide, render_png, render_svg
from necli.infrastructure.tools.files.pptx_tool import pptx


def test_svg_and_png_render_geometry_text_chart_group_and_merges(tmp_path):
    """Render representative slide content through both public outputs"""
    document = PptxDocument.create_blank(width_emu=952500, height_emu=952500)
    anchor = ByteAnchor(original_xml="")
    shape = Element(id="1", type="shape", anchor=anchor, transform=Transform(offset=EmuRect(x=0, y=0, cx=380000, cy=190000), flip_h=True), fill={"type": "solid", "color": "#FF0000"}, text=TextBody(wrap=False, paragraphs=[Paragraph(runs=[TextRun(text="Hello")], bullet={"type": "number"}), Paragraph(runs=[TextRun(text="World")], bullet={"type": "number"})]))
    line = Element(id="2", type="shape", anchor=anchor, transform=Transform(offset=EmuRect(x=0, y=300000, cx=380000, cy=190000)), preset_geometry="line", stroke={"fill": {"type": "solid", "color": "#000000"}})
    chart = Element(id="3", type="chart", anchor=anchor, transform=Transform(offset=EmuRect(x=500000, y=0, cx=380000, cy=380000)), chart={"kind": "bar", "series": [{"values": [-2, 3]}]})
    table = Element(id="4", type="table", anchor=anchor, transform=Transform(offset=EmuRect(x=0, y=600000, cx=380000, cy=190000)), col_widths=[190000, 190000], row_heights=[190000], rows=[[{"grid_span": 2, "fill": {"type": "solid", "color": "#00FF00"}}, {"merged": True}]])
    group = Element(id="5", type="group", anchor=anchor, transform=Transform(offset=EmuRect(x=500000, y=500000, cx=380000, cy=380000)), child_offset=EmuRect(x=0, y=0, cx=190000, cy=190000), children=[Element(id="6", type="shape", anchor=anchor, transform=Transform(offset=EmuRect(x=0, y=0, cx=190000, cy=190000)), fill={"type": "solid", "color": "#0000FF"})])
    document.slide(index=0).elements = [shape, line, chart, table, group]
    svg = render_svg(document=document, slide_index=0, fit_width_px=100)
    root = ET.fromstring(text=svg)
    assert "1. " in svg and "2. " in svg
    assert 'scale(2.0 2.0)' in svg
    assert all(float(rect.get("height", "0")) >= 0 for rect in root.findall(path=".//{http://www.w3.org/2000/svg}rect") if rect.get("height") != "100%")
    path = tmp_path / "slide.png"
    render_png(document=document, slide_index=0, output_path=str(path), fit_width_px=100)
    image = Image.open(fp=path).convert(mode="RGB")
    assert image.size == (100, 100)
    assert image.getpixel(xy=(30, 70))[1] > 200
    assert image.getpixel(xy=(70, 70))[2] > 200


def test_crop_gradient_and_chart_kinds_render_to_both_formats(tmp_path):
    """Render a cropped image, gradient and non-bar chart to SVG and PNG"""
    document = PptxDocument.create_blank(width_emu=952500, height_emu=952500)
    anchor = ByteAnchor(original_xml="")
    image = Image.new(mode="RGB", size=(20, 10), color="red")
    buffer = BytesIO()
    image.save(fp=buffer, format="PNG")
    document.archive.entries["ppt/media/picture.png"] = buffer.getvalue()
    picture = Element(id="1", type="picture", anchor=anchor, transform=Transform(offset=EmuRect(cx=400000, cy=400000)), media_ref="ppt/media/picture.png", src_rect={"l": 0.25})
    gradient = Element(id="2", type="shape", anchor=anchor, transform=Transform(offset=EmuRect(x=500000, cx=400000, cy=400000)), fill={"type": "gradient", "stops": [{"pos": 0, "color": "#000000"}, {"pos": 1, "color": "#FFFFFF"}]})
    chart = Element(id="3", type="chart", anchor=anchor, transform=Transform(offset=EmuRect(y=500000, cx=400000, cy=400000)), chart={"kind": "line", "series": [{"values": [-1, 2]}]})
    document.slide(index=0).elements = [picture, gradient, chart]
    svg = render_svg(document=document, slide_index=0, fit_width_px=100)
    assert 'preserveAspectRatio="none"' in svg
    assert "linearGradient" in svg and "polyline" in svg
    path = tmp_path / "slide.png"
    render_png(document=document, slide_index=0, output_path=str(path), fit_width_px=100)
    result = Image.open(fp=path).convert(mode="RGB")
    assert result.getpixel(xy=(10, 10))[0] > 200
    assert result.getpixel(xy=(55, 20)) != result.getpixel(xy=(85, 20))


def test_image_fill_resolves_slide_relationship():
    """Resolve image fill relationships into embedded SVG content"""
    document = PptxDocument.create_blank(width_emu=952500, height_emu=952500)
    slide = document.slide(index=0)
    relations = document.archive.read_rels(part_path=slide.path)
    relations["rId99"] = Relationship(id="rId99", type="image", target="../media/fill.png")
    document.archive.write_rels(part_path=slide.path, relationships=relations)
    image = Image.new(mode="RGB", size=(2, 2), color="red")
    buffer = BytesIO()
    image.save(fp=buffer, format="PNG")
    document.archive.entries["ppt/media/fill.png"] = buffer.getvalue()
    slide.elements = [Element(id="1", type="shape", anchor=ByteAnchor(original_xml=""), transform=Transform(offset=EmuRect(cx=952500, cy=952500)), fill={"type": "image", "rel_id": "rId99"})]
    svg = render_svg(document=document, slide_index=0, fit_width_px=100)
    assert 'data:image/png;base64,' in svg
    assert 'url(#img-1)' in svg


def _render_image(document, tmp_path, width=200):
    """Render both preview formats and return the PNG pixels and parsed SVG"""

    svg = render_svg(document=document, slide_index=0, fit_width_px=width)
    root = ET.fromstring(text=svg)
    path = tmp_path / "preview.png"
    render_png(document=document, slide_index=0, output_path=str(path), fit_width_px=width)
    with Image.open(fp=path) as image:
        return image.convert(mode="RGB"), root


def _rect(x, y, width, height):
    """Convert preview pixel coordinates to presentation coordinates"""

    return EmuRect(x=x * 9525, y=y * 9525, cx=width * 9525, cy=height * 9525)


def test_measured_wrapping_spacing_autofit_and_fonts(tmp_path):
    """Measure actual run widths and preserve paragraph and autofit semantics"""

    document = PptxDocument.create_blank(width_emu=1905000, height_emu=1905000)
    anchor = ByteAnchor(original_xml="")
    body = TextBody(insets={"l": 0, "r": 0, "t": 0, "b": 0}, paragraphs=[
        Paragraph(runs=[TextRun(text="WWWWWW", font_size=12, font_family="DejaVu Sans")], mar_l=95250, indent=47625, space_before=6),
        Paragraph(runs=[TextRun(text="iiiiii", font_size=12, font_family="DejaVu Sans")], mar_l=95250),
    ])
    scaled = TextBody(insets={"l": 0, "r": 0, "t": 0, "b": 0}, wrap=False, font_scale=0.5, autofit="shrink", paragraphs=[Paragraph(runs=[TextRun(text="Unbroken text", font_size=24, font_family="DejaVu Sans Mono")])])
    document.slide(index=0).elements = [
        Element(id="a", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=0, y=0, width=70, height=100)), text=body),
        Element(id="b", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=80, y=0, width=110, height=30)), text=scaled),
    ]
    tree = build_render_slide(document=document, slide_index=0, fit_width_px=200)
    first = tree["nodes"][0]["text"]["lines"]
    wide = [line for line in first if line["paragraph_index"] == 0]
    narrow = [line for line in first if line["paragraph_index"] == 1]
    assert len(wide) > len(narrow) == 1
    assert wide[0]["x"] == 15
    assert wide[1]["x"] == 10
    assert wide[0]["y"] >= 8
    assert all(line["x"] + line["width"] <= 70.1 for line in first)
    second = tree["nodes"][1]["text"]
    assert second["lines"][0]["runs"][0]["font_size"] <= 16
    assert second["width"] <= 110
    assert second["height"] <= 30
    image, root = _render_image(document=document, tmp_path=tmp_path)
    assert image.crop(box=(80, 0, 190, 30)).getbbox() is not None
    assert len(image.crop(box=(80, 0, 190, 30)).getcolors(maxcolors=3300)) > 1
    tspans = root.findall(path=".//{http://www.w3.org/2000/svg}tspan")
    assert any(span.get("font-family") == "DejaVu Sans Mono" for span in tspans)


def test_image_fill_gradient_pattern_and_svg_images_in_png(tmp_path):
    """Render image fills, angled and radial gradients, patterns and vector pictures"""

    document = PptxDocument.create_blank(width_emu=1905000, height_emu=1905000)
    slide = document.slide(index=0)
    relations = document.archive.read_rels(part_path=slide.path)
    relations["fill"] = Relationship(id="fill", type="image", target="../media/two.png")
    document.archive.write_rels(part_path=slide.path, relationships=relations)
    source = Image.new(mode="RGB", size=(20, 10), color="red")
    for x in range(10, 20):
        for y in range(10):
            source.putpixel(xy=(x, y), value=(0, 0, 255))

    buffer = BytesIO()
    source.save(fp=buffer, format="PNG")
    document.archive.entries["ppt/media/two.png"] = buffer.getvalue()
    document.archive.entries["ppt/media/vector.svg"] = b'<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"><rect width="20" height="20" fill="lime"/></svg>'
    anchor = ByteAnchor(original_xml="")
    slide.elements = [
        Element(id="a", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=0, y=0, width=60, height=60)), fill={"type": "image", "rel_id": "fill"}),
        Element(id="b", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=70, y=0, width=60, height=60)), preset_geometry="ellipse", fill={"type": "gradient", "angle": 90, "stops": [{"pos": 0, "color": "#000000"}, {"pos": 1, "color": "#FFFFFF"}]}),
        Element(id="c", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=140, y=0, width=60, height=60)), fill={"type": "pattern", "preset": "horz", "fg": "#000000", "bg": "#FFFFFF"}),
        Element(id="d", type="picture", anchor=anchor, transform=Transform(offset=_rect(x=0, y=80, width=60, height=60)), media_ref="ppt/media/vector.svg"),
        Element(id="e", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=70, y=80, width=60, height=60)), fill={"type": "gradient", "path": "circle", "stops": [{"pos": 0, "color": "#FF0000"}, {"pos": 1, "color": "#0000FF"}]}),
        Element(id="f", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=140, y=80, width=60, height=60)), fill={"type": "pattern", "preset": "vert", "fg": "#000000", "bg": "#FFFFFF"}),
    ]
    image, root = _render_image(document=document, tmp_path=tmp_path)
    assert image.getpixel(xy=(10, 30))[0] > 200
    assert image.getpixel(xy=(50, 30))[2] > 200
    assert image.getpixel(xy=(100, 15))[0] < image.getpixel(xy=(100, 45))[0]
    assert image.getpixel(xy=(71, 1)) == (255, 255, 255)
    assert image.getpixel(xy=(20, 100))[1] > 200
    assert image.getpixel(xy=(100, 110))[0] > image.getpixel(xy=(100, 110))[2]
    assert image.getpixel(xy=(100, 82))[2] > image.getpixel(xy=(100, 82))[0]
    horizontal = image.crop(box=(140, 0, 148, 8))
    vertical = image.crop(box=(140, 80, 148, 88))
    assert horizontal.tobytes() != vertical.tobytes()
    assert len(horizontal.getcolors(maxcolors=64)) == 2
    assert len(root.findall(path=".//{http://www.w3.org/2000/svg}linearGradient")) == 1
    assert len(root.findall(path=".//{http://www.w3.org/2000/svg}radialGradient")) == 1
    assert len(root.findall(path=".//{http://www.w3.org/2000/svg}pattern")) == 3


def test_rotation_group_mapping_picture_crop_and_flipped_text(tmp_path):
    """Apply flips and rotation to geometry while preserving readable text"""

    document = PptxDocument.create_blank(width_emu=1905000, height_emu=1905000)
    anchor = ByteAnchor(original_xml="")
    text = TextBody(insets={"l": 0, "r": 0, "t": 0, "b": 0}, paragraphs=[Paragraph(runs=[TextRun(text="F", font_size=18, font_family="DejaVu Sans", color="#000000")])])
    group = Element(id="g", type="group", anchor=anchor, transform=Transform(offset=_rect(x=100, y=100, width=80, height=80), rot=5400000), child_offset=_rect(x=20, y=30, width=40, height=40), children=[Element(id="child", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=20, y=30, width=20, height=20)), fill={"type": "solid", "color": "#0000FF"})])
    normal = Element(id="n", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=0, y=0, width=60, height=50)), fill={"type": "solid", "color": "#FFFFFF"}, text=text)
    flipped = Element(id="f", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=70, y=0, width=60, height=50), flip_h=True, flip_v=True), fill={"type": "solid", "color": "#FFFFFF"}, text=text)
    rotated = Element(id="r", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=10, y=110, width=80, height=20), rot=5400000), fill={"type": "solid", "color": "#FF0000"})
    document.slide(index=0).elements = [normal, flipped, rotated, group]
    image, root = _render_image(document=document, tmp_path=tmp_path)
    assert image.crop(box=(0, 0, 60, 50)).tobytes() == image.crop(box=(70, 0, 130, 50)).tobytes()
    assert image.getpixel(xy=(50, 90))[0] > 200 and image.getpixel(xy=(50, 90))[1] < 30
    assert image.getpixel(xy=(15, 120)) == (255, 255, 255)
    assert image.getpixel(xy=(160, 120))[2] > 200 and image.getpixel(xy=(160, 120))[0] < 30
    assert image.getpixel(xy=(110, 120)) == (255, 255, 255)
    assert len(root.findall(path=".//{http://www.w3.org/2000/svg}text")) == 2


def test_chart_kinds_signed_values_and_multiple_series(tmp_path):
    """Render signed bars, separate lines, area fills and pie sectors in both formats"""

    document = PptxDocument.create_blank(width_emu=1905000, height_emu=1905000)
    anchor = ByteAnchor(original_xml="")
    charts = [
        {"kind": "bar", "series": [{"values": [-2, 2]}]},
        {"kind": "line", "series": [{"values": [1, 2]}, {"values": [2, 1]}]},
        {"kind": "area", "series": [{"values": [1, 3, 2]}]},
        {"kind": "pie", "series": [{"values": [1, 1]}]},
    ]
    document.slide(index=0).elements = [
        Element(id=str(index), type="chart", anchor=anchor, transform=Transform(offset=_rect(x=(index % 2) * 100, y=(index // 2) * 100, width=100, height=100)), chart=chart)
        for index, chart in enumerate(charts)
    ]
    image, root = _render_image(document=document, tmp_path=tmp_path)
    rects = root.findall(path=".//{http://www.w3.org/2000/svg}rect")
    assert all(float(rect.get("height", "0")) >= 0 for rect in rects if rect.get("height") != "100%")
    assert image.getpixel(xy=(25, 68)) != (255, 255, 255)
    assert image.getpixel(xy=(65, 32)) != (255, 255, 255)
    assert len(root.findall(path=".//{http://www.w3.org/2000/svg}polyline")) == 3
    assert len(root.findall(path=".//{http://www.w3.org/2000/svg}polygon")) == 1
    assert len(root.findall(path=".//{http://www.w3.org/2000/svg}path")) >= 2
    assert len(image.crop(box=(110, 110, 190, 190)).getcolors(maxcolors=6400)) >= 3


@pytest.mark.parametrize(argnames="chart_kind", argvalues=["scatter", "combo"])
def test_reopened_chart_archive_renders_series(tmp_path, chart_kind):
    """Parse cached OOXML chart data from a real package and render both outputs"""

    document = PptxDocument.create_blank(width_emu=1905000, height_emu=1905000)
    slide = document.slide(index=0)
    relations = document.archive.read_rels(part_path=slide.path)
    relations["rId99"] = Relationship(id="rId99", type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart", target="../charts/chart1.xml")
    document.archive.write_rels(part_path=slide.path, relationships=relations)
    frame = '''<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="9" name="Chart"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr><p:xfrm><a:off x="0" y="0"/><a:ext cx="1905000" cy="1905000"/></p:xfrm><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart"><c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" r:id="rId99"/></a:graphicData></a:graphic></p:graphicFrame>'''
    xml = document.archive.read_text(path=slide.path)
    document.archive.write_text(path=slide.path, content=xml.replace("</p:spTree>", frame + "</p:spTree>"))
    if chart_kind == "scatter":
        plot = '''<c:scatterChart><c:ser><c:xVal><c:numRef><c:numCache><c:pt idx="0"><c:v>0</c:v></c:pt><c:pt idx="1"><c:v>1</c:v></c:pt><c:pt idx="2"><c:v>10</c:v></c:pt><c:pt idx="3"><c:v/></c:pt></c:numCache></c:numRef></c:xVal><c:yVal><c:numRef><c:numCache><c:pt idx="0"><c:v>1</c:v></c:pt><c:pt idx="1"><c:v>2</c:v></c:pt><c:pt idx="2"><c:v>3</c:v></c:pt><c:pt idx="3"><c:v>4</c:v></c:pt></c:numCache></c:numRef></c:yVal></c:ser></c:scatterChart>'''
    else:
        plot = '''<c:barChart><c:ser><c:val><c:numLit><c:pt idx="0"><c:v>2</c:v></c:pt></c:numLit></c:val></c:ser></c:barChart><c:lineChart><c:ser><c:val><c:numLit><c:pt idx="0"><c:v>1</c:v></c:pt><c:pt idx="1"><c:v>3</c:v></c:pt></c:numLit></c:val></c:ser></c:lineChart>'''
    document.archive.write_text(path="ppt/charts/chart1.xml", content=f'<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"><c:chart><c:plotArea>{plot}</c:plotArea></c:chart></c:chartSpace>')
    restored = PptxDocument.open_bytes(data=document.to_bytes())
    chart = restored.slide(index=0).elements[0].chart
    image, root = _render_image(document=restored, tmp_path=tmp_path)
    lines = root.findall(path=".//{http://www.w3.org/2000/svg}polyline")
    assert len(lines) == 1
    if chart_kind == "scatter":
        assert chart["series"][0]["x_values"] == [0, 1, 10, None]
        assert chart["series"][0]["values"] == [1, 2, 3, 4]
        points = lines[0].get("points").split()
        assert [float(point.split(",")[0]) for point in points] == [20, 36, 180]
        assert image.getpixel(xy=(36, 104)) != (255, 255, 255)
    else:
        assert [item["kind"] for item in chart["series"]] == ["bar", "line"]
        assert any(rect.get("fill") == "#4472C4" for rect in root.findall(path=".//{http://www.w3.org/2000/svg}rect"))
        assert lines[0].get("stroke") == "#ED7D31"
        assert image.getpixel(xy=(30, 100)) != (255, 255, 255)


def test_svg_browser_renders_fills_crops_and_group_transforms(tmp_path):
    """Check real browser rasterization of the generated SVG preview"""

    browser = shutil.which(cmd="chromium")
    if not browser:
        pytest.skip(reason="Chromium is unavailable")

    document = PptxDocument.create_blank(width_emu=1905000, height_emu=1905000)
    anchor = ByteAnchor(original_xml="")
    source = Image.new(mode="RGB", size=(20, 10), color="red")
    for x in range(10, 20):
        for y in range(10):
            source.putpixel(xy=(x, y), value=(0, 0, 255))

    buffer = BytesIO()
    source.save(fp=buffer, format="PNG")
    document.archive.entries["ppt/media/image.png"] = buffer.getvalue()
    document.slide(index=0).elements = [
        Element(id="1", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=0, y=0, width=60, height=60)), fill={"type": "gradient", "angle": 90, "stops": [{"pos": 0, "color": "#000000"}, {"pos": 1, "color": "#FFFFFF"}]}),
        Element(id="2", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=70, y=0, width=60, height=60)), fill={"type": "pattern", "preset": "horz", "fg": "#000000", "bg": "#FFFFFF"}),
        Element(id="3", type="picture", anchor=anchor, transform=Transform(offset=_rect(x=140, y=0, width=60, height=60)), media_ref="ppt/media/image.png", src_rect={"l": 0.5}),
        Element(id="4", type="group", anchor=anchor, transform=Transform(offset=_rect(x=70, y=100, width=60, height=60)), child_offset=_rect(x=500, y=500, width=30, height=30), children=[Element(id="5", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=500, y=500, width=30, height=30)), fill={"type": "solid", "color": "#00FF00"})]),
    ]
    image, _ = _render_image(document=document, tmp_path=tmp_path)
    svg_path = tmp_path / "preview.svg"
    svg_path.write_text(data=render_svg(document=document, slide_index=0, fit_width_px=200), encoding="utf-8")
    page = tmp_path / "preview.html"
    page.write_text(data='<html><style>html,body{margin:0}img{width:200px;height:200px}</style><img src="preview.svg"></html>', encoding="utf-8")
    screenshot = tmp_path / "browser.png"
    subprocess.run(args=[browser, "--headless", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1", "--window-size=500,500", f"--screenshot={screenshot}", page.as_uri()], check=True, capture_output=True, timeout=30)
    with Image.open(fp=screenshot) as browser_image:
        result = browser_image.convert(mode="RGB")
        assert result.getpixel(xy=(30, 10))[0] < result.getpixel(xy=(30, 50))[0]
        assert result.getpixel(xy=(170, 30))[2] > 200 and result.getpixel(xy=(170, 30))[0] < 30
        assert result.getpixel(xy=(100, 120))[1] > 200 and result.getpixel(xy=(100, 120))[0] < 30
        assert len(result.crop(box=(70, 0, 78, 8)).getcolors(maxcolors=64)) > 1
        for xy in ((30, 10), (30, 50), (170, 30), (100, 120)):
            assert max(abs(a - b) for a, b in zip(result.getpixel(xy=xy), image.getpixel(xy=xy), strict=True)) < 10


def test_reopened_ooxml_fill_and_inherited_font_render_to_pixels(tmp_path):
    """Render archived DrawingML through parsing and both public preview outputs"""

    document = PptxDocument.create_blank(width_emu=1905000, height_emu=1905000)
    slide = document.slide(index=0)
    xml = document.archive.read_text(path=slide.path)
    shape = '''<p:sp><p:nvSpPr><p:cNvPr id="4" name="shape"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="952500" cy="952500"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:srgbClr val="FF0000"/></a:solidFill></p:spPr><p:txBody><a:bodyPr lIns="0" rIns="0" tIns="0" bIns="0"><a:normAutofit fontScale="50000"/></a:bodyPr><a:lstStyle/><a:p><a:pPr><a:defRPr sz="2400"><a:latin typeface="DejaVu Sans Mono"/></a:defRPr></a:pPr><a:r><a:rPr/><a:t>Text</a:t></a:r></a:p></p:txBody></p:sp>'''
    document.archive.write_text(path=slide.path, content=xml.replace("</p:spTree>", shape + "</p:spTree>"))
    package = document.to_bytes()
    restored = PptxDocument.open_bytes(data=package)
    slide_xml_before = restored.archive.read_bytes(path=slide.path)
    image, root = _render_image(document=restored, tmp_path=tmp_path)
    assert restored.archive.read_bytes(path=slide.path) == slide_xml_before
    assert restored.to_bytes() == package
    assert image.getpixel(xy=(80, 80)) == (255, 0, 0)
    run = root.find(path=".//{http://www.w3.org/2000/svg}tspan")
    assert run is not None
    assert run.get("font-family") == "DejaVu Sans Mono"
    assert float(run.get("font-size")) == 16
    assert any(image.getpixel(xy=(x, y))[0] < 200 for x in range(50) for y in range(30))


def test_tool_render_writes_both_formats_without_modifying_the_deck(tmp_path):
    """Render archived slides through the public tool filesystem boundary"""

    document = PptxDocument.create_blank(width_emu=1905000, height_emu=1905000)
    document.slide(index=0).elements = [Element(id="2", type="shape", anchor=ByteAnchor(original_xml=""), transform=Transform(offset=_rect(x=0, y=0, width=100, height=100)), fill={"type": "solid", "color": "#FF0000"})]
    document.slide(index=0).structure_dirty = True
    package = document.to_bytes()
    (tmp_path / "input.pptx").write_bytes(data=package)
    with use_working_dir(path=str(tmp_path)):
        for output_format in ("svg", "png"):
            call = ToolCall(command="pptx", tool_name="pptx", args={"action": "render", "path": "input.pptx", "out": f"preview.{output_format}", "format": output_format, "width": 200})
            result = pptx(call=call)
            assert result.status == "ok"

    assert (tmp_path / "input.pptx").read_bytes() == package
    root = ET.fromstring(text=(tmp_path / "preview.svg").read_text(encoding="utf-8"))
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    with Image.open(fp=tmp_path / "preview.png") as image:
        assert image.convert(mode="RGB").getpixel(xy=(50, 50)) == (255, 0, 0)


def test_picture_crop_rotation_and_semitransparency(tmp_path):
    """Crop a multicolour image before rotation and blend shape alpha"""

    document = PptxDocument.create_blank(width_emu=1905000, height_emu=1905000)
    source = Image.new(mode="RGB", size=(40, 20), color="red")
    for x in range(20, 40):
        for y in range(20):
            source.putpixel(xy=(x, y), value=(0, 0, 255))

    buffer = BytesIO()
    source.save(fp=buffer, format="PNG")
    document.archive.entries["ppt/media/stripes.png"] = buffer.getvalue()
    anchor = ByteAnchor(original_xml="")
    document.slide(index=0).elements = [
        Element(id="1", type="picture", anchor=anchor, transform=Transform(offset=_rect(x=20, y=20, width=80, height=40), rot=5400000), media_ref="ppt/media/stripes.png", src_rect={"l": 0.5}),
        Element(id="2", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=120, y=20, width=60, height=60)), fill={"type": "solid", "color": "#FF000080"}),
    ]
    image, root = _render_image(document=document, tmp_path=tmp_path)
    assert image.getpixel(xy=(60, 10))[2] > 240
    assert image.getpixel(xy=(60, 10))[0] < 20
    assert image.getpixel(xy=(25, 40)) == (255, 255, 255)
    red, green, blue = image.getpixel(xy=(150, 50))
    assert red > 240 and 110 <= green <= 135 and 110 <= blue <= 135
    red_fill = next(element for element in root.findall(path=".//{http://www.w3.org/2000/svg}rect") if element.get("fill") == "#FF0000")
    assert 0.49 < float(red_fill.get("fill-opacity")) < 0.51
    assert root.find(path=".//{http://www.w3.org/2000/svg}clipPath") is not None


def test_linear_pattern_strokes_and_none_table_cells(tmp_path):
    """Preserve gradient outlines, line geometry, and transparent table cells"""

    document = PptxDocument.create_blank(width_emu=1905000, height_emu=1905000)
    anchor = ByteAnchor(original_xml="")
    document.slide(index=0).elements = [
        Element(id="1", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=10, y=10, width=80, height=80)), fill={"type": "none"}, stroke={"width": 95250, "fill": {"type": "gradient", "stops": [{"pos": 0, "color": "#FF0000"}, {"pos": 1, "color": "#0000FF"}]}}),
        Element(id="2", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=110, y=10, width=80, height=80)), preset_geometry="line", stroke={"width": 47625, "fill": {"type": "solid", "color": "#00FF00"}}),
        Element(id="3", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=0, y=110, width=80, height=80)), fill={"type": "solid", "color": "#FF0000"}),
        Element(id="4", type="table", anchor=anchor, transform=Transform(offset=_rect(x=0, y=110, width=80, height=80)), col_widths=[762000], row_heights=[762000], rows=[[{"fill": {"type": "none"}}]]),
    ]
    image, root = _render_image(document=document, tmp_path=tmp_path)
    assert image.getpixel(xy=(20, 10))[0] > image.getpixel(xy=(20, 10))[2]
    assert image.getpixel(xy=(80, 10))[2] > image.getpixel(xy=(80, 10))[0]
    assert image.getpixel(xy=(150, 50))[1] > 200 and image.getpixel(xy=(150, 50))[0] < 50
    assert image.getpixel(xy=(40, 150)) == (255, 0, 0)
    gradients = root.findall(path=".//{http://www.w3.org/2000/svg}linearGradient")
    assert len(gradients) == 1
    table_rect = next(element for element in root.findall(path=".//{http://www.w3.org/2000/svg}rect") if element.get("stroke") == "#6B7280")
    assert table_rect.get("fill") == "none"


def test_group_flip_repositions_children_without_mirroring_text(tmp_path):
    """Keep grouped text readable when its parent group is flipped"""

    document = PptxDocument.create_blank(width_emu=1905000, height_emu=1905000)
    anchor = ByteAnchor(original_xml="")
    text = TextBody(insets={"l": 0, "r": 0, "t": 0, "b": 0}, paragraphs=[Paragraph(runs=[TextRun(text="F", font_size=18, font_family="DejaVu Sans")])])
    left = Element(id="1", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=0, y=0, width=60, height=50)), text=text)
    right_child = Element(id="2", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=0, y=0, width=60, height=50)), text=text)
    right = Element(id="3", type="group", anchor=anchor, transform=Transform(offset=_rect(x=70, y=0, width=60, height=50), flip_h=True), child_offset=_rect(x=0, y=0, width=60, height=50), children=[right_child])
    document.slide(index=0).elements = [left, right]
    image, root = _render_image(document=document, tmp_path=tmp_path)
    assert image.crop(box=(0, 0, 60, 50)).tobytes() == image.crop(box=(70, 0, 130, 50)).tobytes()
    assert len(root.findall(path=".//{http://www.w3.org/2000/svg}text")) == 2


def test_group_child_coordinates_outside_slide_are_mapped_before_clipping(tmp_path):
    """Render group children in their own coordinate system even outside the slide"""

    document = PptxDocument.create_blank(width_emu=1905000, height_emu=1905000)
    anchor = ByteAnchor(original_xml="")
    child = Element(id="2", type="shape", anchor=anchor, transform=Transform(offset=_rect(x=500, y=600, width=40, height=40)), fill={"type": "solid", "color": "#0000FF"})
    document.slide(index=0).elements = [Element(id="1", type="group", anchor=anchor, transform=Transform(offset=_rect(x=20, y=30, width=80, height=80)), child_offset=_rect(x=500, y=600, width=40, height=40), children=[child])]
    image, root = _render_image(document=document, tmp_path=tmp_path)
    assert image.getpixel(xy=(60, 70)) == (0, 0, 255)
    assert image.getpixel(xy=(10, 10)) == (255, 255, 255)
    assert root.find(path=".//{http://www.w3.org/2000/svg}g") is not None


def test_degenerate_slide_dimensions_fail_consistently(tmp_path):
    """Reject invalid deck geometry at both public rendering boundaries"""

    document = PptxDocument.create_blank()
    document.deck.size.cx = 0
    with pytest.raises(PptxError, match="slide dimensions"):
        render_svg(document=document, slide_index=0)

    with pytest.raises(PptxError, match="slide dimensions"):
        render_png(document=document, slide_index=0, output_path=str(tmp_path / "bad.png"))
