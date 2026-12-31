use super::transcript_links::{TranscriptBlock, TranscriptLink};
use crossterm::{
    event::{Event, KeyCode, KeyEvent, KeyEventKind, KeyModifiers},
    execute,
    terminal::{self, BeginSynchronizedUpdate, EndSynchronizedUpdate},
};
use indexmap::IndexMap;
use ratatui::{
    backend::{Backend, ClearType, CrosstermBackend, TestBackend, WindowSize},
    buffer::{Buffer, Cell},
    layout::{Position, Rect, Size},
    style::Color,
    widgets::Widget,
    Frame, Terminal, TerminalOptions, Viewport,
};
use std::{
    collections::BTreeSet,
    io::{self, IsTerminal, Write},
    time::{Duration, Instant},
};

use unicode_width::UnicodeWidthStr;

/// Track the cursor while the asynchronous key reader owns terminal input.
/// The initial cursor query happens before EventStream starts. A resize
/// may re-anchor only while processing the corresponding input event, never
/// during redraw, when the asynchronous reader may already be polling.
struct TerminalBackend<W: Write> {
    output: W,
    pending: Option<Vec<u8>>,
    cursor: Option<Position>,
    cursor_visible: Option<bool>,
    basic_colors: bool,
}

impl<W: Write> TerminalBackend<W> {
    fn new(output: W) -> Self {
        Self {
            output,
            pending: None,
            cursor: None,
            cursor_visible: None,
            basic_colors: detect_color_depth() == ColorDepth::Ansi16,
        }
    }

    fn forget_cursor(&mut self) {
        self.cursor = None;
        self.cursor_visible = None;
    }

    fn query_cursor() -> io::Result<Position> {
        crossterm::cursor::position().map(|(x, y)| Position::new(x, y))
    }
}
impl<W: Write> Write for TerminalBackend<W> {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        if let Some(frame) = self.pending.as_mut() {
            frame.write(buf)
        } else {
            self.output.write(buf)
        }
    }
    fn flush(&mut self) -> io::Result<()> {
        if self.pending.is_some() {
            Ok(())
        } else {
            self.output.flush()
        }
    }
}
impl<W: Write> Backend for TerminalBackend<W> {
    fn draw<'a, I>(&mut self, cells: I) -> io::Result<()>
    where
        I: Iterator<Item = (u16, u16, &'a Cell)>,
    {
        let mut cursor = self.cursor;
        // The layout follows Unicode 16, where trigrams consume two cells.
        // On older terminals they advance by one. Keep an uninterrupted
        // run after such a symbol uninterrupted on the wire so the terminal
        // advances by its own width. Only the
        // backend's adjacency check sees synthetic x values; any gap,
        // new line or independent diff starts at its real coordinate.
        let mut continuation: Option<(Position, u16)> = None;
        let mut updates = cells
            .map(|(x, y, cell)| {
                let wire_x = match continuation {
                    Some((pos, wire)) if pos.x == x && pos.y == y => wire,
                    _ => x,
                };
                let symbol = cell.symbol();
                let trigram = unicode16_diagram(symbol);
                let width = if trigram {
                    2
                } else {
                    symbol.width().min(usize::from(u16::MAX)) as u16
                };
                let next = Position::new(x.saturating_add(width), y);
                continuation = (trigram || wire_x != x).then_some((next, wire_x.saturating_add(1)));
                // Don't elide a subsequent explicit cursor command while
                // the physical cursor depends on terminal Unicode support.
                cursor = continuation.is_none().then_some(next);
                (wire_x, y, cell)
            })
            .peekable();
        if updates.peek().is_none() {
            return Ok(());
        }
        if self.basic_colors {
            // Crossterm serializes even its 16 named colors using the
            // 256-color extension. On a basic ANSI terminal that would
            // silently drop both foreground and selection background.
            let mut raw = Vec::new();
            CrosstermBackend::new(&mut raw).draw(updates)?;
            let text = std::str::from_utf8(&raw)
                .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
            self.write_all(basic_ansi(text).as_bytes())?;
        } else {
            CrosstermBackend::new(&mut *self).draw(updates)?;
        }
        self.cursor = cursor;
        Ok(())
    }
    fn append_lines(&mut self, n: u16) -> io::Result<()> {
        CrosstermBackend::new(&mut *self).append_lines(n)?;
        if let Some(cursor) = &mut self.cursor {
            cursor.y = cursor.y.saturating_add(n);
        }
        Ok(())
    }
    fn hide_cursor(&mut self) -> io::Result<()> {
        if self.cursor_visible != Some(false) {
            CrosstermBackend::new(&mut *self).hide_cursor()?;
            self.cursor_visible = Some(false);
        }
        Ok(())
    }
    fn show_cursor(&mut self) -> io::Result<()> {
        if self.cursor_visible != Some(true) {
            CrosstermBackend::new(&mut *self).show_cursor()?;
            self.cursor_visible = Some(true);
        }
        Ok(())
    }
    fn get_cursor_position(&mut self) -> io::Result<Position> {
        if let Some(cursor) = self.cursor {
            let bounds = self.size()?;
            return Ok(Position::new(
                cursor.x.min(bounds.width.saturating_sub(1)),
                cursor.y.min(bounds.height.saturating_sub(1)),
            ));
        }
        let cursor = Self::query_cursor()?;
        self.cursor = Some(cursor);
        Ok(cursor)
    }
    fn set_cursor_position<P: Into<Position>>(&mut self, position: P) -> io::Result<()> {
        let cursor = position.into();
        if self.cursor != Some(cursor) {
            CrosstermBackend::new(&mut *self).set_cursor_position(cursor)?;
            self.cursor = Some(cursor);
        }
        Ok(())
    }
    fn clear(&mut self) -> io::Result<()> {
        self.clear_region(ClearType::All)
    }
    fn clear_region(&mut self, kind: ClearType) -> io::Result<()> {
        CrosstermBackend::new(&mut *self).clear_region(kind)
    }
    fn size(&self) -> io::Result<Size> {
        CrosstermBackend::new(io::sink()).size()
    }
    fn window_size(&mut self) -> io::Result<WindowSize> {
        CrosstermBackend::new(io::sink()).window_size()
    }
    fn flush(&mut self) -> io::Result<()> {
        Write::flush(self)
    }
}

fn unicode16_diagram(symbol: &str) -> bool {
    matches!(
        symbol.chars().next(),
        Some('\u{2630}'..='\u{2637}' | '\u{4dc0}'..='\u{4dff}')
    )
}

/// A partial repaint after a diagram cannot assume whether the terminal
/// advanced one or two columns. Rewrite just the affected line's suffix
/// from the icon, in one contiguous run. Leave unchanged rows alone.
fn reanchor_diagram_updates(previous: &mut Buffer, next: &Buffer) {
    let width = usize::from(next.area.width).max(1);
    let blank = Cell::default();
    for (old, new) in previous
        .content
        .chunks_mut(width)
        .zip(next.content.chunks(width))
    {
        // adapt_prompt_colors marks the continuation of an ambiguous glyph.
        let Some(start) = (1..new.len()).find_map(|i| {
            ((new[i].skip && unicode16_diagram(new[i - 1].symbol()))
                || (old[i].skip && unicode16_diagram(old[i - 1].symbol())))
            .then_some(i - 1)
        }) else {
            continue;
        };
        if old[start..] == new[start..] {
            continue;
        }
        let end = new
            .iter()
            .zip(old.iter())
            .rposition(|(a, b)| a != &blank || b != &blank)
            .unwrap_or(start)
            .max(start);
        // Only the old snapshot is changed. Diff still honors wide cells
        // and skips in the new frame, and the next comparison stays clean.
        for cell in &mut old[start..=end] {
            cell.set_skip(true);
        }
    }
}

/// Present complete frames through synchronized VT output.
pub struct TerminalApplication<W: Write> {
    terminal: Terminal<TerminalBackend<W>>,
    vt: bool,
    catalog: Option<Terminal<TerminalBackend<W>>>,
    deferred: Vec<TranscriptUpdate>,
    defer_transcript: bool,
    in_frame: bool,
    frame_bytes: Vec<u8>,
    clear_owned_surface: bool,
    elastic: Option<ElasticInline>,
}

/// Prompt-toolkit's inline surface begins at the transcript tail and grows
/// only as required. A fixed-height Ratatui Inline viewport reserves its
/// entire height (and scrolls old rows away) even when the prompt uses four
/// lines. Use a Ratatui frame as the layout canvas with a movable origin.
struct ElasticInline {
    origin: u16,
    #[cfg(unix)]
    cursor_reports: bool,
    layout: Option<Terminal<TestBackend>>,
    painted: Option<Buffer>,
    needs_erase: bool,
}

impl ElasticInline {
    fn erase<W: Write>(&mut self, backend: &mut TerminalBackend<W>) -> io::Result<()> {
        self.painted = None;
        self.needs_erase = false;
        let size = backend.size()?;
        self.origin = self.origin.min(size.height.saturating_sub(1));
        backend.set_cursor_position(Position::new(0, self.origin))?;
        backend.clear_region(ClearType::AfterCursor)
    }

