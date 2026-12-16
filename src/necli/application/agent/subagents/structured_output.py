import json
from dataclasses import dataclass

from jsonschema.exceptions import SchemaError, best_match
from jsonschema.protocols import Validator
from jsonschema.validators import Draft202012Validator, validator_for
from referencing import Registry


def response_validator(*, schema: dict[str, object] | bool) -> Validator:
    """Check a workflow response schema and build a validator without external retrieval"""
    validator_class = Draft202012Validator

    if isinstance(schema, dict) and "$schema" in schema:
        validator_class = validator_for(schema=schema, default=None)

    if validator_class is None:
        raise ValueError("Unsupported JSON Schema dialect")

    if schema is False:
        raise ValueError("The false schema does not accept any response")

    try:
        validator_class.check_schema(schema=schema)
    except SchemaError as error:
        raise ValueError(error.message) from error

    if (isinstance(schema, dict) and schema.get("type") == "object" and "$ref" not in schema
            and schema.get("additionalProperties") is False and not schema.get("patternProperties")):
        forbidden = set(schema.get("required", ())) - schema.get("properties", {}).keys()

        if forbidden:
            raise ValueError(f"Required properties are forbidden by additionalProperties: {', '.join(sorted(forbidden))}")

    return validator_class(schema=schema, registry=Registry())


@dataclass(slots=True)
class StructuredOutputGuard:
    """Validate complete JSON responses and bound format corrections"""

    validator: Validator
    pending_message: str | None = None
    output: object = None
    failures: int = 0

    def should_continue(self, *, text: str, called_tools: bool) -> bool:
        """Continue after tools or request a correction for invalid JSON"""
        if called_tools:
            return True

        try:
            output = json.loads(s=text)
            json.dumps(obj=output, allow_nan=False)
        except ValueError as error:
            issue = f"Invalid JSON: {error}"
        else:
            error = best_match(errors=self.validator.iter_errors(instance=output))

            if error is None:
                self.output = output
                return False

            issue = f"{error.json_path}: {error.message}"

        self.failures += 1
        issue = issue[:1000]

        if self.failures >= 5:
            raise ValueError(f"Structured output failed validation after {self.failures} attempts: {issue}")

        self.pending_message = f"Return a single JSON value matching the response schema, without Markdown fences. Validation error: {issue}"
        return True
