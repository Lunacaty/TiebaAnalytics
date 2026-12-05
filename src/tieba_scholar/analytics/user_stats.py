"""Behavioral, temporal, textual, and social-graph analytics for a single Tieba user."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from ..models import UserDataset, UserProfile
from .metrics import (
    burstiness_index,
    descriptive_stats,
    gini_coefficient,
    herfindahl_index,
    pielou_evenness,
    shannon_entropy,
)

CST = timezone(timedelta(hours=8))

STOPWORDS = {
    "的", "了", "是", "我", "你", "他", "她", "它", "们", "在", "有", "和", "就", "不", "人", "都",
    "一", "一个", "上", "也", "很", "到", "说", "要", "去", "会", "着", "没有", "看", "好", "自己",
    "这", "那", "吗", "呢", "吧", "啊", "呀", "哦", "嗯", "哈哈", "哈哈哈", "什么", "怎么", "这个",
    "那个", "还是", "就是", "可以", "真的", "感觉", "觉得", "现在", "已经", "如果", "因为", "所以",
    "但是", "不过", "其实", "应该", "可能", "不是", "这么", "那么", "一下", "出来", "回复", "楼主",
    "the", "and", "for", "that", "this", "with", "you", "are", "have", "from", "not", "but",
}


def _tokenize(texts: list[str]) -> list[str]:
    """Tokenize Chinese/English text using jieba if installed, else clean regex n-gram fallback."""
    tokens: list[str] = []
    try:
        import jieba  # type: ignore[import-not-found]

        for text in texts:
            for tok in jieba.cut(text):
                t = tok.strip().lower()
                if (
                    len(t) >= 2
                    and t not in STOPWORDS
                    and not t.isdigit()
                    and re.search(r"[a-zA-Z\u4e00-\u9fff]", t)
                ):
                    tokens.append(t)
        return tokens
    except ImportError:
        pass

    word_re = re.compile(r"[a-zA-Z0-9_]{2,}|[\u4e00-\u9fff]{2,}")
    for text in texts:
        for seg in word_re.findall(text):
            low = seg.lower()
            if re.fullmatch(r"[a-z0-9_]+", low):
                # Require a real letter: "_" and "123" pass the fullmatch above
                # and polluted the keyword list when jieba was unavailable.
                if low not in STOPWORDS and not low.isdigit() and re.search(r"[a-z]", low):
                    tokens.append(low)
            else:
                if len(low) <= 4:
                    if low not in STOPWORDS:
                        tokens.append(low)
                else:
                    for i in range(len(low) - 1):
                        bg = low[i : i + 2]
                        if bg not in STOPWORDS:
                            tokens.append(bg)
    return tokens


@dataclass(slots=True)
class UserAnalyticsReport:
    profile: UserProfile
    followed_forum_count: int
    top_followed_forums: list[dict[str, Any]]
    forum_interest_entropy: float
    forum_interest_evenness: float
    forum_exp_gini: float
    forum_exp_hhi: float
    total_collected_threads: int
    total_collected_posts: int
    comment_ratio: float
    hourly_activity: list[int]
    weekday_activity: list[int]
    heatmap_7x24: list[list[int]]
    nocturnal_ratio: float
    peak_hour_cst: int | None
    burstiness: float
    active_span_days: float
    text_length_stats: dict[str, float]
    type_token_ratio: float
    question_rate: float
    exclamation_rate: float
    rich_media_rate: float
    top_keywords: list[tuple[str, int]]
    active_posting_forums: list[tuple[str, int]]
    avg_thread_views: float
    avg_thread_replies: float
    avg_thread_agree: float
    following_count: int
    follower_count: int
    follower_following_ratio: float
    mutual_follow_count: int
    reciprocity_rate: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile.to_dict(),
            "forum_interests": {
                "followed_forum_count": self.followed_forum_count,
                "forum_interest_entropy": round(self.forum_interest_entropy, 4),
                "forum_interest_evenness": round(self.forum_interest_evenness, 4),
                "forum_exp_gini": round(self.forum_exp_gini, 4),
                "forum_exp_hhi": round(self.forum_exp_hhi, 4),
                "top_followed_forums": self.top_followed_forums,
                "active_posting_forums": self.active_posting_forums,
            },
            "temporal_dynamics": {
                "total_collected_threads": self.total_collected_threads,
                "total_collected_posts": self.total_collected_posts,
                "comment_ratio": round(self.comment_ratio, 4),
                "nocturnal_ratio": round(self.nocturnal_ratio, 4),
                "peak_hour_cst": self.peak_hour_cst,
                "burstiness": round(self.burstiness, 4),
                "active_span_days": round(self.active_span_days, 2),
                "hourly_activity": self.hourly_activity,
                "weekday_activity": self.weekday_activity,
                "heatmap_7x24": self.heatmap_7x24,
            },
            "textual_features": {
                "text_length_stats": self.text_length_stats,
                "type_token_ratio": round(self.type_token_ratio, 4),
                "question_rate": round(self.question_rate, 4),
                "exclamation_rate": round(self.exclamation_rate, 4),
                "rich_media_rate": round(self.rich_media_rate, 4),
                "top_keywords": self.top_keywords,
            },
            "engagement": {
                "avg_thread_views": round(self.avg_thread_views, 2),
                "avg_thread_replies": round(self.avg_thread_replies, 2),
                "avg_thread_agree": round(self.avg_thread_agree, 2),
            },
            "social_graph": {
                "following_count": self.following_count,
                "follower_count": self.follower_count,
                "follower_following_ratio": round(self.follower_following_ratio, 4),
                "mutual_follow_count": self.mutual_follow_count,
                "reciprocity_rate": round(self.reciprocity_rate, 4),
            },
        }


def analyze_user_dataset(dataset: UserDataset, *, top_k_forums: int = 20) -> UserAnalyticsReport:
    """Compute comprehensive quantitative user profile from collected threads, posts, and follows."""
    # 负值会触发 Python 倒数切片，把“Top-K”变成“去掉末 K”。
    top_k_forums = max(0, int(top_k_forums))
    sorted_forums_raw = sorted(
        dataset.followed_forums, key=lambda x: (x.effective_exp(), x.level), reverse=True
    )
    seen_forums: set[str] = set()
    sorted_forums = [
        f for f in sorted_forums_raw
        if f.fname and not (f.fname in seen_forums or seen_forums.add(f.fname))
    ]
    forum_exps = [f.effective_exp() for f in sorted_forums]
    top_forums = [
        {"fname": f.fname, "level": f.level, "exp": f.effective_exp()}
        for f in sorted_forums[:top_k_forums]
    ]

    timestamps: list[int] = []
    hourly = [0] * 24
    weekday = [0] * 7
    heatmap = [[0] * 24 for _ in range(7)]

    for th in dataset.threads:
        if th.create_time > 0:
            timestamps.append(th.create_time)
    for p in dataset.posts:
        if p.create_time > 0:
            timestamps.append(p.create_time)

    normalized_ts: list[int] = []
    for ts in timestamps:
        if ts > 100_000_000_000:  # milliseconds
            ts //= 1000
        try:
            dt = datetime.fromtimestamp(ts, tz=CST)
        except (ValueError, OverflowError, OSError):
            continue
        if dt.year < 2000 or dt.year > 2100:
            continue
        normalized_ts.append(ts)
        hourly[dt.hour] += 1
        weekday[dt.weekday()] += 1
        heatmap[dt.weekday()][dt.hour] += 1
    timestamps = normalized_ts

    total_events = len(timestamps)
    nocturnal = sum(hourly[0:6]) / total_events if total_events > 0 else 0.0
    peak_hour = int(max(range(24), key=lambda h: hourly[h])) if total_events > 0 else None
    span_days = (max(timestamps) - min(timestamps)) / 86400.0 if len(timestamps) >= 2 else 0.0

    all_texts: list[str] = []
    rich_media_hits = 0
    posting_forums: Counter[str] = Counter()

    for th in dataset.threads:
        combined = f"{th.title} {th.text}".strip()
        if combined:
            all_texts.append(combined)
        if th.image_count > 0 or th.emoji_count > 0:
            rich_media_hits += 1
        if th.fname:
            posting_forums[th.fname] += 1

    comment_cnt = 0
    for p in dataset.posts:
        if p.text.strip():
            all_texts.append(p.text.strip())
        if p.is_comment:
            comment_cnt += 1
        if p.image_count > 0:
            rich_media_hits += 1
        if p.fname:
            posting_forums[p.fname] += 1

    total_items = len(dataset.threads) + len(dataset.posts)
    lengths = [len(t) for t in all_texts]
    tokens = _tokenize(all_texts)
    ttr = len(set(tokens)) / len(tokens) if tokens else 0.0
    q_rate = sum(1 for t in all_texts if "?" in t or "？" in t) / len(all_texts) if all_texts else 0.0
    exc_rate = sum(1 for t in all_texts if "!" in t or "！" in t) / len(all_texts) if all_texts else 0.0
    media_rate = rich_media_hits / total_items if total_items > 0 else 0.0
    comment_ratio = comment_cnt / len(dataset.posts) if dataset.posts else 0.0

    n_th = len(dataset.threads)
    avg_views = sum(t.view_num for t in dataset.threads) / n_th if n_th else 0.0
    avg_replies = sum(t.reply_num for t in dataset.threads) / n_th if n_th else 0.0
    avg_agree = sum(t.agree for t in dataset.threads) / n_th if n_th else 0.0

    def _relation_ids(r: Any) -> set[str]:
        # L-04: 与 UserProfile.has_identity 对齐——空白 portrait 不算身份，
        # 非正 user_id 也不构成 key。
        portrait = str(getattr(r, "target_portrait", "") or "").split("?")[0].strip()
        uid = int(getattr(r, "target_user_id", 0) or 0)
        keys = {portrait} if portrait else set()
        if uid > 0:
            keys.add(f"uid:{uid}")
        return keys

    uid_to_portrait: dict[int, str] = {}
    for record in list(dataset.followings) + list(dataset.followers):
        # M-03: 与 _relation_ids/_entity 对齐——空白 portrait 不是有效映射，
        # 否则不同 uid 会被折叠成同一个 "   " 实体键。
        portrait = str(getattr(record, "target_portrait", "") or "").split("?")[0].strip()
        uid = int(getattr(record, "target_user_id", 0) or 0)
        if portrait and uid > 0:
            uid_to_portrait[uid] = portrait

    def _entity(r: Any) -> str:
        portrait = str(getattr(r, "target_portrait", "") or "").split("?")[0].strip()
        uid = int(getattr(r, "target_user_id", 0) or 0)
        if uid > 0 and uid in uid_to_portrait:
            return uid_to_portrait[uid]
        if portrait:
            return portrait
        return f"uid:{uid}" if uid > 0 else ""

    following_entities: dict[str, set[str]] = {}
    for r in dataset.followings:
        entity = _entity(r)
        if not entity:
            continue
        following_entities.setdefault(entity, set()).update(_relation_ids(r))
    follower_union: set[str] = set()
    follower_entities: set[str] = set()
    for r in dataset.followers:
        entity = _entity(r)
        if entity:
            follower_entities.add(entity)
        follower_union.update(_relation_ids(r))
    following_sets = list(following_entities.values())
    mutual_cnt = sum(1 for ids in following_sets if ids & follower_union)
    f_out = max(dataset.profile.follow_num, len(following_entities))
    f_in = max(dataset.profile.fan_num, len(follower_entities))
    ff_ratio = f_in / f_out if f_out > 0 else 0.0
    reciprocity = mutual_cnt / len(following_entities) if following_entities else 0.0

    return UserAnalyticsReport(
        profile=dataset.profile,
        followed_forum_count=len(sorted_forums),
        top_followed_forums=top_forums,
        forum_interest_entropy=shannon_entropy(forum_exps),
        forum_interest_evenness=pielou_evenness(forum_exps),
        forum_exp_gini=gini_coefficient(forum_exps),
        forum_exp_hhi=herfindahl_index(forum_exps),
        total_collected_threads=len(dataset.threads),
        total_collected_posts=len(dataset.posts),
        comment_ratio=comment_ratio,
        hourly_activity=hourly,
        weekday_activity=weekday,
        heatmap_7x24=heatmap,
        nocturnal_ratio=nocturnal,
        peak_hour_cst=peak_hour,
        burstiness=burstiness_index(timestamps),
        active_span_days=span_days,
        text_length_stats=descriptive_stats(lengths),
        type_token_ratio=ttr,
        question_rate=q_rate,
        exclamation_rate=exc_rate,
        rich_media_rate=media_rate,
        top_keywords=Counter(tokens).most_common(25),
        active_posting_forums=posting_forums.most_common(15),
        avg_thread_views=avg_views,
        avg_thread_replies=avg_replies,
        avg_thread_agree=avg_agree,
        following_count=f_out,
        follower_count=f_in,
        follower_following_ratio=ff_ratio,
        mutual_follow_count=mutual_cnt,
        reciprocity_rate=reciprocity,
    )
