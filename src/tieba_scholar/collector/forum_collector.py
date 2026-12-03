"""Multi-strategy async forum member & composition collector with drilldown support."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Callable

from ..models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserProfile,
)
from .gateway import TiebaGateway
from .user_collector import UserCollector, _extract_profile

logger = logging.getLogger(__name__)


class ForumCollector:
    """Collects members of a Tieba forum and their cross-forum composition.

    Supports three academic sampling strategies:
    - `member_list`: Recent followers via `client.get_member_users` (preserves original tiebachengfen behavior)
    - `rank_list`: High-level core members via `client.get_rank_users`
    - `active_threads`: Recently active posters/repliers via `client.get_threads`
    """

    def __init__(self, gateway: TiebaGateway) -> None:
        self.gateway = gateway
        self.user_collector = UserCollector(gateway)

    async def sample_members(
        self,
        forum_name: str,
        *,
        strategy: str = "member_list",
        pages: int = 10,
        level_to_out: int = 4,
    ) -> tuple[list[tuple[UserProfile, int]], int]:
        """Sample forum users and return `(qualified_users_with_level, filtered_low_level_count)`."""
        client = self.gateway.client
        seen: dict[str, tuple[UserProfile, int]] = {}
        filtered_low = 0

        if strategy == "member_list":
            for pn in range(1, pages + 1):
                res = await self.gateway.call(client.get_member_users, forum_name, pn=pn)
                objs = (res.objs if hasattr(res, "objs") else list(res))
                if not objs:
                    break
                for m in objs:
                    lvl = int(getattr(m, "level", 1) or 1)
                    if lvl < level_to_out:
                        filtered_low += 1
                        continue
                    prof = UserProfile(
                        portrait=str(getattr(m, "portrait", "") or ""),
                        user_name=str(getattr(m, "user_name", "") or ""),
                        nick_name=str(getattr(m, "nick_name", "") or getattr(m, "user_name", "") or ""),
                    )
                    seen.setdefault(prof.canonical_key, (prof, lvl))
                if not getattr(res, "has_more", False):
                    break

        elif strategy == "rank_list":
            for pn in range(1, pages + 1):
                res = await self.gateway.call(client.get_rank_users, forum_name, pn=pn)
                objs = (res.objs if hasattr(res, "objs") else list(res))
                if not objs:
                    break
                for m in objs:
                    lvl = int(getattr(m, "level", 1) or 1)
                    if lvl < level_to_out:
                        filtered_low += 1
                        continue
                    prof = UserProfile(
                        user_id=int(getattr(m, "user_id", 0) or 0),
                        portrait=str(getattr(m, "portrait", "") or ""),
                        user_name=str(getattr(m, "user_name", "") or ""),
                        nick_name=str(getattr(m, "nick_name", "") or getattr(m, "user_name", "") or ""),
                    )
                    seen.setdefault(prof.canonical_key, (prof, lvl))
                if not getattr(res, "has_more", False):
                    break

        elif strategy == "active_threads":
            for pn in range(1, pages + 1):
                res = await self.gateway.call(client.get_threads, forum_name, pn=pn, rn=30)
                objs = (res.objs if hasattr(res, "objs") else list(res))
                if not objs:
                    break
                for th in objs:
                    author = getattr(th, "user", None)
                    if author is None:
                        continue
                    lvl = int(getattr(author, "level", 1) or 1)
                    if lvl < level_to_out:
                        filtered_low += 1
                        continue
                    prof = _extract_profile(author)
                    seen.setdefault(prof.canonical_key, (prof, lvl))
                if not getattr(res, "has_more", False):
                    break
        else:
            raise ValueError(f"Unsupported sampling strategy: {strategy}")

        return list(seen.values()), filtered_low

    async def collect_forum_composition(
        self,
        forum_name: str,
        *,
        strategy: str = "member_list",
        pages: int = 10,
        level_to_out: int = 4,
        level_to_valid: int = 4,
        enrich_profile: bool = True,
        follow_forum_pages: int = 5,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> tuple[ForumSnapshotMeta, list[ForumMemberSample]]:
        """Collect forum members, their demographic profiles, and their followed forums."""
        fid = 0
        if hasattr(self.gateway.client, "get_fid"):
            try:
                fid = int(await self.gateway.call(self.gateway.client.get_fid, forum_name) or 0)
            except Exception:  # noqa: BLE001
                fid = 0

        qualified, filtered_low = await self.sample_members(
            forum_name, strategy=strategy, pages=pages, level_to_out=level_to_out
        )
        total = len(qualified)
        done = 0

        async def _process_member(prof: UserProfile, target_level: int) -> ForumMemberSample:
            nonlocal done
            id_arg: str | int = prof.portrait or prof.user_id or prof.user_name
            if enrich_profile and (not prof.age and not prof.ip_location and prof.gender == "unknown"):
                try:
                    enriched = await self.user_collector.resolve_profile(id_arg)
                    if enriched.portrait or enriched.user_id:
                        prof = enriched
                        id_arg = prof.user_id or prof.portrait or id_arg
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Profile enrich failed for %s: %s", id_arg, exc)

            follows, hidden = await self.user_collector.fetch_follow_forums(
                prof.canonical_key, id_arg, max_pages=follow_forum_pages
            )
            prof.follow_forums_hidden = hidden
            done += 1
            if progress_cb is not None:
                progress_cb(done, total)
            return ForumMemberSample(
                profile=prof,
                target_forum_level=target_level,
                followed_forums=follows,
                privacy_hidden=hidden,
            )

        samples = await asyncio.gather(*(_process_member(p, lvl) for p, lvl in qualified))
        valid_users = sum(
            1
            for s in samples
            if not s.privacy_hidden and any(f.level >= level_to_valid for f in s.followed_forums)
        )
        hidden_users = sum(1 for s in samples if s.privacy_hidden)

        meta = ForumSnapshotMeta(
            snapshot_id=f"snap_{uuid.uuid4().hex[:10]}",
            forum_name=forum_name,
            fid=fid,
            sampling_strategy=strategy,
            pages_requested=pages,
            level_to_out=level_to_out,
            level_to_valid=level_to_valid,
            total_sampled_users=total,
            valid_users=valid_users,
            hidden_users=hidden_users,
            filtered_low_level_users=filtered_low,
        )
        return meta, list(samples)

    @staticmethod
    def build_drilldown_snapshot(
        parent_meta: ForumSnapshotMeta,
        parent_samples: list[ForumMemberSample],
        sub_forum_name: str,
        level_to_valid: int = 4,
    ) -> tuple[ForumSnapshotMeta, list[ForumMemberSample]]:
        """Drill down into the intersection cohort who also follow `sub_forum_name` (>= level_to_valid).

        Replaces and upgrades the original tiebachengfen interactive repeat-query feature
        without needing redundant network calls when data is already persisted.
        """
        matched_samples: list[ForumMemberSample] = []
        for s in parent_samples:
            if s.privacy_hidden:
                continue
            sub_match = next(
                (f for f in s.followed_forums if f.fname == sub_forum_name and f.level >= level_to_valid),
                None,
            )
            if sub_match is not None:
                matched_samples.append(
                    ForumMemberSample(
                        profile=s.profile,
                        target_forum_level=sub_match.level,
                        followed_forums=s.followed_forums,
                        privacy_hidden=False,
                    )
                )

        meta = ForumSnapshotMeta(
            snapshot_id=f"drill_{uuid.uuid4().hex[:10]}",
            forum_name=f"{parent_meta.forum_name} ∩ {sub_forum_name}",
            fid=0,
            sampling_strategy=f"drilldown({parent_meta.sampling_strategy})",
            pages_requested=parent_meta.pages_requested,
            level_to_out=parent_meta.level_to_out,
            level_to_valid=level_to_valid,
            total_sampled_users=len(matched_samples),
            valid_users=len(matched_samples),
            hidden_users=0,
            filtered_low_level_users=0,
            parent_snapshot_id=parent_meta.snapshot_id,
        )
        return meta, matched_samples
