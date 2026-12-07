"""Approximate forum-composition history via member-list ordering.

Why this exists
---------------
Tieba exposes **no** API to query "members who joined before time T". The only
member endpoint (``get_member_users`` -> ``/bawu2/platform/listMemberInfo``)
returns the *latest followed users* page by page, newest first and oldest last.
We therefore reconstruct an **ordinal timeline**: split the full member list
(reversed to oldest -> newest) into cohorts and treat each cohort as a proxy
"generation". This is an approximation, documented by ``ForumHistoryDataset.note``.

Hard limits of the proxy:
* The member page list is capped at 500 pages; beyond that Baidu redirects to
  page 1. So this only covers forums with roughly < 12,000 members.
* Members who unfollowed are absent -> survivorship bias in older cohorts.
* Cohorts are ordinal, not calendar dates (no join timestamps are exposed).
"""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass, field
from typing import Any, Callable

from ..analytics.history_stats import CohortData
from ..config import DEFAULT_SAMPLE_CAP
from ..models import ForumMemberSample, UserProfile
from .concurrency import has_page_error, run_bounded
from .gateway import TiebaGateway, _PermanentUpstreamError
from .serialization import sample_from_dict, sample_to_dict
from .user_collector import UserCollector

logger = logging.getLogger(__name__)

MAX_MEMBER_PAGES = 500  # Baidu redirects page > 500 back to page 1
TIME_FILTER_SUPPORTED = False
TIME_FILTER_NOTE = (
    "贴吧未提供按时间查询成员的接口；成员列表按关注先后返回（新成员在前、老成员在后），"
    "因此历史分层是按加入顺序的「序数分代」而非日历时间。"
)


@dataclass(slots=True)
class ForumHistoryDataset:
    forum_name: str
    total_pages: int
    total_members_listed: int
    truncated: bool
    max_pages: int
    page_capped: bool = False
    cohorts: list[CohortData] = field(default_factory=list)
    note: str = ""
    time_filter_supported: bool = TIME_FILTER_SUPPORTED

    def to_meta_dict(self) -> dict[str, Any]:
        return {
            "forum_name": self.forum_name,
            "total_pages": self.total_pages,
            "total_members_listed": self.total_members_listed,
            "truncated": self.truncated,
            "page_capped": self.page_capped,
            "max_pages": self.max_pages,
            "time_filter_supported": self.time_filter_supported,
            "note": self.note,
            "cohorts": [c.to_dict() for c in self.cohorts],
        }

    def to_dict(self) -> dict[str, Any]:
        data = self.to_meta_dict()
        data["cohorts"] = [
            {**c.to_dict(), "samples": [s.profile.to_dict() for s in c.samples]}
            for c in self.cohorts
        ]
        return data

    def to_payload(self) -> dict[str, Any]:
        return {
            "forum_name": self.forum_name,
            "total_pages": self.total_pages,
            "total_members_listed": self.total_members_listed,
            "truncated": self.truncated,
            "page_capped": self.page_capped,
            "max_pages": self.max_pages,
            "note": self.note,
            "cohorts": [
                {
                    "label": c.label,
                    "member_count": c.member_count,
                    "start_rank": c.start_rank,
                    "end_rank": c.end_rank,
                    "sampled": c.sampled,
                    "samples": [sample_to_dict(s) for s in c.samples],
                }
                for c in self.cohorts
            ],
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any]) -> "ForumHistoryDataset":
        # A corrupted cache row may hold valid JSON that is not an object, or
        # an object whose cohorts contain null: both must fail as TypeError so
        # the cache layer falls back to re-collection instead of crashing.
        if not isinstance(data, dict):
            raise TypeError(f"历史数据集必须是 JSON 对象，实际为 {type(data).__name__}")
        raw_cohorts = data.get("cohorts", [])
        if not isinstance(raw_cohorts, list):
            raise TypeError("cohorts 必须是数组")
        cohorts = []
        for c in raw_cohorts:
            if not isinstance(c, dict):
                raise TypeError("cohorts 的每个元素必须是 JSON 对象")
            raw_samples = c.get("samples", [])
            if not isinstance(raw_samples, list):
                raise TypeError("samples 必须是数组")
            cohorts.append(
                CohortData(
                    label=c.get("label", ""),
                    member_count=int(c.get("member_count", 0) or 0),
                    samples=[sample_from_dict(s) for s in raw_samples],
                    start_rank=int(c.get("start_rank", 0) or 0),
                    end_rank=int(c.get("end_rank", 0) or 0),
                    sampled=int(c.get("sampled", 0) or 0),
                )
            )
        return cls(
            forum_name=data.get("forum_name", ""),
            total_pages=int(data.get("total_pages", 0) or 0),
            total_members_listed=int(data.get("total_members_listed", 0) or 0),
            truncated=bool(data.get("truncated", False)),
            max_pages=int(data.get("max_pages", 500) or 500),
            page_capped=bool(data.get("page_capped", False)),
            cohorts=cohorts,
            note=data.get("note", ""),
        )


