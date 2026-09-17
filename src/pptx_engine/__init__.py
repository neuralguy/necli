"""Expose the supported public PPTX editing and rendering API

Objects
- Element: Represents a presentation element returned by the public model API

Classes
- PptxDocument: Provides the public in-memory presentation editing interface
- PptxError: Reports explicit presentation editing and operation failures

Functions
- apply_operations: Applies validated declarative operations to a presentation document
- build_render_slide: Builds the render tree consumed by SVG and PNG preview renderers
- render_png: Writes a raster preview of one presentation slide
- render_svg: Returns an SVG preview of one presentation slide
"""

from pptx_engine.engine import PptxDocument as PptxDocument
from pptx_engine.engine import PptxError as PptxError
from pptx_engine.models import Element as Element
from pptx_engine.operations import apply_operations as apply_operations
from pptx_engine.render import build_render_slide as build_render_slide
from pptx_engine.render import render_png as render_png
from pptx_engine.render import render_svg as render_svg
