from necli.application.model_routes import ModelRouteResolver
from necli.application.providers.service import ProviderService
from necli.core.ports.settings import SettingsPort


def create_model_route_resolver(
    *, settings: SettingsPort, providers: ProviderService
) -> ModelRouteResolver:
    """Build a model route resolver from supplied settings and provider service"""
    return ModelRouteResolver(settings=settings, providers=providers)
