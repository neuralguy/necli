use super::*;
use futures::future::BoxFuture;
use necli_presentation::commands::{
    definitions::contracts::{CardDetails, CommandUi, MenuItem, TextValidator},
    menus::themes::ThemeSelector,
    models::ModelSelector,
};
use std::{collections::BTreeSet, path::PathBuf};

fn rows(items: &[MenuItem]) -> Vec<Value> {
    items
        .iter()
        .map(|item| {
            let separator = item.is_separator();
            json!({
                "label": item.label,
                "hint": item.hint,
                "value": if separator { "" } else { item.value.as_str() },
                "separator": separator
            })
        })
        .collect()
}

fn model_rows(selector: &ModelSelector) -> Vec<Value> {
    let mut items = rows(&selector.items());
    for (row, &index) in items.iter_mut().zip(&selector.order) {
        if let Some(([input, output, context, _], pinned)) = selector.catalog_entry(index) {
            row["model"] =
                json!({"input":input, "output":output, "context":context, "pinned":pinned});
        }
    }
    items
}

impl Dialogue {
    async fn input(
        &self,
        label: String,
        mut initial: String,
        validator: Option<TextValidator>,
        password: bool,
        multiline: bool,
    ) -> Option<String> {
        let mut error = None::<String>;
        loop {
            let data = json!({
                "label": label,
                "initial": initial,
                "password": password,
                "multiline": multiline,
                "error": error
            });
            let answer = self.ask("input", data).await.ok()?;
            let Value::String(value) = answer else {
                return None;
            };
            error = validator.as_ref().and_then(|check| check(&value));
            if error.is_none() {
                return Some(value);
            }
            if !password {
                initial = value;
            }
        }
    }
    async fn choice(
        &self,
        mut data: Value,
        items: Vec<MenuItem>,
        checkable: usize,
        checked: BTreeSet<usize>,
        details: CardDetails,
    ) -> (Option<usize>, BTreeSet<usize>) {
        data["items"] = json!(rows(&items));
        data["checkable"] = checkable.into();
        data["checked"] = json!(checked);
        data["status"] = details.status.into();
        data["facts"] = json!(details.facts);
        *self.menu_items.lock() = items;
        let answer = self.ask("choice", data).await;
        let items = std::mem::take(&mut *self.menu_items.lock());
        let Ok(answer) = answer else {
            return (None, checked);
        };
        let index = answer["index"]
            .as_u64()
            .and_then(|n| usize::try_from(n).ok())
            .filter(|&i| items.get(i).is_some_and(|item| !item.is_separator()));
        if index.is_none() {
            return (None, checked);
        }
        let marked = answer["checked"]
            .as_array()
            .map(|a| {
                a.iter()
                    .filter_map(Value::as_u64)
                    .map(|i| i as usize)
                    .filter(|&i| {
                        i < checkable && items.get(i).is_some_and(|item| !item.is_separator())
                    })
                    .collect()
            })
            .unwrap_or(checked);
        (index, marked)
    }
}

