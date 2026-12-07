"""Activity-based forum composition history with real calendar timestamps.

This is the precise "third method": instead of guessing time from member-list
order, it scans the forum's threads by **publish time** (newest first), reads
each thread's replies and embedded comments, and assigns every author to the
calendar period in which they actually posted. Threads are read until the page
is provably older than the requested window, so the crawl stops early.

Precision vs. coverage
----------------------
* Precise in *time* (real ``create_time``), unlike the member-order proxy.
* Only covers **active posters** (people who posted/replied/commented); purely
  silent members are invisible in this mode.
* Comments are the ones embedded by ``get_posts(with_comments=True)`` (up to
  ``comment_limit`` per floor by default); the remainder can be fetched at
  higher cost with a larger ``comment_limit``.
"""

from __future__ import annotations

import logging
import math
import random
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Callable

from ..analytics.history_stats import CohortData
from ..config import DEFAULT_SAMPLE_CAP
from ..models import ForumMemberSample, UserProfile
from .concurrency import has_page_error, run_bounded
from .gateway import TiebaGateway, UpstreamCollectionError, _PermanentUpstreamError
from .user_collector import UserCollector

logger = logging.getLogger(__name__)
CST = timezone(timedelta(hours=8))

# ThreadSortType / PostSortType integer values (avoids importing aiotieba here)
_THREAD_SORT_CREATE = 1
#: 纯水回复：整条只有数字 / 符号 / 中文数字，且很短。
#: 例：3、+3.6、+6、三、六、11、+1
_WATER_TEXT_PATTERN = re.compile(r"^[+\-0-9.．]+$")
_WATER_CN_DIGITS = set("一二三四五六七八九十百千万零两")


#: 标题里出现这些词，整帖跳过（盖楼/签到/水帖，不产出有意义成分）。
_WATER_THREAD_HINTS = (
    "水楼", "水贴", "水帖", "水塔", "盖楼", "刷经验", "水经验",
    "签到楼", "打卡楼", "经验楼", "经验+3", "经验+三", "水一贴",
)


def is_water_text(text: Any) -> bool:
    """判断一条回复是不是纯水（数字盖楼），是则不计入成分。

    只匹配「整条就是一个数字或带符号数字」以及「整条都是中文数字」两种形态，
    不碰「好」「嗯」这类短但真实的回复，避免误杀。
    """
    t = str(text or "").strip()
    if not t or len(t) > 8:
        return False
    if _WATER_TEXT_PATTERN.match(t):
        return True
    return all(ch in _WATER_CN_DIGITS for ch in t)


def is_water_thread_title(title: Any) -> bool:
    """标题命中水楼关键字时整帖跳过。"""
    t = str(title or "").strip()
    if not t:
        return False
    return any(hint in t for hint in _WATER_THREAD_HINTS)
_POST_SORT_DESC = 1


@dataclass(slots=True)
class ActivityPeriod:
    label: str
    start_ts: int
    end_ts: int

    def contains(self, ts: int) -> bool:
        return ts > 0 and self.start_ts <= ts <= self.end_ts


@dataclass(slots=True)
class ActivityHistoryDataset:
    forum_name: str
    periods: list[ActivityPeriod]
    sort: str
    threads_scanned: int
    posts_scanned: int
    truncated: bool
    note: str
    cohorts: list[CohortData] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    event_remap: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_meta_dict(self) -> dict[str, Any]:
        return {
            "forum_name": self.forum_name,
            "sort": self.sort,
            "periods": [
                {"label": p.label, "start_ts": p.start_ts, "end_ts": p.end_ts}
                for p in self.periods
            ],
            "threads_scanned": self.threads_scanned,
            "posts_scanned": self.posts_scanned,
            "truncated": self.truncated,
            "note": self.note,
            "cohorts": [c.to_dict() for c in self.cohorts],
        }


def parse_date_to_ts(text: str, *, end_of_day: bool = False) -> int:
    """Parse ``YYYY-MM-DD`` or ``YYYY-MM-DD HH:MM`` in UTC+8 into a Unix ts."""
    value = text.strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(value, fmt)
        except ValueError:
            continue
        if fmt == "%Y-%m-%d" and end_of_day:
            dt = dt.replace(hour=23, minute=59, second=59)
        return int(dt.replace(tzinfo=CST).timestamp())
    raise ValueError(f"无法解析日期: {text!r}（应为 YYYY-MM-DD 或 YYYY-MM-DD HH:MM）")


def build_periods(start_text: str, end_text: str, segments: int) -> list[ActivityPeriod]:
    """Split ``[start, end]`` into ``segments`` equal calendar periods."""
    start = parse_date_to_ts(start_text)
    end = parse_date_to_ts(end_text, end_of_day=True)
    if end <= start:
        raise ValueError("结束日期必须晚于开始日期")
    span = end - start
    n = max(1, int(segments))
    if span < n:
        # Not enough seconds to split: one period would have start_ts > end_ts.
        n = max(1, int(span))
    step = span / n
    fmt = "%Y-%m-%d %H:%M" if step < 86400 else "%Y-%m-%d"
    periods: list[ActivityPeriod] = []
    for k in range(n):
        s = int(start + step * k)
        e = int(start + step * (k + 1)) - 1 if k < n - 1 else end
        if e < s:
            e = s
        sd = datetime.fromtimestamp(s, tz=CST).strftime(fmt)
        ed = datetime.fromtimestamp(e, tz=CST).strftime(fmt)
        periods.append(ActivityPeriod(label=f"{sd}~{ed}", start_ts=s, end_ts=e))
    return periods