    fn scroll<W: Write>(
        &mut self,
        backend: &mut TerminalBackend<W>,
        height: u16,
        count: u16,
    ) -> io::Result<()> {
        if count != 0 {
            backend.set_cursor_position(Position::new(0, height.saturating_sub(1)))?;
            backend.append_lines(count)?;
            self.origin = self.origin.saturating_sub(count);
        }
        Ok(())
    }

    fn draw<W: Write>(
        &mut self,
        backend: &mut TerminalBackend<W>,
        render: impl FnOnce(&mut Frame<'_>, &mut Option<(u16, u16)>) -> (u16, Option<(u16, u16)>),
    ) -> io::Result<()> {
        let size = backend.size()?;
        if size.width == 0 || size.height == 0 {
            return Ok(());
        }
        if self
            .layout
            .as_ref()
            .is_none_or(|t| t.backend().buffer().area.as_size() != size)
        {
            self.layout = Some(Terminal::new(TestBackend::new(size.width, size.height))?);
            self.needs_erase = true;
        }
        if self.needs_erase {
            self.erase(backend)?;
        }
        let mut tail = None;
        let (height, cursor) = {
            let frame = &mut self.layout.as_mut().expect("initialized above").get_frame();
            frame.buffer_mut().reset();
            let (height, cursor) = render(frame, &mut tail);
            (height.min(size.height), cursor)
        };
        let scroll = self
            .origin
            .saturating_add(height)
            .saturating_sub(size.height);
        if scroll != 0 {
            self.erase(backend)?;
            self.scroll(backend, size.height, scroll)?;
        }
        let area = Rect::new(
            0,
            0,
            size.width,
            height.max(
                self.painted
                    .as_ref()
                    .map_or(0, |previous| previous.area.height),
            ),
        );
        let canvas = &mut self.layout.as_mut().unwrap().get_frame();
        let mut next = Buffer::empty(area);
        let count = usize::from(height) * usize::from(size.width);
        next.content[..count].clone_from_slice(&canvas.buffer_mut().content[..count]);
        let grew = self
            .painted
            .as_ref()
            .is_some_and(|old| old.area.height < height);
        let mut previous = self.painted.take().unwrap_or_else(|| Buffer::empty(area));
        previous.resize(area);
        reanchor_diagram_updates(&mut previous, &next);
        let updates = previous.diff(&next);
        if !updates.is_empty() {
            backend.hide_cursor()?;
            backend.draw(
                updates
                    .into_iter()
                    .map(|(x, y, cell)| (x, y + self.origin, cell)),
            )?;
        }
        // Prompt-toolkit erases the unused end of a completed input row.
        // Physical padding spaces would reflow into a spurious row in xterm.
        if let Some((x, y)) = tail.filter(|&(_, y)| grew && y < height) {
            if (x..size.width).all(|column| next[(column, y)].symbol() == " ") {
                backend.set_cursor_position(Position::new(x, self.origin + y))?;
                backend.clear_region(ClearType::UntilNewLine)?;
            }
        }
        next.resize(Rect::new(0, 0, size.width, height));
        self.painted = Some(next);
        if let Some((x, y)) = cursor {
            backend.set_cursor_position(Position::new(x, y + self.origin))?;
            backend.show_cursor()?;
        } else {
            backend.hide_cursor()?;
            backend.set_cursor_position(Position::new(0, self.origin))?;
        }
        Backend::flush(backend)
    }

    fn insert<W: Write>(
        &mut self,
        backend: &mut TerminalBackend<W>,
        lines: Vec<ratatui::text::Line<'static>>,
    ) -> io::Result<()> {
        self.insert_linked(backend, lines, &[])
    }

    fn insert_linked<W: Write>(
        &mut self,
        backend: &mut TerminalBackend<W>,
        lines: Vec<ratatui::text::Line<'static>>,
        links: &[TranscriptLink],
    ) -> io::Result<()> {
        let size = backend.size()?;
        if size.width == 0 || size.height == 0 {
            return Ok(());
        }
        if self.painted.is_some() {
            self.erase(backend)?;
        }
        backend.hide_cursor()?;
        let mut ordered = links.iter().collect::<Vec<_>>();
        ordered.sort_by_key(|link| (link.row, link.column));
        let mut links = ordered.into_iter().peekable();
        let mut emit =
            |height, paragraph: ratatui::widgets::Paragraph<'_>, source: Option<usize>| {
                let area = Rect::new(0, 0, size.width, height);
                let mut rows = Buffer::empty(area);
                paragraph.render(area, &mut rows);
                let clean = Buffer::empty(area);
                let updates = clean.diff(&rows);
                let mut updates = updates.into_iter().peekable();
                for y in 0..height {
                    let position = self.origin;
                    let row = std::iter::from_fn(|| {
                        if updates.peek().is_some_and(|(_, row, _)| *row == y) {
                            updates.next().map(|(x, _, cell)| (x, position, cell))
                        } else {
                            None
                        }
                    });
                    let row_number = source.map(|offset| offset + usize::from(y));
                    if let Some(row_number) = row_number {
                        while links.next_if(|link| link.row < row_number).is_some() {}
                    }
                    if row_number.is_some_and(|n| links.peek().is_some_and(|link| link.row == n)) {
                        let cells = row.collect::<Vec<_>>();
                        let mut from = 0;
                        while let Some(link) = links.next_if(|link| Some(link.row) == row_number) {
                            let Some((x, end, uri)) = link.at_cells(&rows, y) else {
                                continue;
                            };
                            let first = cells.partition_point(|(c, _, _)| *c < x);
                            let last = cells.partition_point(|(c, _, _)| *c < end);
                            if first < from || first == last {
                                continue;
                            }
                            backend.draw(cells[from..first].iter().copied())?;
                            write!(backend, "\x1b]8;;{uri}\x1b\\")?;
                            let painted = backend.draw(cells[first..last].iter().copied());
                            let closed = backend.write_all(b"\x1b]8;;\x1b\\");
                            painted.and(closed)?;
                            from = last;
                        }
                        backend.draw(cells[from..].iter().copied())?;
                    } else {
                        backend.draw(row)?;
                    }
                    if self.origin + 1 == size.height {
                        self.scroll(backend, size.height, 1)?;
                    }
                    self.origin += 1;
                }
                Ok::<_, io::Error>(())
            };
        // Most transcript renderables are already laid out to this terminal
        // width. Ratatui's word wrapper places an extra empty row before an
        // all-whitespace line even when it fits exactly; that row belongs to
        // the coloured prompt echo, not to another transcript entry.
        let mut source_row = 0;
        for group in lines.chunk_by(|a, b| {
            (a.width() <= usize::from(size.width)) == (b.width() <= usize::from(size.width))
        }) {
            if group[0].width() <= usize::from(size.width) {
                for page in group.chunks(256) {
                    let paragraph =
                        ratatui::widgets::Paragraph::new(ratatui::text::Text::from(page.to_vec()));
                    emit(page.len() as u16, paragraph, Some(source_row))?;
                    source_row += page.len();
                }
            } else {
                // A reflowed line has no independent cell coordinates; keep
                // links off that line without affecting the next native row.
                let text = ratatui::text::Text::from(group.to_vec());
                super::rendering::wrapped_pages(&text, size.width, |height, paragraph| {
                    emit(height, paragraph, None)
                })?;
                source_row += group.len();
            }
        }
        Ok(())
    }
}
enum TranscriptUpdate {
    Clear,
    Text(String),
    Linked(TranscriptBlock),
    Lines(Vec<ratatui::text::Line<'static>>, Option<TranscriptLink>),
    RefreshWelcome(u16, Vec<ratatui::text::Line<'static>>),
}
impl<W: Write> Drop for TerminalApplication<W> {
    fn drop(&mut self) {
        if self.catalog.is_none() && !self.clear_owned_surface {
            return;
        }
        let _ = self.synchronized(|this| {
            this.leave_catalog()?;
            this.clear_shell_surface()
        });
    }
}

#[cfg(unix)]
fn cursor_query_enabled(term: &str, disable: &str) -> bool {
    disable != "1" && !term.eq_ignore_ascii_case("dumb") && !term.eq_ignore_ascii_case("unknown")
}

impl<W: Write> TerminalApplication<W> {
    pub fn new(output: W, height: u16, vt: bool) -> io::Result<Self> {
        let options = TerminalOptions {
            viewport: Viewport::Inline(height.max(1)),
        };
        Ok(Self {
            terminal: Terminal::with_options(TerminalBackend::new(output), options)?,
            vt,
            catalog: None,
            deferred: vec![],
            defer_transcript: false,
            in_frame: false,
            frame_bytes: Vec::new(),
            clear_owned_surface: false,
            elastic: None,
        })
    }

    pub(super) fn with_shell(output: W, vt: bool) -> io::Result<Self> {
        let mut backend = TerminalBackend::new(output);
        // Respect the explicit CPR opt-out and dumb terminals
        // Do not shorten the wait for valid replies on slow connections.
        #[cfg(unix)]
        if !cursor_query_enabled(
            &std::env::var("TERM").unwrap_or_default(),
            &std::env::var("PROMPT_TOOLKIT_NO_CPR").unwrap_or_default(),
        ) {
            backend.cursor = Some(Position::ORIGIN);
        }
        // Never repeat a failed or explicitly disabled query on resize.
        #[cfg(unix)]
        let queried = backend.cursor.is_none();
        let initial = backend.get_cursor_position();
        #[cfg(unix)]
        let cursor_reports = queried && initial.is_ok();
        let origin = initial.unwrap_or(Position::ORIGIN).y;
        let options = TerminalOptions {
            viewport: Viewport::Fixed(Rect::ZERO),
        };
        let terminal = Terminal::with_options(backend, options)?;
        Ok(Self {
            terminal,
            vt,
            catalog: None,
            deferred: vec![],
            defer_transcript: false,
            in_frame: false,
            frame_bytes: Vec::new(),
            clear_owned_surface: false,
            elastic: Some(ElasticInline {
                origin,
                #[cfg(unix)]
                cursor_reports,
                layout: None,
                painted: None,
                needs_erase: false,
            }),
        })
    }

    /// Reflow can move the prompt on resize. Query the cursor where it stands
    /// and subtract its previous row offset within the prompt. Never move or
    /// erase the visible prompt before asking: an absent or slow reply would
    /// leave a blank screen until the next render.
    #[cfg(unix)]
    pub(super) fn reanchor_shell(&mut self) -> io::Result<()> {
        let Some(inline) = self.elastic.as_mut() else {
            return Ok(());
        };
        if !self.vt || self.catalog.is_some() || !inline.cursor_reports || inline.painted.is_none()
        {
            return Ok(());
        }
        let backend = self.terminal.backend_mut();
        let Some(cursor) = backend.cursor else {
            return Ok(());
        };
        let row_offset = cursor.y.saturating_sub(inline.origin);
        let width = backend.size()?.width.max(1);
        match TerminalBackend::<W>::query_cursor() {
            Ok(actual) => {
                let mut offset = row_offset;
                if let Some(buffer) = inline.painted.as_ref().filter(|b| b.area.width > width) {
                    for y in 0..row_offset.min(buffer.area.height) {
                        if let Some(x) = (0..buffer.area.width)
                            .rev()
                            .find(|&x| buffer[(x, y)].symbol() != " ")
                        {
                            offset = offset.saturating_add(x / width);
                        }
                    }
                    offset = offset.saturating_add(cursor.x / width);
                }
                backend.cursor = Some(actual);
                inline.origin = actual.y.saturating_sub(offset);
            }
            Err(_) => {
                inline.cursor_reports = false;
                backend.cursor = None;
            }
        }
        inline.needs_erase = true;
        Ok(())
    }

    /// Restore the ordinary terminal surface when a colored Shell frame ends.
    /// Only the application's inline region is erased, not its transcript.
    pub fn clear_surface_on_drop(&mut self) {
        self.clear_owned_surface = true;
    }

    /// A catalog occupies an independent buffer. Switch buffers inside the
    /// same synchronized update that draws the new UI.
    fn apply_catalog(&mut self, enabled: bool, output: impl FnOnce() -> W) -> io::Result<()> {
        if enabled == self.catalog.is_some() {
            return Ok(());
        }
        if enabled {
            let primary = self.terminal.backend_mut();
            let mut backend = TerminalBackend::new(output());
            if primary.pending.is_some() {
                backend.pending = Some(Vec::new());
            }
            let fullscreen = Terminal::new(backend)?;
            // A narrower terminal reflows even the hidden primary buffer.
            // Leaving the old status and input rows there lets their wrapped
            // fragments move above our origin, where a later erase cannot
            // reach them. Retire only the live surface before switching,
            // inside this same synchronized frame, never the transcript.
            if let Some(inline) = self.elastic.as_mut().filter(|i| i.painted.is_some()) {
                inline.erase(primary)?;
            }
            crossterm::queue!(primary, terminal::EnterAlternateScreen)?;
            Backend::flush(primary)?;
            self.catalog = Some(fullscreen);
        } else {
            self.leave_catalog()?;
        }
        Ok(())
    }

    fn leave_catalog(&mut self) -> io::Result<()> {
        let Some(screen) = self.catalog.take() else {
            return Ok(());
        };
        // Ratatui may show the hidden cursor on drop. A staged writer
        // discards that now-obsolete change before leaving its screen.
        drop(screen);
        let backend = self.terminal.backend_mut();
        crossterm::queue!(backend, terminal::LeaveAlternateScreen)?;
        backend.forget_cursor();
        if let Some(inline) = self.elastic.as_mut() {
            inline.needs_erase = true;
        } else {
            self.terminal.clear()?;
        }
        Ok(())
    }

    fn clear_shell_surface(&mut self) -> io::Result<()> {
        if self.clear_owned_surface {
            crossterm::queue!(self.terminal.backend_mut(), crossterm::style::ResetColor)?;
            if let Some(inline) = self.elastic.as_mut() {
                inline.erase(self.terminal.backend_mut())?;
            } else {
                self.terminal.clear()?;
            }
            self.clear_owned_surface = false;
        }
        self.terminal.backend_mut().show_cursor()
    }

    pub fn set_catalog(&mut self, enabled: bool, output: impl FnOnce() -> W) -> io::Result<()> {
        if enabled == self.catalog.is_some() {
            return Ok(());
        }
        self.synchronized(|this| this.apply_catalog(enabled, output))
    }

    pub(super) fn resume_after_editor(&mut self) {
        self.surface().backend_mut().forget_cursor();
    }

    pub fn defer_transcript(&mut self, defer: bool) {
        // The inline diff erases rows that disappear; overlays need no
        // unconditional clear of the resting prompt.
        self.defer_transcript = defer;
    }

    pub(super) fn shell_origin(&self) -> u16 {
        self.elastic.as_ref().map_or(0, |inline| inline.origin)
    }
    /// The live prompt controls its background through OSC 11; an isolated
    /// embedded surface has to paint its own cells instead.
    pub(super) fn manages_terminal_colors(&self) -> bool {
        self.elastic.is_some()
    }
    pub fn finish_pending(&mut self, _output: impl FnOnce() -> W) -> io::Result<()> {
        self.defer_transcript = false;
        if self.deferred.is_empty() && self.catalog.is_none() && !self.clear_owned_surface {
            Ok(())
        } else {
            self.synchronized(|this| {
                this.leave_catalog()?;
                this.flush_transcript()?;
                this.clear_shell_surface()
            })
        }
    }
    fn surface(&mut self) -> &mut Terminal<TerminalBackend<W>> {
        self.catalog.as_mut().unwrap_or(&mut self.terminal)
    }
    /// Compose the whole frame before touching a VT. Backend helpers can
    /// request a flush, but it doesn't publish a cleared viewport or a
    /// partially drawn catalog. A short frame is also delivered as one write
    /// to terminals that ignore synchronized-output mode.
    fn synchronized<T>(
        &mut self,
        operation: impl FnOnce(&mut Self) -> io::Result<T>,
    ) -> io::Result<T> {
        if self.in_frame {
            return operation(self);
        }
        let stage = self.vt && cfg!(unix);
        const BEGIN: &[u8] = b"\x1b[?2026h";
        const END: &[u8] = b"\x1b[?2026l";
        if stage {
            let mut bytes = std::mem::take(&mut self.frame_bytes);
            bytes.extend_from_slice(BEGIN);
            self.terminal.backend_mut().pending = Some(bytes);
            if let Some(catalog) = self.catalog.as_mut() {
                catalog.backend_mut().pending = Some(Vec::new());
            }
        } else if self.vt {
            execute!(self.terminal.backend_mut(), BeginSynchronizedUpdate)?;
        }
        self.in_frame = true;
        let outcome = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| operation(self)));
        self.in_frame = false;
        let end = if stage {
            let mut bytes = self.terminal.backend_mut().pending.take().unwrap();
            if let Some(catalog) = self.catalog.as_mut() {
                if let Some(layer) = catalog.backend_mut().pending.take() {
                    bytes.extend_from_slice(&layer);
                }
            }
            let force = !matches!(&outcome, Ok(Ok(_)));
            let result = if bytes.len() > BEGIN.len() || force {
                bytes.extend_from_slice(END);
                let out = self.terminal.backend_mut();
                let result = out.write_all(&bytes).and_then(|_| Write::flush(out));
                if result.is_err() {
                    // A partial terminal write must not leave the emulator
                    // waiting for an end marker until its recovery timeout.
                    let _ = out.write_all(END).and_then(|_| Write::flush(out));
                }
                result
            } else {
                Ok(())
            };
            bytes.clear();
            // Reuse ordinary frame storage, not a one-off full history dump.
            if bytes.capacity() <= 2 * 1024 * 1024 {
                self.frame_bytes = bytes;
            }
            result
        } else if self.vt {
            execute!(self.terminal.backend_mut(), EndSynchronizedUpdate)
        } else {
            Ok(())
        };
        match outcome {
            Ok(result) => {
                let value = result?;
                end?;
                Ok(value)
            }
            Err(panic) => std::panic::resume_unwind(panic),
        }
    }

