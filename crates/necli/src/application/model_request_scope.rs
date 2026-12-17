use futures::{
    future::{BoxFuture, Shared},
    FutureExt,
};
use parking_lot::Mutex;
use std::{
    any::Any,
    future::Future,
    panic::AssertUnwindSafe,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
};
use tokio::runtime::Handle;

type Cleanup = Box<dyn FnOnce() -> BoxFuture<'static, Result<(), String>> + Send>;
type Close = Shared<BoxFuture<'static, Result<(), String>>>;

struct Entry {
    key: Box<dyn Any + Send>,
    resource: Arc<dyn Any + Send + Sync>,
    cleanup: Cleanup,
}

enum Resources {
    Open(Vec<Entry>),
    Closed(Option<Close>),
}

async fn close_resources(entries: Vec<Entry>) -> Result<(), String> {
    let mut result = Ok(());
    for entry in entries.into_iter().rev() {
        // A broken transport should not prevent the remaining leases from
        // releasing. Keep the existing last-error semantics.
        match AssertUnwindSafe(async move { (entry.cleanup)().await })
            .catch_unwind()
            .await
        {
            Ok(Ok(())) => {}
            Ok(Err(error)) => result = Err(error),
            Err(_) => result = Err("Model transport cleanup panicked".into()),
        }
    }
    result
}

/// Own lazily acquired transport resources on one asynchronous runtime.
pub struct ModelRequestScope {
    runtime: Handle,
    pub min_network_timeout: i64,
    pub closed: AtomicBool,
    resources: Mutex<Resources>,
}
impl ModelRequestScope {
    pub fn new(min_network_timeout: i64) -> Self {
        Self {
            runtime: Handle::current(),
            min_network_timeout,
            closed: AtomicBool::new(false),
            resources: Mutex::new(Resources::Open(Vec::new())),
        }
    }

    pub fn acquire<K, R, C, F>(
        &self,
        key: K,
        create: impl FnOnce() -> R,
        close: C,
    ) -> Result<Arc<R>, String>
    where
        K: Any + Send + Eq,
        R: Any + Send + Sync,
        C: FnOnce(Arc<R>) -> F + Send + 'static,
        F: Future<Output = Result<(), String>> + Send + 'static,
    {
        let mut state = self.resources.lock();
        let Resources::Open(resources) = &mut *state else {
            return Err("Model request scope closed".into());
        };
        if self.closed.load(Ordering::Acquire) {
            return Err("Model request scope closed".into());
        }
        if let Some(entry) = resources
            .iter()
            .find(|entry| entry.key.downcast_ref::<K>() == Some(&key))
        {
            return entry
                .resource
                .clone()
                .downcast::<R>()
                .map_err(|_| "Resource key reused with a different type".into());
        }
        let resource = Arc::new(create());
        let target = resource.clone();
        resources.push(Entry {
            key: Box::new(key),
            resource: resource.clone(),
            cleanup: Box::new(move || Box::pin(close(target))),
        });
        Ok(resource)
    }

    fn begin_close(&self) -> Option<Close> {
        let mut state = self.resources.lock();
        let entries = match &mut *state {
            Resources::Closed(closing) => return closing.clone(),
            Resources::Open(entries) => std::mem::take(entries),
        };
        self.closed.store(true, Ordering::Release);
        // The runtime owns the drain even when *all* waiters are dropped.
        // Empty scopes, common for local operations, need no task at all.
        let closing = (!entries.is_empty()).then(|| {
            let task = self.runtime.spawn(close_resources(entries));
            async move { task.await.map_err(|e| e.to_string())? }
                .boxed()
                .shared()
        });
        *state = Resources::Closed(closing.clone());
        closing
    }

    pub async fn aclose(&self) -> Result<(), String> {
        match self.begin_close() {
            Some(closing) => closing.await,
            None => Ok(()),
        }
    }
}

