"""Multi-strategy async forum member & composition collector with drilldown support."""

from __future__ import annotations

import asyncio
import logging
import random
import time
import uuid
from typing import Any, Callable

from ..models import (
    ForumMemberSample,
    ForumSnapshotMeta,
    UserProfile,
    expand_target_forums,
)
from .concurrency import fetch_pages, run_bounded
from .gateway import TiebaGateway, UpstreamCollectionError, _PermanentUpstreamError
from .user_collector import UserCollector, _extract_profile
from ..config import DEFAULT_SAMPLE_CAP, MAX_MEMBER_PAGES, MAX_MEMBER_SAMPLES

logger = logging.getLogger(__name__)

# ThreadSortType.CREATE = 1（aiotieba 的 get_threads 默认 REPLY = 6，本模块一律不用）
_THREAD_SORT_CREATE = 1

async def _safe_get_member_users(client: Any, forum_name: str, pn: int) -> Any:
    """Wrap ``get_member_users`` so an empty member list does not abort the crawl.

    aiotieba raises ``IndexError: list index out of range`` for forums whose
    member list is empty (closed/small/renamed bars). An empty page is a valid
    result for our purposes, so turn that specific failure into an empty page.
    """
    try:
        return await client.get_member_users(forum_name, pn=pn)
    except IndexError:
        logger.warning("get_member_users(%r, pn=%d) 返回空列表，按 0 名成员处理", forum_name, pn)
        return None

#: Above this share of failed member fetches the snapshot is refused rather
#: than cached as complete; below it the loss is recorded in the metadata.
FAILURE_ABORT_RATIO = 0.05


def _level_of(obj: Any, default: int = 0) -> int:
    """Read .level without turning a legitimate 0 into something else.

    ``getattr(obj, "level", 1) or 1`` treated every falsy value as "missing",
    so a user at Lv.0 (posts in the forum without following it) was recorded as
    Lv.1 and slipped past ``level_to_out=1``.
    """
    raw = getattr(obj, "level", None)
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


