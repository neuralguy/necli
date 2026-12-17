//! Context-bound terminal projection. Thread-local frames shadow the surrounding Tokio task.
use super::{projection::CliAgentProjection, stream_blocks::LatexConverter};
use parking_lot::Mutex;
use std::{cell::RefCell, future::Future, sync::Arc};
pub type SharedProjection = Arc<Mutex<CliAgentProjection>>;
tokio::task_local! { static TASK_PROJECTION:SharedProjection; }
thread_local! {static FRAME_PROJECTION:RefCell<Vec<SharedProjection>>=const{RefCell::new(Vec::new())};}
struct Guard;
impl Drop for Guard {
    fn drop(&mut self) {
        FRAME_PROJECTION.with_borrow_mut(|frames| {
            frames.pop();
        });
    }
}
pub fn use_cli_projection<T>(projection: SharedProjection, operation: impl FnOnce() -> T) -> T {
    FRAME_PROJECTION.with_borrow_mut(|frames| frames.push(projection));
    let _guard = Guard;
    operation()
}
pub async fn with_cli_projection<T>(
    projection: SharedProjection,
    operation: impl Future<Output = T>,
) -> T {
    TASK_PROJECTION.scope(projection, operation).await
}
pub fn get_cli_projection() -> Option<SharedProjection> {
    FRAME_PROJECTION
        .with_borrow(|frames| frames.last().cloned())
        .or_else(|| TASK_PROJECTION.try_with(Arc::clone).ok())
}
pub fn latex_converter_for_render() -> Option<LatexConverter> {
    get_cli_projection().and_then(|p| p.try_lock().and_then(|state| state.latex_converter.clone()))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn nested_scopes_restore_owning_projection() {
        let outer = SharedProjection::default();
        let nested = SharedProjection::default();
        with_cli_projection(outer.clone(), async {
            use_cli_projection(nested.clone(), || {
                assert!(Arc::ptr_eq(&nested, &get_cli_projection().unwrap()))
            });
            tokio::task::yield_now().await;
            assert!(Arc::ptr_eq(&outer, &get_cli_projection().unwrap()));
        })
        .await;
        assert!(get_cli_projection().is_none());
    }
}
