"""Serialization helpers for archived member samples / history datasets."""

from __future__ import annotations

from dataclasses import fields
import math
from typing import Any

from ..models import FollowForumRecord, ForumMemberSample, UserProfile


def _filter_kwargs(cls: type, data: dict[str, Any]) -> dict[str, Any]:
    allowed = {f.name for f in fields(cls)}
    return {k: v for k, v in data.items() if k in allowed}


def profile_to_dict(profile: UserProfile) -> dict[str, Any]:
    return profile.to_dict()


def profile_from_dict(data: dict[str, Any]) -> UserProfile:
    return UserProfile(**_filter_kwargs(UserProfile, data))


def follow_to_dict(record: FollowForumRecord) -> dict[str, Any]:
    return record.to_dict()


def follow_from_dict(data: dict[str, Any]) -> FollowForumRecord:
    return FollowForumRecord(**_filter_kwargs(FollowForumRecord, data))


def _safe_weight(value: Any) -> float:
    try:
        weight = float(value)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(weight) or weight <= 0:
        return 0.0  # preserve explicit zero/invalid-zero semantics
    return weight


def sample_to_dict(sample: ForumMemberSample) -> dict[str, Any]:
    return {
        "profile": profile_to_dict(sample.profile),
        "target_forum_level": sample.target_forum_level,
        "privacy_hidden": sample.privacy_hidden,
        "weight": sample.weight,
        "followed_forums": [follow_to_dict(f) for f in sample.followed_forums],
    }


def sample_from_dict(data: dict[str, Any]) -> ForumMemberSample:
    return ForumMemberSample(
        profile=profile_from_dict(data["profile"]),
        target_forum_level=int(data.get("target_forum_level", 0) or 0),
        followed_forums=[follow_from_dict(f) for f in (data.get("followed_forums") or [])],
        privacy_hidden=bool(data.get("privacy_hidden", False)),
        weight=_safe_weight(data.get("weight", 1.0)),
    )