class ForumCollector:
    """Collects members of a Tieba forum and their cross-forum composition.

    Supports three sampling strategies:
    - `member_list`: Recent followers via `client.get_member_users` (preserves original tiebachengfen behavior)
    - `rank_list`: High-level core members via `client.get_rank_users`
    - `active_threads`: 按**发帖时间**倒序取最新主题帖，采集这些帖子的作者
      （不使用 aiotieba 默认的「按回复时间」排序）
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
        active_threads_window_hours: int = 0,
        with_comments: bool = True,
        comment_limit: int = 10,
        max_reply_pages: int = 3,
        max_threads: int = 400,
        follow_forum_pages: int = 5,
    ) -> tuple[list[tuple[UserProfile, int]], int]:
        """Sample forum users and return `(qualified_users_with_level, filtered_low_level_count)`."""
        client = self.gateway.client
        seen: dict[str, tuple[UserProfile, int]] = {}
        # active_threads 委托成分历史采集后，窗口对数权重从这里传给下游样本。
        self._member_weights: dict[str, float] = {}
        filtered_low = 0
        # max_concurrency <= 0 = 不限制：翻页也全部同时发起。
        # 之前 max(2, 0) 会把「不限」悄悄变成「只并发 2 页」。
        _cc = int(getattr(self.gateway.config, "max_concurrency", 8))
        concurrency = _cc if _cc > 0 else 0

        # Tieba's member/rank list redirects pages > 500 back to page 1.
        if strategy in ("member_list", "rank_list"):
            pages = min(pages, MAX_MEMBER_PAGES)

        def _add(prof: UserProfile, lvl: int) -> None:
            nonlocal filtered_low
            # M-05: 用 has_identity 统一判定——空白 portrait / 负 user_id 都应
            # 视为无效身份，否则 canonical_key 抛 ValueError 打崩整吧采集。
            if not prof.has_identity:
                return  # ignore anonymous/invalid identities
            key = prof.canonical_key
            if lvl < level_to_out:
                if key not in low_seen:
                    low_seen.add(key)
                    filtered_low += 1
                return
            seen.setdefault(key, (prof, lvl))

        low_seen: set[str] = set()

        if strategy == "member_list":
            try:
                page_results, failed_pages = await fetch_pages(
                    lambda pn: self.gateway.call(client.get_member_users, forum_name, pn=pn),
                    max_pages=pages,
                    concurrency=concurrency,
                )
            except (UpstreamCollectionError, RuntimeError) as exc:
                # 空壳吧（有 fid 但无成员列表页）会让 aiotieba 抛
                # "list index out of range"。这类吧本质就是 0 名成员，
                # 记为 0 人快照而非让整批统计失败。
                if "list index out of range" in str(exc):
                    logger.warning("贴吧 %r 无成员列表（空壳吧），记为 0 名成员", forum_name)
                    return [], 0
                raise
            if failed_pages:
                raise RuntimeError(f"成员列表有 {failed_pages} 页抓取失败，拒绝写入不完整快照")
            for res in page_results:
                if res is None:
                    continue
                for m in getattr(res, "objs", []) or []:
                    lvl = _level_of(m)
                    # NEW-02: 与 _extract_profile 统一归一化——空白 portrait/负 id
                    # 不再作为身份参与后续 id_arg 选择与 canonical_key。
                    prof = _extract_profile(m)
                    _add(prof, lvl)

        elif strategy == "rank_list":
            page_results, failed_pages = await fetch_pages(
                lambda pn: self.gateway.call(client.get_rank_users, forum_name, pn=pn),
                max_pages=pages,
                concurrency=concurrency,
            )
            if failed_pages:
                raise RuntimeError(f"等级排行有 {failed_pages} 页抓取失败，拒绝写入不完整快照")
            for res in page_results:
                for m in getattr(res, "objs", []) or []:
                    lvl = _level_of(m)
                    prof = _extract_profile(m)
                    _add(prof, lvl)

        elif strategy == "active_threads":
            # 与「成分历史」完全一致的采集口径：按发帖时间二分定位起始页、
            # 逐帖抓回复与楼中楼、按 activity_window_hours 做 1+log2(N) 对数加权。
            # 只保留窗口内发帖/回复/楼中楼的用户，绝不按回复时间排序。
            from .activity_history import ActivityPeriod, ForumActivityHistoryCollector

            window_hours = float(active_threads_window_hours or 24.0)
            now = int(time.time())
            periods = [
                ActivityPeriod(
                    label=f"近 {window_hours:g} 小时",
                    start_ts=now - int(window_hours * 3600),
                    end_ts=now + 1,
                )
            ]
            act = ForumActivityHistoryCollector(self.gateway)
            dataset = await act.collect_forum_activity_history(
                forum_name,
                periods,
                sort="create",
                rn=30,
                max_pages=pages,
                max_threads=max_threads,
                with_comments=with_comments,
                comment_limit=comment_limit,
                max_reply_pages=max_reply_pages,
                max_users_per_period=MAX_MEMBER_SAMPLES,
                # 与成分历史完全一致的口径：复用调用方传入的关注吧页数，
                # 不再写死 1 —— 否则 active_threads 抓到的成分永远只有第一页。
                follow_forum_pages=follow_forum_pages,
                activity_window_hours=window_hours,
            )
            for cohort in dataset.cohorts:
                for sample in cohort.samples:
                    lvl = int(getattr(sample, "target_forum_level", 0) or 0)
                    prof = sample.profile
                    _add(prof, lvl)
                    key = prof.canonical_key
                    w = float(getattr(sample, "weight", 1.0) or 1.0)
                    prev = self._member_weights.get(key)
                    if prev is None or w > prev:
                        self._member_weights[key] = w

        else:
            raise ValueError(f"Unsupported sampling strategy: {strategy}")

        members = list(seen.values())
        if len(members) > MAX_MEMBER_SAMPLES:
            rng = random.Random(f"{forum_name}:{strategy}:member_cap")
            members = rng.sample(members, MAX_MEMBER_SAMPLES)
        return members, filtered_low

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
        active_threads_window_hours: int = 0,
        with_comments: bool = True,
        comment_limit: int = 10,
        max_reply_pages: int = 3,
        max_threads: int = 400,
        max_members: int | None = DEFAULT_SAMPLE_CAP,
        existing_samples: list[ForumMemberSample] | None = None,
        on_sample: Callable[[ForumMemberSample], None] | None = None,
        progress_cb: Callable[[int, int], None] | None = None,
        user_cache_loader: Callable[[list[str]], Any] | None = None,
        shared_user_cache: dict[str, tuple[UserProfile, list[Any], bool]] | None = None,
        shared_inflight: dict[str, asyncio.Future[tuple[UserProfile, list[Any], bool] | None]] | None = None,
    ) -> tuple[ForumSnapshotMeta, list[ForumMemberSample]]:
        """Collect forum members, their demographic profiles, and their followed forums."""
        fid = 0
        if hasattr(self.gateway.client, "get_fid"):
            try:
                fid = int(await self.gateway.call(self.gateway.client.get_fid, forum_name) or 0)
            except _PermanentUpstreamError:
                # 吧不存在（错误码 3「该吧还未创建」）时绝不能继续：
                # get_member_users 对不存在的吧不报错，而是返回全站随机用户
                # （实测 total_page=56059），会把整份成分统计污染成无关人群。
                raise
            except Exception:  # noqa: BLE001
                fid = 0

        # 成员列表接口对不存在的吧会返回全站随机用户（实测 total_page=56059），
        # 必须先确认吧真实存在。get_forum 对不存在的吧抛 _PermanentUpstreamError，
        # 这里直接向上抛，让调用方按「该吧不可采」跳过而不是写入脏数据。
        try:
            await self.gateway.call(self.gateway.client.get_forum, forum_name)
        except _PermanentUpstreamError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("get_forum(%r) 失败（非永久错误，继续尝试采集）: %s", forum_name, exc)

        qualified, filtered_low = await self.sample_members(
            forum_name,
            strategy=strategy,
            pages=pages,
            level_to_out=level_to_out,
            active_threads_window_hours=active_threads_window_hours,
            with_comments=with_comments,
            comment_limit=comment_limit,
            max_reply_pages=max_reply_pages,
            max_threads=max_threads,
            follow_forum_pages=follow_forum_pages,
        )
        existing = list(existing_samples or [])
        dedup_existing: dict[str, ForumMemberSample] = {}
        for sample in existing:
            dedup_existing.setdefault(sample.profile.canonical_key, sample)
        existing = list(dedup_existing.values())

        def _profile_keys(prof: UserProfile) -> set[str]:
            keys = {prof.canonical_key}
            if prof.portrait:
                keys.add(prof.portrait)
            if prof.user_id:
                keys.add(f"uid:{prof.user_id}")
            if prof.user_name:
                keys.add(f"un:{prof.user_name}")
            return keys

        existing_keys: set[str] = set()
        for sample in existing:
            existing_keys.update(_profile_keys(sample.profile))
        qualified = [
            item for item in qualified if not (_profile_keys(item[0]) & existing_keys)
        ]
        if max_members is not None:
            max_members = int(max_members)
            if max_members > 0:
                remaining = max(0, max_members - len(existing))
                if remaining == 0:
                    qualified = []
                elif len(qualified) > remaining:
                    rng = random.Random(f"{forum_name}:{strategy}:{max_members}")
                    qualified = rng.sample(qualified, remaining)
        total = len(qualified)

        # 跨吧 / 复查用户级缓存预加载：一次批量读 SQLite，命中成员跳过所有网络请求。
        db_cached_users: dict[str, tuple[UserProfile, list[Any]]] = {}
        if user_cache_loader is not None and qualified:
            candidate_keys = list(
                dict.fromkeys(
                    k
                    for prof, _ in qualified
                    for k in _profile_keys(prof)
                )
            )
            try:
                loaded = user_cache_loader(candidate_keys)
                if asyncio.iscoroutine(loaded):
                    loaded = await loaded
                if isinstance(loaded, dict):
                    db_cached_users = loaded
            except Exception as exc:  # noqa: BLE001
                logger.debug("user_cache_loader failed: %s", exc)

        def _merge_profile_fields(base_prof: UserProfile, cached_prof: UserProfile) -> UserProfile:
            merged = UserProfile(
                user_id=cached_prof.user_id or base_prof.user_id,
                portrait=cached_prof.portrait or base_prof.portrait,
                user_name=cached_prof.user_name or base_prof.user_name,
                nick_name=cached_prof.nick_name or base_prof.nick_name,
                tieba_uid=cached_prof.tieba_uid or base_prof.tieba_uid,
                gender=cached_prof.gender if cached_prof.gender != "unknown" else base_prof.gender,
                age=cached_prof.age or base_prof.age,
                ip_location=cached_prof.ip_location or base_prof.ip_location,
                sign=cached_prof.sign or base_prof.sign,
                post_num=cached_prof.post_num or base_prof.post_num,
                thread_num=cached_prof.thread_num or base_prof.thread_num,
                fan_num=cached_prof.fan_num or base_prof.fan_num,
                follow_num=cached_prof.follow_num or base_prof.follow_num,
                forum_num=cached_prof.forum_num or base_prof.forum_num,
                is_vip=cached_prof.is_vip or base_prof.is_vip,
                follow_forums_hidden=cached_prof.follow_forums_hidden,
                follow_forums_fetched=True,
            )
            return merged

        def _lookup_cached(prof: UserProfile) -> tuple[UserProfile, list[Any], bool] | None:
            keys = _profile_keys(prof)
            if shared_user_cache is not None:
                for k in keys:
                    hit = shared_user_cache.get(k)
                    if hit is not None:
                        c_prof, c_follows, c_hidden = hit
                        if not enrich_profile or c_prof.age or c_prof.ip_location or c_prof.gender != "unknown":
                            return _merge_profile_fields(prof, c_prof), c_follows, c_hidden
            if db_cached_users:
                for k in keys:
                    hit = db_cached_users.get(k)
                    if hit is not None:
                        c_prof, c_follows = hit
                        if not enrich_profile or c_prof.age or c_prof.ip_location or c_prof.gender != "unknown":
                            return _merge_profile_fields(prof, c_prof), c_follows, bool(c_prof.follow_forums_hidden and not c_follows)
            return None

        async def _fetch_member_uncached(prof: UserProfile) -> tuple[UserProfile, list[Any], bool] | None:
            # 优先传 user_id (int)：aiotieba.get_follow_forums 遇到 str 会每页额外发一次 get_user_info!
            enrich_id_arg: str | int = prof.portrait or (prof.user_id if prof.user_id > 0 else "") or prof.user_name
            if enrich_profile and (not prof.age and not prof.ip_location and prof.gender == "unknown"):
                try:
                    enriched = await self.user_collector.resolve_profile(enrich_id_arg)
                    if enriched.portrait or enriched.user_id:
                        # A partial enrichment may come back without a portrait;
                        # replacing the profile wholesale then downgraded the
                        # canonical key and detached the sample from its user row.
                        for name in ("portrait", "user_id", "user_name", "nick_name"):
                            if not getattr(enriched, name) and getattr(prof, name):
                                setattr(enriched, name, getattr(prof, name))
                        prof = enriched
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Profile enrich failed for %s: %s", enrich_id_arg, exc)

            follow_id_arg: str | int = (prof.user_id if prof.user_id > 0 else "") or prof.portrait or prof.user_name
            try:
                follows, hidden = await self.user_collector.fetch_follow_forums(
                    prof.canonical_key, follow_id_arg, max_pages=follow_forum_pages,
                    user_name_hint=prof.user_name or "",
                )
            except asyncio.CancelledError:
                raise
            except _PermanentUpstreamError as exc:
                # R16-H01: 单用户永久错误（封禁/注销/无权查看）不可重试。若返回
                # None 会计入失败数——小吧或续采尾部只剩这类成员时失败率必然
                # >= 阈值，采集永久卡死在 running。按「关注列表不可见」正常落盘。
                logger.debug("permanent follow error for %s: %s", follow_id_arg, exc)
                prof.follow_forums_fetched = True
                prof.follow_forums_hidden = True
                return (prof, [], True)
            except Exception as exc:  # noqa: BLE001
                # 瞬态错误返回 None：计入失败数并要求续采重试该成员。
                logger.debug("follow fetch failed for %s: %s", follow_id_arg, exc)
                return None
            prof.follow_forums_fetched = True
            prof.follow_forums_hidden = hidden
            return (prof, follows, hidden)

        async def _process_member(prof: UserProfile, target_level: int) -> ForumMemberSample | None:
            weight = float(getattr(self, "_member_weights", {}).get(prof.canonical_key, 1.0))
            cached = _lookup_cached(prof)
            if cached is not None:
                c_prof, c_follows, c_hidden = cached
                s = ForumMemberSample(
                    profile=c_prof,
                    target_forum_level=target_level,
                    followed_forums=c_follows,
                    privacy_hidden=c_hidden,
                    weight=weight,
                )
                s._from_cache = True   # 已在库中，跳过断点写库
                return s

            ukey = prof.canonical_key
            if shared_inflight is not None:
                wait_cap = max(
                    60.0,
                    float(getattr(self.gateway.config, "request_timeout", 30.0)) * 2.0,
                )
                existing_fut = shared_inflight.get(ukey)
                if existing_fut is not None:
                    try:
                        res = await asyncio.wait_for(asyncio.shield(existing_fut), timeout=wait_cap)
                    except asyncio.TimeoutError:
                        return None
                    if res is None:
                        return None
                    r_prof, r_follows, r_hidden = res
                    s = ForumMemberSample(
                        profile=_merge_profile_fields(prof, r_prof),
                        target_forum_level=target_level,
                        followed_forums=r_follows,
                        privacy_hidden=r_hidden,
                        weight=weight,
                    )
                    s._from_cache = True
                    return s
                loop = asyncio.get_running_loop()
                fut: asyncio.Future[tuple[UserProfile, list[Any], bool] | None] = loop.create_future()
                shared_inflight[ukey] = fut
                res = None
                try:
                    res = await _fetch_member_uncached(prof)
                    if res is not None and shared_user_cache is not None:
                        for k in _profile_keys(res[0]):
                            shared_user_cache[k] = res
                finally:
                    # 无论正常完成、异常还是 owner 被取消，都必须 resolve fut，
                    # 彻底杜绝 waiter 在 asyncio.shield(fut) 上永久挂起。
                    if not fut.done():
                        fut.set_result(res)
                    if shared_inflight.get(ukey) is fut:
                        shared_inflight.pop(ukey, None)
            else:
                res = await _fetch_member_uncached(prof)
                if res is not None and shared_user_cache is not None:
                    for k in _profile_keys(res[0]):
                        shared_user_cache[k] = res

            if res is None:
                return None
            r_prof, r_follows, r_hidden = res
            return ForumMemberSample(
                profile=r_prof,
                target_forum_level=target_level,
                followed_forums=r_follows,
                privacy_hidden=r_hidden,
                weight=weight,
            )

        # Sliding-window concurrency: replaces fixed-wave batching so one slow
        # member never stalls the other workers in its wave.
        concurrency_cfg = int(getattr(self.gateway.config, "max_concurrency", 32))
        worker_limit = max(1, total if concurrency_cfg <= 0 else concurrency_cfg * 2)
        sem = asyncio.Semaphore(worker_limit)
        samples: list[ForumMemberSample] = []
        failures = 0
        done_count = 0
        follow_degraded = False

        async def _run_one(item: tuple[UserProfile, int]) -> None:
            nonlocal failures, done_count, follow_degraded
            async with sem:
                sample = await _process_member(item[0], item[1])
            done_count += 1
            if sample is None:
                failures += 1
            else:
                # 缓存命中（user_cache_loader 命中 / shared cache 命中）的成员
                # 本来就已经在 users + user_follow_forums 表里了，再走 buffer
                # 会让断点写库从 0 次变成 12000 次事务（batch=1 时实测 +40s/吧）。
                if on_sample is not None and not getattr(sample, "_from_cache", False):
                    on_sample(sample)
                samples.append(sample)
            # 关注吧接口整体不可用时（如 tiebac.baidu.com 不可达），继续重试
            # 只会把整个采集熔断掉，拿不到任何成员。此时降级：保留成员资料、
            # 关注吧置空，并在快照 note 里标明成分数据缺失。
            if not follow_degraded and done_count >= 5 and failures / done_count > 0.5:
                follow_degraded = True
                logger.warning(
                    "关注吧接口失败率过高（%d/%d），降级为仅成员资料（成分数据将缺失）",
                    failures,
                    done_count,
                )
            if progress_cb is not None:
                progress_cb(done_count, total)

        if qualified:
            await asyncio.gather(*(_run_one(item) for item in qualified))
        # A wave of failures must not be cached as a legitimate snapshot. The old
        # ceiling allowed up to 50% of members to vanish silently and then cached
        # the result for days with no trace; anything above 5% aborts so the
        # checkpoint survives, and a smaller loss is recorded on the snapshot.
        # BUG-03: 分母必须是含断点已有样本的全量口径——续采尾批 total 很小时，
        # 1 例瞬态失败就会超过 5% 阈值，把整体成功率 99% 的任务误熔断。
        grand_total = len(existing) + total
        if grand_total > 0 and not follow_degraded and (
            len(existing) + len(samples) == 0
            or failures / grand_total > FAILURE_ABORT_RATIO
        ):
            raise RuntimeError(
                f"成员资料抓取失败过多（{failures}/{grand_total}），已中止并保留断点"
            )
        all_samples_map: dict[str, ForumMemberSample] = {}
        for sample in existing + samples:
            all_samples_map.setdefault(sample.profile.canonical_key, sample)
        all_samples = list(all_samples_map.values())
        valid_users = sum(
            1
            for s in all_samples
            if not s.privacy_hidden and any(
                f.level >= level_to_valid and f.fname != forum_name for f in s.followed_forums
            )
        )
        hidden_users = sum(1 for s in all_samples if s.privacy_hidden)

        meta = ForumSnapshotMeta(
            snapshot_id=f"snap_{uuid.uuid4().hex[:10]}",
            forum_name=forum_name,
            fid=fid,
            sampling_strategy=strategy,
            pages_requested=pages,
            level_to_out=level_to_out,
            level_to_valid=level_to_valid,
            total_sampled_users=len(all_samples),
            valid_users=valid_users,
            hidden_users=hidden_users,
            filtered_low_level_users=filtered_low,
            failed_users=failures,
        )
        return meta, all_samples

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
            # BUG-07: 重复关注记录按 (level, effective_exp) 取最高，与
            # analyze_forum_snapshot 的去重口径一致，低等级在前不再引入偏差。
            sub_matches = [
                f for f in s.followed_forums
                if f.fname == sub_forum_name and f.level >= level_to_valid
            ]
            sub_match = (
                max(sub_matches, key=lambda f: (f.level, f.effective_exp()))
                if sub_matches else None
            )
            if sub_match is not None:
                matched_samples.append(
                    ForumMemberSample(
                        profile=s.profile,
                        target_forum_level=sub_match.level,
                        followed_forums=s.followed_forums,
                        privacy_hidden=False,
                        weight=s.weight,
                    )
                )

        drill_name = f"{parent_meta.forum_name} ∩ {sub_forum_name}"
        # BUG-02: 与 analyze_forum_snapshot 口径一致——只有除 A、B 之外还有达标
        # 关注吧的成员才算 valid_users，交集目标吧自身不计入。
        targets = expand_target_forums(drill_name)
        valid_users = sum(
            1 for s in matched_samples
            if any(ff.level >= level_to_valid and ff.fname not in targets for ff in s.followed_forums)
        )
        meta = ForumSnapshotMeta(
            snapshot_id=f"drill_{uuid.uuid4().hex[:10]}",
            forum_name=drill_name,
            fid=0,
            sampling_strategy=f"drilldown({parent_meta.sampling_strategy})",
            pages_requested=parent_meta.pages_requested,
            level_to_out=parent_meta.level_to_out,
            level_to_valid=level_to_valid,
            total_sampled_users=len(matched_samples),
            valid_users=valid_users,
            hidden_users=0,
            filtered_low_level_users=0,
            parent_snapshot_id=parent_meta.snapshot_id,
        )
        return meta, matched_samples
