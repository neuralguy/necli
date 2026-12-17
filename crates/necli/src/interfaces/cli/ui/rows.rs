use super::shell_contracts::ShellBufferHost;
use std::{cell::RefCell, rc::Rc};

/// Couple a dynamic lower-row label with the action opened from that row.
pub struct RowGroup<'a> {
    label_fn: Box<dyn Fn() -> String + 'a>,
    open_fn: Box<dyn Fn() + 'a>,
    pub kind: String,
    pub summary_count: usize,
    pub animated: bool,
    cancel_fn: Option<Box<dyn Fn() -> bool + 'a>>,
    pub shell: Option<Rc<RefCell<dyn ShellBufferHost + 'a>>>,
}

impl<'a> RowGroup<'a> {
    pub fn new(
        label: impl Fn() -> String + 'a,
        open: impl Fn() + 'a,
        kind: &str,
        summary_count: isize,
        animated: bool,
        cancel: Option<Box<dyn Fn() -> bool + 'a>>,
    ) -> Self {
        Self {
            label_fn: Box::new(label),
            open_fn: Box::new(open),
            kind: kind.into(),
            summary_count: summary_count.max(1) as usize,
            animated,
            cancel_fn: cancel,
            shell: None,
        }
    }

    pub fn label(&self) -> String {
        (self.label_fn)()
    }
    pub fn open(&self) {
        (self.open_fn)()
    }
    pub fn cancel(&self) -> bool {
        self.cancel_fn.as_ref().is_some_and(|f| f())
    }
}

/// The message sent by a worker is independent of the shell's UI-thread-only
/// buffer handle. Create the actual row only after receiving it on that thread.
pub struct ActivityRowSpec {
    pub key: String,
    pub kind: &'static str,
    pub summary_count: usize,
    pub animated: bool,
    pub label: Box<dyn Fn() -> String + Send + Sync>,
    pub open: Box<dyn Fn() + Send + Sync>,
    pub cancel: Option<Box<dyn Fn() -> bool + Send + Sync>>,
}
impl ActivityRowSpec {
    pub fn into_group(self) -> RowGroup<'static> {
        let cancel = self.cancel.map(|f| f as Box<dyn Fn() -> bool>);
        RowGroup::new(
            self.label,
            self.open,
            self.kind,
            self.summary_count as isize,
            self.animated,
            cancel,
        )
    }
}
