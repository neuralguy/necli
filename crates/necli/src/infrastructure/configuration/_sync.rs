use parking_lot::ReentrantMutex;
use serde_json::Value;

/// Rust equivalent of the synchronized decorator: capture arguments in the closure.
pub fn synchronized<T>(lock: &ReentrantMutex<()>, func: impl FnOnce() -> T) -> T {
    let _guard = lock.lock();
    func()
}

pub fn set_enabled(items: &mut [Value], item_id: &str, enabled: bool) -> bool {
    for item in items {
        if item.get("id").and_then(Value::as_str) == Some(item_id) {
            item["enabled"] = Value::Bool(enabled);
            return true;
        }
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn update_first_match_under_recursive_lock() {
        let lock = ReentrantMutex::new(());
        let mut items = [serde_json::json!({"id":"a"}), serde_json::json!({"id":"a"})];
        assert!(synchronized(&lock, || synchronized(&lock, || set_enabled(
            &mut items, "a", true
        ))));
        assert_eq!(items[0]["enabled"], true);
        assert!(items[1].get("enabled").is_none());
        assert!(!set_enabled(&mut items, "b", true));
    }
}
