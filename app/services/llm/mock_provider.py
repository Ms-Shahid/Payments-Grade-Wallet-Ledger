"""
Mock LLM provider for testing.

No network calls, no API key required.  Inspects the user_message string to
return deterministic responses that match the shapes the application expects.
"""


class MockProvider:
    def complete(self, system_prompt: str, user_message: str) -> str:
        """
        Return a fixed JSON string based on keywords in user_message.

        - 'classify' or 'fraud'  → fraud-analysis response
        - 'parse' or 'question'  → statement-ask parse response
        - anything else          → 'Mock response'
        """
        lower = user_message.lower()
        if "classify" in lower or "fraud" in lower:
            return (
                '{"label": "likely_ok", '
                '"explanation": "Mock: transfer appears normal. No suspicious pattern detected."}'
            )
        if "parse" in lower or "question" in lower:
            return (
                '{"type": 1, "counterparty": "Rahul", '
                '"from": "2024-01-01", "to": "2024-12-31"}'
            )
        return "Mock response"
