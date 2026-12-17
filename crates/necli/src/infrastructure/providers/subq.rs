use super::base::{duration, normalize_proxy_url};
use crate::core::{
    model_mapper::{value_text, truthy},
    models::{decisions::*, primitives::JsonMap},
    ports::{
        decisions::{DecisionService, SUBQ_API_KEY_SETTING},
        settings::SettingsPort,
    },
};
use base64::{engine::general_purpose::STANDARD, Engine};
use futures::future::BoxFuture;
use indexmap::IndexMap;
use serde_json::{json, Value};
use std::{sync::Arc, time::Duration};

pub fn _encode_question(question: &DecisionQuestion) -> Value {
    match question {
        DecisionQuestion::YesNo(q) => {
            let mut criteria = JsonMap::new();
            if !q.yes.is_null() {
                criteria.insert("true".into(), q.yes.clone());
            }
            if !q.no.is_null() {
                criteria.insert("false".into(), q.no.clone());
            }
            let mut payload = json!({"type":"noul","instructions":q.instructions});
            if !criteria.is_empty() {
                payload["criteria"] = Value::Object(criteria);
            }
            payload
        }
        DecisionQuestion::Choice(q) => {
            json!({"type":"choice","instructions":q.instructions,"criteria":q.options})
        }
        DecisionQuestion::Score(q) => {
            json!({"type":"score","instructions":q.instructions,"criteria":q.levels})
        }
    }
}
pub fn _number(v: &Value) -> Result<f64, String> {
    v.as_f64()
        .filter(|n| n.is_finite())
        .ok_or_else(|| "Expected a finite number".into())
}
pub fn _probability(v: &Value) -> Result<f64, String> {
    let value = _number(v)?;
    if (0.0..=1.0).contains(&value) {
        Ok(value)
    } else {
        Err("Expected a probability".into())
    }
}
fn probabilities(values: &JsonMap) -> Result<IndexMap<String, f64>, String> {
    values
        .iter()
        .map(|(k, v)| Ok((k.clone(), _probability(v)?)))
        .collect()
}
pub fn _decode_answer(
    answer: &Value,
    question: &DecisionQuestion,
) -> Result<DecisionAnswer, String> {
    match (question, answer["type"].as_str()) {
        (DecisionQuestion::YesNo(_), Some("noul")) => Ok(DecisionAnswer::YesNo(YesNoAnswer {
            probability: _probability(&answer["noul"])?,
        })),
        (DecisionQuestion::Choice(q), Some("choice")) => {
            let choice = answer["choice"]
                .as_str()
                .ok_or("Unexpected choice options")?;
            let values = answer["probabilities"]
                .as_object()
                .ok_or("Unexpected choice options")?;
            if !q.options.contains_key(choice)
                || values.len() != q.options.len()
                || !q.options.keys().all(|k| values.contains_key(k))
            {
                return Err("Unexpected choice options".into());
            }
            Ok(DecisionAnswer::Choice(ChoiceAnswer {
                choice: choice.into(),
                confidence: _probability(&answer["confidence"])?,
                probabilities: probabilities(values)?,
            }))
        }
        (DecisionQuestion::Score(q), Some("score")) => {
            let score = _number(&answer["score"])?;
            let legend = answer["legend"]
                .as_object()
                .ok_or("Unexpected score levels")?;
            let values = answer["probabilities"]
                .as_object()
                .ok_or("Unexpected score levels")?;
            let count = q.levels.len();
            if legend.len() != count
                || values.len() != count
                || score < 0.
                || score > count as f64 - 1.
                || !(0..count).all(|idx| {
                    legend.contains_key(&idx.to_string()) && values.contains_key(&idx.to_string())
                })
            {
                return Err("Unexpected score levels".into());
            }
            Ok(DecisionAnswer::Score(ScoreAnswer {
                score,
                confidence: _probability(&answer["confidence"])?,
                legend: legend.clone(),
                probabilities: probabilities(values)?,
            }))
        }
        _ => Err("Answer type does not match its question".into()),
    }
}
fn invalid() -> DecisionError {
    DecisionError::new("SubQ returned an invalid decision response", None)
}
pub fn _decode_result(
    body: &Value,
    questions: &IndexMap<String, DecisionQuestion>,
) -> Result<DecisionResult, DecisionError> {
    let answers = body["answers"]
        .as_object()
        .filter(|a| a.len() == questions.len())
        .ok_or_else(invalid)?;
    let model = body["model"].as_str().ok_or_else(invalid)?.to_string();
    let input_tokens = body["usage"]["input_tokens"]
        .as_i64()
        .filter(|v| *v >= 0)
        .ok_or_else(invalid)?;
    let answers = questions
        .iter()
        .map(|(name, question)| {
            let answer = answers.get(name).ok_or_else(invalid)?;
            Ok((
                name.clone(),
                _decode_answer(answer, question).map_err(|_| invalid())?,
            ))
        })
        .collect::<Result<_, DecisionError>>()?;
    Ok(DecisionResult {
        answers,
        model,
        input_tokens,
    })
}