def temporal_activity_weight(timestamps: list[int], window_hours: float = 8.0) -> float:
    """Temporal-dampened activity weight.

    Group a user's posts/comments into fixed wall-clock windows (default 8h) and
    sum ``1 + log2(count)`` per window. A 100-message argument inside one window
    thus contributes only ~7.6 instead of 100, while sustained activity across
    many windows keeps accumulating.
    """
    valid = [int(ts) for ts in timestamps if ts and ts > 0]
    if not valid:
        return 1.0
    # 建议3: 上界 10 年——传入 1e308 这类极大有限值时 window_hours*3600 会
    # 上溢 inf，令所有时间戳落入同一桶并破坏权重语义。
    window_hours = float(window_hours)
    if not math.isfinite(window_hours):
        # NaN 经 max/min 实参顺序会穿透钳制（此前靠 max(1.0, nan) 实参顺序
        # 隐式落到 1.0），现显式化：非有限值一律按最小窗口 1.0 处理。
        window_hours = 1.0
    window = max(1.0, min(window_hours, 87600.0)) * 3600.0
    buckets = Counter(int(ts // window) for ts in valid)
    return float(sum(1.0 + math.log2(count) for count in buckets.values() if count > 0))


def _as_int(value: Any) -> int:
    """Best-effort int conversion for untrusted upstream fields."""
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


def _dedupe_events(
    events: list[dict[str, Any]], resolve: Callable[[str], str]
) -> list[dict[str, Any]]:
    """Collapse identical ``(user_key, ts, kind)`` events after key unification.

    A resumed scan may re-read floors already archived by an earlier attempt
    (page drift after new posts), and the restored ``prior_events`` already
    contain them. SQLite de-duplicates on insert, but the in-memory list feeds
    ``temporal_activity_weight`` directly, so a duplicate would double the
    weight of that event for the run that resumed.
    """
    deduped: dict[tuple[str, int, str], dict[str, Any]] = {}
    for event in events:
        key = resolve(str(event.get("user_key") or ""))
        event["user_key"] = key
        deduped.setdefault(
            (key, int(event.get("ts") or 0), str(event.get("kind") or "")), event
        )
    return list(deduped.values())


class ForumActivityHistoryCollector:
    """Collect composition cohorts from users who actually posted in each period."""

    def __init__(self, gateway: TiebaGateway) -> None:
        self.gateway = gateway
        self.user_collector = UserCollector(gateway)
        # aliases (portrait / uid: / un:) -> provisional canonical key
        self._identity: dict[str, str] = {}
        self._alias_upgrades: dict[str, str] = {}

    def _concurrency(self) -> int:
        return max(2, int(getattr(self.gateway.config, "max_concurrency", 8)))

    @staticmethod
    def _thread_ts(thread: Any) -> int:
        return int(getattr(thread, "create_time", 0) or 0)

    @classmethod
    def _valid_stamps(cls, threads: Any) -> list[int]:
        """Timestamps of ordinary (non-pinned, positive) threads only.

        Pinned old announcements and zero-timestamp threads on page 1 would
        otherwise break the monotonicity the binary search relies on.
        """
        stamps: list[int] = []
        for thread in threads:
            if getattr(thread, "is_top", False):
                continue
            ts = cls._thread_ts(thread)
            if ts > 0:
                stamps.append(ts)
        return stamps

    @staticmethod
    def _period_index(periods: list[ActivityPeriod], ts: int) -> int | None:
        for i, period in enumerate(periods):
            if period.contains(ts):
                return i
        return None

    @staticmethod
    def _overlaps(periods: list[ActivityPeriod], created: int, last: int) -> bool:
        if created <= 0:
            return False
        last = last or created
        for period in periods:
            if created <= period.end_ts and last >= period.start_ts:
                return True
        return False

    @staticmethod
    def _entry_key(entry: dict[str, Any]) -> str:
        """Canonical key consistent with ``UserProfile.canonical_key``."""
        # R16-M01: 与 UserProfile.has_identity 对齐——空白 portrait/user_name
        # 不是身份，非正 user_id 也不构成 uid: 键。
        portrait = str(entry.get("portrait", "") or "").strip()
        uid = _as_int(entry.get("user_id", 0))
        name = str(entry.get("user_name", "") or "").strip()
        if portrait:
            return portrait
        if uid > 0:
            return f"uid:{uid}"
        if name:
            return f"un:{name}"
        return ""

    @staticmethod
    def _identity_keys(entry: dict[str, Any]) -> list[str]:
        keys: list[str] = []
        portrait = str(entry.get("portrait") or "").strip()
        if portrait:
            keys.append(portrait)
        uid = _as_int(entry.get("user_id", 0))
        if uid > 0:
            keys.append(f"uid:{uid}")
        name = str(entry.get("user_name") or "").strip()
        if name:
            keys.append(f"un:{name}")
        return keys

    def _resolve_identity(self, key: str) -> str:
        seen: set[str] = set()
        while key in self._identity and self._identity[key] != key and key not in seen:
            seen.add(key)
            key = self._identity[key]
        return key

    def _normalize_alias_upgrades(self) -> None:
        """Collapse every recorded upgrade onto its final target.

        A user can be upgraded twice (un:alice -> uid:100 -> tb.1.aaa). The
        per-step records would then ask the database to first move uid:100 and
        afterwards move un:alice *into* the now-empty uid:100, stranding those
        events on an intermediate key. Resolving each target here keeps the
        mapping order-independent.
        """
        for alias, target in list(self._alias_upgrades.items()):
            final = self._resolve_identity(target)
            if final != alias and self._identity.get(alias) != final:
                self._identity[alias] = final
            if final == alias:
                self._alias_upgrades.pop(alias, None)
            else:
                self._alias_upgrades[alias] = final

    def _sample_quality(self, sample: ForumMemberSample) -> tuple[int, int, int]:
        """Rank two samples of the same person; larger wins (N-02)."""
        try:
            rank = self._key_rank(sample.profile.canonical_key)[0]
        except ValueError:
            rank = 3  # 无身份：最弱
        return (
            0 if sample.privacy_hidden else 1,
            -rank,
            len(sample.followed_forums),
        )

    @staticmethod
    def _key_rank(key: str) -> tuple[int, str]:
        """Order identity keys by strength: portrait > uid: > un:, then lexicographically."""
        if key.startswith("uid:"):
            return (1, key)
        if key.startswith("un:"):
            return (2, key)
        return (0, key)

    def _merge_identity(self, entry: dict[str, Any]) -> tuple[str, set[str]]:
        """Deterministically merge one identity entry into the alias table.

        Returns ``(canonical_key, old_roots)``. The root used to be picked with
        ``next(iter(set))``, whose order follows the hash seed: on roughly half of
        the runs an already-known portrait was downgraded to ``un:``, which broke
        the link to the ``users`` row and dropped the profile on cache replay.
        Selection here is total and stable: portrait first, then ``uid:``, then
        ``un:``, ties broken lexicographically.
        """
        keys = self._identity_keys(entry)
        if not keys:
            return "", set()
        portrait = str(entry.get("portrait") or "").strip()
        old_roots = {self._resolve_identity(k) for k in keys if k in self._identity}
        candidates = old_roots | set(keys)
        primary = portrait or min(candidates, key=self._key_rank)
        canonical = self._resolve_identity(primary)
        # Path-compress every alias pointing at a folded root, checking the
        # *resolved* target so multi-hop nodes are compressed too, and overwrite
        # the upgrade record (a second upgrade must move the alias onward).
        # Collect first, then rewrite: mutating the table while resolving would
        # change the result of the next lookup.
        stale_aliases = [
            alias
            for alias, target in self._identity.items()
            if alias != canonical and self._resolve_identity(target) in old_roots
        ]
        for alias in stale_aliases:
            self._identity[alias] = canonical
            self._alias_upgrades[alias] = canonical
        for root in old_roots:
            if root != canonical:
                self._alias_upgrades[root] = canonical
        for alias in keys:
            self._identity[alias] = canonical
        return canonical, old_roots

    def _record(
        self,
        store: dict[str, dict[str, Any]],
        events: list[dict[str, Any]],
        user: Any,
        ts: int,
        kind: str,
    ) -> None:
        if user is None:
            return
        # R16-M01: 上游脏字段不得进入身份表——空白 portrait 与非正整数
        # user_id 会虚增 member_count，并在 _build 处抛 ValueError 造成
        # sampled < member_count 与永久缓存穿透。
        entry = {
            "portrait": str(getattr(user, "portrait", "") or "").strip(),
            "user_id": max(0, _as_int(getattr(user, "user_id", 0))),
            "user_name": str(getattr(user, "user_name", "") or "").strip(),
        }
        canonical, old_roots = self._merge_identity(entry)
        if not canonical:
            return
        keys = self._identity_keys(entry)
        # Fold every bucket keyed by a previous root (or by another alias of
        # this entry) into the canonical bucket, so a multi-hop upgrade
        # (un:alice -> uid:100 -> tb.1.aaa) never leaves a second entity.
        for stale_key in sorted(old_roots | set(keys)):
            if stale_key == canonical or stale_key not in store:
                continue
            stale = store.pop(stale_key)
            stale["user_key"] = canonical
            self._alias_upgrades[stale_key] = canonical
            merged = store.get(canonical)
            if merged is None:
                store[canonical] = stale
            else:
                for name in ("portrait", "user_id", "user_name"):
                    if stale.get(name):
                        merged[name] = stale[name]
        existing = store.get(canonical)
        if existing is None:
            store[canonical] = {"user_key": canonical, **entry}
        else:
            for name in ("portrait", "user_id", "user_name"):
                if entry[name]:
                    existing[name] = entry[name]
        if ts > 0:
            events.append(
                {
                    "user_key": canonical,
                    "user_id": entry["user_id"],
                    "portrait": entry["portrait"],
                    "user_name": entry["user_name"],
                    "ts": int(ts),
                    "kind": kind,
                }
            )

    def _fold_store(self, store: dict[str, dict[str, Any]]) -> None:
        """Re-key one period store so every alias points at its final canonical key."""
        if not store:
            return
        folded: dict[str, dict[str, Any]] = {}
        for key in sorted(store):
            entry = dict(store[key])
            canonical = self._resolve_identity(key) or key
            if canonical != key:
                self._alias_upgrades[key] = canonical
            entry["user_key"] = canonical
            merged = folded.get(canonical)
            if merged is None:
                folded[canonical] = entry
                continue
            for name in ("portrait", "user_id", "user_name"):
                if entry.get(name):
                    merged[name] = entry[name]
        store.clear()
        store.update(folded)

    async def _locate_start_page(
        self, forum_name: str, end_ts: int, total_page: int, max_pages: int, rn: int
    ) -> int | None:
        """Binary-search the first page whose oldest thread is at/older than ``end_ts``.

        Pages before it are entirely newer than the window and can be skipped
        without reading. Returns ``None`` when the whole forum is newer than the
        window.
        """
        client = self.gateway.client
        thread_sort = _THREAD_SORT_CREATE
        upper = min(total_page, max_pages)
        if upper <= 0:
            return None

        # Page 1 is the *newest* page. For a historical window its threads are
        # all newer than end_ts, so we must NOT bail out here; instead binary
        # search for the first page whose oldest thread is at/older than end_ts.
        # ``page_min_ts`` is non-increasing with page number (descending order),
        # so the predicate ``page_min <= end_ts`` is monotone False -> True.
        lo, hi = 1, upper
        start_page: int | None = None
        while lo <= hi:
            mid = (lo + hi) // 2
            res = await self.gateway.call(client.get_threads, forum_name, pn=mid, rn=rn, sort=thread_sort)
            if has_page_error(res):
                # 软错误不能当成「该页无帖」参与二分，否则会定位错页并采空。
                raise UpstreamCollectionError(
                    f"线程页 {mid} 返回错误: {getattr(res, 'err', None)!r}"
                )
            objs = list(getattr(res, "objs", []) or [])
            if not objs:
                hi = mid - 1
                continue
            stamps = self._valid_stamps(objs)
            if not stamps:
                # Page contains only pinned / zero-timestamp threads: no usable
                # ordering signal, so move toward older pages.
                lo = mid + 1
                continue
            if min(stamps) <= end_ts:
                start_page = mid
                hi = mid - 1
            else:
                lo = mid + 1
        return start_page

    async def _locate_post_page(
        self, tid: int, end_ts: int, total_page: int, rn: int
    ) -> int:
        """Find the first reply page whose oldest floor is at/older than ``end_ts``.

        Replies are newest-first; without this, a thread bumped by hundreds of
        post-window replies would exhaust the page budget on newer pages and
        miss every in-window floor.
        """
        # 没有页数上限后，二分只在「确实需要跳页」时才有意义：
        # 单页帖子不必探测，其余一律二分定位到时间窗口边界。
        if total_page <= 1:
            return 1
        client = self.gateway.client
        lo, hi = 1, total_page
        best = total_page
        while lo <= hi:
            mid = (lo + hi) // 2
            res = await self.gateway.call(
                client.get_posts,
                tid,
                pn=mid,
                rn=rn,
                sort=_POST_SORT_DESC,
                with_comments=False,
                comment_rn=1,
            )
            if has_page_error(res):
                # Cannot trust this probe; keep the conservative page bound.
                raise UpstreamCollectionError(
                    f"楼层页 {mid} 返回错误: {getattr(res, 'err', None)!r}"
                )
            posts = list(getattr(res, "objs", []) or [])
            probe = posts
            if mid == 1:
                # Page 1 in descending order often embeds the thread's OP floor,
                # whose old timestamp would always force best=1.
                non_op = [
                    p for p in posts
                    if int(getattr(p, "floor", 0) or 0) > 1
                ]
                probe = non_op or posts
            stamps = [int(getattr(p, "create_time", 0) or 0) for p in probe]
            stamps = [ts for ts in stamps if ts > 0]
            if not stamps:
                hi = mid - 1
                continue
            if min(stamps) <= end_ts:
                best = mid
                hi = mid - 1
            else:
                lo = mid + 1
        return best

    async def _collect_thread_replies(
        self,
        thread: Any,
        periods: list[ActivityPeriod],
        stores: list[dict[str, dict[str, Any]]],
        events: list[dict[str, Any]],
        *,
        with_comments: bool,
        comment_limit: int,
        max_reply_pages: int,
        rn: int,
    ) -> tuple[int, bool]:
        client = self.gateway.client
        tid = int(getattr(thread, "tid", 0) or 0)
        if not tid or int(getattr(thread, "reply_num", 0) or 0) <= 0:
            return 0, False
        min_start = periods[0].start_ts
        # periods are sorted by start, so the last one is not the latest end:
        # a nested interval ([100,500] then [200,300]) would truncate the window.
        end_ts = max(p.end_ts for p in periods)
        thread_last = int(getattr(thread, "last_time", 0) or 0)
        first = await self.gateway.call(
            client.get_posts,
            tid,
            pn=1,
            rn=rn,
            sort=_POST_SORT_DESC,
            with_comments=False,
            comment_rn=1,
        )
        if has_page_error(first):
            # 含 err 的结果不能当作「没有回复」；交给调用方计入失败。
            raise UpstreamCollectionError(
                f"帖子 {tid} 楼层页 1 返回错误: {getattr(first, 'err', None)!r}"
            )
        total_page = int(getattr(getattr(first, "page", None), "total_page", 1) or 1)
        start_page = await self._locate_post_page(tid, end_ts, total_page, rn)

        counted = 0
        pn = start_page
        scanned = 0
        truncated = False
        exhausted = False  # a normal termination path was reached
        # 不设页数上限：一直翻到「最旧楼层早于时间窗口起点」或翻完真实页码为止。
        # 之前用 max_reply_pages 硬砍，窗口内的长楼会被静默截断。
        while pn <= total_page:
            res = await self.gateway.call(
                client.get_posts,
                tid,
                pn=pn,
                rn=rn,
                sort=_POST_SORT_DESC,
                with_comments=with_comments,
                comment_rn=comment_limit,
            )
            if has_page_error(res):
                raise UpstreamCollectionError(
                    f"帖子 {tid} 楼层页 {pn} 返回错误: {getattr(res, 'err', None)!r}"
                )
            posts = list(getattr(res, "objs", []) or [])
            if not posts:
                exhausted = True
                break
            scanned += 1
            stamps = [int(getattr(p, "create_time", 0) or 0) for p in posts]
            stamps = [ts for ts in stamps if ts > 0]
            if stamps and max(stamps) < min_start and (
                not with_comments or thread_last < min_start
            ):
                # Descending order: rest are older. When comments are enabled and
                # the thread was active recently, keep a few more pages because an
                # old floor may still carry an in-window 楼中楼.
                exhausted = True
                break
            for post in posts:
                counted += 1
                pt = int(getattr(post, "create_time", 0) or 0)
                idx = self._period_index(periods, pt)
                # 倒序抓楼层时第 1 页内嵌的 1 楼（楼主发帖）已在主题扫描阶段按
                # kind="thread" 记录；去重键含 kind，这里再记一次会让楼主权重翻倍。
                if (
                    idx is not None
                    and int(getattr(post, "floor", 0) or 0) != 1
                    and not is_water_text(getattr(post, "text", ""))
                ):
                    self._record(stores[idx], events, getattr(post, "user", None), pt, "post")
                for comment in getattr(post, "comments", []) or []:
                    ct = int(getattr(comment, "create_time", 0) or 0)
                    cidx = self._period_index(periods, ct)
                    if cidx is not None and not is_water_text(
                        getattr(comment, "text", "")
                    ):
                        self._record(stores[cidx], events, getattr(comment, "user", None), ct, "comment")
            if not getattr(res, "has_more", False):
                exhausted = True
                break
            pn += 1
        # 没有页数预算，只剩「真实页码翻完但上游说还有更多」这一种异常截断。
        if not exhausted and pn <= total_page:
            truncated = True
        return counted, truncated

    async def collect_forum_activity_history(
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
        prior_events: list[dict[str, Any]] | None = None,
        resume_cursor: dict[str, Any] | None = None,
        on_page: Callable[[list[dict[str, Any]], dict[str, Any]], None] | None = None,
        existing_samples_by_period: list[list[ForumMemberSample]] | None = None,
        on_sample_period: Callable[[int, ForumMemberSample], None] | None = None,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> ActivityHistoryDataset:
        if not periods:
            raise ValueError("至少需要一个时间段")
        if sort != "create":
            raise ValueError("activity 仅支持按发布时间（sort=create）采集，reply 模式已移除")
        self._identity = {}
        self._alias_upgrades = {}
        periods = sorted(periods, key=lambda p: p.start_ts)
        min_start = periods[0].start_ts
        max_end = max(p.end_ts for p in periods)

        # Respect aiotieba's value ranges to avoid raising inside get_posts.
        rn = max(2, min(30, int(rn)))
        comment_limit = max(1, min(50, int(comment_limit)))
        max_reply_pages = max(1, int(max_reply_pages))

        client = self.gateway.client
        thread_sort = _THREAD_SORT_CREATE

        # H-04：先解析断点游标。扫描阶段已完成（stopped_by_time / scan_truncated）
        # 时不能再拉主题页 1 并重新定位起始页——期间新增的帖子会把目标窗口推出
        # max_pages，_locate_start_page 返回 None 后整个 dataset 被清空，
        # cache 层随之 finish_run 把已采进度永久抹掉。
        cursor = resume_cursor or {}
        # R16-H02: 自然扫完全部计划页（last_page_done 达到 min(total_page, max_pages)）
        # 同样意味着扫描阶段已完成。只判 stopped_by_time/scan_truncated 会漏掉这
        # 一条：小吧扫完 1 页后若在采样阶段中断，续采仍会重拉首页并重新定位，
        # 一旦新帖把窗口推出 max_pages，断点被整体清空。
        last_page_done = _as_int(cursor.get("last_page_done", 0))
        prev_total_page = _as_int(cursor.get("total_page", 0))
        scan_exhausted = prev_total_page > 0 and last_page_done >= min(prev_total_page, max_pages)
        skip_scan = (
            bool(cursor.get("stopped_by_time"))
            or bool(cursor.get("scan_truncated"))
            or scan_exhausted
        )
        if skip_scan:
            total_page = int(cursor.get("total_page", 1) or 1)
            start_page = int(cursor.get("start_page", 1) or 1)
        else:
            first = await self.gateway.call(client.get_threads, forum_name, pn=1, rn=rn, sort=thread_sort)
            if has_page_error(first):
                # 软错误（权限不足 / 贴吧不存在）绝不能登记成「该时间段无活动」，
                # activity_coverage_ranges 按设计永不过期，空覆盖会永久污染结果。
                raise UpstreamCollectionError(
                    f"线程页 1 返回错误: {getattr(first, 'err', None)!r}"
                )
            total_page = int(getattr(getattr(first, "page", None), "total_page", 1) or 1)
            start_page = await self._locate_start_page(forum_name, max_end, total_page, max_pages, rn)

        notes = [
            "本模式按真实发帖时间（线程/回复/楼中楼 create_time）划分时间段，时间精度高于按成员顺序的近似模式；"
            "线程默认按**发布时间**倒序扫描，读到早于区间即停；只覆盖在对应时间段内**发过帖/回复/楼中楼**的活跃用户，纯潜水成员不可见。"
        ]
        if with_comments:
            notes.append(f"楼中楼按每层最多 {comment_limit} 条抓取，更多需调大 comment_limit（请求量随之上升）。")

        dataset = ActivityHistoryDataset(
            forum_name=forum_name,
            periods=periods,
            sort=sort,
            threads_scanned=0,
            posts_scanned=0,
            truncated=False,
            note=" ".join(notes),
        )
        if start_page is None and not skip_scan:
            if total_page > max_pages:
                dataset.truncated = True
                dataset.note += (
                    f" 未能在 {max_pages} 页内定位到该时间段（全吧共 {total_page} 页），"
                    "可能需增大 --max-pages；结果为空。"
                )
            else:
                dataset.note += " 该时间段早于本吧最早帖子或无可读线程，结果为空。"
            dataset.cohorts = [
                CohortData(label=p.label, member_count=0, samples=[], sampled=0) for p in periods
            ]
            return dataset

        stores: list[dict[str, dict[str, Any]]] = [dict() for _ in periods]
        events: list[dict[str, Any]] = list(prior_events or [])
        for event in events:
            # Same deterministic merge as the live scan: restoring row by row
            # without folding prior roots split one user into un:/uid:/portrait
            # entities and re-fetched the same profile several times.
            event_portrait = str(event.get("portrait") or "").strip()
            event_key = str(event.get("user_key") or "").strip()
            if not event_portrait and event_key and not event_key.startswith(("uid:", "un:")):
                # BUG-01: 旧版本迁移遗留的强键行 portrait 为空——以键本身作为
                # portrait 参与合并，避免按 user_id 降级回弱键、同一用户分裂。
                event_portrait = event_key
            canonical, _ = self._merge_identity(
                {
                    "portrait": event_portrait,
                    "user_id": int(event.get("user_id", 0) or 0),
                    "user_name": str(event.get("user_name") or ""),
                }
            )
            if not canonical:
                continue
            # Registering the keys above may itself be an alias upgrade for an
            # event restored earlier, so every event is resolved a second time.
            event["user_key"] = self._resolve_identity(canonical)
        for event in events:
            raw_key = str(event.get("user_key") or "")
            resolved = self._resolve_identity(raw_key)
            # Restored events are rewritten in memory, but the rows already in
            # SQLite still carry the stale key: without this record the merge
            # below emits no remap and the old key survives forever, which later
            # reads as a user with no profile (permanent cache miss).
            if raw_key and resolved != raw_key:
                self._alias_upgrades[raw_key] = resolved
            event["user_key"] = resolved
        events = _dedupe_events(events, self._resolve_identity)
        for event in events:
            idx = self._period_index(periods, int(event["ts"]))
            if idx is not None:
                entry = stores[idx].setdefault(
                    event["user_key"],
                    {"user_key": event["user_key"], "user_id": 0, "portrait": "", "user_name": ""},
                )
                # Merge rather than keep the first row: an early event may carry
                # only a user_name while a later one has the portrait, and the
                # entry feeds profile resolution — losing the portrait there
                # resolved the user back down to un: and rewrote the good key.
                for name in ("portrait", "user_id", "user_name"):
                    value = event.get(name)
                    if value:
                        entry[name] = value
        truncated = False
        stopped_by_time = False
        cursor = resume_cursor or {}
        truncated = bool(cursor.get("scan_truncated", False))
        stopped_by_time = bool(cursor.get("stopped_by_time", False))
        # H-03: 页级断点无法回到已扫描的页去重抓失败帖子，因此单独持久化
        # 失败帖子的精简元数据，续采时补抓；失败数以其剩余条目数为准，
        # 避免游标里的旧计数让任务永久停留在 running。
        failed_threads: dict[int, dict[str, Any]] = {}
        raw_failed_threads = cursor.get("failed_threads")
        if isinstance(raw_failed_threads, list):
            for item in raw_failed_threads:
                if not isinstance(item, dict):
                    continue
                tid_item = int(item.get("tid", 0) or 0)
                if tid_item <= 0:
                    continue
                failed_threads[tid_item] = {
                    "tid": tid_item,
                    "reply_num": int(item.get("reply_num", 0) or 0),
                    "last_time": int(item.get("last_time", 0) or 0),
                }
        retry_tids = list(failed_threads)
        reply_failures = len(failed_threads)
        # BUG-03: sample_failures 只统计本轮实际采样失败数，不从游标恢复。上一轮
        # 失败的用户本就未进入 existing_samples，本轮会自动重抓；沿用旧计数会让
        # 续采全部成功后仍然 truncated，覆盖区间永不登记（永久缓存穿透）。
        sample_failures = 0
        reply_truncated_any = bool(cursor.get("reply_truncated_any", False))
        last_page = min(total_page, max_pages)
        pn = max(start_page, int(cursor.get("last_page_done", 0) or 0) + 1)
        done_threads = int(cursor.get("done_threads", 0) or 0)
        # L-02: 只有「准备处理第 max_threads+1 个线程而跳出」才算线程预算截断；
        # 恰好用满不算。诊断文本必须据此区分，否则回复失败导致的 truncated
        # 会被误报成「线程预算」。
        thread_budget_hit = bool(cursor.get("thread_budget_hit", False))

        def _page_cursor(page_no: int) -> dict[str, Any]:
            return {
                "last_page_done": page_no,
                "done_threads": done_threads,
                "start_page": start_page,
                "total_page": total_page,
                "reply_failures": reply_failures,
                "failed_threads": list(failed_threads.values()),
                "reply_truncated_any": reply_truncated_any,
                "sample_failures": sample_failures,
                "scan_truncated": truncated,
                "stopped_by_time": stopped_by_time,
                "thread_budget_hit": thread_budget_hit,
            }

        # 断点续采时 stopped_by_time / truncated 已从游标恢复，直接终止扫描，
        # 避免重扫主题页（新帖翻页漂移会引发重复采集甚至误置 truncated）。
        while pn <= last_page and not stopped_by_time and not truncated:
            page_events_start = len(events)
            res = await self.gateway.call(client.get_threads, forum_name, pn=pn, rn=rn, sort=thread_sort)
            if has_page_error(res):
                # 含 err 的一页不计入扫描，整轮标记为不完整（不写覆盖区间）。
                raise UpstreamCollectionError(
                    f"线程页 {pn} 返回错误: {getattr(res, 'err', None)!r}"
                )
            threads = list(getattr(res, "objs", []) or [])
            if not threads:
                stopped_by_time = True
                # 提前 break 会跳过循环尾部的 on_page 回调，终止标志必须就地持久化。
                if on_page is not None:
                    on_page(events[page_events_start:], _page_cursor(pn))
                break
            stamps = self._valid_stamps(threads)
            if not stamps:
                pn += 1
                continue
            if max(stamps) < min_start:
                stopped_by_time = True
                if on_page is not None:
                    on_page(events[page_events_start:], _page_cursor(pn))
                break
            for thread in threads:
                if getattr(thread, "is_top", False):
                    continue  # skip pinned announcements (old create_time, not activity)
                if is_water_thread_title(getattr(thread, "title", "")):
                    continue  # 水楼/签到楼整帖跳过，不产出有意义成分
                if done_threads >= max_threads:
                    truncated = True
                    thread_budget_hit = True
                    break
                done_threads += 1
                dataset.threads_scanned += 1
                created = int(getattr(thread, "create_time", 0) or 0)
                last = int(getattr(thread, "last_time", 0) or 0)
                idx = self._period_index(periods, created)
                if idx is not None:
                    self._record(stores[idx], events, getattr(thread, "user", None), created, "thread")
                if self._overlaps(periods, created, last):
                    try:
                        counted, reply_truncated = await self._collect_thread_replies(
                            thread,
                            periods,
                            stores,
                            events,
                            with_comments=with_comments,
                            comment_limit=comment_limit,
                            max_reply_pages=max_reply_pages,
                            rn=rn,
                        )
                        dataset.posts_scanned += counted
                        if reply_truncated:
                            reply_truncated_any = True
                        failed_threads.pop(int(getattr(thread, "tid", 0) or 0), None)
                    except _PermanentUpstreamError as exc:
                        # H-01：帖子已被删除 / 无权查看属永久错误，重试也不会成功。
                        # 登记为可重试失败会让任务永久停在 running。
                        logger.debug(
                            "permanent reply error for tid %s: %s",
                            getattr(thread, "tid", "?"), exc,
                        )
                    except Exception as exc:  # noqa: BLE001
                        tid_failed = int(getattr(thread, "tid", 0) or 0)
                        if tid_failed > 0:
                            failed_threads[tid_failed] = {
                                "tid": tid_failed,
                                "reply_num": int(getattr(thread, "reply_num", 0) or 0),
                                "last_time": int(getattr(thread, "last_time", 0) or 0),
                            }
                            reply_failures = len(failed_threads)
                        logger.warning("thread %s replies failed: %s", getattr(thread, "tid", "?"), exc)
                if progress_cb is not None:
                    progress_cb(done_threads, max_threads)
            if on_page is not None:
                on_page(events[page_events_start:], _page_cursor(pn))
            if truncated:
                break
            pn += 1

        # H-03: 补抓上一轮失败的帖子回复。页级断点无法回到已扫描的页重扫，
        # 因此单独重试这些帖子；成功后从集合中移除，失败数按剩余条目重算。
        retry_events_start = len(events)
        if retry_tids:
            for tid_retry in retry_tids:
                item = failed_threads.get(tid_retry)
                if item is None:
                    continue
                stub = SimpleNamespace(
                    tid=item["tid"],
                    reply_num=item["reply_num"],
                    last_time=item["last_time"],
                )
                try:
                    counted, reply_truncated = await self._collect_thread_replies(
                        stub,
                        periods,
                        stores,
                        events,
                        with_comments=with_comments,
                        comment_limit=comment_limit,
                        max_reply_pages=max_reply_pages,
                        rn=rn,
                    )
                    dataset.posts_scanned += counted
                    if reply_truncated:
                        reply_truncated_any = True
                    failed_threads.pop(tid_retry, None)
                except _PermanentUpstreamError as exc:
                    # H-01：永久错误重试无意义，直接从失败集合移除。
                    logger.debug("retry thread %s permanently failed: %s", tid_retry, exc)
                    failed_threads.pop(tid_retry, None)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("retry thread %s replies failed: %s", tid_retry, exc)
            reply_failures = len(failed_threads)
            # R16-M02: 补抓到的回复必须立即随游标落盘。此前只改内存：若随后的
            # 用户采样阶段被取消，补抓结果全部丢失，下次续采还要再抓一遍。
            # 补抓成功但区间内回复为 0 时同样要刷盘——否则失败的 tid 会留在
            # cursor.failed_threads 里，下次续采还会多抓一次。
            retried_ok = any(tid not in failed_threads for tid in retry_tids)
            if on_page is not None and (len(events) > retry_events_start or retried_ok):
                on_page(
                    events[retry_events_start:],
                    _page_cursor(max(pn - 1, last_page_done)),
                )
        # M-01: 预算恰好用满（done_threads == max_threads）不算截断——循环内
        # 只有在准备处理第 max_threads+1 个线程时才置位 truncated 并随游标
        # 持久化，这里的旧置位会把“刚好完整扫完”误标为不完整。
        if not stopped_by_time and last_page < total_page:
            truncated = True  # stopped by page budget before reaching the window floor
        if reply_failures:
            truncated = True
        if reply_truncated_any:
            truncated = True
        dataset.truncated = truncated
        # Events are de-duplicated and remapped below; assigning the list here
        # would keep a reference to the pre-normalisation copy.
        if truncated:
            reasons: list[str] = []
            if thread_budget_hit:
                reasons.append(f"线程预算 {max_threads}")
            if not stopped_by_time and last_page < total_page:
                reasons.append(f"页预算 {max_pages}（全吧 {total_page} 页）")
            if reply_failures:
                reasons.append(f"{reply_failures} 个帖子回复抓取失败")
            if reply_truncated_any:
                reasons.append("部分帖子回复页预算耗尽")
            dataset.note += " 采样可能不完整（" + "；".join(reasons or ["原因未知"]) + "）。"

        # Build samples per period.
        total_users = sum(len(s) for s in stores)
        built = 0
        remap: dict[str, UserProfile] = {}
        # 跨周期活跃的同一用户会多次进入 _build：按 ident 缓存已解析的
        # (profile, follows, hidden)，避免后一周期 resolve_profile 瞬态失败
        # 时样本退回弱键（users 表出现重复行、权重查询落空）。
        resolved_cache: dict[str, tuple[UserProfile, list[Any], bool]] = {}

        async def _build(entry: dict[str, Any], weight: float) -> ForumMemberSample | None:
            nonlocal built, sample_failures
            ident: str | int = entry["portrait"] or entry["user_id"] or entry["user_name"]
            profile = UserProfile(
                portrait=entry["portrait"],
                user_id=entry["user_id"],
                user_name=entry["user_name"],
                nick_name=entry["user_name"],
            )
            cache_hit = resolved_cache.get(str(ident))
            if cache_hit is not None:
                profile, follows, hidden = cache_hit
            else:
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
                    logger.debug("activity history profile resolve failed for %s: %s", ident, exc)
            # Keep archived event keys aligned with the profile's canonical key
            # (portrait may have been filled in during resolve).
            canonical = profile.canonical_key
            # Remap every key this entry could have been persisted under, not just
            # the derived one: a user first seen as user_name="alice" stored rows
            # under "un:alice", while _entry_key() now derives "uid:100" once the
            # same entry learned a user_id. Missing "un:alice" left both rows in
            # SQLite, inflating member_count and missing the cache forever.
            persisted_keys = {str(entry.get("user_key") or ""), self._entry_key(entry)}
            persisted_keys.update(self._identity_keys(entry))
            for stale in persisted_keys:
                if not stale or not canonical or stale == canonical:
                    continue
                if self._key_rank(stale) < self._key_rank(canonical):
                    # Resolution produced a weaker identity (portrait -> un:),
                    # e.g. because the profile call failed. Never downgrade.
                    continue
                remap.setdefault(stale, profile)
                self._alias_upgrades[stale] = canonical
            if cache_hit is None:
                try:
                    follows, hidden = await self.user_collector.fetch_follow_forums(
                        profile.canonical_key,
                        (profile.user_id if profile.user_id > 0 else "") or profile.portrait or ident,
                        max_pages=follow_forum_pages,
                    )
                    profile.follow_forums_fetched = True
                except _PermanentUpstreamError as exc:
                    # H-01：永久错误不可重试，按「关注列表不可见」落盘并计入缓存，
                    # 否则 sample_failures 恒 >0，覆盖区间永不登记（永久缓存穿透）。
                    logger.debug("permanent follow error for %s: %s", ident, exc)
                    follows, hidden = [], True
                    profile.follow_forums_fetched = True
                except Exception as exc:  # noqa: BLE001
                    # A transient failure must not be stored as "public, follows 0".
                    logger.warning("activity history follow fetch failed for %s: %s", ident, exc)
                    sample_failures += 1
                    built += 1
                    return None
                profile.follow_forums_hidden = hidden
                resolved_cache[str(ident)] = (profile, follows, hidden)
            built += 1
            return ForumMemberSample(
                profile=profile,
                target_forum_level=0,
                followed_forums=follows,
                privacy_hidden=hidden,
                weight=weight,
            )

        # The alias table is final at this point (scanning and the resumed-sample
        # feedback are both done). Folding every period store now prevents one
        # user from holding two candidate slots in the same period: two entries
        # would be sampled independently, pushing sampled above member_count and
        # duplicating the user in the cohort at full weight.
        for store in stores:
            self._fold_store(store)

        period_ts: list[dict[str, list[int]]] = [dict() for _ in periods]
        for event in events:
            idx = self._period_index(periods, int(event["ts"]))
            if idx is not None:
                period_ts[idx].setdefault(event["user_key"], []).append(int(event["ts"]))
        weights = [
            {key: temporal_activity_weight(ts, activity_window_hours) for key, ts in bucket.items()}
            for bucket in period_ts
        ]

        for i, period in enumerate(periods):
            existing_samples = list(
                (existing_samples_by_period[i] if existing_samples_by_period and i < len(existing_samples_by_period) else [])
            )
            existing_keys: set[str] = set()
            for s in existing_samples:
                aliases = self._identity_keys({
                    "portrait": s.profile.portrait,
                    "user_id": s.profile.user_id,
                    "user_name": s.profile.user_name,
                })
                existing_keys.update(aliases)
                canonical = s.profile.canonical_key
                existing_keys.add(canonical)
                # Feed the resumed sample's identity back into the alias table so
                # weights computed from still-uid-keyed events resolve to it.
                for alias in aliases:
                    self._identity.setdefault(alias, canonical)
                    if alias == canonical:
                        continue
                    # 强键守卫（H-01）：alias 比本样本键更强、或已有更强的解析
                    # 结果时，不得把 alias 降级映射回弱键续采样本。
                    if self._key_rank(alias) < self._key_rank(canonical):
                        continue
                    resolved = self._resolve_identity(alias)
                    if resolved and self._key_rank(resolved) < self._key_rank(canonical):
                        continue
                    remap.setdefault(alias, s.profile)
                    # M-04: 同步登记升级关系，否则下面的 _normalize_alias_upgrades
                    # 看不到这条别名，最终事件重映射会停留在中间键。
                    self._alias_upgrades[alias] = canonical
                self._identity.setdefault(canonical, canonical)
            entries = sorted(
                (
                    e for e in stores[i].values()
                    if not (set(self._identity_keys(e)) & existing_keys)
                ),
                # BUG-07: str(0) 恒为真会吞掉 user_name 回退；user_id 缺席时须落空串。
                key=lambda e: (e["portrait"] or (f"uid:{e['user_id']}" if e["user_id"] else "") or e["user_name"]),
            )
            cap = int(max_users_per_period)
            if cap > 0:
                remaining = max(0, cap - len(existing_samples))
            else:
                remaining = len(entries)  # 0/negative = unlimited
            if remaining == 0:
                entries = []
            elif len(entries) > remaining:
                rng = random.Random(f"{forum_name}:{period.label}:{cap}")
                entries = rng.sample(entries, remaining)
            samples = await run_bounded(
                entries,
                lambda entry: _build(entry, weights[i].get(self._entry_key(entry), 1.0)),
                limit=self._concurrency(),
            )
            new_valid = [s for s in samples if s is not None]
            if on_sample_period is not None:
                for sample in new_valid:
                    on_sample_period(i, sample)
            merged: dict[str, ForumMemberSample] = {}
            for sample in existing_samples + new_valid:
                merged.setdefault(sample.profile.canonical_key, sample)
            all_samples = list(merged.values())
            dataset.cohorts.append(
                CohortData(
                    label=period.label,
                    member_count=len(stores[i]),
                    samples=all_samples,
                    sampled=len(all_samples),
                )
            )

        if remap:
            for event in events:
                profile = remap.get(event["user_key"])
                if profile is not None:
                    event["user_key"] = profile.canonical_key
                    if profile.portrait:
                        event["portrait"] = profile.portrait
                    if profile.user_id:
                        event["user_id"] = profile.user_id
                    if profile.user_name:
                        event["user_name"] = profile.user_name
            dataset.event_remap = {
                old: {
                    "user_key": profile.canonical_key,
                    "user_id": profile.user_id,
                    "portrait": profile.portrait,
                    "user_name": profile.user_name,
                }
                for old, profile in remap.items()
            }
        # Absorb profile-resolution remaps *before* the upgrades are normalized:
        # otherwise a scan-time upgrade (un:alice -> uid:100) is normalized while
        # uid:100 still has no target, and SQLite later moves un:alice into the
        # just-emptied uid:100 bucket instead of onto the final portrait.
        for old, profile in remap.items():
            target = profile.canonical_key
            # 强键守卫（H-01）：别名已有更强（rank 更小）的解析结果时不覆盖，
            # 防止弱键续采样本把 uid:/un: 降级拉回弱键。
            current = self._resolve_identity(old)
            if not current or self._key_rank(target) <= self._key_rank(current):
                self._identity[old] = target
            for alias in self._identity_keys({
                "portrait": profile.portrait,
                "user_id": profile.user_id,
                "user_name": profile.user_name,
            }):
                cur = self._resolve_identity(alias)
                if not cur or self._key_rank(target) <= self._key_rank(cur):
                    self._identity[alias] = target
        # Folded aliases (uid: -> portrait) must be written back even when the
        # profile happened to resolve without an extra remap entry. Targets are
        # normalized to the *final* canonical key and profile-backed entries are
        # seeded first, so a multi-hop alias (un:alice -> uid:100 -> tb.1.aaa)
        # lands on tb.1.aaa instead of being stranded on uid:100.
        self._normalize_alias_upgrades()
        for old, canonical in self._alias_upgrades.items():
            final = self._resolve_identity(canonical)
            if not final or final == old:
                continue
            profile = remap.get(canonical) or remap.get(old)
            entry = dataset.event_remap.get(old)
            if entry is not None and entry.get("user_key") == final:
                continue
            if profile is not None:
                dataset.event_remap[old] = {
                    "user_key": final,
                    "user_id": profile.user_id,
                    "portrait": profile.portrait or (final if final.startswith("tb.") else ""),
                    "user_name": profile.user_name,
                }
            else:
                dataset.event_remap[old] = {
                    "user_key": final,
                    "user_id": 0,
                    "portrait": final if final.startswith("tb.") else "",
                    "user_name": "",
                }
        # M-04: 把事件重映射表统一归一到最终目标键。否则 SQLite 会先按
        # (uid:100 -> tb.1.aaa) 迁走并删除 uid:100，再把 (un:alice -> uid:100)
        # 迁入刚被清空的 uid:100，事件永久滞留孤立中间键。
        if dataset.event_remap:
            normalized_remap: dict[str, dict[str, Any]] = {}
            for old_key, entry in dataset.event_remap.items():
                final_key = self._resolve_identity(str(entry.get("user_key") or old_key))
                if not final_key or final_key == old_key:
                    continue
                resolved_entry = dict(entry)
                resolved_entry["user_key"] = final_key
                if not resolved_entry.get("portrait") and final_key.startswith("tb."):
                    resolved_entry["portrait"] = final_key
                normalized_remap[old_key] = resolved_entry
            dataset.event_remap = normalized_remap

        for event in events:
            event["user_key"] = self._resolve_identity(event["user_key"])
        # Final pass: key unification above may collapse two formerly distinct
        # events onto the same (user_key, ts, kind), and they must not both feed
        # temporal_activity_weight.
        events = _dedupe_events(events, self._resolve_identity)
        dataset.events = events
        unified_ts: list[dict[str, list[int]]] = [dict() for _ in periods]
        for event in events:
            idx = self._period_index(periods, int(event["ts"]))
            if idx is not None:
                unified_ts[idx].setdefault(event["user_key"], []).append(int(event["ts"]))
        for i, cohort in enumerate(dataset.cohorts):
            if i < len(unified_ts):
                cohort.member_count = len(unified_ts[i])
            # M-04: 别名归一后按最终键重新去重——续采遗留的弱键样本（un:alice）
            # 与本轮解析出的强键样本（tb.1.aaa）可能指向同一人，否则
            # sampled > member_count，权重与关注吧会被重复计入。
            deduped: dict[str, ForumMemberSample] = {}
            for sample in cohort.samples:
                resolved = self._resolve_identity(sample.profile.canonical_key)
                key = resolved or sample.profile.canonical_key
                kept = deduped.get(key)
                # N-02: 择优而非「先到先得」——续采遗留的弱键样本既不隐藏、
                # 关注列表也为空，若只按隐私位比较会丢弃本轮解析出的强键样本
                # 及其完整关注列表。质量序：非隐藏 > 身份键更强 > 关注数更多。
                if kept is None or self._sample_quality(sample) > self._sample_quality(kept):
                    deduped[key] = sample
            cohort.samples = list(deduped.values())
            cohort.sampled = len(cohort.samples)
            for sample in cohort.samples:
                # 样本键先走别名解析：跨周期活跃用户的弱键样本（后一周期解析
                # 失败）也能命中已重映射到强键的事件时间戳。
                key = self._resolve_identity(sample.profile.canonical_key) or sample.profile.canonical_key
                sample.weight = temporal_activity_weight(
                    unified_ts[i].get(key, []) if i < len(unified_ts) else [],
                    activity_window_hours,
                )
        if sample_failures:
            dataset.truncated = True
            dataset.note += f" 有 {sample_failures} 名用户的关注吧抓取失败，样本不完整。"
        if progress_cb is not None:
            progress_cb(1, 1)  # signal completion (thread-phase progress is monotonic)
        return dataset
