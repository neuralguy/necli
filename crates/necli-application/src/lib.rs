#![deny(unsafe_code)]

use crate as application;
use necli_core as core;

pub mod agent;
pub mod insights;
pub mod integrations;
pub mod planning;
pub mod presets;
pub mod prompts;
pub mod sessions;
pub mod skills;
pub mod tools;
pub mod workspace_context;

pub mod lines;
pub use lines::splitlines;

pub mod autoprune_policy;
pub mod diagnostics;
pub mod model_images;
pub mod permissions;
pub mod sandbox;

/// Scoped binding: bind only during a call or while polling a future, restoring
/// the previous value even on unwind or migration.
pub(crate) fn scoped<T: 'static, R>(
    key: &'static std::thread::LocalKey<std::cell::RefCell<T>>,
    value: T,
    f: impl FnOnce() -> R,
) -> R {
    struct Reset<'a, T>(&'a std::cell::RefCell<T>, Option<T>);
    impl<T> Drop for Reset<'_, T> {
        fn drop(&mut self) {
            self.0.replace(self.1.take().unwrap());
        }
    }
    key.with(|slot| {
        let _reset = Reset(slot, Some(slot.replace(value)));
        f()
    })
}

pub(crate) async fn scoped_future<T: Clone + 'static, F: std::future::Future>(
    key: &'static std::thread::LocalKey<std::cell::RefCell<T>>,
    value: T,
    future: F,
) -> F::Output {
    let mut future = std::pin::pin!(future);
    std::future::poll_fn(|cx| scoped(key, value.clone(), || future.as_mut().poll(cx))).await
}
pub mod attachment_context;
pub mod context_pruner;
pub mod conversation;
pub mod frontend;
pub mod history_mapper;
pub mod maintenance;
pub mod model_access;
pub mod model_helpers;
pub mod model_invocation;
pub mod model_request_scope;
pub mod model_routes;
pub mod providers;
pub mod telegram_pool;
