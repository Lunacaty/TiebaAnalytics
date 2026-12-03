"""Collection service: archive everything queried and reuse it when still valid.

Policy
------
* **Forum composition** -> cached as a snapshot (``ref_id`` = snapshot_id).
* **User dataset** (profile / threads / posts / follows) -> cached as a user_key.
* **Member-order history** -> cached as a serialized payload.
* **Activity history** -> archived as raw ``activity_events`` rows plus a covered
  calendar window. Any later statistic inside that window is computed from the
  archive without touching the network.

Reuse rule ("如果统计要求的时间不是新的就复用旧数据"):
* For a time-ranged request, if the archived coverage already contains the
  requested window, reuse it regardless of age (historical data does not change).
* Otherwise (a "current"/newer request) reuse only while within ``max_age_seconds``.
"""

from __future__ import annotations

import json
import logging
import random
import time
from datetime import datetime, timezone
from typing import Any

from ..analytics.history_stats import CohortData
from ..models import ForumMemberSample, UserProfile
from ..storage.database import ScholarDatabase
from .activity_history import ActivityHistoryDataset, ActivityPeriod, ForumActivityHistoryCollector
from .forum_collector import ForumCollector
from .gateway import TiebaGateway
from .history_collector import ForumHistoryDataset, ForumHistoryCollector
from .user_collector import UserCollector

logger = logging.getLogger(__name__)

DEFAULT_MAX_AGE_SECONDS = 7 * 24 * 3600


