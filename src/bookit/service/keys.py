"""Checking an Anthropic API key before it is saved."""

from __future__ import annotations

import anthropic


def check_anthropic_key(key: str) -> tuple[bool, str | None]:
    """Returns (usable, warning).

    A key the API rejects as invalid is not usable. When the API cannot be
    reached, or answers with anything but a clear yes or no, the key is saved
    anyway with a warning: the first article will tell for sure.
    """
    client = anthropic.Anthropic(api_key=key, max_retries=0, timeout=15.0)
    try:
        client.models.list(limit=1)
    except anthropic.AuthenticationError:
        return False, None
    except anthropic.APIStatusError as e:
        return True, f"Saved, but Anthropic answered {e.status_code} when checking it, so it isn't verified yet."
    except anthropic.APIConnectionError:
        return True, "Saved, but Anthropic couldn't be reached to check it, so it isn't verified yet."
    finally:
        client.close()
    return True, None
