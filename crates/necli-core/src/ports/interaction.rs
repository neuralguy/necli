use crate::models::interaction::PollAnswer;
use crate::models::interaction::PollRequest;
use std::future::Future;
use std::path::PathBuf;
use std::pin::Pin;

/// Defines asynchronous user interaction
pub trait UserInteractionPort: Send + Sync {
    /// Collects answers to a poll request
    fn poll(
        &self,
        request: PollRequest,
    ) -> Pin<Box<dyn Future<Output = Result<Vec<PollAnswer>, String>> + Send + '_>>;
}

/// Deliver local files through the active frontend
pub trait FileDeliveryPort: Send + Sync {
    /// Report whether the frontend can deliver files now
    fn can_send_files(&self) -> bool;
    /// Deliver files with optional rich context and return confirmed message IDs in order
    /// Defaults: rich_text=''
    fn send_files<'a>(
        &'a self,
        paths: Vec<PathBuf>,
        as_photo: bool,
        rich_text: &'a str,
    ) -> Pin<Box<dyn Future<Output = Result<Vec<i64>, String>> + Send + 'a>>;
}