class CollectionService:
    def __init__(self, db: ScholarDatabase, gateway: TiebaGateway) -> None:
        self.db = db
        self.gateway = gateway

    # ------------------------------------------------------------------ #
    # Cache helpers
    # ------------------------------------------------------------------ #
    @staticmethod
    def _age_seconds(fetched_at: str) -> float:
        try:
            dt = datetime.fromisoformat(fetched_at)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - dt).total_seconds()
        except (ValueError, TypeError):
            return float("inf")

    def _reusable(
        self,
        entry: dict[str, Any] | None,
        *,
        requested_end_ts: int | None,
        max_age_seconds: int,
        refresh: bool,
    ) -> bool:
        if refresh or entry is None:
            return False
        if requested_end_ts is not None:
            covered = entry.get("coverage_end_ts")
            if covered is not None and int(covered) >= int(requested_end_ts):
                return True  # historical window fully archived -> reuse
        return self._age_seconds(entry.get("fetched_at", "")) <= max_age_seconds

    # ------------------------------------------------------------------ #
    # Forum composition
    # ------------------------------------------------------------------ #
    async def forum_composition(
        self,
        forum_name: str,
        *,
        strategy: str = "member_list",
        pages: int = 10,
        level_to_out: int = 4,
        level_to_valid: int = 4,
        max_members: int | None = None,
        refresh: bool = False,
        max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
    ):
        key = f"forum:{forum_name}|{strategy}|p{pages}|o{level_to_out}|v{level_to_valid}|m{max_members}"
        entry = self.db.get_cache(key)
        if self._reusable(entry, requested_end_ts=None, max_age_seconds=max_age_seconds, refresh=refresh) and entry.get("ref_id"):
            try:
                return self.db.load_forum_snapshot(entry["ref_id"])
            except KeyError:
                pass

        meta, samples = await ForumCollector(self.gateway).collect_forum_composition(
            forum_name,
            strategy=strategy,
            pages=pages,
            level_to_out=level_to_out,
            level_to_valid=level_to_valid,
            max_members=max_members,
        )
        self.db.save_forum_snapshot(meta, samples)
        self.db.put_cache(
            key,
            "forum",
            {"forum": forum_name, "strategy": strategy, "pages": pages,
             "level_to_out": level_to_out, "level_to_valid": level_to_valid, "max_members": max_members},
            ref_id=meta.snapshot_id,
            coverage_end_ts=int(time.time()),
        )
        return meta, samples

    # ------------------------------------------------------------------ #
    # User dataset
    # ------------------------------------------------------------------ #
    async def user_dataset(
        self,
        identifier: str | int,
        *,
        thread_pages: int = 5,
        post_pages: int = 5,
        follow_forum_pages: int = 10,
        refresh: bool = False,
        max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
    ):
        key = f"user:{identifier}|tp{thread_pages}|pp{post_pages}|fp{follow_forum_pages}"
        entry = self.db.get_cache(key)
        if self._reusable(entry, requested_end_ts=None, max_age_seconds=max_age_seconds, refresh=refresh) and entry.get("ref_id"):
            try:
                return self.db.load_user_dataset(entry["ref_id"])
            except KeyError:
                pass

        dataset = await UserCollector(self.gateway).collect_user(
            identifier,
            thread_pages=thread_pages,
            post_pages=post_pages,
            follow_forum_pages=follow_forum_pages,
        )
        self.db.save_user_dataset(dataset)
        self.db.put_cache(
            key,
            "user",
            {"identifier": identifier, "thread_pages": thread_pages,
             "post_pages": post_pages, "follow_forum_pages": follow_forum_pages},
            ref_id=dataset.profile.canonical_key,
            coverage_end_ts=int(time.time()),
        )
        return dataset

    # ------------------------------------------------------------------ #
    # Member-order history
    # ------------------------------------------------------------------ #
    async def member_history(
        self,
        forum_name: str,
        *,
        cohorts: int = 8,
        sample_per_cohort: int = 60,
        max_pages: int = 500,
        follow_forum_pages: int = 5,
        refresh: bool = False,
        max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
    ) -> ForumHistoryDataset:
        key = f"member_history:{forum_name}|c{cohorts}|s{sample_per_cohort}|p{max_pages}|f{follow_forum_pages}"
        entry = self.db.get_cache(key)
        if self._reusable(entry, requested_end_ts=None, max_age_seconds=max_age_seconds, refresh=refresh) and entry.get("payload_json"):
            try:
                return ForumHistoryDataset.from_payload(json.loads(entry["payload_json"]))
            except (ValueError, KeyError):
                pass

        dataset = await ForumHistoryCollector(self.gateway).collect_forum_history(
            forum_name,
            cohorts=cohorts,
            sample_per_cohort=sample_per_cohort,
            max_pages=max_pages,
            follow_forum_pages=follow_forum_pages,
        )
        for cohort in dataset.cohorts:
            for sample in cohort.samples:
                self.db.save_profile_and_follows(sample.profile, sample.followed_forums)
        self.db.put_cache(
            key,
            "member_history",
            {"forum": forum_name, "cohorts": cohorts, "sample": sample_per_cohort,
             "max_pages": max_pages, "follow_forum_pages": follow_forum_pages},
            payload=dataset.to_payload(),
            coverage_end_ts=int(time.time()),
        )
        return dataset

    # ------------------------------------------------------------------ #
    # Activity history (raw-event archive)
    # ------------------------------------------------------------------ #
    @staticmethod
    def _period_index(periods: list[ActivityPeriod], ts: int) -> int | None:
        for i, period in enumerate(periods):
            if period.start_ts <= ts <= period.end_ts:
                return i
        return None

    def _dataset_from_events(
        self,
        forum_name: str,
        periods: list[ActivityPeriod],
        sort: str,
        max_users_per_period: int,
    ) -> ActivityHistoryDataset:
        events = self.db.get_activity_events(forum_name, periods[0].start_ts, periods[-1].end_ts)
        stores: list[dict[str, dict[str, Any]]] = [dict() for _ in periods]
        for ev in events:
            idx = self._period_index(periods, int(ev["ts"]))
            if idx is None:
                continue
            key = ev["user_key"]
            if key not in stores[idx]:
                stores[idx][key] = {
                    "user_id": int(ev.get("user_id", 0) or 0),
                    "portrait": ev.get("portrait", ""),
                    "user_name": ev.get("user_name", ""),
                }

        cohorts: list[CohortData] = []
        missing = 0
        for i, period in enumerate(periods):
            entries = sorted(
                stores[i].values(),
                key=lambda e: (e["portrait"] or str(e["user_id"]) or e["user_name"]),
            )
            if len(entries) > max_users_per_period:
                rng = random.Random(f"{forum_name}:{period.label}:{max_users_per_period}")
                entries = rng.sample(entries, max_users_per_period)
            samples: list[ForumMemberSample] = []
            for entry in entries:
                key = entry["portrait"] or (f"uid:{entry['user_id']}" if entry["user_id"] else entry["user_name"])
                loaded = self.db.load_profile_and_follows(key)
                if loaded is not None:
                    profile, follows = loaded
                else:
                    missing += 1
                    profile = UserProfile(
                        portrait=entry["portrait"], user_id=entry["user_id"],
                        user_name=entry["user_name"], nick_name=entry["user_name"],
                    )
                    follows = []
                samples.append(
                    ForumMemberSample(
                        profile=profile, target_forum_level=0,
                        followed_forums=follows, privacy_hidden=profile.follow_forums_hidden,
                    )
                )
            cohorts.append(
                CohortData(label=period.label, member_count=len(stores[i]), samples=samples, sampled=len(samples))
            )

        note = "复用已归档的活动事件（未重新爬取网络）。"
        if missing:
            note += f" 其中 {missing} 名用户缺少已归档资料，已按「无关注」处理（其成分贡献可能偏低）。"
        return ActivityHistoryDataset(
            forum_name=forum_name,
            periods=periods,
            sort=sort,
            threads_scanned=0,
            posts_scanned=0,
            truncated=False,
            note=note,
            cohorts=cohorts,
        )

    async def activity_history(
        self,
        forum_name: str,
        periods: list[ActivityPeriod],
        *,
        sort: str = "create",
        rn: int = 30,
        max_pages: int = 200,
        max_threads: int = 400,
        with_comments: bool = True,
        comment_limit: int = 10,
        max_reply_pages: int = 3,
        max_users_per_period: int = 150,
        follow_forum_pages: int = 5,
        refresh: bool = False,
        max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
    ) -> ActivityHistoryDataset:
        periods = sorted(periods, key=lambda p: p.start_ts)
        start_ts = periods[0].start_ts
        end_ts = periods[-1].end_ts
        contiguous = all(
            periods[i].start_ts <= periods[i - 1].end_ts + 1 for i in range(1, len(periods))
        )
        coverage = self.db.get_activity_coverage(forum_name)
        covered = (
            coverage is not None
            and coverage.get("sort") == sort
            and int(coverage.get("coverage_start_ts", 0)) <= start_ts
            and int(coverage.get("coverage_end_ts", 0)) >= end_ts
            and int(coverage.get("max_users", 0) or 0) >= max_users_per_period
        )
        if covered and not refresh:
            return self._dataset_from_events(forum_name, periods, sort, max_users_per_period)

        dataset = await ForumActivityHistoryCollector(self.gateway).collect_forum_activity_history(
            forum_name,
            periods,
            sort=sort,
            rn=rn,
            max_pages=max_pages,
            max_threads=max_threads,
            with_comments=with_comments,
            comment_limit=comment_limit,
            max_reply_pages=max_reply_pages,
            max_users_per_period=max_users_per_period,
            follow_forum_pages=follow_forum_pages,
        )
        self.db.add_activity_events(forum_name, dataset.events)
        for cohort in dataset.cohorts:
            for sample in cohort.samples:
                self.db.save_profile_and_follows(sample.profile, sample.followed_forums)
        if not dataset.truncated and contiguous:
            self.db.set_activity_coverage(
                forum_name, sort, start_ts, end_ts, max_users_per_period
            )
        elif not contiguous:
            dataset.note += " 传入时间段不连续，未登记为连续覆盖区间（下次查询将重新抓取）。"
        return dataset