fn transport_error(error: reqwest::Error) -> DecisionError {
    if error.is_timeout() {
        DecisionError::new("SubQ decision request timed out", None)
    } else {
        DecisionError::new("Could not send SubQ decision request", None)
    }
}
/// Each decision service can bind its own request transport without
/// changing provider configuration, credentials, or other invocations.
#[derive(Clone)]
pub struct SubQTransportOptions {
    pub timeout: Duration,
    pub proxy: String,
}
pub struct SubQTransportResponse {
    pub status: u16,
    pub body: Vec<u8>,
}
pub type SubQTransport = Arc<
    dyn Fn(
            reqwest::Request,
            SubQTransportOptions,
        ) -> BoxFuture<'static, Result<SubQTransportResponse, reqwest::Error>>
        + Send
        + Sync,
>;
pub struct SubQDecisionService {
    settings: Arc<dyn SettingsPort>,
    transport: Option<SubQTransport>,
}
impl SubQDecisionService {
    pub fn new(settings: Arc<dyn SettingsPort>) -> Self {
        Self {
            settings,
            transport: None,
        }
    }
    pub fn with_transport(mut self, transport: SubQTransport) -> Self {
        self.transport = Some(transport);
        self
    }
    fn setting(&self, key: &str) -> String {
        let value = self.settings.get(key, "".into());
        if truthy(&value) {
            value_text(&value).trim().to_owned()
        } else {
            String::new()
        }
    }
    pub fn _api_key(&self) -> String {
        self.setting(SUBQ_API_KEY_SETTING)
    }
    pub fn payload(
        state: &DecisionState,
        questions: &IndexMap<String, DecisionQuestion>,
        images: &[DecisionImage],
    ) -> Value {
        let encoded = questions
            .iter()
            .map(|(k, v)| (k.clone(), _encode_question(v)))
            .collect::<JsonMap>();
        let mut payload = json!({"model":"subq-snap-1.3","state":state,"questions":encoded});
        if !images.is_empty() {
            payload["images"] = Value::Array(
                images
                    .iter()
                    .map(|v| json!({"mediaType":v.media_type,"base64":STANDARD.encode(&v.data)}))
                    .collect(),
            );
        }
        payload
    }
}
impl DecisionService for SubQDecisionService {
    fn is_configured(&self) -> bool {
        !self._api_key().is_empty()
    }
    fn decide(
        &self,
        state: DecisionState,
        questions: IndexMap<String, DecisionQuestion>,
        images: Vec<DecisionImage>,
    ) -> BoxFuture<'_, Result<DecisionResult, DecisionError>> {
        Box::pin(async move {
            let key = self._api_key();
            if key.is_empty() {
                return Err(
                    DecisionNotConfigured::new("SubQ API key is not configured", None).into(),
                );
            }
            if !key.bytes().all(|c| c.is_ascii_graphic()) {
                return Err(DecisionError::new(
                    "SubQ API key is not a valid bearer token",
                    None,
                ));
            }
            let payload = Self::payload(&state, &questions, &images);
            let proxy = normalize_proxy_url(&self.setting("proxy"))
                .map_err(|_| DecisionError::new("Could not send SubQ decision request", None))?;
            let options = SubQTransportOptions {
                timeout: duration(60.),
                proxy,
            };
            let mut builder = reqwest::Client::builder()
                .no_proxy()
                .timeout(options.timeout)
                .redirect(reqwest::redirect::Policy::none());
            if !options.proxy.is_empty() {
                builder = builder
                    .proxy(reqwest::Proxy::all(options.proxy.as_str()).map_err(transport_error)?);
            }
            let client = builder.build().map_err(transport_error)?;
            let request = client
                .post("https://api.subq.ai/v1/systemone")
                .bearer_auth(key)
                .json(&payload)
                .build()
                .map_err(transport_error)?;
            let check_status = |status: u16| {
                if (200..300).contains(&status) {
                    Ok(())
                } else {
                    Err(DecisionError::new(
                        format!("SubQ decision request failed (HTTP {status})"),
                        Some(i64::from(status)),
                    ))
                }
            };
            let body = if let Some(transport) = &self.transport {
                let response = transport(request, options).await.map_err(transport_error)?;
                check_status(response.status)?;
                serde_json::from_slice(&response.body)
            } else {
                let response = client.execute(request).await.map_err(transport_error)?;
                check_status(response.status().as_u16())?;
                let bytes = response.bytes().await.map_err(transport_error)?;
                serde_json::from_slice(&bytes)
            }
            .map_err(|_| invalid())?;
            _decode_result(&body, &questions)
        })
    }
}
