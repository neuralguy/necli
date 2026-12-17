//! Session usage is accumulated in typed rows. Only the persistence boundary
//! needs the original JSON representation and its stable key order.
use crate::core::{
    models::{
        agent::TokenUsage,
        primitives::JsonMap,
        usage::{input_cost_with_cache, try_cache_cost_params, CacheCostParams},
    },
    ports::pricing::PricingCatalog,
};
use indexmap::IndexMap;
use serde_json::{json, Value};
use std::sync::Arc;

pub type UsageRow = (String, i64, i64, Option<JsonMap>);

/// Only local session records contain these rates. They are an estimate at
/// the time of the request, not a payment or a field from the provider.
pub(crate) const PRICE_QUOTE: &str = "price_quote";
/// A second text block derived from a provider response that was already
/// recorded. It remains in history, but is not another model request.
pub(crate) const DERIVED_REPLY_USAGE: &str = "derived_reply";

pub(crate) fn derived_reply(usage: Option<&JsonMap>) -> bool {
    usage.and_then(|usage| usage.get(DERIVED_REPLY_USAGE)) == Some(&Value::Bool(true))
}

#[derive(serde::Serialize, serde::Deserialize)]
pub(crate) struct RequestPriceQuote {
    pub provider_id: String,
    pub model_id: String,
    pub rates: Option<(f64, f64)>,
}

pub(crate) fn valid_rates(rates: (f64, f64)) -> Option<(f64, f64)> {
    [rates.0, rates.1]
        .into_iter()
        .all(|rate| rate.is_finite() && rate >= 0.0)
        .then_some(rates)
}

/// Absent means legacy data; an explicitly missing/invalid quote must not
/// be repriced using a display name or a different provider's current rate.
pub(crate) fn read_price_quote(usage: Option<&JsonMap>) -> Option<Option<(f64, f64)>> {
    let quote = usage?.get(PRICE_QUOTE)?;
    Some(
        serde_json::from_value::<RequestPriceQuote>(quote.clone())
            .ok()
            .and_then(|quote| quote.rates)
            .and_then(valid_rates),
    )
}

#[derive(Default)]
struct ModelCharges {
    legacy_prices: Option<Option<(f64, f64)>>,
    unpriced: bool,
    tokens: TokenUsage,
    input_cost: f64,
    output_cost: f64,
    cache_read_billed_tokens: f64,
}

impl ModelCharges {
    fn record(
        &mut self,
        input: i64,
        output: i64,
        params: CacheCostParams,
        prices: Option<(f64, f64)>,
    ) -> Result<(), &'static str> {
        let cached = params.cache_read_tokens.clamp(0, input.max(0));
        self.tokens = self
            .tokens
            .checked_add(&TokenUsage {
                input_tokens: input,
                output_tokens: output,
                cache_read_tokens: cached,
            })
            .ok_or("session token count exceeds supported range")?;
        self.cache_read_billed_tokens += cached as f64 * params.cache_read_factor;
        if let Some((price_in, price_out)) = prices {
            self.input_cost += input_cost_with_cache(input, price_in, params);
            self.output_cost += output as f64 * price_out / 1_000_000.0;
        } else {
            self.unpriced |= input != 0 || output != 0;
        }
        Ok(())
    }

    fn finish(self) -> Result<Value, String> {
        let total_cost = self.input_cost + self.output_cost;
        if !self.cache_read_billed_tokens.is_finite() || !total_cost.is_finite() {
            return Err("session cost exceeds supported range".into());
        }
        let mut row = json!({
            "input_tokens": self.tokens.input_tokens,
            "output_tokens": self.tokens.output_tokens,
            "input_cost": self.input_cost,
            "output_cost": self.output_cost,
            "cache_read_tokens": self.tokens.cache_read_tokens,
            "cache_read_billed_tokens": self.cache_read_billed_tokens,
            "total_cost": total_cost,
        });
        if self.unpriced {
            row["cost_known"] = false.into();
        }
        Ok(row)
    }
}

#[derive(Clone)]
pub struct UsageAccounting {
    pub pricing: Arc<dyn PricingCatalog>,
}

impl UsageAccounting {
    pub fn new(pricing: Arc<dyn PricingCatalog>) -> Self {
        Self { pricing }
    }

