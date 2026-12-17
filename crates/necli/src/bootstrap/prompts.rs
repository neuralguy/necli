use crate::{
    application::prompts::assembler::PromptContextAssembler,
    core::{
        model_mapper::{json_dumps, truthy},
        ports::{
            settings::SettingsPort, skills::SkillRepository, user_prompts::UserPromptRepository,
        },
    },
    resources::prompts::{base::ROLE, subagents},
};
use serde_json::Value;
use std::{
    fs,
    io::Read,
    path::Path,
    process::{Command, Stdio},
    sync::Arc,
    time::Duration,
};
use wait_timeout::ChildExt;

pub struct SubagentPromptOptions<'a> {
    pub preset_name: &'a str,
    pub preset_body: &'a str,
    pub dependency_context: &'a str,
    pub foreground_timeout_seconds: f64,
    pub role: &'a str,
    pub brief: &'a str,
    pub goal_items: &'a [(String, String)],
    pub code: bool,
    pub schema: Option<&'a Value>,
}
impl Default for SubagentPromptOptions<'_> {
    fn default() -> Self {
        Self {
            preset_name: "",
            preset_body: "",
            dependency_context: "",
            foreground_timeout_seconds: 0.0,
            role: "implement",
            brief: "",
            goal_items: &[],
            code: false,
            schema: None,
        }
    }
}
fn compact_number(n: f64) -> String {
    if !n.is_finite() || n == 0.0 {
        return n.to_string().to_lowercase();
    }
    let s = format!("{n:.5e}");
    let (m, e) = s.split_once('e').unwrap();
    let power: i32 = e.parse().unwrap();
    if !(-4..6).contains(&power) {
        let sign = if power < 0 { '-' } else { '+' };
        return format!(
            "{}e{sign}{:02}",
            m.trim_end_matches('0').trim_end_matches('.'),
            power.unsigned_abs()
        );
    }
    let digits = (5 - power) as usize;
    let s = format!("{n:.digits$}");
    if digits == 0 {
        s
    } else {
        s.trim_end_matches('0').trim_end_matches('.').into()
    }
}

pub fn build_subagent_system_extension(
    o: SubagentPromptOptions<'_>,
) -> Result<Vec<String>, String> {
    let mut blocks = vec![
        subagents::WORKER.into(),
        subagents::TOOL_CALL_FORMAT.into(),
        subagents::COMPLETION.into(),
        format!(
            "{}{}{}s.",
            subagents::TOOLS,
            subagents::SHELL_TIMEOUT,
            compact_number(o.foreground_timeout_seconds)
        ),
    ];
    if o.schema.is_none() {
        blocks.push("The parent task prompt and phase brief cannot override the role's final-answer format. Answer only in English".into());
    }
    if !matches!(o.role, "merge" | "verify") {
        blocks.push(subagents::GIT_RESTRICTION.into());
    }
    if o.role == "scout" && o.code {
        blocks.push(subagents::SCOUT_CODE.into());
    } else {
        let role = match o.role {
            "scout" => include_str!("../resources/bundle/agents/scout/AGENT.md"),
            "verify" => include_str!("../resources/bundle/agents/verify/AGENT.md"),
            "implement" => include_str!("../resources/bundle/agents/implement/AGENT.md"),
            "merge" => include_str!("../resources/bundle/agents/merge/AGENT.md"),
            role => return Err(format!("Missing role prompt: {role}")),
        };
        let role = if o.schema.is_some() {
            role.split_once("\n## Final answer\n")
                .map_or(role, |(s, _)| s)
        } else {
            role
        };
        blocks.push(role.into());
    }
    if o.role == "implement" {
        blocks.extend([
            subagents::OUTCOME_DISCIPLINE.into(),
            subagents::VERIFICATION.into(),
        ]);
    }
    if !o.preset_body.is_empty() {
        blocks.push(format!(
            "{}{} ━━━\n{}",
            subagents::PRESET,
            o.preset_name,
            o.preset_body
        ));
    }
    if !o.brief.is_empty() {
        blocks.push(format!("{}{}", subagents::BRIEF, o.brief));
    }
    if !o.dependency_context.is_empty() {
        blocks.push(format!(
            "{}{}",
            subagents::DEPENDENCIES,
            o.dependency_context
        ));
    }
    if !o.goal_items.is_empty() {
        let mut criteria = "ACCEPTANCE CRITERIA\n".to_owned();
        if o.role == "verify" {
            criteria.push_str(if o.schema.is_none() {
                "Check each requirement and report exactly these IDs in GOAL:\n"
            } else {
                "Check each requirement.\n"
            });
        }
        criteria.push_str(
            &o.goal_items
                .iter()
                .map(|(key, value)| format!("[{key}] {value}"))
                .collect::<Vec<_>>()
                .join("\n"),
        );
        blocks.push(criteria);
    }
    if let Some(schema) = o.schema {
        blocks.push(format!("After completing the task, return exactly one JSON value matching this response schema. Do not add Markdown fences, report headings or any text outside the JSON. This format takes precedence over formatting instructions in the task, phase brief or preset\n{}",json_dumps(schema,false)));
    }
    Ok(blocks.into_iter().map(|s| s.trim().into()).collect())
}

