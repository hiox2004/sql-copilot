"""User feedback loop: an append-only log of thumbs up/down, and a promotion path into the
example store.

Feedback text is UNTRUSTED. `store` only records it (after size caps and control-character
stripping). `promote` is the only way it can reach the example store, and only after a human has
reviewed it (set by the CLI, never by the API) and it passes every safety rule.
"""