    fn flush_transcript(&mut self) -> io::Result<()> {
        if self.defer_transcript || self.catalog.is_some() {
            return Ok(());
        }
        for event in std::mem::take(&mut self.deferred) {
            match event {
                TranscriptUpdate::Clear => self.clear_transcript()?,
                TranscriptUpdate::Text(text) => self.insert_text(&text)?,
                TranscriptUpdate::Linked(block) => self.insert_transcript_block(block)?,
                TranscriptUpdate::Lines(lines, link) => self.insert_linked_lines(lines, link)?,
                TranscriptUpdate::RefreshWelcome(previous, lines) => {
                    if let Some(inline) = self.elastic.as_mut() {
                        inline.origin = inline.origin.saturating_sub(previous);
                        let backend = self.terminal.backend_mut();
                        inline.erase(backend)?;
                        inline.insert(backend, lines)?;
                    }
                }
            }
        }
        Ok(())
    }
    pub fn redraw(&mut self, render: impl FnOnce(&mut Frame<'_>)) -> io::Result<()> {
        self.synchronized(|this| {
            this.flush_transcript()?;
            this.surface().draw(render).map(|_| ())
        })
    }

    pub(super) fn redraw_shell(
        &mut self,
        catalog: bool,
        output: impl FnOnce() -> W,
        render: impl FnOnce(&mut Frame<'_>, &mut Option<(u16, u16)>) -> (u16, Option<(u16, u16)>),
    ) -> io::Result<()> {
        self.synchronized(|this| {
            this.apply_catalog(catalog, output)?;
            this.flush_transcript()?;
            match (&mut this.elastic, &mut this.catalog) {
                (Some(inline), None) => inline.draw(this.terminal.backend_mut(), render),
                _ => {
                    let mut visible = false;
                    this.surface().draw(|frame| {
                        let (_, cursor) = render(frame, &mut None);
                        if let Some(cursor) = cursor {
                            visible = true;
                            frame.set_cursor_position(cursor);
                        }
                    })?;
                    if !visible && this.catalog.is_some() {
                        this.surface()
                            .backend_mut()
                            .set_cursor_position(Position::new(0, 0))?;
                    }
                    Ok(())
                }
            }
        })
    }
}

/// Own terminal background and cursor colors for one session.
pub struct TerminalBackground<W: Write> {
    output: W,
    reset_to_profile: bool,
    original: IndexMap<&'static str, String>,
    applied: IndexMap<&'static str, Option<String>>,
    requested: BTreeSet<&'static str>,
    pending: String,
    pending_keys: Vec<KeyEvent>,
    flush_keys_at: Option<Instant>,
    deadline: Option<Instant>,
    closed: bool,
}

impl<W: Write> TerminalBackground<W> {
    pub fn new(output: W) -> Self {
        Self {
            output,
            reset_to_profile: false,
            original: IndexMap::new(),
            applied: IndexMap::new(),
            requested: BTreeSet::new(),
            pending: String::new(),
            pending_keys: Vec::new(),
            flush_keys_at: None,
            deadline: None,
            closed: false,
        }
    }

    pub fn output(&self) -> &W {
        &self.output
    }

    fn write(&mut self, code: &str, value: &str) -> io::Result<()> {
        write!(self.output, "\x1b]{code};{value}\x1b\\")?;
        self.output.flush()
    }

    pub fn update(&mut self, color: &str, cursor: Option<&str>) -> io::Result<()> {
        self.update_at(color, cursor, Instant::now())
    }

    pub fn update_at(&mut self, color: &str, cursor: Option<&str>, now: Instant) -> io::Result<()> {
        if self.closed {
            return Ok(());
        }
        if !self.reset_to_profile && self.deadline.is_none() {
            self.deadline = Some(now + Duration::from_secs(1));
            self.requested = if cursor.is_some() {
                BTreeSet::from(["11", "12"])
            } else {
                BTreeSet::from(["11"])
            };
            for code in self.requested.clone() {
                self.write(code, "?")?;
            }
        }
        for (code, v) in [("11", Some(color)), ("12", cursor)] {
            if let Some(value) = v {
                if (self.reset_to_profile || self.original.contains_key(code))
                    && self.applied.get(code).and_then(Option::as_deref) != Some(value)
                {
                    // A writer can accept bytes and then fail to flush; still
                    // restore the capture if any part of the update reached it.
                    self.applied.insert(code, None);
                    self.write(code, value)?;
                    self.applied.insert(code, Some(value.into()));
                }
            }
        }
        Ok(())
    }

    pub fn feed(&mut self, data: &str, forward: impl FnMut(&str)) {
        self.feed_at(data, Instant::now(), forward);
    }

    pub fn feed_at(&mut self, data: &str, now: Instant, mut forward: impl FnMut(&str)) {
        let mut complete = std::mem::take(&mut self.pending);
        complete.push_str(data);
        let mut rest = complete.as_str();
        let prefixes = self
            .requested
            .iter()
            .map(|&code| (format!("\x1b]{code};"), code))
            .collect::<Vec<_>>();
        while !rest.is_empty() {
            if let Some((prefix, code)) =
                prefixes.iter().find(|(prefix, _)| rest.starts_with(prefix))
            {
                let body = &rest[prefix.len()..];
                let end = match (body.find('\x07'), body.find("\x1b\\")) {
                    (Some(a), Some(b)) if b < a => Some((b, 2)),
                    (Some(a), _) => Some((a, 1)),
                    (None, Some(b)) => Some((b, 2)),
                    _ => None,
                };
                let Some((end, term_len)) = end else {
                    if rest.chars().count() <= 128 {
                        self.pending = rest.into();
                    } else {
                        forward(rest);
                    }
                    return;
                };
                let value = &body[..end];
                let valid = value.strip_prefix("rgb:").is_some_and(|s| {
                    let channels = s.split('/').collect::<Vec<_>>();
                    channels.len() == 3
                        && channels.iter().all(|c| {
                            (1..=4).contains(&c.len()) && c.bytes().all(|b| b.is_ascii_hexdigit())
                        })
                });
                if valid
                    && !self.original.contains_key(code)
                    && !self.closed
                    && self.deadline.is_some_and(|d| now <= d)
                {
                    self.original.insert(*code, value.into());
                }
                rest = &body[end + term_len..];
                continue;
            }
            if prefixes.iter().any(|(prefix, _)| prefix.starts_with(rest)) {
                self.pending = rest.into();
                return;
            }
            let start = rest.chars().next().unwrap().len_utf8();
            let end = rest[start..].find('\x1b').map_or(rest.len(), |i| start + i);
            forward(&rest[..end]);
            rest = &rest[end..];
        }
    }

    pub fn flush(&mut self, mut forward: impl FnMut(&str)) {
        let pending = std::mem::take(&mut self.pending);
        if !pending.is_empty() {
            forward(&pending);
        }
    }

    /// EventStream is the sole reader. On VT input Crossterm represents
    /// ESC ] / ESC \\ as Alt+] / Alt+\\, BEL as Ctrl+G, and a fragmented
    /// ESC as its own key. Reassemble only potential OSC replies, keeping the
    /// original key events to replay verbatim if a prefix does not match.
    pub(crate) fn filter_event(&mut self, event: Event, mut forward: impl FnMut(Event)) {
        if self.reset_to_profile {
            forward(event);
            return;
        }
        let Event::Key(key) = event else {
            // Resize and focus notifications can occur between reply bytes.
            if matches!(event, Event::Paste(_)) {
                self.flush_keys(&mut forward);
            }
            forward(event);
            return;
        };
        let mut buf = [0; 4];
        let bytes = match (key.code, key.modifiers, key.kind) {
            (KeyCode::Char(']'), KeyModifiers::ALT, KeyEventKind::Press) => "\x1b]",
            (KeyCode::Esc, KeyModifiers::NONE, KeyEventKind::Press) => "\x1b",
            _ if self.pending_keys.is_empty() => {
                forward(event);
                return;
            }
            (KeyCode::Char('\\'), KeyModifiers::ALT, KeyEventKind::Press) => "\x1b\\",
            (KeyCode::Char('g'), KeyModifiers::CONTROL, KeyEventKind::Press) => "\x07",
            (KeyCode::Char(c), mods, KeyEventKind::Press)
                if (mods == KeyModifiers::NONE || mods == KeyModifiers::SHIFT)
                    && c.is_ascii_graphic() =>
            {
                c.encode_utf8(&mut buf)
            }
            _ => {
                self.flush_keys(&mut forward);
                forward(event);
                return;
            }
        };
        let mut unmatched = false;
        self.feed(bytes, |_| unmatched = true);
        if unmatched {
            for event in self.pending_keys.drain(..) {
                forward(Event::Key(event));
            }
        }
        if self.pending.is_empty() {
            if unmatched {
                forward(event);
            }
            self.pending_keys.clear();
            self.flush_keys_at = None;
        } else {
            self.pending_keys.push(key);
            // Match the source shell's VT prefix timeout. Do not lose a
            // standalone Escape, an Alt shortcut, or an unfinished sequence.
            self.flush_keys_at = Some(Instant::now() + Duration::from_millis(50));
        }
    }

    pub(crate) fn key_deadline(&self) -> Option<Instant> {
        self.flush_keys_at
    }

    pub(crate) fn flush_keys(&mut self, mut forward: impl FnMut(Event)) {
        self.pending.clear();
        self.flush_keys_at = None;
        for key in self.pending_keys.drain(..) {
            forward(Event::Key(key));
        }
    }

    pub fn restore(&mut self) -> io::Result<()> {
        self.closed = true;
        let mut first_error = None;
        for code in self.applied.keys().copied().collect::<Vec<_>>() {
            let result = if self.reset_to_profile {
                write!(self.output, "\x1b]1{code}\x1b\\").and_then(|_| self.output.flush())
            } else {
                self.write(code, &self.original[code].clone())
            };
            if let Err(error) = result {
                first_error.get_or_insert(error);
            } else {
                self.applied.shift_remove(code);
            }
        }
        first_error.map_or(Ok(()), Err)
    }
}

impl<W: Write> Drop for TerminalBackground<W> {
    fn drop(&mut self) {
        // The guard may own a console that is already closing; restoration
        // must not mask the originating failure or unwind.
        let _ = self.restore();
    }
}

pub(super) fn windows_vt() -> bool {
    #[cfg(windows)]
    return crossterm::ansi_support::supports_ansi();
    #[cfg(not(windows))]
    false
}

pub(super) fn windows_terminal() -> bool {
    windows_vt() && std::env::var_os("WT_SESSION").is_some()
}

pub(super) fn console_background() -> Option<TerminalBackground<io::Stdout>> {
    let interactive = io::stdin().is_terminal()
        && io::stdout().is_terminal()
        && std::env::var_os("NO_COLOR").is_none_or(|value| value.is_empty())
        && !std::env::var("TERM").is_ok_and(|term| term.eq_ignore_ascii_case("dumb"));
    bind_terminal_background(
        io::stdout(),
        interactive,
        cfg!(unix),
        cfg!(unix) || windows_terminal(),
    )
}

pub fn bind_terminal_background<W: Write>(
    output: W,
    output_is_tty: bool,
    vt_input: bool,
    vt_output: bool,
) -> Option<TerminalBackground<W>> {
    (output_is_tty && vt_output).then(|| {
        let mut background = TerminalBackground::new(output);
        background.reset_to_profile = !vt_input;
        background
    })
}

pub fn term_size() -> (u16, u16) {
    terminal::size().unwrap_or((80, 24))
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ColorDepth {
    Mono,
    Ansi16,
    Ansi256,
    Truecolor,
}

pub fn detect_color_depth() -> ColorDepth {
    detect_color_depth_from(
        std::env::var("UI_COLOR_DEPTH").unwrap_or_default().as_str(),
        std::env::var("COLORTERM").unwrap_or_default().as_str(),
        std::env::var("TERM").unwrap_or_default().as_str(),
        windows_vt(),
    )
}

fn detect_color_depth_from(
    override_value: &str,
    colorterm: &str,
    term: &str,
    windows_vt: bool,
) -> ColorDepth {
    match override_value.trim().to_ascii_lowercase().as_str() {
        "1" | "mono" => return ColorDepth::Mono,
        "4" | "16" => return ColorDepth::Ansi16,
        "8" | "256" => return ColorDepth::Ansi256,
        "24" | "truecolor" => return ColorDepth::Truecolor,
        _ => {}
    }
    if matches!(
        colorterm.to_ascii_lowercase().as_str(),
        "truecolor" | "24bit"
    ) {
        return ColorDepth::Truecolor;
    }
    let term = term.to_ascii_lowercase();
    if windows_vt && term != "dumb" {
        ColorDepth::Truecolor
    } else if term.contains("256") || term.contains("direct") {
        ColorDepth::Ansi256
    } else if term.is_empty() || term == "dumb" {
        ColorDepth::Mono
    } else {
        ColorDepth::Ansi16
    }
}

pub fn color_system_for(depth: ColorDepth) -> &'static str {
    match depth {
        ColorDepth::Mono | ColorDepth::Ansi16 => "standard",
        ColorDepth::Ansi256 => "256",
        ColorDepth::Truecolor => "truecolor",
    }
}

fn basic_ansi(text: &str) -> std::borrow::Cow<'_, str> {
    use std::sync::LazyLock;
    static COLORS: LazyLock<regex::Regex> = LazyLock::new(|| {
        regex::Regex::new(r"\x1b\[([34]9|[34]8;5;[0-9]{1,3})(?:;([34]9|[34]8;5;[0-9]{1,3}))?m")
            .expect("basic palette SGR expression")
    });
    fn basic(field: &str) -> String {
        if let Some((kind, number)) = field.split_once(";5;") {
            if let Ok(index @ 0..=15) = number.parse::<u8>() {
                let base = if index < 8 { 30 } else { 90 };
                return (base + index % 8 + if kind == "48" { 10 } else { 0 }).to_string();
            }
        }
        field.to_owned()
    }
    COLORS.replace_all(text, |c: &regex::Captures<'_>| {
        let fg = basic(&c[1]);
        if let Some(bg) = c.get(2) {
            format!("\x1b[{fg};{}m", basic(bg.as_str()))
        } else {
            format!("\x1b[{fg}m")
        }
    })
}

/// Prompt-toolkit uses Euclidean palette matching for the interactive
/// surface, independently of Rich's color reduction for printed panels.
fn prompt_ink(color: Color, depth: ColorDepth, exclude: Option<u8>) -> Color {
    if depth == ColorDepth::Mono {
        return Color::Reset;
    }
    let Color::Rgb(r, g, b) = color else {
        return color;
    };
    let distance = |[rr, gg, bb]: [u8; 3]| {
        i32::from(r.abs_diff(rr)).pow(2)
            + i32::from(g.abs_diff(gg)).pow(2)
            + i32::from(b.abs_diff(bb)).pow(2)
    };
    match depth {
        ColorDepth::Ansi256 => {
            // Do not match the first 16 entries: they are configurable in
            // the terminal rather than part of the fixed xterm palette.
            let index = (16..=u8::MAX)
                .min_by_key(|&n| distance(crate::infrastructure::configuration::ui::ansi_rgb(n)))
                .unwrap_or(16);
            Color::Indexed(index)
        }
        ColorDepth::Ansi16 => {
            const PALETTE: [(u8, [u8; 3]); 16] = [
                (0, [0, 0, 0]),
                (7, [229; 3]),
                (8, [127; 3]),
                (15, [255; 3]),
                (1, [205, 0, 0]),
                (2, [0, 205, 0]),
                (3, [205, 205, 0]),
                (4, [0, 0, 205]),
                (5, [205, 0, 205]),
                (6, [0, 205, 205]),
                (9, [255, 0, 0]),
                (10, [0, 255, 0]),
                (11, [255, 255, 0]),
                (12, [0, 0, 255]),
                (13, [255, 0, 255]),
                (14, [0, 255, 255]),
            ];
            let saturated = r.max(g).max(b) - r.min(g).min(b) > 15;
            let entry = PALETTE
                .into_iter()
                .filter(|&(i, _)| Some(i) != exclude && !(saturated && matches!(i, 0 | 15)))
                .min_by_key(|&(_, rgb)| distance(rgb))
                .unwrap();
            Color::Indexed(entry.0)
        }
        _ => color,
    }
}

pub(super) fn adapt_prompt_colors(buffer: &mut Buffer, depth: ColorDepth) {
    // Keep Ratatui's diff coordinates in the same Unicode version as
    // wcwidth. Otherwise moving from a heading containing ☷ to another
    // page overwrites the preceding cell and leaves the final glyph stale.
    for row in buffer
        .content
        .chunks_mut(usize::from(buffer.area.width).max(1))
    {
        let mut i = 0;
        while i < row.len() {
            let symbol = row[i].symbol();
            if unicode16_diagram(symbol) && symbol.width() == 1 {
                if i + 1 == row.len() {
                    row[i].reset();
                    break;
                }
                row[i + 1..].rotate_right(1);
                row[i + 1].reset();
                row[i + 1].set_skip(true);
                i += 1;
            }
            i += 1;
        }
    }
    if depth == ColorDepth::Truecolor {
        return;
    }
    let mut palette = std::collections::HashMap::new();
    for cell in &mut buffer.content {
        let pair = (cell.fg, cell.bg);
        (cell.fg, cell.bg) = *palette.entry(pair).or_insert_with(|| {
            let fg = prompt_ink(pair.0, depth, None);
            let exclude = match fg {
                Color::Indexed(index) if pair.0 != pair.1 && matches!(pair.0, Color::Rgb(..)) => {
                    Some(index)
                }
                _ => None,
            };
            (fg, prompt_ink(pair.1, depth, exclude))
        });
    }
}

impl<W: Write> TerminalApplication<W> {
    pub fn clear_transcript(&mut self) -> io::Result<()> {
        if !self.in_frame || self.defer_transcript || self.catalog.is_some() {
            self.deferred.clear();
            self.deferred.push(TranscriptUpdate::Clear);
            return Ok(());
        }
        if self.vt {
            write_clear_sequence(self.terminal.backend_mut())?;
        } else {
            execute!(
                self.terminal.backend_mut(),
                terminal::Clear(terminal::ClearType::All),
                terminal::Clear(terminal::ClearType::Purge),
                crossterm::cursor::MoveTo(0, 0)
            )?;
        }
        // ED + HOME moves the actual cursor to the origin. Tell Ratatui's
        // inline viewport the same thing without a second terminal read.
        self.terminal.backend_mut().cursor = Some(Position::ORIGIN);
        if let Some(inline) = self.elastic.as_mut() {
            inline.origin = 0;
            inline.painted = None;
            return Ok(());
        }
        let area = Rect::from((Position::ORIGIN, self.terminal.size()?));
        self.terminal.resize(area)
    }

