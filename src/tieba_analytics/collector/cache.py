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

import asyncio
import functools
import inspect
import json
import logging
import math
import random
import time
from datetime import datetime, timezone
from typing import Any

from ..analytics.history_stats import CohortData
from ..config import DEFAULT_SAMPLE_CAP
from ..models import ForumMemberSample
from ..storage.database import AnalyticsDatabase
from .activity_history import (
    ActivityHistoryDataset,
    ActivityPeriod,
    ForumActivityHistoryCollector,
    temporal_activity_weight,
)
from .forum_collector import ForumCollector
from .gateway import TiebaGateway, _PermanentUpstreamError
from .history_collector import ForumHistoryDataset, ForumHistoryCollector
from .user_collector import UserCollector

logger = logging.getLogger(__name__)

DEFAULT_MAX_AGE_SECONDS = 7 * 24 * 3600
# Per-sample checkpoint writes are buffered and flushed in one executemany,
# so a 12,000-sample crawl does not open 12,000 SQLite connections.
# 每个用户采集完成立刻落库：中断时最多丢 1 个人，而不是 200 个。
# 单条 upsert 的开销远小于一次网络请求，这里不做批量攒批。
PARTIAL_SAMPLE_BATCH = 1




def periods_fully_archived(
    periods: list[Any],
    ranges: list[dict[str, Any]],
    *,
    depth_ok: Any,
    fresh: Any,
) -> bool:
    """True when every requested period already lies inside archived coverage.

    Activity history periods nest: a newer period usually spans all older ones.
    Reuse is only valid when **each** period is independently covered by some
    archived range at sufficient depth, otherwise the newest segment would be
    returned from data that never scanned it.
    """
    for period in periods:
        start = int(period.start_ts)
        end = int(period.end_ts)
        hit = any(
            depth_ok(row)
            and int(row.get("start_ts", 0)) <= start
            and int(row.get("end_ts", 0)) >= end
            and fresh(row)
            for row in ranges
        )
        if not hit:
            return False
    return True

class _PartialSampleBuffer:
    """Buffer checkpoint samples and flush them in batches."""

    def __init__(
        self,
        db: AnalyticsDatabase,
        run_key: str,
        batch_size: int | None = None,
    ) -> None:
        self._db = db
        self._run_key = run_key
        self._batch = max(1, int(batch_size if batch_size is not None else PARTIAL_SAMPLE_BATCH))
        self._pending: dict[int, list[ForumMemberSample]] = {}
        self._count = 0

    def add(self, sample: ForumMemberSample, period_index: int = -1) -> None:
        self._pending.setdefault(int(period_index), []).append(sample)
        self._count += 1
        if self._count >= self._batch:
            self.flush()

    def flush(self) -> None:
        for period_index, samples in self._pending.items():
            if samples:
                self._db.add_partial_samples(self._run_key, samples, period_index=period_index)
        self._pending.clear()
        self._count = 0


def _rekey_dataset_items(dataset: Any, resolved_key: str) -> None:
    """BUG-10.2: point every in-memory child item at the resolved (strong) key.

    A reverse identity merge re-keys the rows in SQLite, but the items already in
    the returned UserDataset still carry the old weak key; callers that look them
    up by item.user_key would miss.
    """
    for items in (
        dataset.followed_forums,
        dataset.threads,
        dataset.posts,
        dataset.followings,
        dataset.followers,
    ):
        for item in items:
            if getattr(item, "user_key", None) != resolved_key:
                item.user_key = resolved_key


def _lock_key(method, args: tuple[Any, ...], kwargs: dict[str, Any]) -> str:
    """Canonical single-flight key from the bound signature.

    Positional/keyword/default/type variants of the same collection must map to
    one lock; control switches (refresh/restart/max_age) are excluded.
    """
    controlled = {"self", "refresh", "restart", "max_age_seconds", "load_samples", "max_load_samples"}
    try:
        bound = inspect.signature(method).bind(None, *args, **kwargs)
        bound.apply_defaults()
        params = dict(bound.arguments)
    except (TypeError, ValueError):
        params = {"args": args, "kwargs": kwargs}
    first = params.get("forum_name") or params.get("identifier") or params.get("run_key")
    parts = [method.__name__, str(first)]
    for name, value in sorted(params.items()):
        if name in controlled:
            continue
        # BUG-10.1/二次审计: max_members / sample_per_cohort 的 <=0 与 None 语义
        # 相同（下游均按不限/自动处理），锁键必须归一，否则拿不到同一把单飞锁。
        if name in ("max_members", "sample_per_cohort") and value is not None and value <= 0:
            value = None
        # BUG-09: activity_history 的语义等价参数同步归一。
        if name == "max_users_per_period":
            value = 0 if value is None or value <= 0 else int(value)
        if name == "activity_window_hours":
            value = float(value)
        # BUG-06: 锁键与采集层钳制口径一致（_lock_key 读的是原始入参）。
        if name == "rn" and value is not None:
            value = max(2, min(30, int(value)))
        if name == "comment_limit" and value is not None:
            value = max(1, min(50, int(value)))
        if name == "max_reply_pages" and value is not None:
            value = max(1, int(value))
        if name == "activity_window_hours" and value is not None:
            value = float(value)
            if not math.isfinite(value):
                value = 1.0  # NaN 穿透 min/max 实参顺序，显式兜底
            else:
                value = min(max(value, 1.0), 87600.0)
        if name in ("identifier",) and value is not None:
            value = str(value)
        if name == "periods" and isinstance(value, (list, tuple)):
            # activity_history() sorts periods by start_ts before deriving its
            # run_key, so the lock key must sort too; otherwise [P2, P1] and
            # [P1, P2] take different locks yet contend on one run_key.
            ordered = sorted(value, key=lambda p: getattr(p, "start_ts", 0))
            value = tuple(
                (getattr(p, "start_ts", 0), getattr(p, "end_ts", 0), getattr(p, "label", ""))
                for p in ordered
            )
        parts.append(f"{name}={value!r}")
    return "|".join(parts)


