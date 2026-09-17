"""Run repository-specific static and project-aware diagnostics

Constants:
    CONTROL_NODES - Identifies control-flow statements that require spacing checks
    HYPOTHETICAL_PHRASES - Identifies prose that appears to justify speculative future behavior

Objects:
    NORMALIZATION_METHODS - Names common string-normalization operations used by repetition checks
    START_WORDS - Names lifecycle words associated with operation-start log messages
    DONE_WORDS - Names lifecycle words associated with operation-completion log messages
    UNIT_WORDS - Names units accepted by composed-numeric-expression comments

Classes:
    Severity - Represents the importance of one repository-rule finding
    Finding - Describes one repository-rule violation
    AnalyzerConfig - Configures one target-file diagnostic run
    Analyzer - Checks one Python file with repository-wide semantic context
        __init__ - Creates an analyzer for one parsed target file and project index
        run - Runs all applicable source and project-aware checks
        _check_source - Runs per-file syntax, text, flow, and semantic checks
        _check_constants - Checks module constants, runtime state, duplicate values, and numeric composition
        _check_constant_scope - Compares constant placement with known cross-file and cross-package consumers
        _check_exact_value_comment - Detects adjacent comments that repeat an assigned literal value
        _check_duplicate_alias - Detects direct aliases that duplicate another available source value
        _check_composed_numeric - Requires a meaning-and-unit comment for composed numeric literal expressions
        _check_comments - Checks comment language, punctuation, decoration, and implementation-justification patterns
        _check_strings - Checks source strings and docstrings for repository text rules
        _check_imports - Checks import placement, dependency probing, relative imports, and private-module use
        _check_functions - Checks function contracts, documentation, helpers, parameters, and terminal paths
        _check_redundant_nonoptional_fallback - Detects fallback expressions that contradict non-optional annotations
        _check_redundant_nonoptional_none_guard - Detects None guards that contradict non-optional annotations
        _check_simple_helper - Detects single-use helpers that add no meaningful operation boundary
        _check_behaviorless_getter - Detects methods that only expose immutable values without behavior
        _check_dead_parameters - Detects function parameters with no behavioral use
        _check_explicit_terminal_paths - Checks whether function control flow returns or raises explicitly on every path
        _check_retry_last_exception - Detects retry loops that store the last exception only to raise it later
        _check_intermediates - Detects unnecessary single-use intermediate variables
        _check_keyword_calls - Checks known project calls for keyword-capable positional arguments
        _check_control_spacing - Checks required blank lines around independent control-flow blocks
        _check_regexes - Requires an adjacent English explanation for every regular expression
        _check_logging - Checks logger ownership, interpolation, and lifecycle-level consistency
        _check_log_lifecycle - Checks matching start and completion log messages for level consistency
        _check_expressions - Checks assignment expressions, conditional expressions, repeated normalization, slicing, and canceling calculations
        _check_legacy_symbols - Reports compatibility-looking symbols without verified project consumers
        _check_duplicate_branches - Detects identical validation treatments and duplicated branch-processing suffixes
        _check_function_order - Checks local caller and callee definition order
        _check_private_module_consumers - Reports underscore-prefixed modules imported outside their owning package
        _check_all_exports - Reports __all__ declarations without a verified wildcard-import contract
        _check_wrappers - Detects modules that contain only re-exports and no substantive implementation
        _check_module_docstring - Validates the required module description and exact symbol inventory
        _check_error_swallowing - Detects exception handlers and suppress contexts that discard errors
        _add - Appends a finding for one AST node
        _add_token - Appends a finding for one tokenize token
        _add_line - Appends a finding at an explicit source position

Functions:
    load_cli_names - Reads declared command-line entry-point names from project metadata
    load_dependency_roots - Reads declared project dependency roots from project metadata
    find_source_root - Finds the Python source root that owns a target file
    assignment_name_and_value - Returns a simple assignment name and value when available
    is_literal_tree - Reports whether an expression consists only of literal container content
    is_inlineable_constant - Reports whether a constant expression is safe to flag for direct inlining
    is_constant_candidate - Reports whether an expression represents constant-like configuration data
    is_runtime_state - Reports whether an expression constructs mutable or stateful runtime data
    literal_display - Returns a readable literal representation for exact-value comment checks
    contains_literal_text - Reports whether prose visibly repeats a literal value
    module_package - Returns the owning package for a dotted module name
    is_config_path - Reports whether a path belongs to project configuration
    strip_comment_marker - Removes the Python comment marker and surrounding whitespace
    is_comment_directive - Reports whether a comment is a recognized tool or type-checker directive
    is_decorative_comment - Reports whether a comment is a decorative separator or banner
    is_english_text - Reports whether alphabetic prose contains only English-language characters
    likely_prose - Reports whether text looks like human-readable prose rather than syntax or data
    ends_with_forbidden_period - Reports whether standalone prose ends with a forbidden period
    contains_word - Reports whether text contains a whole-word occurrence
    collect_docstring_nodes - Returns string-expression nodes that act as module, class, or function docstrings
    inside_function - Reports whether an AST node is nested inside a function body
    enclosing_function - Returns the nearest enclosing function for an AST node
    enclosing_class - Returns the nearest enclosing class for an AST node
    enclosing_class_name - Returns the nearest enclosing class name for an AST node
    import_node_target - Returns the best-effort module target for one import statement
    imported_roots_in_try - Returns dependency roots imported by a try block
    exception_type_names - Returns simple exception type names caught by one handler type expression
    catches_import_error - Reports whether a try statement catches an import-related exception
    all_arguments - Returns every declared argument for a function definition
    positional_parameters - Returns positional parameters in callable order
    decorator_name - Returns the dotted best-effort name of a decorator expression
    has_interface_sensitive_decorator - Reports whether decorators imply an externally constrained callable signature
    is_interface_sensitive_name - Reports whether a function name convention implies an externally constrained signature
    is_ellipsis_expr - Reports whether a statement is an ellipsis placeholder
    is_yield_node - Reports whether a node is a yield expression
    is_irrefutable_match_case - Reports whether a match case is unconditionally selected
    statement_terminates - Reports whether a statement always terminates its current control-flow path
    block_terminates - Reports whether a statement block always terminates its current control-flow path
    loop_stores_exception - Reports whether a loop assigns a caught exception to a named variable
    is_trivial_direct_expression - Reports whether an expression is simple enough for direct use without an intermediate name
    visibly_immutable_getter_value - Returns the immutable value exposed by a behaviorless getter when recognizable
    name_loaded_in - Reports whether a name is loaded within an AST subtree
    logger_level - Returns the project logger level used by a call expression
    literal_string - Returns a literal string value when an expression contains one
    has_logging_placeholder - Reports whether a logging string uses placeholder interpolation syntax
    child_suites - Returns child statement suites belonging to one control-flow node
    control_prefix_boundary_line - Returns the line before which a control-flow block should be separated from setup statements
    repeated_normalizations - Returns repeated normalization expressions within one syntax tree
    expression_text - Returns normalized source text for an expression when available
    is_length_limit_test - Reports whether a comparison checks a collection length against a limit expression
    redundant_slice_guard - Returns a slicing assignment guarded only by a redundant length check
    cancels_directly - Reports whether a binary calculation immediately reverses an earlier equivalent calculation
    is_empty_string - Reports whether an expression is the empty string literal
    parameter_annotation - Returns the annotation for a named function parameter
    annotation_allows_none - Reports whether an annotation visibly permits None
    none_guarded_name - Returns the parameter name protected by a simple None comparison
    same_statement - Reports whether two statements are structurally equivalent
    common_statement_suffix - Returns the structurally shared suffix of two statement lists
    branch_prefix_differs - Reports whether branches differ before a shared processing suffix
    is_module_docstring_statement - Reports whether a statement is a plain string expression suitable as a module docstring
    expected_inventory - Builds the exact symbol names required by the module inventory rule
    count_sentences - Returns a conservative sentence count for inventory descriptions
    parse_inventory - Parses the strict module inventory format and returns structural errors
    statement_is_logging_only - Reports whether a statement only calls the project logger
    handler_swallowing_error - Reports whether an exception handler visibly discards the caught error
    is_numeric_composition - Reports whether an expression combines multiple numeric literals arithmetically
    inside_safe_limit_guard - Reports whether a node is already protected by a recognized safe limiting guard
    find_definition_colon - Finds the source location of the colon ending a function definition header
    analyze_python_file - Runs repository diagnostics for one Python file
    analyze_documentation_file - Checks one documentation file for English-only text
"""

from __future__ import annotations

import ast
import re
import tokenize
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

try:
    import tomllib
except ImportError:
    import tomli as tomllib

from diagnostic_project import ProjectIndex, SourceFile, call_name, get_project_index

CONTROL_NODES = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.Try,
    ast.With,
    ast.AsyncWith,
    ast.Match,
)
NORMALIZATION_METHODS = {"strip", "lstrip", "rstrip", "lower", "upper", "casefold", "normalize"}
START_WORDS = {"start", "starting", "begin", "beginning", "open", "opening"}
DONE_WORDS = {"complete", "completed", "finish", "finished", "done", "success", "succeeded"}
UNIT_WORDS = {
    "byte",
    "bytes",
    "kb",
    "kib",
    "mb",
    "mib",
    "gb",
    "gib",
    "second",
    "seconds",
    "millisecond",
    "milliseconds",
    "minute",
    "minutes",
    "hour",
    "hours",
    "day",
    "days",
    "pixel",
    "pixels",
    "hz",
    "khz",
    "mhz",
    "percent",
    "percentage",
    "characters",
    "tokens",
    "items",
    "entries",
    "requests",
    "attempts",
}
HYPOTHETICAL_PHRASES = (
    "for future",
    "future-proof",
    "future proof",
    "in case we need",
    "in case this is needed",
    "might need",
    "may need later",
    "could need later",
    "for potential",
    "just in case",
)


class Severity(str, Enum):
    """Represent the importance of a repository-rule finding"""

    ERROR = "error"
    WARNING = "warning"
    REVIEW = "review"
    INFO = "info"


@dataclass(slots=True)
class Finding:
    """Describe one repository-rule violation"""

    rule: str
    path: Path
    line: int
    column: int
    message: str
    severity: Severity = Severity.WARNING
    confidence: float = 1.0
    evidence: list[str] = field(default_factory=list)