    pub fn replace_transcript(&mut self, blocks: &[String]) -> io::Result<()> {
        self.clear_transcript()?;
        for block in blocks {
            self.insert_text(block)?;
        }
        Ok(())
    }

    pub(super) fn refresh_welcome(
        &mut self,
        previous: u16,
        lines: Vec<ratatui::text::Line<'static>>,
    ) {
        self.deferred
            .push(TranscriptUpdate::RefreshWelcome(previous, lines));
    }

    pub fn insert_lines(&mut self, lines: Vec<ratatui::text::Line<'static>>) -> io::Result<()> {
        self.insert_linked_lines(lines, None)
    }

    pub(super) fn insert_linked_lines(
        &mut self,
        lines: Vec<ratatui::text::Line<'static>>,
        link: Option<TranscriptLink>,
    ) -> io::Result<()> {
        if !self.in_frame || self.defer_transcript || self.catalog.is_some() {
            self.deferred.push(TranscriptUpdate::Lines(lines, link));
            return Ok(());
        }
        if lines.is_empty() {
            return Ok(());
        }
        let usable_vt = link.is_some() && self.supports_links();
        if let Some(inline) = self.elastic.as_mut() {
            let links = if usable_vt { link.as_slice() } else { &[] };
            return inline.insert_linked(self.terminal.backend_mut(), lines, links);
        }
        self.terminal.autoresize()?;
        let width = self.terminal.get_frame().area().width.max(1);
        super::rendering::wrapped_pages(
            &ratatui::text::Text::from(lines),
            width,
            |height, paragraph| {
                self.terminal.insert_before(height, move |buf| {
                    paragraph.render(buf.area, buf);
                })
            },
        )
    }

