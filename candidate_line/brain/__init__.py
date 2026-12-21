from typing import Any

from candidate_line.brain.provider import (
    AnthropicMessagesBrain,
    BedrockConverseBrain,
    Brain,
    EchoBrain,
    Message,
    Reply,
    ToolCall,
    ToolResult,
    ToolSpec,
    make_brain,
)

# The check's names load on first use: an eager import here would load candidate_line.brain.check once as the
# package's and again as __main__ under `python -m candidate_line.brain.check`, with runpy's warning.
_CHECK_NAMES = ("BrainWatch", "CheckResult", "check_brain")


def __getattr__(name: str) -> Any:
    if name in _CHECK_NAMES:
        from candidate_line.brain import check

        return getattr(check, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AnthropicMessagesBrain",
    "BedrockConverseBrain",
    "Brain",
    "BrainWatch",
    "CheckResult",
    "EchoBrain",
    "Message",
    "Reply",
    "ToolCall",
    "ToolResult",
    "ToolSpec",
    "check_brain",
    "make_brain",
]
