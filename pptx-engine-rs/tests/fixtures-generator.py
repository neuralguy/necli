"""External PPTX compatibility fixtures, generated with python-pptx for ignored differential tests."""
import io
import sys
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches, Pt

output = Path(sys.argv[1])
output.mkdir(parents=True, exist_ok=True)
for case in ["blank", "basic", "table", "picture", "chart", "title", "decorated", "relocated_theme", "adjusted", "merged_table", "rich_text", "custom_slide_name", "nested_group", "external_link", "background", "multi_slide", "rotated_picture", "layout_id9", "no_layout", "missing_size", "partial_size"]:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[0 if case == "title" else 6])
    if case == "title":
        slide.shapes.title.text = "Hello"
        slide.placeholders[1].text = "Subtitle"
    if case == "basic":
        rect = slide.shapes.add_shape(
            MSO_SHAPE.ROUNDED_RECTANGLE, Inches(1), Inches(1), Inches(4), Inches(2)
        )
        rect.fill.solid()
        rect.fill.fore_color.rgb = RGBColor(102, 85, 68)
        rect.text_frame.text = "Hello World!"
        font = rect.text_frame.paragraphs[0].runs[0].font
        font.size = Pt(20)
        font.bold = True
        slide.shapes.add_textbox(Inches(1), Inches(4), Inches(5), Inches(1)).text = (
            "Second text"
        )
    if case == "decorated":
        from pptx.enum.dml import MSO_LINE_DASH_STYLE
        rect = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE, Inches(1), Inches(1), Inches(6), Inches(3)
        )
        rect.fill.gradient()
        rect.fill.gradient_stops[0].color.rgb = RGBColor(20, 30, 40)
        rect.fill.gradient_stops[1].color.rgb = RGBColor(200, 170, 140)
        rect.line.color.rgb = RGBColor(0x22, 0x33, 0x44)
        rect.line.width = Pt(3)
        rect.line.dash_style = MSO_LINE_DASH_STYLE.DASH
        rect.text = "Gradient and Border"
        rect.text_frame.word_wrap = False
        paragraph = rect.text_frame.paragraphs[0]
        paragraph.runs[0].font.italic = True
        paragraph.runs[0].font.underline = True
        paragraph.runs[0].font.color.rgb = RGBColor(90, 70, 50)
        paragraph.runs[0].font.size = Pt(25)
    if case == "adjusted":
        chevron = slide.shapes.add_shape(MSO_SHAPE.CHEVRON, Inches(1), Inches(1), Inches(5), Inches(3))
        chevron.adjustments[0] = 0.32
        chevron.text = "Adjusted geometry"
    if case == "merged_table":
        table = slide.shapes.add_table(3, 3, Inches(1), Inches(1), Inches(7), Inches(3)).table
        for i in range(3):
            for j in range(3):
                table.cell(i,j).text = f"{i}-{j}"
        table.cell(0,0).merge(table.cell(0,1))
        table.cell(1,0).merge(table.cell(2,0))
    if case == "rich_text":
        from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
        from pptx.dml.color import RGBColor
        shape = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(7), Inches(4))
        shape.text_frame.vertical_anchor = MSO_ANCHOR.BOTTOM
        para = shape.text_frame.paragraphs[0]
        para.alignment = PP_ALIGN.RIGHT
        para.space_after = Pt(14)
        r = para.add_run()
        r.text = "Rich 😇 text"
        r.font.bold = True
        r.font.color.rgb = RGBColor(12, 34, 56)
        r.font.size = Pt(27)
        r2 = para.add_run()
        r2.text = " and next"
        r2.font.italic = True
    if case == "relocated_theme":
        from pptx.enum.dml import MSO_THEME_COLOR
        themed = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1), Inches(1), Inches(5), Inches(2))
        themed.fill.solid()
        themed.fill.fore_color.theme_color = MSO_THEME_COLOR.ACCENT_1
        themed.text = "Theme accent"
    if case == "table":
        table = slide.shapes.add_table(
            2, 3, Inches(1), Inches(1), Inches(6), Inches(2)
        ).table
        for i in range(2):
            for j in range(3):
                table.cell(i, j).text = f"{i}:{j}"
    if case == "picture":
        img = Image.new("RGB", (50, 50), (90, 190, 100))
        data = io.BytesIO()
        img.save(data, format="PNG")
        slide.shapes.add_picture(io.BytesIO(data.getvalue()), Inches(2), Inches(2),
                                 Inches(1), Inches(1))
    if case == "chart":
        data = CategoryChartData()
        data.categories = ["Jan", "Feb"]
        data.add_series("Sales", (5, 8))
        slide.shapes.add_chart(
            XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1),
            Inches(6), Inches(3), data
        )
    if case == "nested_group":
        group = slide.shapes.add_group_shape()
        rectangle = group.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1), Inches(1), Inches(2), Inches(2))
        rectangle.text = "Nested rectangle"
        rectangle.rotation = 15.0
        second = group.shapes.add_textbox(Inches(3), Inches(1), Inches(2), Inches(1))
        second.text = "Nested text"
        inner = group.shapes.add_group_shape()
        inner_rect = inner.shapes.add_shape(MSO_SHAPE.CHEVRON, Inches(2), Inches(3), Inches(3), Inches(1))
        inner_rect.text = "Deeper child"
        inner_rect.adjustments[0] = 0.3
        group.rotation = 26.0
        slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(6), Inches(2), Inches(1), Inches(1))
    if case == "external_link":
        shape = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(2))
        run = shape.text_frame.paragraphs[0].add_run()
        run.text = "Visit example"
        run.hyperlink.address = "https://example.com/?a=1&b=2"
        run.font.color.rgb = RGBColor(34, 17, 153)
    if case == "background":
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = RGBColor(231, 221, 183)
        slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1), Inches(2), Inches(3), Inches(2)).text = "Foreground"
    if case == "multi_slide":
        for index in range(3):
            page = prs.slides.add_slide(prs.slide_layouts[6])
            page.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text = f"Page {index + 2}"
    if case == "rotated_picture":
        img = Image.new("RGB", (80, 40), (120, 50, 90))
        data = io.BytesIO()
        img.save(data, format="PNG")
        picture = slide.shapes.add_picture(io.BytesIO(data.getvalue()), Inches(1), Inches(1), Inches(5), Inches(2))
        picture.rotation = 45.0
        picture.crop_left = 0.12
        picture.crop_top = 0.16
        picture.crop_right = 0.2
        picture.crop_bottom = 0.03
    prs.save(output / (case + ".pptx"))
    if case in {"missing_size", "partial_size"}:
        import re
        import zipfile
        path = output / f"{case}.pptx"
        with zipfile.ZipFile(path) as package:
            parts = {item.filename: package.read(item.filename) for item in package.infolist()}
        original = parts["ppt/presentation.xml"]
        if case == "missing_size":
            edited, count = re.subn(rb'<p:sldSz\b[^>]*/>', b'', original)
        else:
            edited, count = re.subn(rb'<p:sldSz\b[^>]*/>', b'<p:sldSz cx="7777777"/>', original)
        assert count == 1, case
        parts["ppt/presentation.xml"] = edited
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as package:
            for name, data in parts.items():
                package.writestr(name, data)
    if case in {"layout_id9", "no_layout"}:
        import re
        import zipfile
        path = output / f"{case}.pptx"
        with zipfile.ZipFile(path) as package:
            parts = {item.filename: package.read(item.filename) for item in package.infolist()}
        rel_name = "ppt/slides/_rels/slide1.xml.rels"
        if case == "layout_id9":
            parts[rel_name] = parts[rel_name].replace(b'Id="rId1"', b'Id="rId9"')
        else:
            parts[rel_name] = re.sub(rb'<Relationship\b[^>]*Type="[^"]*/slideLayout"[^>]*/>', b'', parts[rel_name])
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as package:
            for name, data in parts.items():
                package.writestr(name, data)
    if case == "custom_slide_name":
        import zipfile
        path = output / "custom_slide_name.pptx"
        with zipfile.ZipFile(path) as package:
            parts = {item.filename: package.read(item.filename) for item in package.infolist()}
        parts["ppt/slides/slide17.xml"] = parts.pop("ppt/slides/slide1.xml")
        parts["ppt/slides/_rels/slide17.xml.rels"] = parts.pop("ppt/slides/_rels/slide1.xml.rels")
        parts["ppt/_rels/presentation.xml.rels"] = parts["ppt/_rels/presentation.xml.rels"].replace(
            b'slides/slide1.xml', b'slides/slide17.xml')
        parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
            b'/ppt/slides/slide1.xml', b'/ppt/slides/slide17.xml')
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as package:
            for name, data in parts.items():
                package.writestr(name, data)
    if case == "relocated_theme":
        # Legitimate OOXML can refer to a differently named theme part.
        import zipfile
        path = output / "relocated_theme.pptx"
        with zipfile.ZipFile(path) as package:
            parts = {item.filename: package.read(item.filename) for item in package.infolist()}
        theme = parts.pop("ppt/theme/theme1.xml").replace(b'val="4F81BD"', b'val="123ABC"')
        parts["ppt/theme/customPalette42.xml"] = theme
        rel_name = "ppt/slideMasters/_rels/slideMaster1.xml.rels"
        parts[rel_name] = parts[rel_name].replace(b'../theme/theme1.xml', b'../theme/customPalette42.xml')
        parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(b'/ppt/theme/theme1.xml', b'/ppt/theme/customPalette42.xml')
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as package:
            for name, data in parts.items():
                package.writestr(name, data)