impl Drop for ModelRequestScope {
    fn drop(&mut self) {
        if matches!(self.resources.get_mut(), Resources::Open(_)) {
            drop(self.begin_close());
        }
    }
}

tokio::task_local! { static CURRENT_SCOPE: Arc<ModelRequestScope>; }

/// This private observation is scoped to one consumer's request, including
/// the winning router route. It does not modify provider/model events.
pub(crate) type CompletedModel = Arc<Mutex<Option<(String, String)>>>;
tokio::task_local! { static COMPLETED_MODEL: CompletedModel; }

pub(crate) async fn capture_completed_model<T>(
    target: CompletedModel,
    request: impl Future<Output = T>,
) -> T {
    COMPLETED_MODEL.scope(target, request).await
}

pub(crate) fn record_completed_model(identity: impl FnOnce() -> (String, String)) {
    let _ = COMPLETED_MODEL.try_with(|target| {
        let (provider, model) = identity();
        if !provider.is_empty() && !model.is_empty() {
            *target.lock() = Some((provider, model));
        }
    });
}
pub fn current_model_request_scope() -> Option<Arc<ModelRequestScope>> {
    let scope = CURRENT_SCOPE.try_with(Arc::clone).ok()?;
    (!scope.closed.load(Ordering::Acquire)
        && scope.runtime.id() == Handle::try_current().ok()?.id())
    .then_some(scope)
}
pub fn network_timeout(seconds: f64) -> f64 {
    match current_model_request_scope() {
        Some(scope) if seconds < scope.min_network_timeout as f64 => {
            scope.min_network_timeout as f64
        }
        _ => seconds,
    }
}

struct CloseOnDrop(Option<Arc<ModelRequestScope>>);
impl Drop for CloseOnDrop {
    fn drop(&mut self) {
        if let Some(scope) = self.0.take() {
            drop(scope.begin_close());
        }
    }
}

pub async fn model_request_scope<T>(
    min_network_timeout: i64,
    operation: impl Future<Output = Result<T, String>>,
) -> Result<T, String> {
    let scope = Arc::new(ModelRequestScope::new(min_network_timeout));
    let mut guard = CloseOnDrop(Some(scope.clone()));
    let output = CURRENT_SCOPE.scope(scope.clone(), operation).await;
    guard.0.take();
    scope.aclose().await?;
    output
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn completed_model_observation_follows_the_individual_request() {
        let first = Arc::new(Mutex::new(None));
        let second = Arc::new(Mutex::new(None));
        tokio::join!(
            capture_completed_model(first.clone(), async {
                tokio::task::yield_now().await;
                record_completed_model(|| ("oauth_a".into(), "model_a".into()));
            }),
            capture_completed_model(second.clone(), async {
                record_completed_model(|| ("oauth_b".into(), "model_b".into()));
                tokio::task::yield_now().await;
            }),
        );
        record_completed_model(|| panic!("there is no observing request in scope"));
        assert_eq!(*first.lock(), Some(("oauth_a".into(), "model_a".into())));
        assert_eq!(*second.lock(), Some(("oauth_b".into(), "model_b".into())));
    }

    #[tokio::test]
    async fn reuses_each_resource_and_closes_in_reverse_order() {
        let log = Arc::new(Mutex::new(Vec::new()));
        model_request_scope(180, async {
            assert_eq!(network_timeout(30.), 180.);
            let scope = current_model_request_scope().unwrap();
            for n in [1, 2, 1] {
                let log = log.clone();
                assert_eq!(
                    *scope.acquire(
                        n,
                        || n,
                        move |v| async move {
                            log.lock().push(*v);
                            Ok(())
                        }
                    )?,
                    n
                );
            }
            model_request_scope(10, async {
                assert_eq!(network_timeout(30.), 30.);
                Ok(())
            })
            .await?;
            assert_eq!(network_timeout(30.), 180.);
            Ok(())
        })
        .await
        .unwrap();
        assert_eq!(network_timeout(30.), 30.);
        assert_eq!(*log.lock(), [2, 1]);
    }
}
