"""Core domain dataclasses for Tieba Analytics."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


# Tieba level -> minimum cumulative experience mapping (preserved & standardized from tiebachengfen)
LEVEL_MIN_EXP: dict[int, int] = {
    1: 1,
    2: 5,
    3: 15,
    4: 30,
    5: 50,
    6: 100,
    7: 200,
    8: 500,
    9: 1000,
    10: 2000,
    11: 3000,
    12: 6000,
    13: 10000,
    14: 30000,
    15: 60000,
    16: 100000,
    17: 300000,
    18: 500000,
}


def level_to_min_exp(level: int) -> int:
    """Return canonical minimum experience for a Tieba forum level (1-18)."""
    if level <= 0:
        return 0
    return LEVEL_MIN_EXP.get(min(level, 18), 0)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class UserProfile:
    user_id: int = 0
    portrait: str = ""
    user_name: str = ""
    nick_name: str = ""
    tieba_uid: int = 0
    gender: str = "unknown"  # "male" | "female" | "unknown"
    age: float = 0.0  # 吧龄 (years)
    ip_location: str = ""
    sign: str = ""
    post_num: int = 0
    thread_num: int = 0
    fan_num: int = 0
    follow_num: int = 0
    forum_num: int = 0
    is_vip: bool = False
    follow_forums_hidden: bool = False
    follow_forums_fetched: bool = False
    fetched_at: str = field(default_factory=utc_now_iso)

    @property
    def has_identity(self) -> bool:
        # L-02: 空白 portrait 与非正 user_id 不构成有效身份。
        return bool(
            (self.portrait or "").strip()
            or (self.user_id is not None and self.user_id > 0)
            or (self.user_name or "").strip()
        )

    @property
    def canonical_key(self) -> str:
        """Stable unique key across endpoints (portrait > user_id > user_name)."""
        portrait = (self.portrait or "").strip()
        if portrait:
            return portrait
        if self.user_id is not None and self.user_id > 0:
            return f"uid:{self.user_id}"
        user_name = (self.user_name or "").strip()
        if user_name:
            return f"un:{user_name}"
        raise ValueError("UserProfile has no identity (portrait/user_id/user_name are all empty)")

    @property
    def display_name(self) -> str:
        return self.nick_name or self.user_name or self.portrait or str(self.user_id)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class FollowForumRecord:
    user_key: str
    fname: str
    fid: int = 0
    level: int = 1
    exp: int = 0
    source: str = "follow_forums"  # "follow_forums" | "follow_forums_pc" | "member_list" | "rank_list"

    def effective_exp(self) -> int:
        return self.exp if self.exp > 0 else level_to_min_exp(self.level)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class UserThreadRecord:
    user_key: str
    tid: int
    pid: int = 0
    fid: int = 0
    fname: str = ""
    title: str = ""
    text: str = ""
    view_num: int = 0
    reply_num: int = 0
    share_num: int = 0
    agree: int = 0
    disagree: int = 0
    image_count: int = 0
    emoji_count: int = 0
    at_count: int = 0
    create_time: int = 0  # Unix timestamp (seconds)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class UserPostRecord:
    user_key: str
    pid: int
    tid: int
    fid: int = 0
    fname: str = ""
    thread_title: str = ""
    text: str = ""
    is_comment: bool = False
    image_count: int = 0
    at_count: int = 0
    create_time: int = 0  # Unix timestamp (seconds)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class UserRelationRecord:
    user_key: str
    target_user_id: int
    target_portrait: str
    target_name: str
    relation_type: str  # "following" | "follower"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def expand_target_forums(forum_name: str) -> set[str]:
    """Expand a (possibly drilldown) forum name to all its constituent targets.

    A drilldown snapshot is named ``"A ∩ B"``; every place that excludes the
    target forum(s) from cross-forum counting must exclude BOTH A and B, not
    just the combined literal (BUG-02).
    """
    targets = {forum_name}
    if " ∩ " in forum_name:
        targets.update(part.strip() for part in forum_name.split(" ∩ ") if part.strip())
    return targets


@dataclass(slots=True)
class ForumSnapshotMeta:
    snapshot_id: str
    forum_name: str
    fid: int = 0
    sampling_strategy: str = "member_list"
    pages_requested: int = 10
    level_to_out: int = 4
    level_to_valid: int = 4
    total_sampled_users: int = 0
    valid_users: int = 0
    hidden_users: int = 0
    filtered_low_level_users: int = 0
    # Members whose profile could not be fetched; a non-zero value means the
    # snapshot is partial and must not be presented as a complete census.
    failed_users: int = 0
    parent_snapshot_id: str | None = None
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ForumMemberSample:
    """A sampled member in the target forum along with their profile & followed forums."""

    profile: UserProfile
    target_forum_level: int
    followed_forums: list[FollowForumRecord] = field(default_factory=list)
    privacy_hidden: bool = False
    # Contribution weight (e.g. temporal-dampened activity count). 1.0 = one unit.
    weight: float = 1.0
    _from_cache: bool = field(default=False, repr=False, compare=False)


@dataclass(slots=True)
class UserDataset:
    """Complete dataset collected for a single Tieba user."""

    profile: UserProfile
    followed_forums: list[FollowForumRecord] = field(default_factory=list)
    threads: list[UserThreadRecord] = field(default_factory=list)
    posts: list[UserPostRecord] = field(default_factory=list)
    followings: list[UserRelationRecord] = field(default_factory=list)
    followers: list[UserRelationRecord] = field(default_factory=list)