    fn supports_links(&self) -> bool {
        self.vt
            && std::env::var("TERM").is_ok_and(|term| {
                !term.is_empty()
                    && !term.eq_ignore_ascii_case("dumb")
                    && !term.eq_ignore_ascii_case("unknown")
            })
    }

    pub(super) fn insert_transcript_block(&mut self, block: TranscriptBlock) -> io::Result<()> {
        if !block.has_links() || !self.supports_links() || self.elastic.is_none() {
            return self.insert_text(&block.text);
        }
        if !self.in_frame || self.defer_transcript || self.catalog.is_some() {
            self.deferred.push(TranscriptUpdate::Linked(block));
            return Ok(());
        }
        let lines = if block.text.contains('\x1b') {
            super::agent::tool_view::ansi_rows_for_panel(&block.text)
        } else {
            block
                .text
                .lines()
                .map(|row| ratatui::text::Line::raw(row.to_owned()))
                .collect()
        };
        self.elastic.as_mut().expect("checked above").insert_linked(
            self.terminal.backend_mut(),
            lines,
            &block.links,
        )
    }

    pub fn insert_text(&mut self, text: &str) -> io::Result<()> {
        if !self.in_frame || self.defer_transcript || self.catalog.is_some() {
            self.deferred.push(TranscriptUpdate::Text(text.to_owned()));
            return Ok(());
        }
        let lines = if text.contains('\x1b') {
            super::agent::tool_view::ansi_rows_for_panel(text)
        } else {
            text.lines()
                .map(|row| ratatui::text::Line::from(row.to_owned()))
                .collect()
        };
        self.insert_lines(lines)
    }
}

/// Clear the visible viewport and old scrollback, then leave the cursor
/// at the beginning of the next transcript's first line.
pub fn write_clear_sequence(mut output: impl Write) -> io::Result<()> {
    output.write_all(super::agent::replay::clear_terminal().as_bytes())?;
    output.flush()
}

#[cfg(all(test, unix))]
mod terminal_transaction_tests {
    use super::*;
    use std::sync::Arc;

