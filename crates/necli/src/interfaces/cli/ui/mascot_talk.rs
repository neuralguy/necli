use super::mascot_phrases::{AMBIENT_PHRASES, RARE_PHRASES, REACTION_PHRASES};
use chrono::Timelike;
use rand::{Rng, RngCore, SeedableRng};
use std::{
    collections::{HashMap, VecDeque},
    sync::Arc,
};

pub struct Talker {
    clock: Arc<dyn Fn() -> f64 + Send + Sync>,
    local_hour: Arc<dyn Fn() -> u32 + Send + Sync>,
    rng: Box<dyn RngCore + Send>,
    last_used: HashMap<String, f64>,
    recent_by_pool: HashMap<String, VecDeque<&'static str>>,
    recent_phrases: VecDeque<&'static str>,
    recent_categories: VecDeque<&'static str>,
    pub first_done: bool,
}
impl Default for Talker {
    fn default() -> Self {
        Self::new(false)
    }
}
impl Talker {
    pub fn new(first_done: bool) -> Self {
        Self::with_sources(
            Arc::new(crate::infrastructure::tools::runtime::background::monotonic),
            Arc::new(|| chrono::Local::now().hour()),
            Box::new(rand::rngs::StdRng::from_os_rng()),
            first_done,
        )
    }
    pub fn with_sources(
        clock: Arc<dyn Fn() -> f64 + Send + Sync>,
        local_hour: Arc<dyn Fn() -> u32 + Send + Sync>,
        rng: Box<dyn RngCore + Send>,
        first_done: bool,
    ) -> Self {
        Self {
            clock,
            local_hour,
            rng,
            last_used: HashMap::new(),
            recent_by_pool: HashMap::new(),
            recent_phrases: VecDeque::new(),
            recent_categories: VecDeque::new(),
            first_done,
        }
    }
    pub fn pick(&mut self, event: &str, force: bool, count: Option<i64>) -> Option<String> {
        if event == "first_run" {
            if self.first_done {
                return None;
            }
            self.first_done = true;
        }
        if event != "ambient" && !REACTION_PHRASES.iter().any(|(known, _)| *known == event) {
            return None;
        }
        let now = (self.clock)();
        if !force && now - self.last_used.get(event).copied().unwrap_or(-1e9) < 90.0 {
            return None;
        }
        self.last_used.insert(event.into(), now);
        let choice = if event != "first_run" && self.rng.random::<f64>() < 0.01 {
            self.pick_variant("rare", RARE_PHRASES)
        } else {
            self.pick_event(event)
        };
        Some(count.map_or_else(|| choice.into(), |n| choice.replace("{N}", &n.to_string())))
    }
    fn pick_event(&mut self, event: &str) -> &'static str {
        let blend = match event {
            "idle_short" => 0.8,
            "idle_long" => 0.9,
            "task_done" => 0.6,
            _ => 0.0,
        };
        if event == "ambient" || (blend > 0.0 && self.rng.random::<f64>() < blend) {
            return self.pick_ambient();
        }
        let variants = REACTION_PHRASES
            .iter()
            .find(|(known, _)| *known == event)
            .expect("known phrase event")
            .1;
        self.pick_variant(event, variants)
    }
    fn pick_ambient(&mut self) -> &'static str {
        let hour = (self.local_hour)();
        let categories = AMBIENT_PHRASES
            .iter()
            .filter(|(name, _)| *name != "late_night" || !(6..23).contains(&hour))
            .collect::<Vec<_>>();
        let available = categories
            .iter()
            .copied()
            .filter(|(name, _)| !self.recent_categories.contains(name))
            .collect::<Vec<_>>();
        let pool = if available.is_empty() {
            &categories
        } else {
            &available
        };
        let (category, variants) = pool[self.rng.random_range(0..pool.len())];
        self.recent_categories.push_back(category);
        if self.recent_categories.len() > 5 {
            self.recent_categories.pop_front();
        }
        self.pick_variant(&format!("ambient:{category}"), variants)
    }
    fn pick_variant(&mut self, pool_key: &str, variants: &[&'static str]) -> &'static str {
        let recent = self.recent_by_pool.entry(pool_key.into()).or_default();
        let pool = variants
            .iter()
            .copied()
            .filter(|phrase| !recent.contains(phrase) && !self.recent_phrases.contains(phrase))
            .collect::<Vec<_>>();
        let other = if pool.is_empty() {
            variants
                .iter()
                .copied()
                .filter(|phrase| !recent.contains(phrase))
                .collect::<Vec<_>>()
        } else {
            Vec::new()
        };
        let pool = if !pool.is_empty() {
            &pool[..]
        } else if !other.is_empty() {
            &other[..]
        } else {
            variants
        };
        let choice = pool[self.rng.random_range(0..pool.len())];
        recent.push_back(choice);
        let limit = variants.len().saturating_sub(1).clamp(1, 20);
        while recent.len() > limit {
            recent.pop_front();
        }
        self.recent_phrases.push_back(choice);
        while self.recent_phrases.len() > 80 {
            self.recent_phrases.pop_front();
        }
        choice
    }
}
