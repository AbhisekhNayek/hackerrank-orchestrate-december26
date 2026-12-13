"""Keep per-case usage additive across local resumes."""

from collections import Counter

from providers.gemini import TOKEN_FIELDS, GeminiProvider

COUNTERS = ("api_calls", "cache_hits", "calls_with_usage", "calls_without_usage")
BREAKDOWNS = ("failed_attempts", "token_field_observations")


def usage_snapshot(provider: GeminiProvider | None) -> dict:
    return provider.usage_summary() if provider else {
        **dict.fromkeys(COUNTERS, 0), **dict.fromkeys(TOKEN_FIELDS, None),
        **{name: {} for name in BREAKDOWNS},
    }


def usage_delta(before: dict, after: dict) -> dict:
    observations = Counter(after["token_field_observations"]) - Counter(before["token_field_observations"])
    return {
        **{key: after[key] - before[key] for key in COUNTERS},
        **{key: (after[key] - (before[key] or 0)) if observations[key] else None for key in TOKEN_FIELDS},
        "token_field_observations": dict(observations),
        "failed_attempts": dict(Counter(after["failed_attempts"]) - Counter(before["failed_attempts"])),
    }


def combine_usage(rows) -> dict:
    usage = usage_snapshot(None)
    for row in rows:
        for key in COUNTERS:
            usage[key] += row[key]
        for key in TOKEN_FIELDS:
            if row[key] is not None:
                usage[key] = (usage[key] or 0) + row[key]
        for key in BREAKDOWNS:
            usage[key] = dict(Counter(usage[key]) + Counter(row[key]))
    return usage