    #[derive(Default)]
    struct CaptureState {
        output: Vec<u8>,
        flush_count: usize,
    }

    #[derive(Clone, Default)]
    struct Capture(Arc<parking_lot::Mutex<CaptureState>>);

    impl Write for Capture {
        fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
            self.0.lock().output.write(bytes)
        }

        fn flush(&mut self) -> io::Result<()> {
            self.0.lock().flush_count += 1;
            Ok(())
        }
    }

    #[test]
    fn intermediate_flush_does_not_reach_the_vt_and_redundant_state_emits_nothing() {
        let output = Capture::default();
        let terminal = Terminal::with_options(
            TerminalBackend::new(output.clone()),
            TerminalOptions {
                viewport: Viewport::Fixed(Rect::ZERO),
            },
        )
        .unwrap();
        let mut application = TerminalApplication {
            terminal,
            vt: true,
            catalog: None,
            deferred: Vec::new(),
            defer_transcript: false,
            in_frame: false,
            frame_bytes: Vec::new(),
            clear_owned_surface: false,
            elastic: None,
        };
        let draw = |application: &mut TerminalApplication<Capture>| {
            let backend = application.terminal.backend_mut();
            backend.set_cursor_position(Position::new(4, 3))?;
            Backend::flush(backend)?;
            // Exposed solely through the commit, never through an individual
            // backend routine that requests its own flush.
            backend.show_cursor()?;
            Backend::flush(backend)
        };
        application
            .synchronized(|application| {
                draw(application)?;
                assert_eq!(output.0.lock().flush_count, 0);
                assert!(output.0.lock().output.is_empty());
                Ok(())
            })
            .unwrap();
        let expected = b"\x1b[?2026h\x1b[4;5H\x1b[?25h\x1b[?2026l";
        assert_eq!(output.0.lock().output, expected);
        assert_eq!(output.0.lock().flush_count, 1);
        application.synchronized(draw).unwrap();
        assert_eq!(output.0.lock().output, expected);
        assert_eq!(output.0.lock().flush_count, 1);
    }
}

