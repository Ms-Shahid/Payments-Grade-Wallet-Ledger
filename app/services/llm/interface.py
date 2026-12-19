"""
LLM provider protocol.

All business logic imports only this interface — never a concrete provider.
"""

from typing import Protocol


class LLMProvider(Protocol):
    def complete(self, system_prompt: str, user_message: str) -> str:
        """
        Send a chat completion request and return the assistant's reply as a
        plain string.

        Args:
            system_prompt: The system message.
            user_message: The user message.

        Returns:
            The model's text response.
        """
        ...
