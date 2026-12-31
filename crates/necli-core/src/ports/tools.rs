use crate::models::agent::AgentMode;
use crate::models::tools::ToolCall;
use crate::models::tools::ToolDescriptor;
use crate::models::tools::ToolResult;
use std::future::Future;
use std::path::Path;
use std::pin::Pin;

/// Defines lookup of available tool descriptors
pub trait ToolCatalog: Send + Sync {
    /// Returns descriptors available in a mode
    fn descriptors(&self, mode: AgentMode) -> Vec<ToolDescriptor>;
    /// Return the requested descriptor or absence for an unknown tool
    fn get(&self, name: &str) -> Option<ToolDescriptor>;
    /// Return every registered descriptor without mode filtering
    fn all_descriptors(&self) -> Vec<ToolDescriptor>;
    fn requires_permission(&self, name: &str) -> bool {
        self.get(name).is_some()
    }
}

/// Defines registration and removal of externally provided tools
pub trait DynamicToolSource<RegisteredToolType>: Send + Sync {
    /// Register one external tool
    fn register(&self, tool: RegisteredToolType);
    /// Remove one external tool
    fn unregister(&self, name: &str) -> Option<RegisteredToolType>;
}

/// Defines asynchronous tool execution
pub trait ToolExecutor: Send + Sync {
    /// Executes a tool call in a working directory
    fn execute<'a>(
        &'a self,
        call: ToolCall,
        working_directory: &'a Path,
    ) -> Pin<Box<dyn Future<Output = ToolResult> + Send + 'a>>;

    /// Preserve exceptions separately from ordinary nonzero tool results.
    fn try_execute<'a>(
        &'a self,
        call: ToolCall,
        working_directory: &'a Path,
    ) -> Pin<Box<dyn Future<Output = Result<ToolResult, String>> + Send + 'a>> {
        Box::pin(async move { Ok(self.execute(call, working_directory).await) })
    }
}
