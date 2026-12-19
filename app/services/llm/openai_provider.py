"""
OpenAI LLM provider.

Uses the official openai Python SDK with the gpt-4o-mini model.
"""

import openai

from app.config import settings


class OpenAIProvider:
    def complete(self, system_prompt: str, user_message: str) -> str:
        """
        Call the OpenAI chat completions API and return the assistant's reply.

        Raises:
            openai.OpenAIError: on API or authentication errors.
        """
        client = openai.OpenAI(api_key=settings.OPENAI_API_KEY)
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
        )
        return response.choices[0].message.content
