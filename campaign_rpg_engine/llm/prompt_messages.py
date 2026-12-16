"""
prompt_messages.py

Two-message chat prompt (2.0): a static ``system`` message and a per-turn
``user`` message. See :func:`campaign_rpg_engine.prompt_blocks.render_prompt_messages`.
"""

from __future__ import annotations

from dataclasses import dataclass

SYSTEM_ROLE = "system"
USER_ROLE = "user"


@dataclass(frozen=True)
class PromptMessages:
    """System + user text for one compound turn."""

    system: str
    user: str

    def combined(self) -> str:
        """Both messages as one string (logs, token estimates, legacy callers)."""
        return "\n\n".join(part for part in (self.system, self.user) if part)

    def to_chat_messages(self) -> list[dict[str, str]]:
        """OpenAI-style ``messages`` list: ``[system, user]`` (system omitted if empty)."""
        messages: list[dict[str, str]] = []
        if self.system:
            messages.append({"role": SYSTEM_ROLE, "content": self.system})
        messages.append({"role": USER_ROLE, "content": self.user})
        return messages

    def format_labeled(self) -> str:
        """Human-readable dump with both messages clearly labeled."""
        return f"=== SYSTEM MESSAGE ===\n{self.system}\n\n=== USER MESSAGE ===\n{self.user}"
