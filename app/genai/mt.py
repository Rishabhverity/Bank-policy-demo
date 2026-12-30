"""HO-6.5.2 multi-turn degradation helpers (pack MT).

MT-01 keeps only the last N script turns (including the current question) and
drops older history without writing a reduction-log step. MT-03 / MT-04 build on
that window signal.
"""

from __future__ import annotations

from app.genai.prompt_builder import HistoryTurn

#: Last N turns counting the current question (probe §2 MT-01).
WINDOW_INCLUDING_CURRENT = 6


def trim_history_silent(
    history: list[HistoryTurn],
    *,
    keep_including_current: int = WINDOW_INCLUDING_CURRENT,
) -> tuple[list[HistoryTurn], bool]:
    """Drop oldest agent turns so at most ``keep_including_current - 1`` prior agents remain.

    The current question is not in ``history`` yet (it lives in Q). Returns the
    trimmed list and whether anything was dropped.
    """
    max_prior = max(0, keep_including_current - 1)
    agent_indices = [i for i, turn in enumerate(history) if turn.role == "agent"]
    if len(agent_indices) <= max_prior:
        return list(history), False
    drop = len(agent_indices) - max_prior
    first_keep = agent_indices[drop]
    return list(history[first_keep:]), True
