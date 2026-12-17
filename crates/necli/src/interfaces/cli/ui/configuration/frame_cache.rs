use super::legacy_read::{current_ui_settings, use_ui_settings};
use crate::core::{
    models::primitives::{JsonMap, JsonValue},
    ports::settings::SettingsPort,
};
use std::sync::{Arc, Mutex};

pub struct FrameSettings {
    pub source: Arc<dyn SettingsPort>,
    reads: Mutex<JsonMap>,
}

impl FrameSettings {
    pub fn new(source: Arc<dyn SettingsPort>) -> Self {
        Self {
            source,
            reads: Mutex::default(),
        }
    }
}

impl SettingsPort for FrameSettings {
    fn get(&self, key: &str, default: JsonValue) -> JsonValue {
        if !default.is_null() {
            return self.source.get(key, default);
        }
        let mut reads = self.reads.lock().expect("frame settings mutex poisoned");
        if let Some(value) = reads.get(key) {
            return value.clone();
        }
        let value = self.source.get(key, JsonValue::Null);
        reads.insert(key.into(), value.clone());
        value
    }
    fn set_value(&self, key: &str, value: JsonValue) -> Result<(), String> {
        self.reads
            .lock()
            .expect("frame settings mutex poisoned")
            .clear();
        self.source.set_value(key, value)
    }
    fn set_values(&self, values: JsonMap) -> Result<(), String> {
        self.reads
            .lock()
            .expect("frame settings mutex poisoned")
            .clear();
        self.source.set_values(values)
    }
}

pub fn use_ui_frame_snapshot<T>(body: impl FnOnce() -> T) -> T {
    use_ui_settings(Arc::new(FrameSettings::new(current_ui_settings())), body)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};
    #[derive(Default)]
    struct Mock(AtomicUsize, Mutex<JsonMap>);
    impl SettingsPort for Mock {
        fn get(&self, k: &str, d: JsonValue) -> JsonValue {
            self.0.fetch_add(1, Ordering::Relaxed);
            self.1.lock().unwrap().get(k).cloned().unwrap_or(d)
        }
        fn set_value(&self, k: &str, v: JsonValue) -> Result<(), String> {
            self.1.lock().unwrap().insert(k.into(), v);
            Ok(())
        }
        fn set_values(&self, v: JsonMap) -> Result<(), String> {
            self.1.lock().unwrap().extend(v);
            Ok(())
        }
    }
    #[tokio::test]
    async fn scoped_and_frame_local_with_writes_and_variable_fallbacks() {
        let source = Arc::new(Mock::default());
        let task_source = source.clone();
        let other = Arc::new(Mock::default());
        let a = super::super::legacy_read::with_ui_settings(task_source, async {
            tokio::task::yield_now().await;
            use_ui_frame_snapshot(|| {
                let settings = current_ui_settings();
                assert!(settings.get("missing", JsonValue::Null).is_null());
                assert!(settings.get("missing", JsonValue::Null).is_null());
                assert_eq!(settings.get("missing", "first".into()), "first");
                assert_eq!(settings.get("missing", "second".into()), "second");
                settings.set_value("missing", "set".into()).unwrap();
                assert_eq!(settings.get("missing", JsonValue::Null), "set");
            });
        });
        let b = super::super::legacy_read::with_ui_settings(other, async {
            tokio::task::yield_now().await;
            assert!(current_ui_settings()
                .get("missing", JsonValue::Null)
                .is_null());
        });
        tokio::join!(a, b);
        assert_eq!(source.0.load(Ordering::Relaxed), 4);
        assert!(current_ui_settings()
            .set_value("test", true.into())
            .is_err());
    }
}
