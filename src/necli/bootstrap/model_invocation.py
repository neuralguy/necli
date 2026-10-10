from collections.abc import Callable

from necli.application.conversation import ApiSession
from necli.application.model_helpers import ModelHelperService
from necli.application.model_routes import ModelRouteResolver
from necli.application.prompts.helpers import (
    IMAGE_DESCRIPTION_PROMPT,
    build_poke_prompt,
    build_recap_prompt,
)
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.model import ModelGateway


def build_api_session(
    *,
    provider_id: str,
    model_id: str,
    gateway: ModelGateway,
    read_images: Callable[..., list[dict]] | None = None,
) -> ApiSession:
    """Create an application model session with its injected gateway"""
    return ApiSession(
        provider_id=provider_id, model_id=model_id, gateway=gateway, read_images=read_images
    )


def create_model_helpers(
    *,
    session: ApiSession,
    routes: ModelRouteResolver,
    diagnostics: DiagnosticSink,
    read_images: Callable[..., list[dict]],
) -> ModelHelperService:
    """Create helper workflows from their session and required collaborators"""
    return ModelHelperService(
        session=session,
        routes=routes,
        diagnostics=diagnostics,
        read_images=read_images,
        build_poke_prompt=build_poke_prompt,
        build_recap_prompt=build_recap_prompt,
        image_description_prompt=IMAGE_DESCRIPTION_PROMPT,
    )
