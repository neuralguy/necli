use crate::models::desktop::DesktopOperationError;
use crate::models::desktop::DesktopScreenshot;

/// Expose screenshot and input operations to frontend consumers
pub trait DesktopControl: Send + Sync {
    /// Capture the desktop as a PNG screenshot
    fn capture(&self) -> Result<DesktopScreenshot, DesktopOperationError>;
    /// Find the marked location in the original screenshot coordinates
    fn locate_mark(
        &self,
        original: &DesktopScreenshot,
        marked_png: &[u8],
    ) -> Result<Option<(i64, i64)>, DesktopOperationError>;
    /// Click at the specified desktop coordinates
    fn click(&self, x: i64, y: i64, button: i64) -> Result<(), DesktopOperationError>;
    /// Press the supplied key combination
    fn press_keys(&self, text: &str) -> Result<(), DesktopOperationError>;
    /// Type the supplied text
    fn type_text(&self, text: &str) -> Result<(), DesktopOperationError>;
    /// Release desktop resources
    fn close(&self) -> Result<(), DesktopOperationError>;
}