#[cfg(test)]
mod prompt_palette_tests {
    use super::*;

    #[test]
    fn windows_vt_uses_rgb_without_term_and_respects_overrides() {
        for (setting, term, vt, expected) in [
            ("", "", true, ColorDepth::Truecolor),
            ("", "", false, ColorDepth::Mono),
            ("", "dumb", true, ColorDepth::Mono),
            ("16", "", true, ColorDepth::Ansi16),
            ("mono", "", true, ColorDepth::Mono),
        ] {
            assert_eq!(detect_color_depth_from(setting, "", term, vt), expected);
        }
    }

    #[cfg(unix)]
    #[test]
    fn cursor_query_respects_opt_out_without_shortening_normal_reads() {
        assert!(cursor_query_enabled("xterm-256color", ""));
        assert!(cursor_query_enabled("xterm", "0"));
        assert!(cursor_query_enabled("xterm", "true"));
        assert!(!cursor_query_enabled("xterm", "1"));
        assert!(!cursor_query_enabled("DUMB", ""));
        assert!(!cursor_query_enabled("unknown", ""));
    }
    #[test]
    fn editor_return_reasserts_the_unchanged_menu_cursor_once() {
        let mut backend = TerminalBackend::new(Vec::new());
        let anchor = Position::new(0, 13);
        backend.hide_cursor().unwrap();
        backend.set_cursor_position(anchor).unwrap();
        // RawTerminal::drop and the external editor write outside our cache.
        crossterm::queue!(backend, crossterm::cursor::Show).unwrap();
        let before = backend.output.len();
        backend.forget_cursor();
        backend.hide_cursor().unwrap();
        backend.set_cursor_position(anchor).unwrap();
        backend.hide_cursor().unwrap();
        backend.set_cursor_position(anchor).unwrap();
        assert_eq!(&backend.output[before..], b"\x1b[?25l\x1b[14;1H");
    }

