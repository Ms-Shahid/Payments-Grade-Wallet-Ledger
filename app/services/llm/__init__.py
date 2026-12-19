"""
LLM provider factory.

Call get_llm_provider() once at startup.  Business logic receives the provider
through FastAPI dependency injection and calls only the LLMProvider.complete()
interface.
"""

from app.config import settings
from app.services.llm.interface import LLMProvider


def get_llm_provider() -> LLMProvider:
    """
    Return the configured LLM provider instance.

    Reads settings.LLM_PROVIDER:
        'mock'       → MockProvider (for tests — no network, no API key)
        'openrouter' → OpenRouterProvider (default)
        'openai'     → OpenAIProvider
    """
    provider_name = settings.LLM_PROVIDER.lower()

    if provider_name == "mock":
        from app.services.llm.mock_provider import MockProvider
        return MockProvider()

    if provider_name == "openrouter":
        from app.services.llm.openrouter_provider import OpenRouterProvider
        return OpenRouterProvider()

    if provider_name == "openai":
        from app.services.llm.openai_provider import OpenAIProvider
        return OpenAIProvider()

    raise ValueError(
        f"Unknown LLM_PROVIDER '{provider_name}'. "
        "Valid values: mock, openrouter, openai."
    )
