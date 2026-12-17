pub fn build_insights_prompt(
    transcript: &str,
    metrics: &serde_json::Map<String, serde_json::Value>,
    language: &str,
) -> String {
    let language_name = if language == "ru" {
        "Russian (русский)"
    } else {
        "English"
    };
    let metrics_json = format_metrics_json(metrics);
    let mut output = String::new();
    output.push_str("You are an analyst producing a rich, in-depth Interaction Insights report about how a specific user collaborates with the AI coding agent. You are given precomputed METRICS and a TRANSCRIPT of all their sessions. Produce a thorough, evidence-grounded analysis that helps make future interactions dramatically better\n\nWRITE EVERY HUMAN-READABLE STRING IN THIS LANGUAGE: ");
    output.push_str(language_name);
    output.push_str(". Keep code snippets, tool names, file paths, and JSON keys in their original form\n\nReturn strict JSON and nothing else with exactly this shape:\n{\n  \"headline\": \"one vivid sentence characterizing the user as a collaborator\",\n  \"glance\": {\"working\": \"2-3 sentences\", \"hindering\": \"2-3 sentences\", \"quick_wins\": \"2-3 sentences\", \"ambitious\": \"2-3 sentences\"},\n  \"user_profile\": \"3-5 sentences\",\n  \"project_areas\": [{\"name\": \"area\", \"sessions\": \"~N sessions\", \"desc\": \"2-3 sentences\"}],\n  \"intents\": [{\"label\": \"Bug Fixing\", \"count\": 12}],\n  \"session_types\": [{\"label\": \"Single Task\", \"count\": 9}],\n  \"big_wins\": [{\"title\": \"short\", \"desc\": \"2-3 sentences\"}],\n  \"friction\": [{\"title\": \"short\", \"desc\": \"1-2 sentences and mitigation\", \"examples\": [\"transcript example\"]}],\n  \"satisfaction\": [{\"label\": \"Likely Satisfied\", \"count\": 30}],\n  \"features_to_try\": [{\"title\": \"feature\", \"oneliner\": \"purpose\", \"why\": \"user fit\", \"example\": \"copy-paste prompt\"}],\n  \"usage_patterns\": [{\"title\": \"short\", \"summary\": \"1 sentence\", \"detail\": \"2-3 sentences\", \"prompt\": \"copy-paste prompt\"}],\n  \"horizon\": [{\"title\": \"short\", \"possible\": \"2-3 sentences\", \"tip\": \"starting point\", \"prompt\": \"copy-paste prompt\"}],\n  \"agents_md\": [{\"text\": \"rule\", \"why\": \"transcript evidence\"}],\n  \"fun_ending\": {\"headline\": \"memorable highlight\", \"detail\": \"1-2 sentences\"}\n}\n\nGround everything in the transcript and metrics with concrete examples, numbers, and quotes. Never infer productivity, code quality, task completion, provider identity or billing from activity counts or model names. Missing data is unknown, not zero. Branches can repeat shared history. The transcript may be truncated. Label uncertain interpretations and do not invent counts when evidence is absent. Use 3-6 project areas, 3 big wins, 2-4 friction items, 2-4 features, 2-3 usage patterns, 2-3 horizon items, 3-6 AGENTS.md rules, and 3-6 rows for intents, session types, and satisfaction. Return valid JSON without markdown fences\n\nMETRICS:\n");
    output.push_str(&metrics_json);
    output.push_str("\n\n--- TRANSCRIPT ---\n");
    output.push_str(transcript);
    output.push_str("\n--- END ---");
    output
}

fn format_metrics_json(metrics: &serde_json::Map<String, serde_json::Value>) -> String {
    fn value(v: &serde_json::Value) -> String {
        match v {
            serde_json::Value::Object(o) => object(o, false),
            serde_json::Value::Array(a) => {
                format!("[{}]", a.iter().map(value).collect::<Vec<_>>().join(", "))
            }
            v => v.to_string(),
        }
    }
    fn object(o: &serde_json::Map<String, serde_json::Value>, top: bool) -> String {
        let pairs = o
            .iter()
            .filter(|(k, _)| !top || !matches!(k.as_str(), "first_ts" | "last_ts"))
            .map(|(k, v)| format!("{}: {}", serde_json::Value::String(k.clone()), value(v)))
            .collect::<Vec<_>>();
        format!("{{{}}}", pairs.join(", "))
    }
    object(metrics, true)
}
