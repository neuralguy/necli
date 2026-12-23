use crate::core::{
    models::{
        permission::PermissionRequest,
        primitives::JsonMap,
        tools::{ToolCall, ToolDescriptor, ToolResult},
    },
    ports::tools::DynamicToolSource,
};
use futures::future::BoxFuture;
use indexmap::IndexMap;
use parking_lot::RwLock;
use std::{any::Any, path::Path, sync::Arc};
/// A prepared invocation carries an immutable type-erased per-tool value,
/// e.g. a pre-approval WorkflowSource. It is never serialized into model input.
pub type Prepared = Arc<dyn Any + Send + Sync>;
pub type Prepare = Arc<dyn Fn(&ToolCall, &Path) -> Result<Prepared, String> + Send + Sync>;
pub type SyncHandler =
    Arc<dyn Fn(&ToolCall, Option<&Prepared>) -> Result<ToolResult, String> + Send + Sync>;
pub type AsyncHandler = Arc<
    dyn Fn(ToolCall, Option<Prepared>) -> BoxFuture<'static, Result<ToolResult, String>>
        + Send
        + Sync,
>;
pub type PermissionAssessor = Arc<dyn Fn(&ToolCall) -> PermissionRequest + Send + Sync>;
pub type ModeSchema = Arc<dyn Fn(&str) -> JsonMap + Send + Sync>;
#[derive(Clone)]
pub enum ToolHandler {
    Sync(SyncHandler),
    Async(AsyncHandler),
}
impl ToolHandler {
    pub fn sync(
        handler: impl Fn(&ToolCall) -> Result<ToolResult, String> + Send + Sync + 'static,
    ) -> Self {
        Self::Sync(Arc::new(move |call, _| handler(call)))
    }
    pub fn plain(handler: impl Fn(&ToolCall) -> ToolResult + Send + Sync + 'static) -> Self {
        Self::sync(move |call| Ok(handler(call)))
    }
    pub async fn invoke(
        &self,
        call: ToolCall,
        prepared: Option<Prepared>,
    ) -> Result<ToolResult, String> {
        match self {
            Self::Sync(f) => f(&call, prepared.as_ref()),
            Self::Async(f) => f(call, prepared).await,
        }
    }
}
#[derive(Clone, Debug)]
pub struct McpMetadata {
    pub server_id: String,
    pub server_description: String,
}
#[derive(Clone)]
pub struct RegisteredTool {
    pub descriptor: ToolDescriptor,
    pub handler: ToolHandler,
    pub permission_assessor: PermissionAssessor,
    pub permission_required: bool,
    pub strict_schema: bool,
    pub mode_schema: Option<ModeSchema>,
    pub available: Option<Arc<dyn Fn() -> bool + Send + Sync>>,
    pub prepare: Option<Prepare>,
    pub requires_unrestricted_filesystem: bool,
    pub mcp: Option<McpMetadata>,
}
impl RegisteredTool {
    pub fn new(
        descriptor: ToolDescriptor,
        handler: ToolHandler,
        permission_assessor: impl Fn(&ToolCall) -> PermissionRequest + Send + Sync + 'static,
    ) -> Self {
        Self {
            descriptor,
            handler,
            permission_assessor: Arc::new(permission_assessor),
            permission_required: true,
            strict_schema: true,
            mode_schema: None,
            available: None,
            prepare: None,
            requires_unrestricted_filesystem: false,
            mcp: None,
        }
    }
}
#[derive(Clone, Default)]
struct Registrations {
    // Registrations are immutable once inserted. A snapshot can outlive
    // the lock and run availability callbacks without cloning every schema.
    tools: IndexMap<String, Arc<RegisteredTool>>,
    generation: u64,
}
#[derive(Default)]
pub struct ToolRegistry {
    state: RwLock<Registrations>,
}
impl ToolRegistry {
    pub fn new() -> Self {
        Self::default()
    }
    pub fn generation(&self) -> u64 {
        self.state.read().generation
    }
    pub fn register(&self, tool: RegisteredTool) {
        let mut state = self.state.write();
        state
            .tools
            .insert(tool.descriptor.name.clone(), Arc::new(tool));
        state.generation += 1;
    }
    pub fn unregister(&self, name: &str) -> Option<RegisteredTool> {
        let mut state = self.state.write();
        let value = state.tools.shift_remove(name)?;
        state.generation += 1;
        Some(Arc::unwrap_or_clone(value))
    }
    pub fn get(&self, name: &str) -> Option<RegisteredTool> {
        self.get_shared(name).map(Arc::unwrap_or_clone)
    }
    pub(crate) fn get_shared(&self, name: &str) -> Option<Arc<RegisteredTool>> {
        self.state.read().tools.get(name).cloned()
    }
    pub fn values(&self) -> Vec<RegisteredTool> {
        self.snapshot()
            .into_iter()
            .map(Arc::unwrap_or_clone)
            .collect()
    }
    pub(crate) fn snapshot(&self) -> Vec<Arc<RegisteredTool>> {
        self.state.read().tools.values().cloned().collect()
    }
    pub fn contains(&self, name: &str) -> bool {
        self.state.read().tools.contains_key(name)
    }
    pub fn names(&self) -> Vec<String> {
        self.state.read().tools.keys().cloned().collect()
    }
    pub fn all_descriptors(&self) -> Vec<ToolDescriptor> {
        self.state
            .read()
            .tools
            .values()
            .map(|t| t.descriptor.clone())
            .collect()
    }
    pub fn copy(&self) -> Self {
        Self {
            state: RwLock::new(self.state.read().clone()),
        }
    }
}
impl IntoIterator for &ToolRegistry {
    type Item = String;
    type IntoIter = std::vec::IntoIter<String>;
    fn into_iter(self) -> Self::IntoIter {
        self.names().into_iter()
    }
}
impl DynamicToolSource<RegisteredTool> for ToolRegistry {
    fn register(&self, tool: RegisteredTool) {
        Self::register(self, tool)
    }
    fn unregister(&self, name: &str) -> Option<RegisteredTool> {
        Self::unregister(self, name)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn old_snapshots_are_stable_across_replacement_and_removal() {
        let registry = ToolRegistry::new();
        let mut entry = RegisteredTool::new(
            ToolDescriptor {
                name: "demo".into(),
                description: "before".into(),
                ..Default::default()
            },
            ToolHandler::plain(|_| ToolResult::default()),
            |_| Default::default(),
        );
        registry.register(entry.clone());
        let snapshot = registry.snapshot();
        let copy = registry.copy();
        entry.descriptor.description = "after".into();
        registry.register(entry);
        let mut removed = copy.unregister("demo").unwrap();
        removed.descriptor.description.clear();
        assert_eq!(snapshot[0].descriptor.description, "before");
        assert_eq!(
            registry.get("demo").unwrap().descriptor.description,
            "after"
        );
        assert!(copy.get("demo").is_none());
    }
}