class ForumHistoryCollector:
    """Collect an approximate composition history for one forum."""

    def __init__(self, gateway: TiebaGateway) -> None:
        self.gateway = gateway
        self.user_collector = UserCollector(gateway)

    def _concurrency(self) -> int:
        return max(2, int(getattr(self.gateway.config, "max_concurrency", 8)))

    async def _fetch_member_pages(self, forum_name: str, max_pages: int) -> tuple[dict[int, list[Any]], int, bool, int]:
        client = self.gateway.client
        first = await self.gateway.call(client.get_member_users, forum_name, pn=1)
        if has_page_error(first):
            # 软错误（权限不足 / 贴吧不存在）绝不能当成空成员列表，否则会用
            # 0 样本的分布覆盖长期缓存。
            logger.warning("成员页 1 返回错误: %r", getattr(first, "err", None))
            return {1: []}, 1, True, 1
        first_objs = list(getattr(first, "objs", []) or [])
        page_meta = getattr(first, "page", None)
        total_page = int(getattr(page_meta, "total_page", 1) or 1)
        last = min(total_page, max_pages)

        pages: dict[int, list[Any]] = {1: first_objs}
        failed = 0
        if last > 1:
            nums = list(range(2, last + 1))
            results = await run_bounded(
                nums,
                lambda pn: self.gateway.call(client.get_member_users, forum_name, pn=pn),
                limit=self._concurrency(),
            )
            for pn, res in zip(nums, results):
                if res is None or has_page_error(res):
                    failed += 1
                    if res is not None:
                        logger.warning("成员页 %d 返回错误: %r", pn, getattr(res, "err", None))
                else:
                    pages[pn] = list(getattr(res, "objs", []) or [])
        truncated = failed > 0
        return pages, total_page, truncated, failed

    @staticmethod
    def _ordered_members(pages: dict[int, list[Any]], last_page: int) -> list[Any]:
        """Members ordered oldest -> newest (page order is newest -> oldest)."""
        newest_first: list[Any] = []
        seen: set[str] = set()
        for pn in range(1, last_page + 1):
            for member in pages.get(pn, []):
                # L-01/N-03: 必须先分别 strip 再回退——"   " 是真值，先 or
                # 后 strip 会把「空白 portrait + 有效 user_name」的合法成员丢弃。
                portrait = str(getattr(member, "portrait", "") or "").strip()
                user_name = str(getattr(member, "user_name", "") or "").strip()
                key = portrait or user_name
                if not key or key in seen:
                    continue
                seen.add(key)
                newest_first.append(member)
        return list(reversed(newest_first))

    async def collect_forum_history(
        self,
        forum_name: str,
        *,
        cohorts: int = 8,
        sample_per_cohort: int | None = None,
        max_pages: int = MAX_MEMBER_PAGES,
        follow_forum_pages: int = 5,
        resume_from: int = 0,
        existing_cohorts: list[CohortData] | None = None,
        retry_cohorts: frozenset[int] | set[int] | None = None,
        bounds: list[tuple[int, int]] | None = None,
        on_bounds: Callable[[list[tuple[int, int]], int, int], None] | None = None,
        on_cohort: Callable[[CohortData, int], None] | None = None,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> ForumHistoryDataset:
        # Baidu redirects member pages beyond 500 back to page 1, so hard-cap.
        max_pages = max(1, min(int(max_pages), MAX_MEMBER_PAGES))
        pages, total_page, truncated, failed = await self._fetch_member_pages(forum_name, max_pages)
        last_page = min(total_page, max_pages)
        ordered = self._ordered_members(pages, last_page)
        total_listed = len(ordered)

        page_capped = total_page > max_pages
        notes = [TIME_FILTER_NOTE]
        if page_capped:
            notes.append(
                f"成员页数 {total_page} 超过 {max_pages} 页上限，仅覆盖最新约 {total_listed} 名成员（正常分页上限，不是抓取失败）。"
            )
        if failed:
            notes.append(f"有 {failed} 页成员抓取失败，已跳过。")
        notes.append("已取消关注的成员不在列表中，早期分代存在幸存者偏差。")

        dataset = ForumHistoryDataset(
            forum_name=forum_name,
            total_pages=total_page,
            total_members_listed=total_listed,
            truncated=truncated,
            max_pages=max_pages,
            page_capped=page_capped,
            note=" ".join(notes),
            cohorts=list(existing_cohorts or []),
        )

        if total_listed == 0:
            return dataset

        if bounds is not None and len(bounds) > 0:
            # Freeze the cohort frame across resumes: membership changes between
            # attempts must not shift already-finished cohort boundaries.
            bounds = [(int(s), int(e)) for s, e in bounds]
            n_cohorts = len(bounds)
            total_listed = max(total_listed, bounds[-1][1])
            dataset.total_members_listed = total_listed
        else:
            n_cohorts = max(1, min(cohorts, total_listed))
            bounds = []
            for k in range(n_cohorts):
                start = (total_listed * k) // n_cohorts
                end = (total_listed * (k + 1)) // n_cohorts
                bounds.append((start, end))
        per_cohort = (
            int(sample_per_cohort)
            if sample_per_cohort is not None and int(sample_per_cohort) > 0
            else max(1, DEFAULT_SAMPLE_CAP // max(1, n_cohorts))
        )
        if on_bounds is not None:
            on_bounds(bounds, total_listed, failed)

        retry_set = set(retry_cohorts or ())
        total_tasks = sum(
            min(per_cohort, max(0, min(end, len(ordered)) - start))
            for k, (start, end) in enumerate(bounds)
            if k >= resume_from or k in retry_set
        )
        done = 0

        async def _build(item: tuple[int, Any]) -> tuple[int, ForumMemberSample] | None:
            nonlocal done
            cohort_index, member = item
            portrait = str(getattr(member, "portrait", "") or "").strip()
            user_name = str(getattr(member, "user_name", "") or "").strip()
            level = int(getattr(member, "level", 0) or 0)
            ident: str | int = portrait or user_name
            if not ident:
                return None
            profile = UserProfile(portrait=portrait, user_name=user_name, nick_name=user_name)
            try:
                enriched = await self.user_collector.resolve_profile(ident)
                if enriched.portrait or enriched.user_id:
                    # A partial enrichment may come back without a portrait;
                    # replacing the profile wholesale then downgraded the
                    # canonical key and detached the sample from its user row.
                    for name in ("portrait", "user_id", "user_name", "nick_name"):
                        if not getattr(enriched, name) and getattr(profile, name):
                            setattr(enriched, name, getattr(profile, name))
                    profile = enriched
            except Exception as exc:  # noqa: BLE001
                logger.debug("history profile resolve failed for %s: %s", ident, exc)
            if not profile.has_identity:
                return None

            try:
                follows, hidden = await self.user_collector.fetch_follow_forums(
                    profile.canonical_key,
                    (profile.user_id if profile.user_id and profile.user_id > 0 else "")
                    or profile.portrait or ident,
                    max_pages=follow_forum_pages,
                )
                profile.follow_forums_fetched = True
            except _PermanentUpstreamError as exc:
                # H-01：封禁/注销/无权查看不可重试。按「关注列表不可见」落盘，
                # 否则该批次永远进 retry_cohorts，任务永久卡在 running。
                logger.debug("permanent follow error for %s: %s", ident, exc)
                follows, hidden = [], True
                profile.follow_forums_fetched = True
            except Exception as exc:  # noqa: BLE001
                # A transient failure must not be stored as a public empty follow list.
                logger.warning("history follow fetch failed for %s: %s", ident, exc)
                return None
            profile.follow_forums_hidden = hidden

            done += 1
            if progress_cb is not None:
                progress_cb(done, max(1, total_tasks))
            return cohort_index, ForumMemberSample(
                profile=profile,
                target_forum_level=level,
                followed_forums=follows,
                privacy_hidden=hidden,
            )

        # One cohort at a time: persist each finished cohort immediately so an
        # interruption cannot lose all cohorts (previous code buffered every
        # cohort until the entire run finished).
        for k, (start, end) in enumerate(bounds):
            if k < resume_from and k not in retry_set:
                continue
            chunk = ordered[start:min(end, len(ordered))]
            label = f"第{k + 1}批"
            if k == 0:
                label += "(最早)"
            elif k == n_cohorts - 1:
                label += "(最新)"
            if not chunk:
                # Member list shrank between runs: keep the frozen cohort frame
                # rather than silently dropping the tail, and flag truncation.
                dataset.truncated = True
                dataset.note += f" 第{k + 1}批成员已不足（关注数缩水），该批为空。"
                cohort = CohortData(
                    label=label, member_count=end - start, samples=[],
                    start_rank=start, end_rank=end, sampled=0,
                )
                if k in retry_set and k < len(dataset.cohorts):
                    # 断点续采重跑的批次：原位替换旧数据，保持批次顺序稳定。
                    dataset.cohorts[k] = cohort
                else:
                    dataset.cohorts.append(cohort)
                if on_cohort is not None:
                    on_cohort(cohort, 0)
                continue
            take = min(per_cohort, len(chunk))
            rng = random.Random(f"{forum_name}:{k}")
            chosen = rng.sample(chunk, take) if take < len(chunk) else list(chunk)
            built = await run_bounded(
                [(k, member) for member in chosen], _build, limit=self._concurrency()
            )
            samples = [item[1] for item in built if item is not None]
            if len(samples) < len(chosen):
                dataset.truncated = True
                dataset.note += f" 第{k + 1}批有 {len(chosen) - len(samples)} 名成员资料抓取失败。"
            cohort = CohortData(
                label=label,
                member_count=end - start,
                samples=samples,
                start_rank=start,
                end_rank=end,
                sampled=len(samples),
            )
            if k in retry_set and k < len(dataset.cohorts):
                # 断点续采重跑的失败批次：原位替换旧数据，保持批次顺序稳定。
                dataset.cohorts[k] = cohort
            else:
                dataset.cohorts.append(cohort)
            if on_cohort is not None:
                on_cohort(cohort, len(chosen) - len(samples))

        return dataset
