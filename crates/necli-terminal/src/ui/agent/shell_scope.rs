//! The cross-task terminal handle carries the shell's scrollback operations, not
//! the non-Send terminal itself. A nested binding never replaces a sibling run.
use super::{
    super::rendering::{Renderable, RichBridge},
    renderer_primitives::Lines,
    stream_blocks::Output,
    subagent_read_model::ChangeCallback,
};
use ratatui::text::Text;
use std::{
    cell::RefCell,
    future::Future,
    marker::PhantomData,
    rc::Rc,
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
};

#[derive(Clone)]
pub struct ShellHandle {
    pub print_static: Output,
    pub ensure_static_blank: ChangeCallback,
}
pub type SharedShell = Arc<ShellHandle>;
tokio::task_local! {static TASK_SHELL:SharedShell;}
thread_local! { static SHELL_STACK:RefCell<Vec<(u64,SharedShell)>>=const{RefCell::new(Vec::new())};}
static SEQUENCE: AtomicU64 = AtomicU64::new(1);

/// A synchronous token is deliberately not Send. Use with_shell across await.
#[must_use]
pub struct Token(u64, PhantomData<Rc<()>>);
impl Drop for Token {
    fn drop(&mut self) {
        let _ = SHELL_STACK.try_with(|stack| stack.borrow_mut().retain(|(id, _)| *id != self.0));
    }
}
pub fn get_shell() -> Option<SharedShell> {
    SHELL_STACK
        .with_borrow(|stack| stack.last().map(|(_, s)| s.clone()))
        .or_else(|| TASK_SHELL.try_with(Arc::clone).ok())
}
pub fn bind_shell(shell: SharedShell) -> Token {
    let id = SEQUENCE.fetch_add(1, Ordering::Relaxed);
    SHELL_STACK.with_borrow_mut(|stack| stack.push((id, shell)));
    Token(id, PhantomData)
}
pub fn reset_shell(token: Token) {
    drop(token)
}
pub async fn with_shell<T>(shell: SharedShell, operation: impl Future<Output = T>) -> T {
    TASK_SHELL.scope(shell, operation).await
}
pub fn print_static(renderable: Lines) {
    if let Some(shell) = get_shell() {
        (shell.print_static)(renderable)
    } else {
        let width = crossterm::terminal::size().map_or(80, |s| s.0);
        println!(
            "{}",
            RichBridge::default().to_ansi(&Renderable::Styled(Text::from(renderable)), width)
        );
    }
}
pub fn ensure_static_blank() {
    if let Some(shell) = get_shell() {
        (shell.ensure_static_blank)()
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn nested_bindings_restore_the_owning_task() {
        let make = || {
            Arc::new(ShellHandle {
                print_static: Arc::new(|_| {}),
                ensure_static_blank: Arc::new(|| {}),
            })
        };
        let a = make();
        let b = make();
        with_shell(a.clone(), async {
            let token = bind_shell(b.clone());
            assert!(Arc::ptr_eq(&get_shell().unwrap(), &b));
            reset_shell(token);
            tokio::task::yield_now().await;
            assert!(Arc::ptr_eq(&get_shell().unwrap(), &a));
            assert!(tokio::spawn(async { get_shell().is_none() }).await.unwrap());
        })
        .await;
        assert!(get_shell().is_none());
    }
}
