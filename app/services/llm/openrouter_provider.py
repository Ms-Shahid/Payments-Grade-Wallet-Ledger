"""
OpenRouter LLM provider.

Uses httpx to call the OpenRouter chat completions API with the
meta-llama/llama-3.1-8b-instruct:free model (cheapest available).
"""

import httpx

from app.config import settings

OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_MODEL = "meta-llama/llama-3.1-8b-instruct:free"


class OpenRouterProvider:
    def complete(self, system_prompt: str, user_message: str) -> str:
        """
        POST to OpenRouter and return the assistant message content.

        Raises:
            httpx.HTTPStatusError: if the API returns a non-2xx status.
        """
        response = httpx.post(
            OPENROUTER_API_URL,
            headers={
                "Authorization": f"Bearer {settings.OPENROUTER_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "model": OPENROUTER_MODEL,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message},
                ],
            },
            timeout=30,
        )
        response.raise_for_status()
        data = response.json()
        return data["choices"][0]["message"]["content"]