@dataclass(slots=True)
class AnalyzerConfig:
    """Configure one target-file diagnostic run"""

    project_root: Path
    source_root: Path
    target: Path
    cli_names: set[str]
    dependency_roots: set[str]
    constant_warning_threshold: int = 8


class Analyzer:
    """Check one Python file with repository-wide semantic context"""

    def __init__(self, *, config: AnalyzerConfig, index: ProjectIndex, source: SourceFile) -> None:
        """Create an analyzer for one parsed target file and project index"""
        self.config = config
        self.index = index
        self.source = source
        self.findings: list[Finding] = []

        return None

    def run(self) -> list[Finding]:
        """Run all applicable source and project-aware checks"""
        self.findings = []
        self._check_source(source=self.source)
        self._check_private_module_consumers()
        self._check_all_exports()
        self._check_constant_scope()
        unique = {
            (finding.rule, finding.line, finding.column, finding.message): finding
            for finding in self.findings
        }
        return sorted(
            unique.values(),
            key=lambda finding: (finding.line, finding.column, finding.rule, finding.message),
        )

    def _check_source(self, source: SourceFile) -> None:
        """Run per-file syntax, text, flow, and semantic checks"""

        self._check_constants(source=source)
        self._check_comments(source=source)
        self._check_strings(source=source)
        self._check_imports(source=source)
        self._check_functions(source=source)
        self._check_control_spacing(source=source)
        self._check_regexes(source=source)
        self._check_logging(source=source)
        self._check_expressions(source=source)
        self._check_duplicate_branches(source=source)
        self._check_legacy_symbols(source=source)
        self._check_function_order(source=source)
        self._check_module_docstring(source=source)
        self._check_wrappers(source=source)
        self._check_error_swallowing(source=source)

        return None

    def _check_constants(self, source: SourceFile) -> None:
        """Check module constants, runtime state, duplicate values, and numeric composition"""

        constants: list[tuple[str, ast.AST, ast.AST]] = []

        for statement in source.tree.body:
            assignment = assignment_name_and_value(statement=statement)

            if assignment is None:
                continue

            name, value = assignment

            if (
                name.isupper()
                and is_constant_candidate(node=value)
                and not is_runtime_state(node=value)
            ):
                constants.append((name, statement, value))
                references = self.index.symbol_reference_count(
                    module=source.module_name,
                    name=name,
                    consumer_root=self.config.source_root,
                )

                if references == 1 and is_inlineable_constant(node=value):
                    self._add(
                        rule="R001",
                        source=source,
                        node=statement,
                        message=f"Module constant {name} has one known runtime reference and should normally be inlined",
                        severity=Severity.WARNING,
                        confidence=0.96,
                    )

            if (
                name.isupper()
                and source.path.name == "constants.py"
                and is_runtime_state(node=value)
            ):
                self._add(
                    rule="R003",
                    source=source,
                    node=statement,
                    message=f"{name} looks like mutable or runtime state rather than a constant",
                    severity=Severity.ERROR,
                    confidence=0.94,
                )

            self._check_exact_value_comment(
                source=source, statement=statement, name=name, value=value
            )
            self._check_duplicate_alias(source=source, statement=statement, name=name, value=value)
            self._check_composed_numeric(source=source, statement=statement, value=value)

        if len(constants) >= self.config.constant_warning_threshold:
            first = constants[0][1]
            self._add(
                rule="R052",
                source=source,
                node=first,
                message=f"Module defines {len(constants)} constants. Review whether all need module scope",
                severity=Severity.INFO,
                confidence=0.70,
            )

        return None

    def _check_constant_scope(self) -> None:
        """Compare constant placement with known cross-file and cross-package consumers"""
        source = self.source

        for statement in source.tree.body:
            assignment = assignment_name_and_value(statement=statement)

            if assignment is None:
                continue

            name, value = assignment

            if not name.isupper() or not is_constant_candidate(node=value):
                continue

            consumers = self.index.symbol_consumer_modules(
                module=source.module_name,
                name=name,
                consumer_root=self.config.source_root,
            )

            if len(consumers) <= 1:
                continue

            consumer_packages = {module_package(module=module) for module in consumers}

            if len(consumer_packages) == 1:
                if source.path.name != "constants.py":
                    self._add(
                        rule="R002",
                        source=source,
                        node=statement,
                        message=f"{name} is consumed by multiple files in one package and should normally live in that package's constants.py",
                        severity=Severity.REVIEW,
                        confidence=0.88,
                        evidence=sorted(consumers),
                    )

                continue

            if not is_config_path(path=source.path):
                self._add(
                    rule="R002",
                    source=source,
                    node=statement,
                    message=f"{name} is consumed across packages and should normally be owned by project configuration",
                    severity=Severity.REVIEW,
                    confidence=0.82,
                    evidence=sorted(consumers),
                )

        return None

    def _check_exact_value_comment(
        self, source: SourceFile, statement: ast.AST, name: str, value: ast.AST
    ) -> None:
        """Detect adjacent comments that repeat an assigned literal value"""

        literal = literal_display(node=value)

        if literal is None or len(literal) < 2:
            return

        comment = source.preceding_comment(statement.lineno)

        if comment is None:
            return

        text = strip_comment_marker(comment=comment.string)

        if not contains_literal_text(text=text, literal=literal):
            return

        self._add_token(
            rule="R017",
            source=source,
            token=comment,
            message=f"Comment adjacent to {name} repeats its assigned value {literal!r}",
            severity=Severity.WARNING,
            confidence=0.91,
        )

        return None

    def _check_duplicate_alias(
        self, source: SourceFile, statement: ast.AST, name: str, value: ast.AST
    ) -> None:
        """Detect direct aliases that duplicate another available source value"""

        if isinstance(value, ast.Name) and value.id != name:
            self._add(
                rule="R045",
                source=source,
                node=statement,
                message=f"{name} directly duplicates {value.id}. Review whether the original source can be used instead",
                severity=Severity.REVIEW,
                confidence=0.72,
            )

        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                if not isinstance(target, ast.Attribute) or not isinstance(value, ast.Attribute):
                    continue

                if ast.dump(target.value, include_attributes=False) != ast.dump(
                    value.value, include_attributes=False
                ):
                    continue

                self._add(
                    rule="R045",
                    source=source,
                    node=statement,
                    message=f"Attribute {target.attr} directly duplicates sibling attribute {value.attr}",
                    severity=Severity.REVIEW,
                    confidence=0.78,
                )

        return None

    def _check_composed_numeric(
        self, source: SourceFile, statement: ast.AST, value: ast.AST
    ) -> None:
        """Require a meaning-and-unit comment for composed numeric literal expressions"""

        expressions = [
            node
            for node in ast.walk(value)
            if isinstance(node, ast.BinOp) and is_numeric_composition(node=node)
        ]

        if not expressions:
            return

        comment = source.preceding_comment(statement.lineno)

        if comment is not None and comment.start[0] in {statement.lineno, statement.lineno - 1}:
            text = strip_comment_marker(comment=comment.string).lower()

            if is_english_text(text=text) and any(unit in text.split() for unit in UNIT_WORDS):
                return

        self._add(
            rule="R046",
            source=source,
            node=expressions[0],
            message="Composed numeric expression needs an adjacent English comment that states its resulting meaning and unit",
            severity=Severity.ERROR,
            confidence=0.94,
        )

        return None

    def _check_comments(self, source: SourceFile) -> None:
        """Check comment language, punctuation, decoration, and implementation-justification patterns"""

        for token in source.comments():
            raw = token.string

            if is_comment_directive(comment=raw):
                continue

            text = strip_comment_marker(comment=raw)

            if not text:
                continue

            if is_decorative_comment(comment=raw):
                self._add_token(
                    rule="R047",
                    source=source,
                    token=token,
                    message="Decorative separator or banner comment is forbidden",
                    severity=Severity.ERROR,
                    confidence=0.99,
                )

            if not is_english_text(text=text):
                self._add_token(
                    rule="R050",
                    source=source,
                    token=token,
                    message="Code comment contains non-English alphabetic text",
                    severity=Severity.ERROR,
                    confidence=0.99,
                )

            if likely_prose(text=text) and ";" in text:
                self._add_token(
                    rule="R011",
                    source=source,
                    token=token,
                    message="Prose comment joins text with a semicolon",
                    severity=Severity.WARNING,
                    confidence=0.96,
                )

            if ends_with_forbidden_period(text=text):
                self._add_token(
                    rule="R033",
                    source=source,
                    token=token,
                    message="Standalone comment ends with a period",
                    severity=Severity.WARNING,
                    confidence=0.98,
                )

            lowered = text.casefold()

            if any(phrase in lowered for phrase in HYPOTHETICAL_PHRASES):
                self._add_token(
                    rule="R004",
                    source=source,
                    token=token,
                    message="Comment appears to justify code with a hypothetical future requirement",
                    severity=Severity.REVIEW,
                    confidence=0.86,
                )

            if any(
                phrase in lowered
                for phrase in (
                    "workaround",
                    "kept because",
                    "keep this because",
                    "needed because",
                    "required because",
                    "must stay because",
                    "intentionally here because",
                    "placed here because",
                    "local import because",
                    "wrapper because",
                    "ordered this way",
                    "for compatibility",
                    "backward compatibility",
                    "historical",
                    "previously",
                    "recent change",
                )
            ):
                self._add_token(
                    rule="R034",
                    source=source,
                    token=token,
                    message="Comment appears to explain or justify an implementation choice or change history",
                    severity=Severity.REVIEW,
                    confidence=0.84,
                )

            for cli_name in self.config.cli_names:
                if contains_word(text=text, word=cli_name):
                    self._add_token(
                        rule="R041",
                        source=source,
                        token=token,
                        message=f"Source comment mentions forbidden CLI name {cli_name!r}",
                        severity=Severity.ERROR,
                        confidence=0.99,
                    )

        return None

    def _check_strings(self, source: SourceFile) -> None:
        """Check likely prose string literals and docstrings for text rules"""

        docstring_nodes = collect_docstring_nodes(tree=source.tree)

        for node in ast.walk(source.tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue

            text = node.value.strip()

            if not text:
                continue

            if likely_prose(text=text) and ";" in text:
                self._add(
                    rule="R011",
                    source=source,
                    node=node,
                    message="Likely prose string joins text with a semicolon",
                    severity=Severity.WARNING,
                    confidence=0.82,
                )

            if likely_prose(text=text) and ends_with_forbidden_period(text=text):
                self._add(
                    rule="R033",
                    source=source,
                    node=node,
                    message="Standalone text ends with a period",
                    severity=Severity.WARNING,
                    confidence=0.88,
                )

            for cli_name in self.config.cli_names:
                if contains_word(text=text, word=cli_name):
                    self._add(
                        rule="R041",
                        source=source,
                        node=node,
                        message=f"Source string mentions forbidden CLI name {cli_name!r}",
                        severity=Severity.ERROR,
                        confidence=0.96,
                    )

            lowered = text.casefold()

            if node in docstring_nodes and any(
                phrase in lowered for phrase in HYPOTHETICAL_PHRASES
            ):
                self._add(
                    rule="R004",
                    source=source,
                    node=node,
                    message="Docstring appears to justify code with a hypothetical future requirement",
                    severity=Severity.REVIEW,
                    confidence=0.82,
                )

        return None

    def _check_imports(self, source: SourceFile) -> None:
        """Check relative imports, local imports, standard logging, and duplicate dependency probes"""

        top_level_roots: set[str] = set()

        for node in source.tree.body:
            if isinstance(node, ast.Import):
                top_level_roots.update(alias.name.split(".", 1)[0] for alias in node.names)

            if isinstance(node, ast.ImportFrom) and node.module:
                top_level_roots.add(node.module.split(".", 1)[0])

        for node in ast.walk(source.tree):
            if isinstance(node, ast.ImportFrom) and node.level:
                self._add(
                    rule="R042",
                    source=source,
                    node=node,
                    message="Relative import is forbidden",
                    severity=Severity.ERROR,
                    confidence=1.0,
                )

            if isinstance(node, (ast.Import, ast.ImportFrom)) and inside_function(
                source=source, node=node
            ):
                imported = import_node_target(index=self.index, source=source, node=node)

                if imported and self.index.import_would_cycle(
                    importer=source.module_name, imported=imported
                ):
                    continue

                self._add(
                    rule="R007",
                    source=source,
                    node=node,
                    message="Function-local import has no verified project import cycle and requires justification or hoisting",
                    severity=Severity.WARNING,
                    confidence=0.92,
                )

            if isinstance(node, ast.Try) and inside_function(source=source, node=node):
                roots = imported_roots_in_try(node=node)
                duplicate = roots.intersection(top_level_roots | self.config.dependency_roots)

                if duplicate and catches_import_error(node=node):
                    self._add(
                        rule="R018",
                        source=source,
                        node=node,
                        message=f"Function probes mandatory dependency already required by the project: {', '.join(sorted(duplicate))}",
                        severity=Severity.ERROR,
                        confidence=0.94,
                    )

        logger_path = (self.config.source_root / "config" / "logger.py").resolve()

        if source.path.resolve() != logger_path:
            for node in ast.walk(source.tree):
                if isinstance(node, ast.Import) and any(
                    alias.name == "logging" for alias in node.names
                ):
                    self._add(
                        rule="R027",
                        source=source,
                        node=node,
                        message="Standard-library logging is forbidden outside the project logger module",
                        severity=Severity.ERROR,
                        confidence=1.0,
                    )

                if isinstance(node, ast.ImportFrom) and node.module == "logging":
                    self._add(
                        rule="R027",
                        source=source,
                        node=node,
                        message="Standard-library logging is forbidden outside the project logger module",
                        severity=Severity.ERROR,
                        confidence=1.0,
                    )

                if (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "logging"
                ):
                    self._add(
                        rule="R027",
                        source=source,
                        node=node,
                        message="Standard-library logging usage is forbidden outside the project logger module",
                        severity=Severity.ERROR,
                        confidence=1.0,
                    )

        return None

    def _check_functions(self, source: SourceFile) -> None:
        """Check function docstrings, parameters, helpers, getters, flow, and local argument usage"""

        for node in ast.walk(source.tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue

            class_name = enclosing_class_name(source=source, node=node)
            docstring = ast.get_docstring(node, clean=False)

            if docstring is None:
                self._add(
                    rule="R048",
                    source=source,
                    node=node,
                    message="Function or method is missing an English docstring",
                    severity=Severity.ERROR,
                    confidence=1.0,
                )
            elif not is_english_text(text=docstring):
                self._add(
                    rule="R048",
                    source=source,
                    node=node,
                    message="Function or method docstring contains non-English alphabetic text",
                    severity=Severity.ERROR,
                    confidence=0.99,
                )

            if node.body and node.body[0].lineno == node.lineno:
                self._add(
                    rule="R025",
                    source=source,
                    node=node,
                    message="Function or method body is written on the definition line",
                    severity=Severity.ERROR,
                    confidence=1.0,
                )

            self._check_dead_parameters(source=source, node=node, class_name=class_name)
            self._check_simple_helper(source=source, node=node, class_name=class_name)
            self._check_behaviorless_getter(source=source, node=node)
            self._check_explicit_terminal_paths(source=source, node=node)
            self._check_retry_last_exception(source=source, node=node)
            self._check_intermediates(source=source, node=node)
            self._check_keyword_calls(source=source, function=node, class_name=class_name)
            self._check_log_lifecycle(source=source, node=node)

        return None

    def _check_dead_parameters(
        self,
        source: SourceFile,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        class_name: str | None,
    ) -> None:
        """Report unused parameters only when an external interface is not obvious"""

        if has_interface_sensitive_decorator(node=node) or is_interface_sensitive_name(
            name=node.name
        ):
            return

        if class_name:
            class_node = enclosing_class(source=source, node=node)

            if class_node is not None and class_node.bases:
                return

        used = {
            child.id
            for child in ast.walk(node)
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load)
        }

        severity = Severity.WARNING
        confidence = 0.90

        if not class_name and not node.name.startswith("_"):
            severity = Severity.REVIEW
            confidence = 0.78

        for argument in all_arguments(arguments=node.args):
            if argument.arg in {"self", "cls"}:
                continue

            if argument.arg not in used:
                self._add(
                    rule="R030",
                    source=source,
                    node=argument,
                    message=f"Parameter {argument.arg} is not used by the function body and no verified external interface is visible",
                    severity=severity,
                    confidence=confidence,
                )

        return None

    def _check_simple_helper(
        self,
        source: SourceFile,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        class_name: str | None,
    ) -> None:
        """Report trivial private helpers with one known caller"""

        if class_name or not node.name.startswith("_") or node.decorator_list:
            return

        references = self.index.name_loads.get((source.module_name, node.name), 0)

        if references != 1 or len(node.body) != 1:
            return

        body = node.body[0]

        if not isinstance(body, (ast.Return, ast.Expr, ast.Raise, ast.Pass)):
            return

        self._add(
            rule="R008",
            source=source,
            node=node,
            message=f"Private helper {node.name} has one known caller and a single simple operation. Review whether it should be inlined",
            severity=Severity.REVIEW,
            confidence=0.82,
        )

        return None

    def _check_behaviorless_getter(
        self, source: SourceFile, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        """Detect methods and properties that only return an existing immutable-looking value"""

        if len(node.body) != 1 or not isinstance(node.body[0], ast.Return):
            return

        returned = node.body[0].value

        if not visibly_immutable_getter_value(node=returned):
            return

        parameter_count = len(all_arguments(arguments=node.args))

        if parameter_count > 1:
            return

        is_property = any(decorator_name(node=item) == "property" for item in node.decorator_list)
        looks_getter = node.name.startswith(("get_", "is_", "has_"))

        if not is_property and not looks_getter:
            return

        self._add(
            rule="R009",
            source=source,
            node=node,
            message=f"{node.name} only returns an existing value and appears behaviorless",
            severity=Severity.REVIEW,
            confidence=0.82,
        )

        return None

    def _check_explicit_terminal_paths(
        self, source: SourceFile, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        """Report functions whose body can fall through without an explicit return or exception"""

        if not node.body:
            return

        if (
            len(node.body) == 1
            and isinstance(node.body[0], ast.Expr)
            and is_ellipsis_expr(statement=node.body[0])
        ):
            return

        if any(is_yield_node(node=child) for child in ast.walk(node)):
            return

        if not block_terminates(statements=node.body):
            self._add(
                rule="R020",
                source=source,
                node=node,
                message="Function has at least one path that can fall through without an explicit return or exception",
                severity=Severity.WARNING,
                confidence=0.88,
            )

        return None

    def _check_retry_last_exception(
        self, source: SourceFile, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        """Detect retry loops that store an exception only to raise it after the loop"""

        body = node.body

        for index, statement in enumerate(body[:-1]):
            if not isinstance(statement, (ast.For, ast.While)):
                continue

            raised = body[index + 1]

            if not isinstance(raised, ast.Raise) or not isinstance(raised.exc, ast.Name):
                continue

            exception_name = raised.exc.id

            if loop_stores_exception(loop=statement, name=exception_name):
                self._add(
                    rule="R019",
                    source=source,
                    node=statement,
                    message=f"Retry loop stores {exception_name} only to raise it after the loop",
                    severity=Severity.ERROR,
                    confidence=0.97,
                )

        return None

    def _check_intermediates(
        self, source: SourceFile, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        """Detect trivial one-use local aliases that add little meaning"""

        loads = Counter(
            child.id
            for child in ast.walk(node)
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load)
        )
        statements = node.body

        for index, statement in enumerate(statements[:-1]):
            assignment = assignment_name_and_value(statement=statement)

            if assignment is None:
                continue

            name, value = assignment

            if name not in {"data", "item", "result", "temp", "tmp", "value"}:
                continue

            if loads.get(name, 0) != 1 or not is_trivial_direct_expression(node=value):
                continue

            next_statement = statements[index + 1]

            if not name_loaded_in(node=next_statement, name=name):
                continue

            self._add(
                rule="R029",
                source=source,
                node=statement,
                message=f"Local {name} is used once immediately after assignment and may be an unnecessary intermediate",
                severity=Severity.REVIEW,
                confidence=0.72,
            )

        return None

    def _check_keyword_calls(
        self,
        source: SourceFile,
        function: ast.FunctionDef | ast.AsyncFunctionDef,
        class_name: str | None,
    ) -> None:
        """Require keyword arguments for resolvable project callables that allow them"""

        for call in [child for child in ast.walk(function) if isinstance(child, ast.Call)]:
            target = self.index.resolve_local_callable(
                source=source, call=call, class_name=class_name
            )

            if target is None or not call.args:
                continue

            parameters = positional_parameters(arguments=target.node.args)
            positional_only_count = len(target.node.args.posonlyargs)

            if (
                isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Name)
                and call.func.value.id in {"self", "cls"}
            ):
                if parameters and parameters[0].arg in {"self", "cls"}:
                    parameters = parameters[1:]
                    positional_only_count = max(0, positional_only_count - 1)

            for position, argument in enumerate(call.args):
                if isinstance(argument, ast.Starred):
                    break

                if position >= len(parameters):
                    break

                if position < positional_only_count:
                    continue

                parameter = parameters[position]
                self._add(
                    rule="R037",
                    source=source,
                    node=argument,
                    message=f"Argument for {target.name}.{parameter.arg} can be passed by keyword",
                    severity=Severity.ERROR,
                    confidence=0.99,
                )

        return None

    def _check_log_lifecycle(
        self, source: SourceFile, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        """Find likely start/completion lifecycle log pairs at different levels"""

        events: list[tuple[str, str, ast.Call, set[str]]] = []

        for call in [child for child in ast.walk(node) if isinstance(child, ast.Call)]:
            level = logger_level(call=call)

            if level is None or not call.args:
                continue

            text = literal_string(node=call.args[0])

            if text is None:
                continue

            # Matches lowercase lifecycle words used to classify start and completion messages
            words = set(re.findall(r"[a-z]+", text.casefold()))
            kind = ""

            if words.intersection(START_WORDS):
                kind = "start"

            if words.intersection(DONE_WORDS):
                kind = "done"

            if kind:
                events.append((kind, level, call, words))

        for start_kind, start_level, start_call, start_words in events:
            if start_kind != "start":
                continue

            for done_kind, done_level, done_call, done_words in events:
                if done_kind != "done" or start_level == done_level:
                    continue

                semantic_overlap = (start_words - START_WORDS).intersection(done_words - DONE_WORDS)

                if not semantic_overlap and len(events) > 2:
                    continue

                self._add(
                    rule="R032",
                    source=source,
                    node=done_call,
                    message=f"Lifecycle start is logged at {start_level.upper()} but completion is logged at {done_level.upper()}",
                    severity=Severity.WARNING,
                    confidence=0.78,
                    evidence=[
                        f"start line {start_call.lineno}",
                        f"completion line {done_call.lineno}",
                    ],
                )
                return

        return None

    def _check_control_spacing(self, source: SourceFile) -> None:
        """Require blank lines around independent control-flow statements in each suite"""

        for parent in ast.walk(source.tree):
            for suite in child_suites(parent=parent):
                for index, statement in enumerate(suite):
                    if not isinstance(statement, CONTROL_NODES):
                        continue

                    if isinstance(statement, ast.If) and redundant_slice_guard(node=statement):
                        continue

                    if index > 0 and statement.lineno > 1:
                        boundary_line = control_prefix_boundary_line(
                            source=source, line=statement.lineno
                        )

                        if boundary_line > 1:
                            preceding_line = source.line_text(boundary_line - 1)
                        else:
                            preceding_line = ""

                        if preceding_line.strip():
                            self._add(
                                rule="R012",
                                source=source,
                                node=statement,
                                message="Independent control-flow block needs a blank line before it",
                                severity=Severity.ERROR,
                                confidence=0.99,
                            )

                    if index < len(suite) - 1:
                        next_statement = suite[index + 1]

                        if statement.end_lineno is None:
                            continue

                        if next_statement.lineno == statement.end_lineno + 1:
                            self._add(
                                rule="R012",
                                source=source,
                                node=statement,
                                message="Independent control-flow block needs a blank line after it",
                                severity=Severity.ERROR,
                                confidence=0.99,
                            )

        return None

    def _check_regexes(self, source: SourceFile) -> None:
        """Require an adjacent English explanation for regular expressions"""

        for node in ast.walk(source.tree):
            pattern_node: ast.AST | None = None

            if isinstance(node, ast.Call):
                name = call_name(node=node.func)

                if (
                    name
                    in {
                        "re.compile",
                        "re.match",
                        "re.search",
                        "re.fullmatch",
                        "re.sub",
                        "re.findall",
                        "re.finditer",
                        "regex.compile",
                        "regex.match",
                        "regex.search",
                    }
                    and node.args
                ):
                    if isinstance(node.args[0], ast.Constant) and isinstance(
                        node.args[0].value, str
                    ):
                        pattern_node = node.args[0]

            if pattern_node is None:
                continue

            comment = source.preceding_comment(node.lineno)

            if comment is not None and comment.start[0] in {node.lineno, node.lineno - 1}:
                explanation = strip_comment_marker(comment=comment.string)

                # Matches English words used to verify that a regex explanation is substantive
                explanation_words = re.findall(r"[A-Za-z]+", explanation)

                if (
                    is_english_text(text=explanation)
                    and len(explanation_words) >= 4
                    and not is_decorative_comment(comment=comment.string)
                ):
                    continue

            self._add(
                rule="R031",
                source=source,
                node=pattern_node,
                message="Regular expression needs an adjacent English comment explaining the matched syntax and constraints",
                severity=Severity.ERROR,
                confidence=0.98,
            )

        return None

    def _check_logging(self, source: SourceFile) -> None:
        """Check interpolation syntax and routine-limit warnings in logger calls"""

        for node in ast.walk(source.tree):
            if not isinstance(node, ast.Call):
                continue

            level = logger_level(call=node)

            if level is not None and node.args:
                first = literal_string(node=node.args[0])

                if first is not None and len(node.args) > 1 and has_logging_placeholder(text=first):
                    self._add(
                        rule="R026",
                        source=source,
                        node=node,
                        message="Logger call uses placeholder arguments instead of an f-string",
                        severity=Severity.ERROR,
                        confidence=0.99,
                    )

            if level == "warning" and inside_safe_limit_guard(source=source, node=node):
                self._add(
                    rule="R024",
                    source=source,
                    node=node,
                    message="Warning appears to describe a routine limit that is safely applied by the surrounding code",
                    severity=Severity.REVIEW,
                    confidence=0.78,
                )

        return None

    def _check_expressions(self, source: SourceFile) -> None:
        """Check walrus operators, conditional expressions, interpolation, normalization, limiting, and cancelling arithmetic"""

        for node in ast.walk(source.tree):
            if isinstance(node, ast.NamedExpr):
                self._add(
                    rule="R010",
                    source=source,
                    node=node,
                    message="Assignment expression is forbidden",
                    severity=Severity.ERROR,
                    confidence=1.0,
                )

            if isinstance(node, ast.IfExp):
                self._add(
                    rule="R035",
                    source=source,
                    node=node,
                    message="Conditional expression is forbidden",
                    severity=Severity.ERROR,
                    confidence=1.0,
                )

            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "format"
            ):
                if isinstance(node.func.value, ast.Constant) and isinstance(
                    node.func.value.value, str
                ):
                    self._add(
                        rule="R026",
                        source=source,
                        node=node,
                        message="str.format interpolation is forbidden. Use an f-string",
                        severity=Severity.ERROR,
                        confidence=1.0,
                    )

            if (
                isinstance(node, ast.BinOp)
                and isinstance(node.op, ast.Mod)
                and isinstance(node.left, ast.Constant)
                and isinstance(node.left.value, str)
            ):
                self._add(
                    rule="R026",
                    source=source,
                    node=node,
                    message="Percent string interpolation is forbidden. Use an f-string",
                    severity=Severity.ERROR,
                    confidence=0.99,
                )

            if isinstance(node, (ast.BoolOp, ast.Compare, ast.comprehension)):
                duplicates = repeated_normalizations(node=node)

                for expression in duplicates:
                    self._add(
                        rule="R022",
                        source=source,
                        node=expression,
                        message="The same normalization expression is computed more than once in one condition or comprehension",
                        severity=Severity.WARNING,
                        confidence=0.94,
                    )

            if isinstance(node, ast.If):
                guarded_slice = redundant_slice_guard(node=node)

                if guarded_slice:
                    self._add(
                        rule="R023",
                        source=source,
                        node=node,
                        message="Length check redundantly guards a safe limiting slice",
                        severity=Severity.ERROR,
                        confidence=0.99,
                    )

            if isinstance(node, ast.BinOp) and cancels_directly(node=node):
                self._add(
                    rule="R036",
                    source=source,
                    node=node,
                    message="Arithmetic expression converts a value and immediately converts it back",
                    severity=Severity.REVIEW,
                    confidence=0.92,
                )

            if isinstance(node, ast.BoolOp):
                self._check_redundant_nonoptional_fallback(source=source, node=node)

            if isinstance(node, ast.If):
                self._check_redundant_nonoptional_none_guard(source=source, node=node)

        return None

    def _check_redundant_nonoptional_fallback(self, source: SourceFile, node: ast.BoolOp) -> None:
        """Detect falsey fallbacks that contradict visibly non-optional parameter annotations"""

        if not isinstance(node.op, ast.Or) or len(node.values) != 2:
            return

        left, right = node.values

        if not isinstance(left, ast.Name):
            return

        fallback_description = ""

        if isinstance(right, ast.Constant) and right.value in {"", 0}:
            fallback_description = repr(right.value)

        if isinstance(right, (ast.List, ast.Tuple, ast.Set)) and not right.elts:
            fallback_description = type(right).__name__.lower()

        if isinstance(right, ast.Dict) and not right.keys:
            fallback_description = "dict"

        if not fallback_description:
            return

        function = enclosing_function(source=source, node=node)

        if function is None:
            return

        annotation = parameter_annotation(function=function, name=left.id)

        if annotation is None or annotation_allows_none(annotation=annotation):
            return

        self._add(
            rule="R006",
            source=source,
            node=node,
            message=f"Fallback to {fallback_description} contradicts the declared non-optional contract for {left.id}",
            severity=Severity.ERROR,
            confidence=0.94,
        )

        return None

    def _check_redundant_nonoptional_none_guard(self, source: SourceFile, node: ast.If) -> None:
        """Detect None guards that contradict a visibly non-optional parameter annotation"""

        name = none_guarded_name(test=node.test)

        if name is None:
            return

        function = enclosing_function(source=source, node=node)

        if function is None:
            return

        annotation = parameter_annotation(function=function, name=name)

        if annotation is None or annotation_allows_none(annotation=annotation):
            return

        self._add(
            rule="R006",
            source=source,
            node=node,
            message=f"None guard contradicts the declared non-optional contract for {name}",
            severity=Severity.REVIEW,
            confidence=0.90,
        )

        return None

    def _check_legacy_symbols(self, source: SourceFile) -> None:
        """Report unconsumed compatibility, legacy, deprecated, and fallback symbols"""

        for statement in source.tree.body:
            name: str | None = None

            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = statement.name
            else:
                assignment = assignment_name_and_value(statement=statement)

                if assignment is not None:
                    name = assignment[0]

            if name is None or not any(
                part in name.casefold()
                for part in (
                    "legacy",
                    "deprecated",
                    "compat",
                    "fallback",
                    "backcompat",
                    "backward_compat",
                )
            ):
                continue

            references = self.index.symbol_reference_count(
                module=source.module_name,
                name=name,
                consumer_root=self.config.source_root,
            )

            if references:
                continue

            self._add(
                rule="R005",
                source=source,
                node=statement,
                message=f"Compatibility-looking symbol {name} has no verified project consumer",
                severity=Severity.REVIEW,
                confidence=0.88,
            )

        return None

    def _check_duplicate_branches(self, source: SourceFile) -> None:
        """Detect identical validation treatments and duplicated processing suffixes across branches"""

        for node in ast.walk(source.tree):
            if not isinstance(node, ast.If):
                continue

            if (
                len(node.body) == 1
                and len(node.orelse) == 1
                and same_statement(left=node.body[0], right=node.orelse[0])
            ):
                self._add(
                    rule="R021",
                    source=source,
                    node=node,
                    message="Different validation states receive structurally identical treatment in separate branches",
                    severity=Severity.REVIEW,
                    confidence=0.93,
                )

            common = common_statement_suffix(left=node.body, right=node.orelse)

            if common and branch_prefix_differs(
                left=node.body, right=node.orelse, suffix_length=len(common)
            ):
                first = common[0]
                self._add(
                    rule="R038",
                    source=source,
                    node=first,
                    message=f"Branches duplicate a common processing suffix of {len(common)} statement(s)",
                    severity=Severity.REVIEW,
                    confidence=0.86,
                )

        return None

    def _check_function_order(self, source: SourceFile) -> None:
        """Check local caller and callee definition order"""

        functions = [
            node
            for node in source.tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        names = {node.name: node for node in functions}
        called_by: dict[str, set[str]] = defaultdict(set)
        calls: dict[str, set[str]] = defaultdict(set)

        for function in functions:
            for child in ast.walk(function):
                if not isinstance(child, ast.Call) or not isinstance(child.func, ast.Name):
                    continue

                if child.func.id not in names:
                    continue

                calls[function.name].add(child.func.id)
                called_by[child.func.id].add(function.name)

        for caller, callees in calls.items():
            for callee in callees:
                stack = list(calls.get(callee, set()))
                seen: set[str] = set()
                recursive_cycle = False

                while stack:
                    dependency = stack.pop()

                    if dependency == caller:
                        recursive_cycle = True
                        break

                    if dependency in seen:
                        continue

                    seen.add(dependency)
                    stack.extend(calls.get(dependency, set()))

                if recursive_cycle:
                    continue

                if names[caller].lineno < names[callee].lineno:
                    self._add(
                        rule="R028",
                        source=source,
                        node=names[caller],
                        message=f"{caller} calls {callee}, but the callee is defined below the caller",
                        severity=Severity.REVIEW,
                        confidence=0.90,
                    )

        return None

    def _check_private_module_consumers(self) -> None:
        """Report underscore-prefixed modules imported outside their owning package"""
        source = self.source
        importer = source.module_name

        for target in self.index.imports.get(importer, set()):
            parts = target.split(".")

            for position, part in enumerate(parts):
                if not part.startswith("_") or (part.startswith("__") and part.endswith("__")):
                    continue

                owner = ".".join(parts[:position])

                if importer == owner or importer.startswith(f"{owner}."):
                    continue

                self._add_line(
                    rule="R039",
                    source=source,
                    line=1,
                    column=0,
                    message=f"Private module {target} is imported outside its owning package {owner or '<root>'}",
                    severity=Severity.ERROR,
                    confidence=0.96,
                    evidence=[importer],
                )

        module_parts = source.module_name.split(".")
        private_position = next(
            (
                position
                for position, part in enumerate(module_parts)
                if part.startswith("_") and not (part.startswith("__") and part.endswith("__"))
            ),
            None,
        )

        if private_position is None:
            return

        owner = ".".join(module_parts[:private_position])

        for consumer, targets in self.index.imports.items():
            if source.module_name not in targets:
                continue

            if consumer == owner or consumer.startswith(f"{owner}."):
                continue

            self._add_line(
                rule="R039",
                source=source,
                line=1,
                column=0,
                message=f"Private module {source.module_name} has a consumer outside its owning package",
                severity=Severity.ERROR,
                confidence=0.98,
                evidence=[consumer],
            )

        return None

    def _check_all_exports(self) -> None:
        """Report __all__ declarations without any verified wildcard-import consumer"""
        source = self.source

        for statement in source.tree.body:
            assignment = assignment_name_and_value(statement=statement)

            if assignment is None or assignment[0] != "__all__":
                continue

            if source.module_name not in self.index.wildcard_imports:
                self._add(
                    rule="R040",
                    source=source,
                    node=statement,
                    message="__all__ has no verified wildcard-import consumer inside the project",
                    severity=Severity.REVIEW,
                    confidence=0.82,
                )

        return None

    def _check_wrappers(self, source: SourceFile) -> None:
        """Detect modules that contain only re-exports and no substantive implementation"""

        if source.path.name == "__init__.py":
            return

        statements = []

        for statement in source.tree.body:
            if is_module_docstring_statement(statement=statement):
                continue

            if isinstance(statement, (ast.Import, ast.ImportFrom)):
                statements.append(statement)
                continue

            assignment = assignment_name_and_value(statement=statement)

            if assignment is not None and assignment[0] == "__all__":
                statements.append(statement)
                continue

            return

        if statements:
            self._add(
                rule="R043",
                source=source,
                node=statements[0],
                message="Module contains only imports/re-exports and appears to be a pointless wrapper",
                severity=Severity.REVIEW,
                confidence=0.84,
            )

        return None

    def _check_module_docstring(self, source: SourceFile) -> None:
        """Validate the required module description and exact symbol inventory"""

        docstring = ast.get_docstring(source.tree, clean=False)

        if docstring is None:
            self._add_line(
                rule="R051",
                source=source,
                line=1,
                column=0,
                message="Source file is missing the required English module docstring and inventory",
                severity=Severity.ERROR,
                confidence=1.0,
            )
            return

        if not is_english_text(text=docstring):
            self._add_line(
                rule="R051",
                source=source,
                line=1,
                column=0,
                message="Module docstring contains non-English alphabetic text",
                severity=Severity.ERROR,
                confidence=0.99,
            )

        expected = expected_inventory(tree=source.tree)
        parsed, errors = parse_inventory(docstring=docstring)

        for error in errors:
            self._add_line(
                rule="R051",
                source=source,
                line=1,
                column=0,
                message=error,
                severity=Severity.ERROR,
                confidence=0.96,
            )

        for section, expected_names in expected.items():
            actual_names = parsed.get(section, set())
            missing = expected_names - actual_names
            extra = actual_names - expected_names

            if missing:
                self._add_line(
                    rule="R051",
                    source=source,
                    line=1,
                    column=0,
                    message=f"Module inventory section {section} is missing: {', '.join(sorted(missing))}",
                    severity=Severity.ERROR,
                    confidence=0.99,
                )

            if extra:
                self._add_line(
                    rule="R051",
                    source=source,
                    line=1,
                    column=0,
                    message=f"Module inventory section {section} contains unknown entries: {', '.join(sorted(extra))}",
                    severity=Severity.ERROR,
                    confidence=0.99,
                )

        for section in parsed:
            if section not in expected and parsed[section]:
                self._add_line(
                    rule="R051",
                    source=source,
                    line=1,
                    column=0,
                    message=f"Module inventory contains unnecessary {section} section",
                    severity=Severity.ERROR,
                    confidence=0.94,
                )

        return None

    def _check_error_swallowing(self, source: SourceFile) -> None:
        """Detect exception handlers and suppress contexts that discard errors"""

        for node in ast.walk(source.tree):
            if isinstance(node, ast.ExceptHandler):
                if handler_swallowing_error(handler=node):
                    self._add(
                        rule="R054",
                        source=source,
                        node=node,
                        message="Exception handler discards an error without re-raising or returning an error result",
                        severity=Severity.REVIEW,
                        confidence=0.93,
                    )

            if isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if not isinstance(item.context_expr, ast.Call):
                        continue

                    if call_name(node=item.context_expr.func) != "contextlib.suppress":
                        continue

                    self._add(
                        rule="R054",
                        source=source,
                        node=item.context_expr,
                        message="contextlib.suppress intentionally discards exceptions and conflicts with the no-swallow rule",
                        severity=Severity.REVIEW,
                        confidence=0.96,
                    )

        return None

    def _add(
        self,
        rule: str,
        source: SourceFile,
        node: ast.AST,
        message: str,
        severity: Severity,
        confidence: float,
        evidence: list[str] | None = None,
    ) -> None:
        """Append a finding for one AST node"""

        self.findings.append(
            Finding(
                rule=rule,
                path=source.path,
                line=getattr(node, "lineno", 1),
                column=getattr(node, "col_offset", 0),
                message=message,
                severity=severity,
                confidence=confidence,
                evidence=evidence or [],
            )
        )

        return None

    def _add_token(
        self,
        rule: str,
        source: SourceFile,
        token: tokenize.TokenInfo,
        message: str,
        severity: Severity,
        confidence: float,
    ) -> None:
        """Append a finding for one tokenize token"""

        self.findings.append(
            Finding(
                rule=rule,
                path=source.path,
                line=token.start[0],
                column=token.start[1],
                message=message,
                severity=severity,
                confidence=confidence,
            )
        )

        return None

    def _add_line(
        self,
        rule: str,
        source: SourceFile,
        line: int,
        column: int,
        message: str,
        severity: Severity,
        confidence: float,
        evidence: list[str] | None = None,
    ) -> None:
        """Append a finding at an explicit source position"""

        self.findings.append(
            Finding(
                rule=rule,
                path=source.path,
                line=line,
                column=column,
                message=message,
                severity=severity,
                confidence=confidence,
                evidence=evidence or [],
            )
        )

        return None


def load_cli_names(*, project_root: Path) -> set[str]:
    """Read declared command-line entry-point names from project metadata"""
    pyproject = project_root / "pyproject.toml"

    if not pyproject.exists():
        return set()

    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return set()

    project = data.get("project", {})
    names = set(project.get("scripts", {}))
    project_name = project.get("name")

    if isinstance(project_name, str) and project_name.strip():
        names.add(project_name.strip())

    return {name for name in names if isinstance(name, str) and len(name) >= 2}


def load_dependency_roots(*, project_root: Path) -> set[str]:
    """Read declared dependency roots from project metadata"""
    pyproject = project_root / "pyproject.toml"

    if not pyproject.exists():
        return set()

    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return set()

    project = data.get("project", {})
    dependencies = list(project.get("dependencies", []))

    for group in project.get("optional-dependencies", {}).values():
        dependencies.extend(group)

    roots: set[str] = set()

    for dependency in dependencies:
        if not isinstance(dependency, str):
            continue

        # Matches the leading distribution name before version markers or extras
        match = re.match(r"([A-Za-z0-9_.-]+)", dependency)

        if match:
            roots.add(match.group(1).replace("-", "_").split(".", 1)[0])

    return roots


def find_source_root(*, path: Path, project_root: Path) -> Path:
    """Choose the import root that owns a target Python file"""
    src_root = (project_root / "src").resolve()

    if src_root.is_dir() and path.is_relative_to(src_root):
        return src_root

    return project_root


def assignment_name_and_value(statement: ast.AST) -> tuple[str, ast.AST] | None:
    """Return a simple assigned name and value for module or local assignments"""

    if (
        isinstance(statement, ast.Assign)
        and len(statement.targets) == 1
        and isinstance(statement.targets[0], ast.Name)
    ):
        return statement.targets[0].id, statement.value

    if (
        isinstance(statement, ast.AnnAssign)
        and isinstance(statement.target, ast.Name)
        and statement.value is not None
    ):
        return statement.target.id, statement.value

    return None


def is_literal_tree(node: ast.AST) -> bool:
    """Return whether an AST subtree consists only of literal container structure"""

    if isinstance(node, ast.Constant):
        return True

    if isinstance(node, (ast.Load, ast.Store)):
        return True

    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return all(is_literal_tree(node=item) for item in node.elts)

    if isinstance(node, ast.Dict):
        nodes = [
            item
            for pair in zip(node.keys, node.values, strict=True)
            for item in pair
            if item is not None
        ]
        return all(is_literal_tree(node=item) for item in nodes)

    return False


def is_inlineable_constant(node: ast.AST) -> bool:
    """Return whether a constant expression is safe enough to suggest inlining"""

    if isinstance(node, ast.Constant):
        return True

    if isinstance(node, (ast.Tuple, ast.List, ast.Set, ast.Dict)):
        return all(is_literal_tree(node=child) for child in ast.iter_child_nodes(node))

    if isinstance(node, ast.Call) and call_name(node=node.func) in {"re.compile", "frozenset"}:
        return all(is_literal_tree(node=argument) for argument in node.args)

    return False


def is_constant_candidate(node: ast.AST) -> bool:
    """Return whether a module value looks like a true constant candidate"""

    return isinstance(node, (ast.Constant, ast.Tuple, ast.BinOp)) or is_inlineable_constant(
        node=node
    )


def is_runtime_state(node: ast.AST) -> bool:
    """Return whether a value looks mutable, stateful, or constructed at runtime"""

    if isinstance(node, (ast.List, ast.Dict, ast.Set)):
        return True

    if isinstance(node, ast.Call):
        name = (call_name(node=node.func) or "").casefold()

        if name in {"tuple", "frozenset", "re.compile"}:
            return False

        return True

    return False


def literal_display(node: ast.AST) -> str | None:
    """Return a compact display string for a simple assigned literal"""

    if isinstance(node, ast.Constant):
        value = node.value

        if isinstance(value, (str, int, float, bool, type(None))):
            return str(value)

        return None

    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, (int, float))
    ):
        value = node.operand.value

        if isinstance(node.op, ast.USub):
            return str(-value)

        if isinstance(node.op, ast.UAdd):
            return str(value)

    return None


def contains_literal_text(text: str, literal: str) -> bool:
    """Return whether prose contains a literal as a separate textual token"""

    escaped = re.escape(literal)
    # Matches the literal only when it is not embedded in a larger word token
    return re.search(rf"(?<!\w){escaped}(?!\w)", text) is not None


def module_package(module: str) -> str:
    """Return the owning package of a dotted module"""

    if "." not in module:
        return ""

    return module.rsplit(".", 1)[0]


def is_config_path(path: Path) -> bool:
    """Return whether a file path is visibly owned by configuration"""

    return path.stem in {"config", "configuration", "settings"} or any(
        part in {"config", "configuration", "settings"} for part in path.parts
    )


def strip_comment_marker(comment: str) -> str:
    """Return ordinary comment text without its leading marker"""

    return comment.lstrip("#").strip()


def is_comment_directive(comment: str) -> bool:
    """Return whether a comment is a machine-readable source directive"""

    lowered = comment.casefold().lstrip()
    return any(
        lowered.startswith(prefix)
        for prefix in (
            "# noqa",
            "# type:",
            "# pyright:",
            "# ruff:",
            "# fmt:",
            "# fmt ",
            "# isort:",
            "# pylint:",
            "# mypy:",
        )
    )


def is_decorative_comment(comment: str) -> bool:
    """Return whether a comment is a visual separator or punctuation-wrapped banner"""

    if is_comment_directive(comment=comment):
        return False

    text = strip_comment_marker(comment=comment)

    if not text:
        return False

    # Matches comments made entirely from at least three separator characters
    if re.fullmatch(r"[-=_*#~.]{3,}", text):
        return True

    # Matches text wrapped on both sides by repeated separator characters
    if re.fullmatch(r"[-=_*#~.]{2,}\s*.+?\s*[-=_*#~.]{2,}", text):
        return True

    # Matches a banner that starts with repeated separators before visible text
    if re.match(r"^[-=_*#~.]{3,}\s+\S", text):
        return True

    # Matches a banner that ends with repeated separators after visible text
    if re.search(r"\S\s+[-=_*#~.]{3,}$", text):
        return True

    punctuation = sum(character in "-=_*#~." for character in text)
    return len(text) >= 6 and punctuation / len(text) >= 0.65


def is_english_text(text: str) -> bool:
    """Return whether alphabetic text uses only the Latin script"""

    for character in text:
        if not character.isalpha():
            continue

        name = unicodedata.name(character, "")

        if "LATIN" not in name:
            return False

    return True


def likely_prose(text: str) -> bool:
    """Return whether a string looks like human-readable prose rather than syntax or data"""

    if "\n" in text and len(text.splitlines()) > 6:
        return False

    # Matches URI schemes so URLs are not classified as ordinary prose
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", text):
        return False

    # Matches compact path-like or identifier-like strings without prose spacing
    if re.fullmatch(r"[A-Za-z0-9_./\\:-]+", text):
        return False

    # Matches alphabetic words long enough to indicate natural-language prose
    words = re.findall(r"[A-Za-z]{2,}", text)
    return len(words) >= 2


def ends_with_forbidden_period(text: str) -> bool:
    """Return whether standalone prose ends with a final sentence period"""

    stripped = text.rstrip()

    if not stripped.endswith("."):
        return False

    if stripped.endswith("..."):
        return False

    # Matches common file or domain suffixes whose final period is not sentence punctuation
    if re.search(r"\b(?:py|md|rst|txt|json|yaml|yml|toml|com|org|net)\.$", stripped, re.IGNORECASE):
        return False

    return likely_prose(text=stripped)


def contains_word(text: str, word: str) -> bool:
    """Return whether text contains a case-insensitive whole-word occurrence"""

    # Matches one whole word without accepting adjacent identifier or hyphen characters
    return re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", text, re.IGNORECASE) is not None


def collect_docstring_nodes(tree: ast.AST) -> set[ast.Constant]:
    """Return string nodes that serve as module, class, function, or method docstrings"""

    nodes: set[ast.Constant] = set()

    for owner in ast.walk(tree):
        if not isinstance(owner, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue

        if not owner.body:
            continue

        first = owner.body[0]

        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            nodes.add(first.value)

    return nodes


def inside_function(source: SourceFile, node: ast.AST) -> bool:
    """Return whether a node is nested inside a function or method"""

    current = source.parents.get(node)

    while current is not None:
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return True

        current = source.parents.get(current)

    return False


def enclosing_function(
    source: SourceFile, node: ast.AST
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """Return the closest enclosing function or method"""

    current = source.parents.get(node)

    while current is not None:
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return current

        current = source.parents.get(current)

    return None


def enclosing_class(source: SourceFile, node: ast.AST) -> ast.ClassDef | None:
    """Return the closest enclosing class"""

    current = source.parents.get(node)

    while current is not None:
        if isinstance(current, ast.ClassDef):
            return current

        current = source.parents.get(current)

    return None


def enclosing_class_name(source: SourceFile, node: ast.AST) -> str | None:
    """Return the name of the closest enclosing class"""

    class_node = enclosing_class(source=source, node=node)

    if class_node is None:
        return None

    return class_node.name


def import_node_target(
    index: ProjectIndex, source: SourceFile, node: ast.Import | ast.ImportFrom
) -> str:
    """Return the primary dotted target of an import node"""

    if isinstance(node, ast.Import):
        if node.names:
            return node.names[0].name

        return ""

    return index.resolve_import_from(source=source, node=node)


def imported_roots_in_try(node: ast.Try) -> set[str]:
    """Return top-level package names imported by a try body"""

    roots: set[str] = set()

    for child in ast.walk(ast.Module(body=node.body, type_ignores=[])):
        if isinstance(child, ast.Import):
            roots.update(alias.name.split(".", 1)[0] for alias in child.names)

        if isinstance(child, ast.ImportFrom) and child.module:
            roots.add(child.module.split(".", 1)[0])

    return roots


def exception_type_names(node: ast.AST) -> set[str]:
    """Return simple exception type names from a handler type expression"""

    if isinstance(node, ast.Name):
        return {node.id}

    if isinstance(node, ast.Tuple):
        result: set[str] = set()

        for item in node.elts:
            result.update(exception_type_names(node=item))

        return result

    if isinstance(node, ast.Attribute):
        return {node.attr}

    return set()


def catches_import_error(node: ast.Try) -> bool:
    """Return whether a try statement catches ImportError or ModuleNotFoundError"""

    for handler in node.handlers:
        if handler.type is None:
            return True

        names = exception_type_names(node=handler.type)

        if names.intersection({"ImportError", "ModuleNotFoundError"}):
            return True

    return False


def all_arguments(arguments: ast.arguments) -> list[ast.arg]:
    """Return all declared named arguments excluding variadic pseudo-parameters"""

    return [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]


def positional_parameters(arguments: ast.arguments) -> list[ast.arg]:
    """Return declared parameters that may consume ordinary positional arguments"""

    return [*arguments.posonlyargs, *arguments.args]


def decorator_name(node: ast.AST) -> str | None:
    """Return the final name component of a decorator expression"""

    name = call_name(node=node)

    if not name:
        return None

    return name.rsplit(".", 1)[-1]


def has_interface_sensitive_decorator(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Return whether decorators suggest an externally constrained function signature"""

    sensitive = {"abstractmethod", "override", "overload", "staticmethod", "classmethod"}
    return any((decorator_name(node=item) or "") in sensitive for item in node.decorator_list)


def is_interface_sensitive_name(name: str) -> bool:
    """Return whether a function name commonly participates in a fixed Python protocol"""

    return name.startswith("__") and name.endswith("__")


def is_ellipsis_expr(statement: ast.Expr) -> bool:
    """Return whether an expression statement is an ellipsis placeholder"""

    return isinstance(statement.value, ast.Constant) and statement.value.value is Ellipsis


def is_yield_node(node: ast.AST) -> bool:
    """Return whether an AST node is a yield operation"""

    return isinstance(node, (ast.Yield, ast.YieldFrom))


def is_irrefutable_match_case(case: ast.match_case) -> bool:
    """Return whether a match case acts as an unconditional catch-all"""

    return (
        isinstance(case.pattern, ast.MatchAs)
        and case.pattern.pattern is None
        and case.guard is None
    )


def block_terminates(statements: list[ast.stmt]) -> bool:
    """Return whether every reachable path through a statement list terminates explicitly"""

    if not statements:
        return False

    for statement in statements:
        if statement_terminates(statement=statement):
            return True

    return False


def statement_terminates(statement: ast.stmt) -> bool:
    """Return whether a statement guarantees explicit function termination"""

    if isinstance(statement, (ast.Return, ast.Raise)):
        return True

    if isinstance(statement, ast.If):
        return (
            bool(statement.orelse)
            and block_terminates(statements=statement.body)
            and block_terminates(statements=statement.orelse)
        )

    if isinstance(statement, ast.Match):
        has_irrefutable = any(is_irrefutable_match_case(case=case) for case in statement.cases)
        return has_irrefutable and all(
            block_terminates(statements=case.body) for case in statement.cases
        )

    if isinstance(statement, ast.Try):
        if statement.finalbody and block_terminates(statements=statement.finalbody):
            return True

        body_terminal = block_terminates(statements=statement.body)
        handlers_terminal = bool(statement.handlers) and all(
            block_terminates(statements=handler.body) for handler in statement.handlers
        )
        else_terminal = not statement.orelse or block_terminates(statements=statement.orelse)
        return body_terminal and handlers_terminal and else_terminal

    return False


def loop_stores_exception(loop: ast.For | ast.While, name: str) -> bool:
    """Return whether a loop stores a caught exception in a named variable"""

    for child in ast.walk(loop):
        if not isinstance(child, ast.ExceptHandler) or child.name is None:
            continue

        caught_name = child.name

        for statement in child.body:
            if isinstance(statement, ast.Assign):
                if any(
                    isinstance(target, ast.Name) and target.id == name
                    for target in statement.targets
                ):
                    if isinstance(statement.value, ast.Name) and statement.value.id == caught_name:
                        return True

    return False


def is_trivial_direct_expression(node: ast.AST) -> bool:
    """Return whether an expression is simple enough to question a one-use alias"""

    if isinstance(node, (ast.Name, ast.Attribute, ast.Constant)):
        return True

    if isinstance(node, ast.Subscript) and isinstance(node.value, (ast.Name, ast.Attribute)):
        return True

    return False


def visibly_immutable_getter_value(node: ast.AST | None) -> bool:
    """Return whether a getter visibly returns an immutable value without inference"""

    if isinstance(node, ast.Constant):
        return True

    if isinstance(node, ast.Name):
        return node.id.isupper()

    if isinstance(node, ast.Attribute):
        return node.attr.isupper()

    return False


def name_loaded_in(node: ast.AST, name: str) -> bool:
    """Return whether a statement loads a specified local name"""

    return any(
        isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load) and child.id == name
        for child in ast.walk(node)
    )


def logger_level(call: ast.Call) -> str | None:
    """Return a recognized logger method level for one call"""

    if not isinstance(call.func, ast.Attribute):
        return None

    if not isinstance(call.func.value, ast.Name) or call.func.value.id != "logger":
        return None

    if call.func.attr not in {
        "trace",
        "debug",
        "info",
        "success",
        "warning",
        "error",
        "critical",
        "exception",
    }:
        return None

    return call.func.attr


def literal_string(node: ast.AST) -> str | None:
    """Return a literal string value when an expression is statically a plain string"""

    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value

    return None


def has_logging_placeholder(text: str) -> bool:
    """Return whether logger text contains percent or brace placeholders"""

    # Matches percent-style or brace-style interpolation placeholders in logger messages
    return bool(re.search(r"%(?:s|r|d|i|f|x|o|e|g|c)|\{[A-Za-z0-9_]*\}", text))


def child_suites(parent: ast.AST) -> list[list[ast.stmt]]:
    """Return direct statement suites owned by one AST node"""

    suites: list[list[ast.stmt]] = []

    for field_name in ("body", "orelse", "finalbody"):
        value = getattr(parent, field_name, None)

        if isinstance(value, list) and all(isinstance(item, ast.stmt) for item in value):
            suites.append(value)

    if isinstance(parent, ast.Try):
        suites.extend(handler.body for handler in parent.handlers)

    if isinstance(parent, ast.Match):
        suites.extend(case.body for case in parent.cases)

    return suites


def control_prefix_boundary_line(source: SourceFile, line: int) -> int:
    """Return the first line of a contiguous comment group attached to a control statement"""

    boundary = line

    while boundary > 1:
        previous = source.line_text(boundary - 1)

        # Matches a comment-only line attached directly above a control statement
        if not re.match(r"^\s*#", previous):
            break

        boundary -= 1

    return boundary


def repeated_normalizations(node: ast.AST) -> list[ast.Call]:
    """Return repeated normalization calls within a condition or comprehension"""

    groups: dict[str, list[ast.Call]] = defaultdict(list)

    for child in ast.walk(node):
        if not isinstance(child, ast.Call) or not isinstance(child.func, ast.Attribute):
            continue

        if child.func.attr not in NORMALIZATION_METHODS:
            continue

        groups[ast.dump(child, include_attributes=False)].append(child)

    duplicates: list[ast.Call] = []

    for calls in groups.values():
        if len(calls) > 1:
            duplicates.extend(calls[1:])

    return duplicates


def expression_text(node: ast.AST) -> str:
    """Return a context-insensitive textual form for an expression"""

    return ast.unparse(node)


def is_length_limit_test(test: ast.AST, target: ast.AST, limit: ast.AST) -> bool:
    """Return whether a condition compares len(target) against the same slice limit"""

    if not isinstance(test, ast.Compare) or len(test.ops) != 1 or len(test.comparators) != 1:
        return False

    if not isinstance(test.ops[0], (ast.Gt, ast.GtE)):
        return False

    left = test.left
    right = test.comparators[0]

    if not isinstance(left, ast.Call) or call_name(node=left.func) != "len" or len(left.args) != 1:
        return False

    return expression_text(node=left.args[0]) == expression_text(node=target) and expression_text(
        node=right
    ) == expression_text(node=limit)


def redundant_slice_guard(*, node: ast.If) -> bool:
    """Report whether an if statement only protects a safe limiting slice"""

    if (
        node.orelse
        or len(node.body) != 1
        or not isinstance(node.body[0], (ast.Assign, ast.AnnAssign))
    ):
        return False

    assignment = node.body[0]
    target: ast.AST | None = None
    value: ast.AST | None = None

    if isinstance(assignment, ast.Assign) and len(assignment.targets) == 1:
        target = assignment.targets[0]
        value = assignment.value

    if isinstance(assignment, ast.AnnAssign):
        target = assignment.target
        value = assignment.value

    if (
        target is None
        or value is None
        or not isinstance(value, ast.Subscript)
        or not isinstance(value.slice, ast.Slice)
    ):
        return False

    if value.slice.lower is not None or value.slice.step is not None or value.slice.upper is None:
        return False

    if expression_text(node=target) != expression_text(node=value.value):
        return False

    return is_length_limit_test(test=node.test, target=target, limit=value.slice.upper)


def cancels_directly(node: ast.BinOp) -> bool:
    """Return whether a direct multiply/divide or add/subtract pair cancels itself"""

    if (
        isinstance(node.op, ast.Div)
        and isinstance(node.left, ast.BinOp)
        and isinstance(node.left.op, ast.Mult)
    ):
        return ast.dump(node.left.right, include_attributes=False) == ast.dump(
            node.right, include_attributes=False
        )

    if (
        isinstance(node.op, ast.Sub)
        and isinstance(node.left, ast.BinOp)
        and isinstance(node.left.op, ast.Add)
    ):
        return ast.dump(node.left.right, include_attributes=False) == ast.dump(
            node.right, include_attributes=False
        )

    if (
        isinstance(node.op, ast.Add)
        and isinstance(node.left, ast.BinOp)
        and isinstance(node.left.op, ast.Sub)
    ):
        return ast.dump(node.left.right, include_attributes=False) == ast.dump(
            node.right, include_attributes=False
        )

    return False


def is_empty_string(node: ast.AST) -> bool:
    """Return whether an expression is exactly an empty string literal"""

    return isinstance(node, ast.Constant) and node.value == ""


def parameter_annotation(
    function: ast.FunctionDef | ast.AsyncFunctionDef, name: str
) -> ast.AST | None:
    """Return the annotation for a named parameter when present"""

    for argument in all_arguments(arguments=function.args):
        if argument.arg == name:
            return argument.annotation

    return None


def annotation_allows_none(annotation: ast.AST) -> bool:
    """Return whether an annotation visibly admits None"""

    text = ast.unparse(annotation).replace(" ", "")
    lowered = text.casefold()
    return "none" in lowered or "optional[" in lowered


def none_guarded_name(test: ast.AST) -> str | None:
    """Return a name compared with None by an if condition"""

    if not isinstance(test, ast.Compare) or len(test.ops) != 1 or len(test.comparators) != 1:
        return None

    if not isinstance(test.ops[0], (ast.Is, ast.IsNot)):
        return None

    left = test.left
    right = test.comparators[0]

    if isinstance(left, ast.Name) and isinstance(right, ast.Constant) and right.value is None:
        return left.id

    if isinstance(right, ast.Name) and isinstance(left, ast.Constant) and left.value is None:
        return right.id

    return None


def same_statement(left: ast.stmt, right: ast.stmt) -> bool:
    """Return whether two statements have the same AST structure"""

    return ast.dump(left, include_attributes=False) == ast.dump(right, include_attributes=False)


def common_statement_suffix(left: list[ast.stmt], right: list[ast.stmt]) -> list[ast.stmt]:
    """Return the structurally identical suffix shared by two branch bodies"""

    common: list[ast.stmt] = []

    for left_statement, right_statement in zip(reversed(left), reversed(right), strict=False):
        if not same_statement(left=left_statement, right=right_statement):
            break

        common.append(left_statement)

    common.reverse()
    return common


def branch_prefix_differs(left: list[ast.stmt], right: list[ast.stmt], suffix_length: int) -> bool:
    """Return whether branches differ before a shared processing suffix"""

    return len(left) > suffix_length or len(right) > suffix_length


def is_module_docstring_statement(statement: ast.stmt) -> bool:
    """Return whether a statement is a plain string expression suitable as a module docstring"""

    return (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and isinstance(statement.value.value, str)
    )


def expected_inventory(tree: ast.Module) -> dict[str, set[str]]:
    """Build the exact symbol names required by the module inventory rule"""

    expected: dict[str, set[str]] = {}
    constants: set[str] = set()
    objects: set[str] = set()
    classes: set[str] = set()
    functions: set[str] = set()

    for statement in tree.body:
        assignment = assignment_name_and_value(statement=statement)

        if assignment is not None:
            name, value = assignment

            if name == "__all__":
                continue

            if (
                name.isupper()
                and is_constant_candidate(node=value)
                and not is_runtime_state(node=value)
            ):
                constants.add(name)
            else:
                objects.add(name)

        if isinstance(statement, ast.ClassDef):
            classes.add(statement.name)

            for child in statement.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    classes.add(f"{statement.name}.{child.name}")

        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.add(statement.name)

    if constants:
        expected["Constants"] = constants

    if objects:
        expected["Objects"] = objects

    if classes:
        expected["Classes"] = classes

    if functions:
        expected["Functions"] = functions

    return expected


def count_sentences(text: str) -> int:
    """Return a conservative sentence count for inventory descriptions"""

    stripped = text.strip()

    if not stripped:
        return 0

    # Matches sentence-ending punctuation followed by whitespace or end of text
    boundaries = re.findall(r"[.!?]+(?=\s|$)", stripped)

    if not boundaries:
        return 1

    return len(boundaries)


def parse_inventory(docstring: str) -> tuple[dict[str, set[str]], list[str]]:
    """Parse the strict module inventory format and return structural errors"""

    valid_sections = {"Constants", "Objects", "Classes", "Functions"}
    parsed: dict[str, set[str]] = defaultdict(set)
    errors: list[str] = []
    lines = docstring.splitlines()

    if not lines or not lines[0].strip():
        errors.append("Module docstring must begin with a one-sentence English file description")
        return parsed, errors

    description = lines[0].strip()

    if not is_english_text(text=description):
        errors.append("Module description must be English")

    if ";" in description:
        errors.append(
            "Module description must be exactly one sentence without semicolon-joined prose"
        )

    section: str | None = None
    current_class: str | None = None
    seen_sections: list[str] = []
    section_order = ["Constants", "Objects", "Classes", "Functions"]

    for line in lines[1:]:
        if not line.strip():
            continue

        stripped = line.strip()

        if stripped.endswith(":") and stripped[:-1] in valid_sections:
            section = stripped[:-1]

            if section in seen_sections:
                errors.append(f"Duplicate module inventory section {section}")
            else:
                seen_sections.append(section)

            current_class = None
            continue

        if section is None:
            errors.append(
                f"Unexpected module docstring content outside an inventory section: {stripped!r}"
            )
            continue

        # Matches one indented inventory symbol followed by its prose description
        match = re.fullmatch(r"(\s+)([A-Za-z_][A-Za-z0-9_]*)\s+-\s+(.+)", line)

        if match is None:
            errors.append(f"Invalid {section} inventory entry format: {stripped!r}")
            continue

        indentation, name, description_text = match.groups()
        indentation_width = len(indentation.expandtabs(4))

        if indentation_width == 4:
            key = name

            if section == "Classes":
                current_class = name
        elif indentation_width == 8 and section == "Classes" and current_class:
            key = f"{current_class}.{name}"
        else:
            errors.append(f"Invalid indentation for {section} entry {name}")
            continue

        parsed[section].add(key)

        if not is_english_text(text=description_text):
            errors.append(f"Inventory description for {key} must be English")

        if description_text.rstrip().endswith("."):
            errors.append(f"Inventory description for {key} must not end with a period")

        if ";" in description_text:
            errors.append(f"Inventory description for {key} must not join prose with a semicolon")

        if count_sentences(text=description_text) != 1:
            errors.append(f"Inventory description for {key} must contain exactly one sentence")

    expected_order = [name for name in section_order if name in seen_sections]

    if seen_sections != expected_order:
        errors.append(
            "Module inventory sections must appear in Constants, Objects, Classes, Functions order"
        )

    return dict(parsed), errors


def statement_is_logging_only(statement: ast.stmt) -> bool:
    """Return whether a statement only calls the project logger"""

    if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
        return False

    return logger_level(call=statement.value) is not None


def handler_swallowing_error(handler: ast.ExceptHandler) -> bool:
    """Return whether an exception handler visibly discards the caught error"""

    if not handler.body:
        return True

    if any(
        isinstance(child, ast.Raise) for statement in handler.body for child in ast.walk(statement)
    ):
        return False

    if len(handler.body) == 1 and isinstance(handler.body[0], (ast.Pass, ast.Continue)):
        return True

    if len(handler.body) == 1 and isinstance(handler.body[0], ast.Return):
        returned = handler.body[0].value

        if returned is None or isinstance(returned, ast.Constant):
            return True

    if all(statement_is_logging_only(statement=statement) for statement in handler.body):
        return True

    return False


def is_numeric_composition(node: ast.BinOp) -> bool:
    """Return whether a binary expression composes at least two numeric literals"""

    allowed_ops = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Pow)

    if not isinstance(node.op, allowed_ops):
        return False

    values = [
        child
        for child in ast.walk(node)
        if isinstance(child, ast.Constant)
        and isinstance(child.value, (int, float))
        and not isinstance(child.value, bool)
    ]

    if len(values) < 2:
        return False

    for child in ast.walk(node):
        if isinstance(child, ast.BinOp) and not isinstance(child.op, allowed_ops):
            return False

        if isinstance(child, (ast.Call, ast.Attribute, ast.Subscript, ast.Compare, ast.BoolOp)):
            return False

    return True


def inside_safe_limit_guard(source: SourceFile, node: ast.AST) -> bool:
    """Return whether a logger call is nested in an if that also applies a limiting slice"""

    current = source.parents.get(node)

    while current is not None:
        if isinstance(current, ast.If):
            for statement in current.body:
                assignment = assignment_name_and_value(statement=statement)

                if assignment is None:
                    continue

                _, value = assignment

                if (
                    isinstance(value, ast.Subscript)
                    and isinstance(value.slice, ast.Slice)
                    and value.slice.upper is not None
                ):
                    return True

            return False

        current = source.parents.get(current)

    return False


def find_definition_colon(line: str) -> int | None:
    """Find the suite colon for a one-line function definition while ignoring annotations and defaults"""

    depth = 0
    in_string = False
    quote = ""
    escaped = False

    for index, character in enumerate(line):
        if in_string:
            if escaped:
                escaped = False
                continue

            if character == "\\":
                escaped = True
                continue

            if character == quote:
                in_string = False

            continue

        if character in {"'", '"'}:
            in_string = True
            quote = character
            continue

        if character in "([{":
            depth += 1
            continue

        if character in ")]}":
            depth -= 1
            continue

        if character == ":" and depth == 0:
            return index

    return None


def analyze_python_file(*, path: Path, project_root: Path) -> list[Finding]:
    """Run repository diagnostics for one Python file"""
    path = path.resolve()
    project_root = project_root.resolve()
    source_root = find_source_root(path=path, project_root=project_root)
    index = get_project_index(root=source_root, project_root=project_root)
    source = index.files.get(path)

    if source is None:
        try:
            source = SourceFile.load(path=path, root=source_root)
        except SyntaxError as error:
            return [
                Finding(
                    rule="PYTHON",
                    path=path,
                    line=error.lineno or 1,
                    column=max(0, (error.offset or 1) - 1),
                    message=f"SyntaxError: {error.msg}",
                    severity=Severity.ERROR,
                )
            ]
        except (OSError, UnicodeDecodeError) as error:
            return [
                Finding(
                    rule="PYTHON",
                    path=path,
                    line=1,
                    column=0,
                    message=f"Unable to parse Python source: {error}",
                    severity=Severity.ERROR,
                )
            ]

    config = AnalyzerConfig(
        project_root=project_root,
        source_root=source_root,
        target=path,
        cli_names=load_cli_names(project_root=project_root),
        dependency_roots=load_dependency_roots(project_root=project_root),
    )
    return Analyzer(config=config, index=index, source=source).run()


def analyze_documentation_file(*, path: Path) -> list[Finding]:
    """Check one documentation file for English-only text"""

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return [
            Finding(
                rule="R049",
                path=path,
                line=1,
                column=0,
                message=f"Unable to read documentation: {error}",
                severity=Severity.ERROR,
            )
        ]

    findings: list[Finding] = []

    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip() or is_english_text(text=line):
            continue

        findings.append(
            Finding(
                rule="R049",
                path=path,
                line=line_number,
                column=0,
                message="Project documentation contains non-English alphabetic text",
                severity=Severity.ERROR,
                confidence=0.99,
            )
        )

    return findings
