use super::{
    commands::{MenuResult, TelegramMenu},
    constants::{BUTTON_LABEL_LIMIT, PAGINATED_PAGE_SIZE},
    input::input_sequence,
    menu_helpers::clamp_page,
    providers::{_is_unspecified_input, provider_command},
    view_helpers::{clip, escape_html},
};
use crate::core::models::constants::DEFAULT_CONTEXT_LIMIT;
use serde_json::{json, Value};
type ModelValues = (i64, f64, f64);
pub fn _parse_model_values(
    context: &str,
    input_price: &str,
    output_price: &str,
    defaults: ModelValues,
) -> MenuResult<ModelValues> {
    let context = if _is_unspecified_input(context) {
        defaults.0
    } else {
        context.trim().parse::<i64>().map_err(|e| e.to_string())?
    };
    let price = |raw: &str, default: f64| {
        if _is_unspecified_input(raw) {
            Ok(default)
        } else {
            raw.trim()
                .replace(',', ".")
                .parse::<f64>()
                .map_err(|e| e.to_string())
        }
    };
    let input = price(input_price, defaults.1)?;
    let output = price(output_price, defaults.2)?;
    if context <= 0 || !input.is_finite() || !output.is_finite() || input < 0. || output < 0. {
        return Err("Model context must be positive and prices cannot be negative".into());
    }
    Ok((context, input, output))
}
impl TelegramMenu {
    pub async fn show_provider_models(
        &self,
        cb: Option<&Value>,
        id: &str,
        page: i64,
    ) -> MenuResult {
        let Some(provider) = self.services.providers.get_provider(id) else {
            return self.show_providers(cb, 0).await;
        };
        let pages = provider.models.len().div_ceil(PAGINATED_PAGE_SIZE).max(1);
        let page = clamp_page(page, pages);
        let mut rows = provider
            .models
            .iter()
            .enumerate()
            .skip(page * PAGINATED_PAGE_SIZE)
            .take(PAGINATED_PAGE_SIZE)
            .map(|(index, m)| {
                vec![(
                    clip(
                        &format!(
                            "🤖 {} (${:.2}/${:.2})",
                            m.display_name, m.input_price, m.output_price
                        ),
                        BUTTON_LABEL_LIMIT + 6,
                    ),
                    format!("prmsa:{id}:{index}"),
                )]
            })
            .collect::<Vec<_>>();
        let arrows = self.arrows(&format!("prms:{id}"), page, pages);
        if !arrows.is_empty() {
            rows.push(arrows)
        }
        rows.push(vec![(self.t("tgm.pmodel_add"), format!("prmadd:{id}"))]);
        rows.push(self.back(&format!("prdsel:{id}")));
        let text = format!(
            "🤖 <b>{}</b>\n<i>{} · {}</i>",
            self.tr(
                "tgm.pmodels_title",
                json!({"name":escape_html(provider.descriptor.name)})
            ),
            self.tr("tgm.page", json!({"i":page+1,"n":pages})),
            provider.models.len()
        );
        self.show(cb, &text, &rows).await
    }
    pub async fn show_provider_model_actions(
        &self,
        cb: Option<&Value>,
        id: &str,
        index: usize,
    ) -> MenuResult {
        let Some(model) = self
            .services
            .providers
            .get_provider(id)
            .and_then(|p| p.models.get(index).cloned())
        else {
            return self.show_provider_models(cb, id, 0).await;
        };
        let text = format!(
            "🤖 <b>{}</b>\n<code>{}</code>\n${:.2}/${:.2} · {}K",
            escape_html(model.display_name),
            escape_html(model.model_id),
            model.input_price,
            model.output_price,
            model.context_window / 1000
        );
        let rows = vec![
            vec![(self.t("tgm.pm_edit"), format!("prmedit:{id}:{index}"))],
            vec![(self.t("tgm.pm_remove"), format!("prmdelask:{id}:{index}"))],
            self.back(&format!("prms:{id}:{}", index / PAGINATED_PAGE_SIZE)),
        ];
        self.show(cb, &text, &rows).await
    }
    pub async fn delete_provider_model(&self, cb: &Value, id: &str, index: usize) -> MenuResult {
        if let Some(m) = self
            .services
            .providers
            .get_provider(id)
            .and_then(|p| p.models.get(index).cloned())
        {
            self.services.providers.execute(provider_command(
                id,
                "model_remove",
                json!({"model_id":m.model_id}),
            ))?;
        }
        self.show_provider_models(Some(cb), id, (index / PAGINATED_PAGE_SIZE) as i64)
            .await
    }
    async fn _correct_model_values(
        &self,
        values: &mut [String],
        defaults: ModelValues,
    ) -> MenuResult<bool> {
        for (offset, key) in ["tgm.pm_ctx_hint", "tgm.pm_in_hint", "tgm.pm_out_hint"]
            .iter()
            .enumerate()
        {
            loop {
                let mut selected = [""; 3];
                selected[offset] = &values[offset];
                if _parse_model_values(selected[0], selected[1], selected[2], defaults).is_ok() {
                    break;
                }
                let hint = format!("{}\n{}", self.t("params.invalid_number"), self.t(key));
                let Some(raw) = self.ask(&hint, Default::default()).await? else {
                    return Ok(false);
                };
                values[offset] = raw;
            }
        }
        Ok(true)
    }
    fn save_model(
        &self,
        id: &str,
        model_id: &str,
        display: &str,
        numbers: ModelValues,
    ) -> MenuResult {
        self.services.providers.execute(provider_command(id,"model_add",json!({"model_id":model_id,"display_name":display,"context_window":numbers.0,"input_price":numbers.1,"output_price":numbers.2})))?;
        Ok(())
    }
    pub async fn add_provider_model_flow(&self, cb: &Value, id: &str) -> MenuResult {
        let prompts = ["id", "name", "ctx", "in", "out"].map(|key| {
            format!(
                "<b>{}</b>\n{}",
                self.t("tgm.pmodel_add"),
                self.t(&format!("tgm.pm_{key}_hint"))
            )
        });
        let Some(mut raw) = input_sequence(&prompts, &self.bridge, &self.state, &self.l()).await?
        else {
            return self.show_provider_models(Some(cb), id, 0).await;
        };
        let defaults = (DEFAULT_CONTEXT_LIMIT, 0., 0.);
        if self._correct_model_values(&mut raw[2..], defaults).await? && !raw[0].is_empty() {
            let display = if _is_unspecified_input(&raw[1]) {
                &raw[0]
            } else {
                &raw[1]
            };
            match _parse_model_values(&raw[2], &raw[3], &raw[4], defaults) {
                Ok(values) => self.save_model(id, &raw[0], display, values)?,
                Err(_) => {
                    self.bridge
                        .say(&escape_html(self.t("params.invalid_number")))
                        .await;
                }
            }
        }
        self.show_provider_models(None, id, 0).await
    }
    pub async fn edit_provider_model_flow(&self, cb: &Value, id: &str, index: usize) -> MenuResult {
        let Some(m) = self
            .services
            .providers
            .get_provider(id)
            .and_then(|p| p.models.get(index).cloned())
        else {
            return self.show_provider_models(Some(cb), id, 0).await;
        };
        let prompts = ["name", "ctx", "in", "out"].map(|key| {
            format!(
                "✏️ <code>{}</code>\n{}",
                escape_html(&m.model_id),
                self.t(&format!("tgm.pm_{key}_hint"))
            )
        });
        let Some(mut raw) = input_sequence(&prompts, &self.bridge, &self.state, &self.l()).await?
        else {
            return self.show_provider_model_actions(Some(cb), id, index).await;
        };
        let defaults = (m.context_window, m.input_price, m.output_price);
        if self._correct_model_values(&mut raw[1..], defaults).await? {
            let display = if _is_unspecified_input(&raw[0]) {
                &m.display_name
            } else {
                &raw[0]
            };
            match _parse_model_values(&raw[1], &raw[2], &raw[3], defaults) {
                Ok(values) => self.save_model(id, &m.model_id, display, values)?,
                Err(_) => {
                    self.bridge
                        .say(&escape_html(self.t("params.invalid_number")))
                        .await;
                }
            }
        }
        self.show_provider_model_actions(None, id, index).await
    }
}
