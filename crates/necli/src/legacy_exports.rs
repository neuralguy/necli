//! Re-exports for established library paths.

/// Re-export domain types and the application's subagent store.
/// New independent consumers can depend on `necli-core` directly.
pub mod core {
    pub mod ports {
        pub use necli_core::ports::*;

        pub use crate::application::agent::subagents::store as subagents;
    }

    pub mod json_parser {
        pub(crate) use necli_core::json_parser::{
            coerce_json_float, loads_bytes_strict, loads_file_text, loads_strict,
            parse_decimal_integer, parse_float,
        };
        pub use necli_core::json_parser::{
            decode_error_text, extract_json, fix_invalid_json_escapes, loads_lenient,
        };
    }

    pub mod model_mapper {
        pub(crate) use necli_core::model_mapper::float_text;
        pub use necli_core::model_mapper::{
            content_to_text, json_dumps, map_model_message, map_token_usage, value_repr, value_text,
            string_repr, truthy,
        };
    }

    pub mod models {
        pub use necli_core::models::*;

        pub mod usage {
            pub use necli_core::models::usage::{
                accumulate_usage, cache_cost_params, cache_read_part, input_cost_with_cache,
                usage_parts, CacheCostParams,
            };
            pub(crate) use necli_core::models::usage::{int_value, try_cache_cost_params};
        }
    }
}

/// Nested module paths retained for existing Rust consumers.
#[doc(hidden)]
pub mod necli {
    pub use crate::{
        application, bootstrap, cli, core, infrastructure, interfaces, resources, runtime, workflow,
    };
}