    #[test]
    fn wide_plan_icon_keeps_column_positions_on_repaint() {
        let mut before = Buffer::with_lines(["☷ abc"]);
        let mut after = Buffer::with_lines(["☷ axc"]);
        for frame in [&mut before, &mut after] {
            frame.resize(Rect::new(0, 0, 8, 1));
            adapt_prompt_colors(frame, ColorDepth::Truecolor);
        }
        assert_eq!(before.diff(&after)[0].0, 4);
    }
    #[test]
    fn inline_partial_plan_change_repaints_only_the_affected_suffix() {
        let mut before = Buffer::with_lines(["  ☷ abc ", "  ☷ abc "]);
        let mut after = Buffer::with_lines(["  ☷ axc ", "  ☷ abc "]);
        for frame in [&mut before, &mut after] {
            adapt_prompt_colors(frame, ColorDepth::Truecolor);
        }
        reanchor_diagram_updates(&mut before, &after);
        let updates = before.diff(&after);
        assert!(updates.iter().all(|(x, y, _)| *x >= 2 && *y == 0));
        assert_eq!(
            updates
                .iter()
                .map(|(_, _, c)| c.symbol())
                .collect::<String>(),
            "☷ axc"
        );
        let mut unchanged = after.clone();
        reanchor_diagram_updates(&mut unchanged, &after);
        assert!(unchanged.diff(&after).is_empty());
    }
    #[test]
    fn plan_icon_text_flows_on_both_cell_widths_and_gaps_reanchor() {
        let mut backend = TerminalBackend::new(Vec::new());
        let mark = Cell::new("☷");
        let blank = Cell::new(" ");
        let label = Cell::new("P");
        backend
            .draw(
                [
                    (2, 0, &mark),
                    (4, 0, &blank),
                    (5, 0, &label),
                    (9, 0, &label),
                    (2, 1, &mark),
                    (4, 1, &label),
                ]
                .into_iter(),
            )
            .unwrap();
        let raw = std::str::from_utf8(&backend.output).unwrap();
        assert!(raw.contains("\x1b[1;3H☷ P\x1b[1;10HP\x1b[2;3H☷P"));
        assert!(backend.cursor.is_none());
    }
    #[test]
    fn basic_terminal_gets_standard_sgr_without_rewriting_visible_characters() {
        assert_eq!(
            basic_ansi("\x1b[38;5;9;48;5;7m38;5;9\x1b[39;48;5;12m\x1b[38;2;3;5;9m"),
            "\x1b[91;47m38;5;9\x1b[39;104m\x1b[38;2;3;5;9m"
        );
    }
    #[test]
    fn prompt_palette_matches_256_color_and_16_color_modes() {
        for (color, ansi256, ansi16) in [
            (Color::Rgb(88, 201, 180), 79, 6),
            (Color::Rgb(46, 111, 115), 23, 8),
            (Color::Rgb(249, 153, 80), 209, 3),
            (Color::Rgb(234, 220, 200), 253, 7),
        ] {
            assert_eq!(
                prompt_ink(color, ColorDepth::Ansi256, None),
                Color::Indexed(ansi256)
            );
            assert_eq!(
                prompt_ink(color, ColorDepth::Ansi16, None),
                Color::Indexed(ansi16)
            );
            assert_eq!(prompt_ink(color, ColorDepth::Mono, None), Color::Reset);
            assert_eq!(prompt_ink(color, ColorDepth::Truecolor, None), color);
        }
    }
}