def _serialized(method):
    """Serialize concurrent identical collection calls (single-flight per key)."""

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        loop_key = id(asyncio.get_running_loop())
        key = (loop_key, _lock_key(method, args, kwargs))
        entry = self._locks.get(key)
        if entry is None:
            entry = [asyncio.Lock(), 0]
            self._locks[key] = entry
        lock, waiters = entry
        entry[1] = waiters + 1
        try:
            async with lock:
                return await method(self, *args, **kwargs)
        finally:
            # Reclaim the lock once nobody is waiting, so long-running services
            # do not accumulate one lock per distinct request.
            entry[1] -= 1
            if entry[1] <= 0:
                self._locks.pop(key, None)

    return wrapper


class CollectionService:
    def __init__(self, db: AnalyticsDatabase, gateway: TiebaGateway) -> None:
        self.db = db
        self.gateway = gateway
        self._locks: dict[tuple[Any, ...], list[Any]] = {}
        # 跨吧共享的用户关注缓存与在途去重表（圈子查询并发抓取多吧时，重合用户只抓一次）。
        self._shared_user_cache: dict[str, tuple[Any, list[Any], bool]] = {}
        self._shared_inflight: dict[str, asyncio.Future[Any]] = {}

    @staticmethod
    async def _off_loop(fn, *args, **kwargs):
        """Run a blocking SQLite call on a worker thread.

        Every AnalyticsDatabase method opens its own connection, so moving the
        multi-second snapshot/profile writes off the event loop is safe and keeps
        concurrent aiotieba requests (and cancellation) responsive.
        """
        return await asyncio.to_thread(fn, *args, **kwargs)

    def _mark_interrupted(self, run_key: str, exc: BaseException) -> None:
        # 永久性上游错误（如“吧不存在”）重试也不会成功，不应残留
        # running 断点阻断历史缓存回退。UserCollector 会把上游错误包装成
        # RuntimeError（瞬态网络错误），因此沿 __cause__ 链回溯识别。
        cursor_exc: BaseException | None = exc
        while cursor_exc is not None:
            if isinstance(cursor_exc, (ValueError, TypeError, _PermanentUpstreamError)):
                self.db.update_run(run_key, stage="failed", status="failed")
                return
            cursor_exc = cursor_exc.__cause__
        if isinstance(exc, asyncio.CancelledError):
            self.db.update_run(run_key, stage="cancelled", status="running")
        else:
            self.db.update_run(run_key, stage="interrupted", status="running")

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
    @_serialized
    async def forum_composition(
        self,
        forum_name: str,
        *,
        strategy: str = "member_list",
        pages: int = 10,
        level_to_out: int = 4,
        level_to_valid: int = 4,
        max_members: int | None = DEFAULT_SAMPLE_CAP,
        follow_forum_pages: int = 5,
        enrich_profile: bool = True,
        refresh: bool = False,
        restart: bool = False,
        max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
        load_samples: bool = True,
        max_load_samples: int = 0,
    ):
        # BUG-10.1/二次审计: <=0 与 None 都表示不限成员，归一后再派生 key/run_key。
        if max_members is not None and max_members <= 0:
            max_members = None
        # level_to_valid 是**分析期过滤参数**（build_composition_table 里按
        # f.level >= level_to_valid 过滤），不影响采集产物：成员列表与每条
        # 关注的 level/exp 在两种口径下完全一致，且 user_follow_forums 表
        # 按用户存全量等级。因此键里用规范值 v1，不同分析口径共享同一份采集。
        # （实测教训：v1/v4 键不同曾导致家族查询把 30 个已缓存吧全部重采，
        # 20+ 分钟无结果。）
        key = (f"forum:{forum_name}|{strategy}|p{pages}|o{level_to_out}"
               f"|v1|m{max_members}|fp{follow_forum_pages}")
        run_key = f"run:forum:{key}"
        if restart:
            self.db.clear_run(run_key)
        run = self.db.get_run(run_key)
        # A live checkpoint takes precedence over an older completed cache.
        if not restart and not (run is not None and run.get("status") == "running"):
            entry = self.db.get_cache(key)
            if self._reusable(entry, requested_end_ts=None, max_age_seconds=max_age_seconds, refresh=refresh) and entry.get("ref_id"):
                try:
                    if not load_samples:
                        meta = await self._off_loop(self.db.load_forum_snapshot_meta, entry["ref_id"])
                        return meta, []
                    return await self._off_loop(
                        self.db.load_forum_snapshot,
                        entry["ref_id"],
                        max_samples=max_load_samples,
                    )
                except KeyError:
                    pass

        existing: list[ForumMemberSample] = []
        if run is not None and run.get("status") == "running" and not restart:
            existing = await self._off_loop(self.db.load_partial_samples, run_key)
        self.db.start_run(run_key, "forum_composition", {
            "forum": forum_name, "strategy": strategy, "pages": pages,
            "level_to_out": level_to_out, "level_to_valid": level_to_valid, "max_members": max_members,
        }, cursor={"partial": len(existing)})
        buffer = _PartialSampleBuffer(self.db, run_key)
        # 控制内存缓存上限，避免长驻服务无限增长。
        if len(self._shared_user_cache) > 25000:
            self._shared_user_cache.clear()
        use_user_cache = (not refresh) and (not restart) and (max_age_seconds > 0)
        cache_loader = (
            (lambda keys: self._off_loop(
                self.db.load_fresh_profiles_and_follows,
                keys,
                max_age_seconds=max_age_seconds,
            ))
            if use_user_cache
            else None
        )
        try:
            meta, samples = await ForumCollector(self.gateway).collect_forum_composition(
                forum_name,
                strategy=strategy,
                pages=pages,
                level_to_out=level_to_out,
                level_to_valid=level_to_valid,
                enrich_profile=enrich_profile,
                max_members=max_members,
                follow_forum_pages=follow_forum_pages,
                existing_samples=existing,
                on_sample=buffer.add,
                user_cache_loader=cache_loader,
                shared_user_cache=self._shared_user_cache if use_user_cache else None,
                shared_inflight=self._shared_inflight,
            )
        except BaseException as exc:
            # flush() can itself fail on a locked database; letting it escape would
            # skip the interrupted marker and lose the original traceback.
            try:
                buffer.flush()  # keep every sample already fetched for the resume
            except Exception as flush_exc:  # noqa: BLE001
                logger.warning("flush while interrupting failed: %s", flush_exc, exc_info=True)
            self._mark_interrupted(run_key, exc)
            raise
        buffer.flush()
        await self._off_loop(self.db.save_forum_snapshot, meta, samples)
        await self._off_loop(
            self.db.put_cache,
            key,
            "forum",
            {"forum": forum_name, "strategy": strategy, "pages": pages,
             "level_to_out": level_to_out, "level_to_valid": level_to_valid, "max_members": max_members},
            ref_id=meta.snapshot_id,
            coverage_end_ts=int(time.time()),
        )
        self.db.finish_run(run_key)
        if not load_samples:
            return meta, []
        return meta, samples

    # ------------------------------------------------------------------ #
    # User dataset
    # ------------------------------------------------------------------ #
    @_serialized
    async def user_dataset(
        self,
        identifier: str | int,
        *,
        thread_pages: int = 5,
        post_pages: int = 5,
        follow_forum_pages: int = 10,
        refresh: bool = False,
        restart: bool = False,
        max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
    ):
        key = f"user:{identifier}|tp{thread_pages}|pp{post_pages}|fp{follow_forum_pages}"
        run_key = f"run:{key}"
        if restart:
            self.db.clear_run(run_key)
        run = self.db.get_run(run_key)
        if not restart and not (run is not None and run.get("status") == "running"):
            entry = self.db.get_cache(key)
            if self._reusable(entry, requested_end_ts=None, max_age_seconds=max_age_seconds, refresh=refresh) and entry.get("ref_id"):
                try:
                    return self.db.load_user_dataset(entry["ref_id"])
                except KeyError:
                    pass

        completed: list[str] = []
        base_dataset = None
        if run is not None and run.get("status") == "running" and not restart:
            cursor = {}
            try:
                cursor = json.loads(run.get("cursor_json") or "{}")
            except ValueError:
                cursor = {}
            if not isinstance(cursor, dict):
                # Valid JSON that is not an object ("null"/"[]") must not crash
                # the resume path; treat it as no checkpoint at all.
                cursor = {}
            raw_completed = cursor.get("completed", [])
            # A corrupted checkpoint may hold null or a number here; iterating it
            # used to raise TypeError and abort the resume instead of restarting it.
            completed = list(raw_completed) if isinstance(raw_completed, list) else []
            user_key = cursor.get("user_key")
            if user_key:
                try:
                    base_dataset = self.db.load_user_dataset(user_key)
                except KeyError:
                    base_dataset = None
            if base_dataset is None:
                completed = []  # never skip resources without their saved data
        self.db.start_run(run_key, "user_dataset", {
            "identifier": identifier, "thread_pages": thread_pages,
            "post_pages": post_pages, "follow_forum_pages": follow_forum_pages,
        }, cursor={"completed": completed})

        def _on_update(dataset, resource: str) -> None:
            # M-01: 断点游标必须记录解析后的强键。反向身份合并后 profile 仍是
            # 弱键，续采会按弱键 load_user_dataset 抛 KeyError，已完成阶段全丢。
            resolved_key = self.db.save_user_dataset(dataset) or dataset.profile.canonical_key
            if resource not in completed:
                completed.append(resource)
            self.db.update_run(
                run_key,
                stage=f"after_{resource}",
                cursor={"completed": completed, "user_key": resolved_key},
            )

        try:
            dataset = await UserCollector(self.gateway).collect_user(
                identifier,
                thread_pages=thread_pages,
                post_pages=post_pages,
                follow_forum_pages=follow_forum_pages,
                skip_resources=set(completed),
                base_dataset=base_dataset,
                on_update=_on_update,
            )
        except BaseException as exc:
            self._mark_interrupted(run_key, exc)
            raise
        # 用落库后解析出的最终 user_key 作为 ref_id：反向身份冲突会把弱身份
        # 合并到库内强键行，沿用 profile.canonical_key 会让缓存与 users 表失配。
        resolved_key = self.db.save_user_dataset(dataset) or dataset.profile.canonical_key
        if resolved_key != dataset.profile.canonical_key:
            # 反向身份合并后库内主键是强键：返回的数据集必须与库内一致，否则
            # 调用方会用弱键写 AI 分析（load_ai_analysis 按 target_key 精确匹配）
            # 并在响应里回一个查不到的 user_key。
            stored = self.db.get_profile(resolved_key)
            if stored is not None:
                # follow_forums_fetched 不落库，只能从本次采集结果带过来；
                # follow_forums_hidden 以库内合并后的值为准。
                stored.follow_forums_fetched = dataset.profile.follow_forums_fetched
                dataset.profile = stored
            _rekey_dataset_items(dataset, resolved_key)
            self.db.update_run(
                run_key, cursor={"completed": completed, "user_key": resolved_key}
            )
        await self._off_loop(
            self.db.put_cache,
            key,
            "user",
            {"identifier": identifier, "thread_pages": thread_pages,
             "post_pages": post_pages, "follow_forum_pages": follow_forum_pages},
            ref_id=resolved_key,
            coverage_end_ts=int(time.time()),
        )
        self.db.finish_run(run_key)
        return dataset

    # ------------------------------------------------------------------ #
    # Member-order history
    # ------------------------------------------------------------------ #
    @_serialized
    async def member_history(
        self,
        forum_name: str,
        *,
        cohorts: int = 8,
        sample_per_cohort: int | None = None,
        max_pages: int = 500,
        follow_forum_pages: int = 5,
        refresh: bool = False,
        restart: bool = False,
        max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
    ) -> ForumHistoryDataset:
        # BUG-10.1/二次审计: <=0 与 None 都表示不限样本，归一后再派生 key/run_key。
        if sample_per_cohort is not None and sample_per_cohort <= 0:
            sample_per_cohort = None
        key = f"member_history:{forum_name}|c{cohorts}|s{sample_per_cohort}|p{max_pages}|f{follow_forum_pages}"
        run_key = f"run:{key}"
        partial_key = f"partial:{run_key}"
        if restart:
            self.db.clear_run(run_key)
            self.db.delete_cache_entry(partial_key)
        run = self.db.get_run(run_key)
        if not restart and not (run is not None and run.get("status") == "running"):
            entry = self.db.get_cache(key)
            if self._reusable(entry, requested_end_ts=None, max_age_seconds=max_age_seconds, refresh=refresh) and entry.get("payload_json"):
                try:
                    return ForumHistoryDataset.from_payload(json.loads(entry["payload_json"]))
                except (ValueError, KeyError, TypeError, AttributeError):
                    pass

        existing_cohorts: list[CohortData] = []
        saved_cursor: dict[str, Any] = {}
        bounds: list[tuple[int, int]] | None = None
        retry_cohorts: set[int] = set()
        if run is not None and run.get("status") == "running" and not restart:
            try:
                saved_cursor = json.loads(run.get("cursor_json") or "{}")
            except ValueError:
                saved_cursor = {}
            if not isinstance(saved_cursor, dict):
                saved_cursor = {}
            partial = self.db.get_cache(partial_key)
            if partial and partial.get("payload_json"):
                try:
                    existing_cohorts = ForumHistoryDataset.from_payload(json.loads(partial["payload_json"])).cohorts
                except (ValueError, KeyError, TypeError, AttributeError):
                    existing_cohorts = []
            raw_bounds = saved_cursor.get("bounds")
            if isinstance(raw_bounds, list) and raw_bounds:
                try:
                    bounds = [(int(s), int(e)) for s, e in raw_bounds]
                except (TypeError, ValueError):
                    bounds = None
            raw_failed = saved_cursor.get("failed_cohorts")
            if isinstance(raw_failed, list) and raw_failed:
                try:
                    retry_cohorts = {int(k) for k in raw_failed}
                except (TypeError, ValueError):
                    retry_cohorts = set()
        self.db.start_run(run_key, "member_history", {
            "forum": forum_name, "cohorts": cohorts, "sample": sample_per_cohort,
            "max_pages": max_pages, "follow_forum_pages": follow_forum_pages,
        }, cursor={"done_cohorts": len(existing_cohorts), "bounds": bounds or [],
                  "failed_cohorts": sorted(retry_cohorts)})

        # 按批次索引对齐的合并列表：重跑批次原位替换（C-02），新批次追加。
        # 旧实现无条件 append，使续采中断后的断点缓存出现批次重复、计数漂移，
        # 并让 resume_from 越过尚未采集的后续批次（永久跳批）。
        merged_cohorts: list[CohortData] = list(existing_cohorts)
        current_bounds: list[tuple[int, int]] = list(bounds or [])
        current_total: int = int(saved_cursor.get("total", 0) or 0)

        def _on_bounds(new_bounds: list[tuple[int, int]], total: int, page_failed: int = 0) -> None:
            nonlocal current_bounds, current_total
            current_bounds = list(new_bounds)
            current_total = int(total)
            self.db.update_run(
                run_key, stage="cohort",
                cursor={
                    "done_cohorts": len(merged_cohorts),
                    "bounds": [[s, e] for s, e in current_bounds],
                    "total": current_total,
                    "truncated": _incomplete_now(),
                    "failed_cohorts": sorted(retry_cohorts),
                },
            )

        def _cohort_index(cohort: CohortData) -> int:
            for i, (s, e) in enumerate(current_bounds):
                if s == int(cohort.start_rank) and e == int(cohort.end_rank):
                    return i
            return -1

        def _incomplete_now() -> bool:
            """基于当前合并结果判定是否仍不完整（C-01：不做历史粘滞）。"""
            return bool(
                retry_cohorts
                or any(c.sampled == 0 and c.member_count > 0 for c in merged_cohorts)
            )

        def _on_cohort(cohort: CohortData, failed: int = 0) -> None:
            # 按批次记录失败标记：成员抓取失败（failed > 0）的批次续采时重跑，
            # 成功后清除。H-06：成员列表缩水的空批次同样必须可重跑——旧实现
            # 只把 failed > 0 计入 retry_cohorts，却仍在完结判定里把缩水批次算
            # 作不完整，于是 resume_from 越过全部批次、成员列表恢复后也永不
            # 重采，任务永久卡在 running 且每次白拉全量成员页。
            idx = _cohort_index(cohort)
            if idx >= 0:
                if failed > 0 or (cohort.sampled == 0 and cohort.member_count > 0):
                    retry_cohorts.add(idx)
                else:
                    retry_cohorts.discard(idx)
            if 0 <= idx < len(merged_cohorts):
                merged_cohorts[idx] = cohort
            else:
                merged_cohorts.append(cohort)
            partial_ds = ForumHistoryDataset(
                forum_name=forum_name, total_pages=0, total_members_listed=0,
                truncated=_incomplete_now(), max_pages=max_pages,
                cohorts=list(merged_cohorts),
            )
            self.db.put_cache(
                partial_key, "member_history_partial", {"run": run_key},
                payload=partial_ds.to_payload(), coverage_end_ts=int(time.time()),
            )
            self.db.update_run(
                run_key, stage="cohort",
                cursor={
                    "done_cohorts": len(merged_cohorts),
                    "bounds": [[s, e] for s, e in current_bounds],
                    "total": current_total,
                    "truncated": _incomplete_now(),
                    "failed_cohorts": sorted(retry_cohorts),
                },
            )
            self.db.save_profiles_and_follows_batch(
                [(s.profile, s.followed_forums) for s in cohort.samples]
            )

        try:
            dataset = await ForumHistoryCollector(self.gateway).collect_forum_history(
                forum_name,
                cohorts=cohorts,
                sample_per_cohort=sample_per_cohort,
                max_pages=max_pages,
                follow_forum_pages=follow_forum_pages,
                resume_from=len(existing_cohorts),
                existing_cohorts=existing_cohorts,
                retry_cohorts=retry_cohorts,
                bounds=bounds,
                on_bounds=_on_bounds,
                on_cohort=_on_cohort,
            )
        except BaseException as exc:
            self._mark_interrupted(run_key, exc)
            raise
        await self._off_loop(
            self.db.save_profiles_and_follows_batch,
            [
                (sample.profile, sample.followed_forums)
                for cohort in dataset.cohorts
                for sample in cohort.samples
            ],
        )
        # Note the two distinct semantics restored here: ``truncated`` means
        # *incomplete* (failures / shrunken member list) and alone forbids
        # caching; ``page_capped`` only reports the coverage range (a normal
        # max_pages or Baidu 500-page cut-off) and must not block the cache,
        # otherwise every forum above ~12,000 members re-crawls forever.
        # C-01：历史游标里的 truncated 不再粘滞——续采后的成员页是本轮全量
        # 重新抓取的，其失败由本轮 dataset.truncated 覆盖；剩余失败批次由
        # retry_cohorts 表达；缩水批次按最终合并结果重算。
        incomplete = bool(
            dataset.truncated
            or retry_cohorts
            or any(c.sampled == 0 and c.member_count > 0 for c in dataset.cohorts)
        )
        dataset.truncated = incomplete
        if not incomplete:
            await self._off_loop(
                self.db.put_cache,
                key,
                "member_history",
                {"forum": forum_name, "cohorts": cohorts, "sample": sample_per_cohort,
                 "max_pages": max_pages, "follow_forum_pages": follow_forum_pages},
                payload=dataset.to_payload(),
                coverage_end_ts=int(time.time()),
            )
            self.db.finish_run(run_key)
            self.db.delete_cache_entry(partial_key)
        else:
            # Destroying the checkpoint of an incomplete run threw away every
            # finished cohort, so the next attempt had to re-crawl from scratch.
            self.db.update_run(run_key, stage="interrupted", status="running")
            dataset.note += " 结果不完整（历史批次失败或成员列表缩水），未写入长期缓存（断点已保留，可续采）。"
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
        activity_window_hours: float = 8.0,
        with_comments: bool = True,
    ) -> ActivityHistoryDataset:
        events = self.db.get_activity_events(
            forum_name, periods[0].start_ts, max(p.end_ts for p in periods)
        )
        if not with_comments:
            events = [ev for ev in events if str(ev.get("kind") or "") != "comment"]
        period_ts: list[dict[str, list[int]]] = [dict() for _ in periods]
        stores: list[dict[str, dict[str, Any]]] = [dict() for _ in periods]
        for ev in events:
            idx = self._period_index(periods, int(ev["ts"]))
            if idx is None:
                continue
            key = ev["user_key"]
            period_ts[idx].setdefault(key, []).append(int(ev["ts"]))
            if key not in stores[idx]:
                stores[idx][key] = {
                    "user_key": key,
                    "user_id": int(ev.get("user_id", 0) or 0),
                    "portrait": ev.get("portrait", ""),
                    "user_name": ev.get("user_name", ""),
                }
        weights = [
            {key: temporal_activity_weight(ts, activity_window_hours) for key, ts in bucket.items()}
            for bucket in period_ts
        ]

        cohorts: list[CohortData] = []
        missing = 0
        for i, period in enumerate(periods):
            entries = sorted(
                stores[i].values(),
                # BUG-07: str(0) 恒为真会吞掉 user_name 回退；user_id 缺席时须落空串。
                key=lambda e: (e["portrait"] or (f"uid:{e['user_id']}" if e["user_id"] else "") or e["user_name"]),
            )
            loaded_map = self.db.load_profiles_and_follows([entry["user_key"] for entry in entries])
            archived = [e for e in entries if loaded_map.get(e["user_key"]) is not None]
            missing += len(entries) - len(archived)
            if not archived:
                # No archived profile at all: a placeholder-only cohort would be
                # all-hidden and must not satisfy the cache reuse check.
                cohorts.append(
                    CohortData(
                        label=period.label,
                        member_count=len(stores[i]),
                        samples=[],
                        sampled=0,
                    )
                )
                continue
            pool = archived
            cap = int(max_users_per_period)
            if cap > 0 and len(pool) > cap:
                rng = random.Random(f"{forum_name}:{period.label}:{cap}")
                pool = rng.sample(pool, cap)
            samples: list[ForumMemberSample] = []
            for entry in pool:
                key = entry["user_key"]
                if not key:
                    continue
                profile, follows = loaded_map[key]
                hidden = profile.follow_forums_hidden
                samples.append(
                    ForumMemberSample(
                        profile=profile, target_forum_level=0,
                        followed_forums=follows, privacy_hidden=hidden,
                        weight=weights[i].get(key, 1.0),
                    )
                )
            cohorts.append(
                CohortData(label=period.label, member_count=len(stores[i]), samples=samples, sampled=len(samples))
            )

        note = "复用已归档的活动事件（未重新爬取网络）。"
        if missing:
            note += f" 其中 {missing} 名用户缺少已归档资料，已从样本中排除（不计入有效分母）。"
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

    @_serialized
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
        max_users_per_period: int = DEFAULT_SAMPLE_CAP,
        follow_forum_pages: int = 5,
        activity_window_hours: float = 8.0,
        refresh: bool = False,
        restart: bool = False,
        max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
    ) -> ActivityHistoryDataset:
        if not periods:
            raise ValueError("至少需要一个时间段")
        # BUG-09: 语义等价参数归一化——max_users_per_period 的 <=0 与 None 都是
        # 「不限」（下游 cap>0 判定），activity_window_hours 统一 float，保证
        # 单飞锁键、run_key 与覆盖区间登记一致，等价调用共享断点与缓存。
        max_users_per_period = 0 if max_users_per_period is None or int(max_users_per_period) <= 0 else int(max_users_per_period)
        activity_window_hours = float(activity_window_hours)
        if not math.isfinite(activity_window_hours):
            # NaN 经 max/min 实参顺序穿透钳制；与 temporal_activity_weight 的
            # 非有限值兜底（有效窗口 1.0 小时）保持一致。
            activity_window_hours = 1.0
        # BUG-06: 与采集层（collect_forum_activity_history 的 rn/comment_limit/
        # max_reply_pages 钳制和 temporal_activity_weight 的窗口上界）完全一致，
        # 保证 run_key、单飞锁与 coverage 登记的都是实际生效参数。
        rn = max(2, min(30, int(rn)))
        comment_limit = max(1, min(50, int(comment_limit)))
        max_reply_pages = max(1, int(max_reply_pages))
        activity_window_hours = min(max(activity_window_hours, 1.0), 87600.0)
        periods = sorted(periods, key=lambda p: p.start_ts)
        start_ts = periods[0].start_ts
        end_ts = max(p.end_ts for p in periods)
        now = int(time.time())
        effective_end = min(end_ts, now)
        # Compare against the running maximum end, not just the previous period:
        # with a nested interval the window [previous.end, max_end] is still
        # covered and a pairwise check would wrongly mark the run discontinuous.
        contiguous = True
        running_end = periods[0].end_ts
        for period in periods[1:]:
            if period.start_ts > running_end + 1:
                contiguous = False
                break
            running_end = max(running_end, period.end_ts)
        period_sig = "|".join(f"{p.label}:{p.start_ts}-{p.end_ts}" for p in periods)
        run_key = (
            f"run:activity:{forum_name}|{sort}|{period_sig}|m{max_pages}|t{max_threads}"
            f"|c{int(with_comments)}|cl{comment_limit}|rp{max_reply_pages}|w{activity_window_hours}"
            f"|u{max_users_per_period}|f{follow_forum_pages}|rn{rn}"
        )
        if restart:
            self.db.clear_run(run_key)
        run = self.db.get_run(run_key)
        has_resume = run is not None and run.get("status") == "running" and not restart
        ranges = self.db.get_activity_ranges(forum_name, sort)

        def _depth_ok(row: dict[str, Any]) -> bool:
            archived_cap = int(row.get("max_users", 0) or 0)
            req_cap = int(max_users_per_period)
            cap_ok = archived_cap <= 0 or (req_cap > 0 and archived_cap >= req_cap)
            return (
                cap_ok
                and (not with_comments or int(row.get("with_comments", 0) or 0) >= 1)
                and (not with_comments or int(row.get("comment_limit", 0) or 0) >= comment_limit)
                and int(row.get("max_reply_pages", 0) or 0) >= max_reply_pages
                and int(row.get("follow_forum_pages", 0) or 0) >= follow_forum_pages
                and abs(float(row.get("weight_window", 0) or 0) - float(activity_window_hours)) < 1e-6
            )

        def _end_ok(row: dict[str, Any]) -> bool:
            end = int(row["end_ts"])
            if end >= effective_end:
                return True
            # A "current" request may reuse slightly older coverage, but only if it
            # still reaches the last requested segment; otherwise the newest
            # segment would come back empty from cache.
            if end_ts < now - 3600:
                return False
            return end >= max(now - max_age_seconds, int(periods[-1].start_ts))

        def _fresh(row: dict[str, Any]) -> bool:
            if int(row["end_ts"]) >= now - 3600:
                return self._age_seconds(row.get("fetched_at", "")) <= max_age_seconds
            return True  # historical windows are immutable

        covering = next(
            (
                r for r in ranges
                if _depth_ok(r)
                and int(r["start_ts"]) <= start_ts
                and _end_ok(r)
                and _fresh(r)
            ),
            None,
        )
        covered = covering is not None
        if (
            covered
            and not refresh
            and not restart
            and not has_resume
            and periods_fully_archived(
                periods, ranges, depth_ok=_depth_ok, fresh=_fresh
            )
        ):
            cached = self._dataset_from_events(
                forum_name, periods, sort, max_users_per_period, activity_window_hours,
                with_comments=with_comments,
            )
            target_met = all(
                cohort.sampled >= (
                    min(cohort.member_count, max_users_per_period)
                    if max_users_per_period > 0 else cohort.member_count
                )
                for cohort in cached.cohorts
            )
            if target_met:
                return cached
        if covered and not refresh and not restart and not has_resume:
            cached = self._dataset_from_events(
                forum_name, periods, sort, max_users_per_period, activity_window_hours,
                with_comments=with_comments,
            )
            target_met = all(
                cohort.sampled >= (
                    min(cohort.member_count, max_users_per_period)
                    if max_users_per_period > 0 else cohort.member_count
                )
                for cohort in cached.cohorts
            )
            if target_met:
                return cached
            # A coarser earlier window may have archived only a fraction of the
            # users needed for this finer split; fall through and collect. Do not
            # silently return a biased/under-sampled dataset.

        cursor: dict[str, Any] = {}
        prior_events: list[dict[str, Any]] = []
        existing_by_period: list[list[ForumMemberSample]] = [[] for _ in periods]
        if run is not None and run.get("status") == "running" and not restart:
            try:
                cursor = json.loads(run.get("cursor_json") or "{}")
            except ValueError:
                cursor = {}
            if not isinstance(cursor, dict):
                cursor = {}
            prior_events = self.db.get_activity_events(forum_name, start_ts, end_ts)
            if not with_comments:
                prior_events = [
                    ev for ev in prior_events if str(ev.get("kind") or "") != "comment"
                ]
            existing_by_period = [
                self.db.load_partial_samples(run_key, i) for i in range(len(periods))
            ]
        self.db.start_run(run_key, "activity_history", {
            "forum": forum_name, "sort": sort, "periods": period_sig,
            "max_pages": max_pages, "max_threads": max_threads,
        }, cursor=cursor)

        def _on_page(new_events: list[dict[str, Any]], page_cursor: dict[str, Any]) -> None:
            self.db.add_activity_events(forum_name, new_events)
            cursor.update(page_cursor)
            self.db.update_run(run_key, stage="scan", cursor=cursor)

        buffer = _PartialSampleBuffer(self.db, run_key)

        def _on_sample_period(period_index: int, sample: ForumMemberSample) -> None:
            buffer.add(sample, period_index)

        try:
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
                activity_window_hours=activity_window_hours,
                prior_events=prior_events,
                resume_cursor=cursor,
                on_page=_on_page,
                existing_samples_by_period=existing_by_period,
                on_sample_period=_on_sample_period,
            )
        except BaseException as exc:
            try:
                buffer.flush()  # keep already-collected per-period samples
            except Exception as flush_exc:  # noqa: BLE001
                logger.warning("flush while interrupting failed: %s", flush_exc, exc_info=True)
            self._mark_interrupted(run_key, exc)
            raise
        buffer.flush()
        await self._off_loop(self.db.add_activity_events, forum_name, dataset.events)
        if dataset.event_remap:
            await self._off_loop(
                self.db.remap_activity_user_keys, forum_name, dataset.event_remap
            )
        items = [
            (sample.profile, sample.followed_forums)
            for cohort in dataset.cohorts
            for sample in cohort.samples
        ]
        resolved_remap = await self._off_loop(self.db.save_profiles_and_follows_batch, items)
        if resolved_remap:
            # BUG-01: 反向身份合并把弱键解析到库内强键后，扫描期以弱键落盘的
            # 活动事件必须跟着迁移，否则永久查不到资料、缓存穿透重抓。
            await self._off_loop(
                self.db.remap_activity_user_keys, forum_name, resolved_remap
            )
        if not dataset.truncated and contiguous and effective_end >= start_ts:
            self.db.set_activity_coverage(
                forum_name,
                sort,
                start_ts,
                effective_end,
                max_users_per_period,
                with_comments=with_comments,
                comment_limit=comment_limit,
                max_reply_pages=max_reply_pages,
                follow_forum_pages=follow_forum_pages,
                weight_window=activity_window_hours,
            )
        elif not contiguous:
            dataset.note += " 传入时间段不连续，未登记为连续覆盖区间（下次查询将重新抓取）。"
        if end_ts > now:
            dataset.note += " 请求区间包含未来时间，覆盖范围仅登记到当前时刻。"
        # M-02: 预算截断（线程/页预算）属正常覆盖范围，正常完结；由瞬态抓取
        # 失败导致的 truncated 不登记覆盖区间，此时保留断点以便下次续采补齐，
        # 否则结果既无缓存又无断点，下次必须从第 1 页重跑。
        if dataset.truncated and "抓取失败" in dataset.note:
            self.db.update_run(run_key, stage="interrupted", status="running")
        else:
            self.db.finish_run(run_key)
        return dataset