    /// Compatibility entry for already normalized rows. Session persistence
    /// uses the fallible path so invalid totals never become cached summaries.
    pub fn compute(&self, usages: impl IntoIterator<Item = UsageRow>) -> JsonMap {
        self.try_compute(usages).unwrap_or_else(|error| {
            log::warn!("Cannot compute model usage: {error}");
            JsonMap::new()
        })
    }

    pub(crate) fn try_compute(
        &self,
        usages: impl IntoIterator<Item = UsageRow>,
    ) -> Result<JsonMap, String> {
        let mut charges = IndexMap::new();
        for (mut model, input, output, usage) in usages {
            if model.is_empty() {
                model = "unknown".into();
            }
            let row = charges
                .entry(model.clone())
                .or_insert_with(ModelCharges::default);
            let prices = read_price_quote(usage.as_ref()).unwrap_or_else(|| {
                *row.legacy_prices
                    .get_or_insert_with(|| self.pricing.known_pricing(&model).and_then(valid_rates))
            });
            row.record(
                input,
                output,
                try_cache_cost_params(usage.as_ref())?,
                prices,
            )?;
        }
        charges
            .into_iter()
            .map(|(model, row)| Ok((model, row.finish()?)))
            .collect()
    }

    pub fn subagent_cost(&self, usage: &JsonMap) -> f64 {
        self.try_subagent_cost(usage).unwrap_or_else(|error| {
            log::warn!("Cannot compute subagent usage: {error}");
            0.0
        })
    }

    pub(crate) fn try_subagent_cost(&self, usage: &JsonMap) -> Result<f64, String> {
        let mut total = 0.0;
        for (model, value) in usage {
            let tokens =
                TokenUsage::try_from(value.as_object().ok_or("invalid subagent usage row")?)?;
            let (price_in, price_out) = self.pricing.get_pricing(model);
            total += input_cost_with_cache(
                tokens.input_tokens,
                price_in,
                CacheCostParams {
                    cache_read_tokens: tokens.cache_read_tokens,
                    ..Default::default()
                },
            );
            total += tokens.output_tokens as f64 * price_out / 1_000_000.0;
        }
        if !total.is_finite() {
            return Err("subagent cost exceeds supported range".into());
        }
        Ok(total)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct SnapshotOnly;
    impl PricingCatalog for SnapshotOnly {
        fn get_pricing(&self, _: &str) -> (f64, f64) {
            (100.0, 100.0)
        }
    }

    fn quote(rates: Option<(f64, f64)>) -> JsonMap {
        let quote = RequestPriceQuote {
            provider_id: "synthetic-oauth".into(),
            model_id: "gpt-6.3-astra".into(),
            rates,
        };
        json!({"cache_read":80000,"cache_read_factor":0.1, (PRICE_QUOTE):quote})
            .as_object()
            .unwrap()
            .clone()
    }

    #[test]
    fn estimate_uses_the_completed_requests_stored_rates_not_the_current_model_label() {
        let accounting = UsageAccounting::new(Arc::new(SnapshotOnly));
        let costs = accounting
            .try_compute([
                (
                    "Router display".into(),
                    100_000,
                    10_000,
                    Some(quote(Some((8.0, 40.0)))),
                ),
                (
                    "Router display".into(),
                    100_000,
                    10_000,
                    Some(quote(Some((2.0, 10.0)))),
                ),
            ])
            .unwrap();
        let route = &costs["Router display"];
        assert!((route["total_cost"].as_f64().unwrap() - 0.78).abs() < 1e-12);
        assert!(route.get("cost_known").is_none());
        assert_eq!(route["cache_read_tokens"], 160_000);
    }

    #[test]
    fn a_recorded_unknown_tariff_is_not_filled_by_a_later_provider() {
        let accounting = UsageAccounting::new(Arc::new(SnapshotOnly));
        let costs = accounting
            .try_compute([(
                "Current model label".into(),
                100_000,
                10_000,
                Some(quote(None)),
            )])
            .unwrap();
        let model = &costs["Current model label"];
        assert_eq!(model["total_cost"], 0.0);
        assert_eq!(model["cost_known"], false);
        assert_eq!(model["input_tokens"], 100_000);
    }
}