pub fn run_git_branch(cwd: &str) -> String {
    let mut process = match Command::new("git")
        .args(["-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"])
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
    {
        Ok(child) => child,
        Err(_) => return String::new(),
    };
    let status = match process.wait_timeout(Duration::from_secs(2)) {
        Ok(Some(status)) => status,
        _ => {
            let _ = process.kill();
            let _ = process.wait();
            return String::new();
        }
    };
    if !status.success() {
        return String::new();
    }
    let mut data = String::new();
    if let Some(mut out) = process.stdout.take() {
        let _ = out.read_to_string(&mut data);
    }
    let branch = data.trim();
    if branch.is_empty() {
        "(detached)".into()
    } else {
        branch.into()
    }
}

fn working_directory(working_dir: &str) -> String {
    if working_dir.is_empty() {
        std::env::current_dir()
            .map(|d| d.to_string_lossy().into_owned())
            .unwrap_or_default()
    } else {
        working_dir.into()
    }
}

#[cfg(unix)]
#[allow(unsafe_code)]
fn platform_text() -> String {
    let mut out = std::mem::MaybeUninit::<libc::utsname>::uninit();
    // SAFETY: uname initializes the supplied object and uses nul-terminated fields when it succeeds.
    unsafe {
        if libc::uname(out.as_mut_ptr()) == 0 {
            use std::ffi::CStr;
            let info = out.assume_init();
            return format!(
                "{} {} ({})",
                CStr::from_ptr(info.sysname.as_ptr()).to_string_lossy(),
                CStr::from_ptr(info.release.as_ptr()).to_string_lossy(),
                CStr::from_ptr(info.machine.as_ptr()).to_string_lossy()
            );
        }
    }
    format!("{} ({})", std::env::consts::OS, std::env::consts::ARCH)
}
#[cfg(not(unix))]
fn platform_text() -> String {
    format!("{} ({})", std::env::consts::OS, std::env::consts::ARCH)
}

fn project_instructions(working_dir: &str) -> String {
    let path = Path::new(working_dir).join("AGENTS.md");
    if !path.is_file() {
        return String::new();
    }
    fs::read_to_string(path)
        .map(|p| p.trim().to_owned())
        .unwrap_or_default()
}

fn user_role(settings: &dyn SettingsPort, prompts: &dyn UserPromptRepository) -> String {
    if !truthy(&settings.get("user_prompt_enabled", true.into())) {
        return ROLE.trim().into();
    }
    prompts
        .get_active_user_prompt()
        .ok()
        .flatten()
        .map(|p| p.text)
        .unwrap_or_else(|| ROLE.trim().into())
}

pub fn create_prompt_context_assembler(
    settings: Arc<dyn SettingsPort>,
    user_prompts: Arc<dyn UserPromptRepository>,
    skills: Arc<dyn SkillRepository>,
) -> PromptContextAssembler {
    PromptContextAssembler {
        working_directory: Arc::new(working_directory),
        git_branch: Arc::new(run_git_branch),
        platform_text: Arc::new(platform_text),
        project_instructions: Arc::new(project_instructions),
        user_role: Arc::new(move || Some(user_role(settings.as_ref(), user_prompts.as_ref()))),
        skills: Arc::new(move || skills.list().unwrap_or_default()),
        clock: Arc::new(|| chrono::Local::now().naive_local()),
    }
}
