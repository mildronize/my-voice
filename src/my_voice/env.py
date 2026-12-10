"""The environment given to every child process (claude and plugins), contract section 7."""
from collections.abc import Mapping


def child_env(parent: Mapping[str, str], extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The parent's environment without crew or Claude Code session variables, plus `extra`.

    Without this a `claude` or `fleet` child would act as whichever agent started my-voice."""
    env = {k: v for k, v in parent.items()
           if not (k.startswith(("TYP_", "CLAUDE_CODE_")) or k in ("CLAUDECODE", "CLAUDE_CONFIG_DIR"))}
    env.update(extra or {})
    return env