impl CommandUi for Dialogue {
    fn on_language_change(&self, language: &str) -> Result<()> {
        self.send(json!({"kind":"language", "language":language}))
    }
    fn notice(&self, text: String) {
        if self.send(json!({"kind":"notice","text":text})).is_err() {
            self.stop()
        }
    }
    fn dynamic_line(&self, key: &str, text: Option<String>) {
        if self
            .send(json!({"kind":"status","key":key,"text":text}))
            .is_err()
        {
            self.stop()
        }
    }
    fn choose(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        search: bool,
    ) -> BoxFuture<'_, Option<usize>> {
        Box::pin(async move {
            self.choice(
                json!({"title":title,"subtitle":subtitle,"selected":selected,"search":search}),
                items,
                0,
                Default::default(),
                Default::default(),
            )
            .await
            .0
        })
    }
    fn choose_models(&self, mut selector: ModelSelector) -> BoxFuture<'_, Option<usize>> {
        Box::pin(async move {
            let mut query = String::new();
            let mut error = None::<String>;
            loop {
                let data = json!({
                    "title": selector.title(), "items": model_rows(&selector),
                    "selected": selector.selected, "search": true, "filter": query,
                    "checked": [], "checkable": 0, "facts": [], "status": error
                });
                let pending = self.ask("choice", data);
                tokio::pin!(pending);
                let answer = loop {
                    tokio::select! {
                        answer = &mut pending => break answer.ok()?,
                        _ = tokio::time::sleep(std::time::Duration::from_secs(1)), if selector.options.live_group_labels.is_some() => {
                            if selector.refresh_groups() {
                                self.send(json!({"kind":"replace", "items":model_rows(&selector), "remap":[]})).ok()?;
                            }
                        }
                    }
                };
                let position = usize::try_from(answer["index"].as_u64()?).ok()?;
                let index = selector.original(position)?;
                if answer["pin"] != true {
                    return Some(index);
                }
                selector.selected = position;
                query = answer["filter"].as_str().unwrap_or_default().into();
                error = selector.toggle_pin().err();
            }
        })
    }
    fn choose_theme(&self, selector: ThemeSelector) -> BoxFuture<'_, Option<(String, String)>> {
        let choices = selector.choices();
        let current = selector.choice_at(selector.selected);
        let selected = choices
            .iter()
            .position(|v| Some(v) == current.as_ref())
            .unwrap_or_default();
        let items = choices
            .iter()
            .map(|(name, variant)| MenuItem {
                label: name.clone(),
                value: variant.clone(),
                ..Default::default()
            })
            .collect();
        let choice = self.choose(selector.title, String::new(), items, selected, true);
        Box::pin(async move { choice.await.and_then(|i| choices.into_iter().nth(i)) })
    }
    fn detailed_card(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        details: CardDetails,
    ) -> BoxFuture<'_, Option<usize>> {
        Box::pin(async move {
            self.choice(
                json!({"title":title,"subtitle":subtitle,"selected":selected}),
                items,
                0,
                Default::default(),
                details,
            )
            .await
            .0
        })
    }
    fn choose_marked(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        checkable: usize,
        checked: BTreeSet<usize>,
    ) -> BoxFuture<'_, (Option<usize>, BTreeSet<usize>)> {
        self.choose_detailed_marked(
            title,
            subtitle,
            items,
            selected,
            checkable,
            checked,
            Default::default(),
        )
    }
    fn choose_detailed_marked(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        selected: usize,
        checkable: usize,
        checked: BTreeSet<usize>,
        details: CardDetails,
    ) -> BoxFuture<'_, (Option<usize>, BTreeSet<usize>)> {
        Box::pin(self.choice(
            json!({"title":title,"subtitle":subtitle,"selected":selected}),
            items,
            checkable,
            checked,
            details,
        ))
    }
    fn ask_text(
        &self,
        label: String,
        validator: Option<TextValidator>,
    ) -> BoxFuture<'_, Option<String>> {
        self.ask_text_default(label, String::new(), validator)
    }
    fn ask_text_default(
        &self,
        label: String,
        initial: String,
        validator: Option<TextValidator>,
    ) -> BoxFuture<'_, Option<String>> {
        Box::pin(self.input(label, initial, validator, false, false))
    }
    fn ask_secret(&self, label: String) -> BoxFuture<'_, Option<String>> {
        Box::pin(self.input(label, String::new(), None, true, false))
    }
    fn open_editor(&self, path: PathBuf) -> BoxFuture<'_, Result<()>> {
        Box::pin(async move {
            let path = path.canonicalize().map_err(error)?;
            if !path.starts_with(BASE_DIR.canonicalize().map_err(error)?) {
                return Err(self
                    .lang
                    .tr("Файл вне профиля", "File is outside the profile")
                    .into());
            }
            let old = std::fs::read_to_string(&path).map_err(error)?;
            if let Some(text) = self
                .input(path.display().to_string(), old.clone(), None, false, true)
                .await
            {
                if std::fs::read_to_string(&path).map_err(error)? != old {
                    return Err(self
                        .lang
                        .tr(
                            "Файл уже изменён на диске",
                            "File has already changed on disk",
                        )
                        .into());
                }
                if text != old {
                    std::fs::write(path, text).map_err(error)?;
                }
            }
            Ok(())
        })
    }
    fn clipboard(&self, text: &str) -> Option<String> {
        necli_presentation::clipboard_copy::copy_to_clipboard(text)
    }
    fn help(&self, _: &localization::Localization<'_>) -> BoxFuture<'_, Result<()>> {
        Box::pin(async { Ok(()) })
    }
    fn replace_choices(&self, items: Vec<MenuItem>) {
        self.replace_catalog(String::new(), String::new(), items, vec![])
    }
    fn replace_catalog(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        remap: Vec<Option<usize>>,
    ) {
        let update = json!({
            "kind": "replace",
            "title": title,
            "subtitle": subtitle,
            "items": rows(&items),
            "remap": remap
        });
        *self.menu_items.lock() = items;
        if self.send(update).is_err() {
            self.stop();
        }
    }
}



#[tauri::command]
pub async fn profile_action(
    engine: Service<'_>,
    project: Workspace<'_>,
    action: String,
    session: Option<String>,
    provider: String,
    model: String,
    output: Channel<Value>,
) -> Result<Value> {
    project.require_trust()?;
    let _idle = engine.gate.try_lock().map_err(|_| {
        engine
            .lang()
            .tr("Дождитесь завершения хода", "Wait for the turn to finish")
    })?;
    let dialogue = engine.dialogue(output);
    let live = engine
        .interactive(
            &project,
            session.as_deref(),
            &provider,
            &model,
            Some(dialogue.clone()),
            false,
        )
        .await?;
    *engine.active.lock() = Some(Active {
        runtime: live.services.runtime.clone(),
        dialogue: dialogue.clone(),
    });
    let result = tokio::select! {
        result = live.dispatch(&engine.composition, dialogue.clone(), &action) => result,
        _ = dialogue.wake.notified() => Err(dialogue.lang.tr("Действие остановлено","Action stopped").into()),
    };
    engine.active.lock().take();
    dialogue.stop();
    result
}
