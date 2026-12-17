/// Supply current token prices for a model
pub trait PricingCatalog: Send + Sync {
    /// Return input and output prices per million tokens
    fn get_pricing(&self, model: &str) -> (f64, f64);

    /// Preserve the lossless estimate when a catalog distinguishes missing
    /// tariffs from an explicitly free model.
    fn known_pricing(&self, model: &str) -> Option<(f64, f64)> {
        Some(self.get_pricing(model))
    }

    /// Rates for one successful request, bound to its provider rather than
    /// the provider a different or later request selected.
    fn request_pricing(&self, _provider_id: &str, model: &str) -> Option<(f64, f64)> {
        self.known_pricing(model)
    }
}

/// Provide pricing and context metadata from the selected frontend's providers.
pub trait ModelStatisticsCatalog: PricingCatalog {
    /// Return the effective context window for the selected model.
    fn get_context_limit(&self, model: &str) -> i64;
}
