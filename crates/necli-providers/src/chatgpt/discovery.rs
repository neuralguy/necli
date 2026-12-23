use super::super::{config::ApiConfiguration, model_catalog::get_pricing};
use crate::core::models::{
    constants::DEFAULT_CONTEXT_LIMIT, provider_definitions::ApiProviderDefinition,
};
use serde_json::{json, Value};

pub async fn discover_models(_definition: &ApiProviderDefinition) -> Vec<Value> {
    [("gpt-6-luna","GPT-6 Luna"),("gpt-6.1-terra","GPT-6.1 Terra"),("gpt-6.2-sol","GPT-6.2 Sol"),("gpt-6.3-astra","GPT-6.3 Astra")]
        .into_iter().map(|(id,display_name)|{
            let(input_price,output_price)=get_pricing(id,&[]);
            json!({"id":id,"display_name":display_name,"context_window":DEFAULT_CONTEXT_LIMIT,"input_price":input_price,"output_price":output_price})
        }).collect()
}
pub fn repair_default_model(
    definition: &ApiProviderDefinition,
    configuration: &ApiConfiguration,
    discovered: &[Value],
) -> Result<(), String> {
    let mut provider = configuration
        .list_api_configs()
        .into_iter()
        .find(|p| p["id"] == definition.id)
        .ok_or_else(|| format!("Provider '{}' not found", definition.id))?;
    if !provider["models"].as_array().is_some_and(|models| {
        models
            .iter()
            .any(|item| item["id"] == provider["default_model"])
    }) {
        provider["default_model"] = discovered
            .first()
            .and_then(|v| v.get("id"))
            .cloned()
            .ok_or("Missing discovered model")?;
        let record = provider.as_object_mut().ok_or("Invalid provider record")?;
        record.shift_remove("id");
        let provider_type = record.shift_remove("type").ok_or("Missing provider type")?;
        record.insert("provider_type".into(), provider_type);
        let name = record.shift_remove("name").unwrap_or_default();
        let url = record.shift_remove("base_url").unwrap_or_default();
        configuration.add_api_config(
            &definition.id,
            name.as_str().unwrap_or_default(),
            url.as_str().unwrap_or_default(),
            record,
        )?;
    }
    Ok(())
}
