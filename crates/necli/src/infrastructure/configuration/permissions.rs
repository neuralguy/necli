use super::super::persistence::settings_store;
use crate::core::{
    models::primitives::JsonMap,
    ports::frontend_settings::{PermissionDecisionValue, PermissionScope, PermissionSettings},
};
use parking_lot::Mutex;
use serde_json::{json, Value};

#[derive(Default)]
struct Temporary {
    session: JsonMap,
    process: JsonMap,
}

#[derive(Default)]
pub struct PermissionSettingsAdapter {
    grants: Mutex<Temporary>,
}

fn set_or_clear(store: &mut JsonMap, tool: &str, decision: &str) {
    if decision == "ask" {
        store.shift_remove(tool);
    } else {
        store.insert(tool.into(), json!(decision));
    }
}
fn clear(store: &mut JsonMap, tool: &str) {
    if tool == "*" {
        store.clear();
    } else {
        store.shift_remove(tool);
    }
}

impl PermissionSettingsAdapter {
    pub fn new() -> Self {
        Self::default()
    }
    fn lookup(&self, tool: &str) -> Option<(PermissionDecisionValue, PermissionScope)> {
        let grants = self.grants.lock();
        let forever = settings_store::get("tool_permissions", json!({}));
        let empty = JsonMap::new();
        for (scope, store) in [
            ("session", &grants.session),
            ("process", &grants.process),
            ("forever", forever.as_object().unwrap_or(&empty)),
        ] {
            for name in [tool, "*"] {
                if let Some(decision @ ("ask" | "allow" | "deny")) =
                    store.get(name).and_then(Value::as_str)
                {
                    return Some((decision.into(), scope.into()));
                }
            }
        }
        None
    }
}
impl PermissionSettings for PermissionSettingsAdapter {
    fn get_decision(&self, tool: &str) -> PermissionDecisionValue {
        self.lookup(tool)
            .map(|p| p.0)
            .unwrap_or_else(|| "ask".into())
    }
    fn get_scope(&self, tool: &str) -> Option<PermissionScope> {
        self.lookup(tool).map(|p| p.1)
    }
    fn set_decision(&self, tool: &str, decision: &str, scope: &str) -> Result<(), String> {
        if !matches!(decision, "allow" | "deny" | "ask") {
            return Err("Invalid permission decision".into());
        }
        let mut grants = self.grants.lock();
        match scope {
            "session" => set_or_clear(&mut grants.session, tool, decision),
            "process" => {
                if decision != "ask" {
                    clear(&mut grants.session, tool);
                }
                set_or_clear(&mut grants.process, tool, decision);
            }
            "forever" => {
                // Commit first: a failed profile write must not erase a
                // temporary denial or expose a broader inherited grant.
                settings_store::edit_object("tool_permissions", |forever| {
                    set_or_clear(forever, tool, decision);
                    Ok(())
                })
                .map_err(|e| e.to_string())?;
                if decision != "ask" {
                    clear(&mut grants.session, tool);
                    clear(&mut grants.process, tool);
                }
            }
            _ => return Err("Invalid permission scope".into()),
        }
        Ok(())
    }

    fn reset_tool(&self, tool: &str) -> Result<(), String> {
        let reset = |store: &mut JsonMap| {
            if tool != "*" && store.contains_key("*") {
                store.insert(tool.into(), json!("ask"));
            } else {
                store.shift_remove(tool);
            }
        };
        let mut grants = self.grants.lock();
        settings_store::edit_object("tool_permissions", |forever| {
            reset(forever);
            Ok(())
        })
        .map_err(|e| e.to_string())?;
        reset(&mut grants.session);
        reset(&mut grants.process);
        Ok(())
    }
    fn reset_session(&self) -> Result<(), String> {
        self.grants.lock().session.clear();
        Ok(())
    }
    fn reset_all(&self) -> Result<(), String> {
        let mut grants = self.grants.lock();
        settings_store::commit_values(JsonMap::from_iter([("tool_permissions".into(), json!({}))]))
            .map_err(|e| e.to_string())?;
        *grants = Temporary::default();
        Ok(())
    }
}
