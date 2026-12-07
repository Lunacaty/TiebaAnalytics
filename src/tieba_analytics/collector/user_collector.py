"""Deep user collector: profile, follow forums, threads, posts/comments, and social graph."""

from __future__ import annotations

import logging
from typing import Any, Callable

from ..models import (
    FollowForumRecord,
    UserDataset,
    UserPostRecord,
    UserProfile,
    UserRelationRecord,
    UserThreadRecord,
)
from .gateway import SOFT_ERROR_HINTS, TiebaGateway, _PermanentUpstreamError

logger = logging.getLogger(__name__)


def _parse_gender(raw: Any) -> str:
    text = str(raw).lower()
    if "male" in text and "female" not in text or text in ("1", "m", "男"):
        return "male"
    if "female" in text or text in ("2", "f", "女"):
        return "female"
    return "unknown"


def _extract_profile(uinfo: Any) -> UserProfile:
    """Normalize any aiotieba UserInfo / Homepage.user dataclass into UserProfile.

    BUG-05: text fields are stripped and ids clamped to >= 0 here, so a blank
    portrait or a negative user_id cannot pass the truthiness guards in
    resolve_profile / the collectors and silently skip every fallback endpoint.
    """
    return UserProfile(
        user_id=max(0, int(getattr(uinfo, "user_id", 0) or 0)),
        portrait=str(getattr(uinfo, "portrait", "") or "").strip(),
        user_name=str(getattr(uinfo, "user_name", "") or "").strip(),
        nick_name=str(
            getattr(uinfo, "nick_name_new", "")
            or getattr(uinfo, "nick_name", "")
            or getattr(uinfo, "show_name", "")
            or ""
        ).strip(),
        tieba_uid=max(0, int(getattr(uinfo, "tieba_uid", 0) or 0)),
        gender=_parse_gender(getattr(uinfo, "gender", "unknown")),
        age=float(getattr(uinfo, "age", 0.0) or 0.0),
        ip_location=str(getattr(uinfo, "ip", "") or "").strip(),
        sign=str(getattr(uinfo, "sign", "") or "").strip(),
        post_num=int(getattr(uinfo, "post_num", 0) or 0),
        thread_num=int(getattr(uinfo, "thread_num", 0) or 0),
        fan_num=int(getattr(uinfo, "fan_num", 0) or 0),
        follow_num=int(getattr(uinfo, "follow_num", 0) or 0),
        forum_num=int(getattr(uinfo, "forum_num", 0) or 0),
        is_vip=bool(getattr(uinfo, "is_vip", False)),
    )


def _reraise_permanent(exc: BaseException) -> None:
    """永久性上游错误与调用方语义错误直接穿透（H-02）。

    吞掉 _PermanentUpstreamError 并包装成“瞬态网络错误”会让
    CollectionService._mark_interrupted 把永久失败标成 running 僵尸断点，
    后续非 restart 请求将永久跳过历史缓存。
    """
    if isinstance(exc, (_PermanentUpstreamError, ValueError, TypeError)):
        raise exc


class UserCollector:
    """Collects comprehensive behavioral, content, and social-graph data for a Tieba user."""

    def __init__(self, gateway: TiebaGateway) -> None:
        self.gateway = gateway

    async def resolve_profile(self, identifier: str | int) -> UserProfile:
        """Resolve a user by user_id, portrait, user_name, or tieba_uid."""
        client = self.gateway.client
        profile = UserProfile()
        network_errors: list[Exception] = []

        # Try homepage first because it returns rich stats (age, ip, post_num, fan_num, follow_num)
        try:
            homepage = await self.gateway.call(
                client.get_homepage, identifier, pn=1, allow_soft_errors=True
            )
            user_obj = getattr(homepage, "user", None)
            if user_obj is not None:
                profile = _extract_profile(user_obj)
        except Exception as exc:  # noqa: BLE001
            logger.debug("get_homepage failed for %s: %s", identifier, exc)
            network_errors.append(exc)

        # Fallback / enrich via get_user_info (may return an empty profile with a soft error).
        if not profile.portrait and not profile.user_id:
            try:
                uinfo = await self.gateway.call(
                    client.get_user_info, identifier, allow_soft_errors=True
                )
                candidate = _extract_profile(uinfo)
                if candidate.portrait or candidate.user_id:
                    profile = candidate
            except Exception as exc:  # noqa: BLE001
                logger.debug("get_user_info failed for %s: %s", identifier, exc)
                network_errors.append(exc)

        # Final fallback: tieba_uid2user_info for pure ASCII digits. This must be
        # attempted even when get_user_info "succeeded" with an empty profile,
        # because gateway returns soft "不存在" results without raising.
        ident_text = str(identifier)
        is_numeric = isinstance(identifier, int) or (ident_text.isascii() and ident_text.isdigit())
        if not profile.portrait and not profile.user_id and is_numeric:
            try:
                uinfo = await self.gateway.call(
                    client.tieba_uid2user_info, int(identifier), allow_soft_errors=True
                )
                candidate = _extract_profile(uinfo)
                if candidate.portrait or candidate.user_id:
                    profile = candidate
            except Exception as exc:  # noqa: BLE001
                logger.debug("tieba_uid2user_info failed for %s: %s", identifier, exc)
                network_errors.append(exc)
        if not profile.has_identity and network_errors:
            permanent = next(
                (e for e in network_errors if isinstance(e, (_PermanentUpstreamError, ValueError, TypeError))),
                None,
            )
            if permanent is not None:
                raise permanent
            raise RuntimeError(f"用户身份解析失败（瞬态网络错误）: {identifier!r}") from network_errors[-1]
        return profile

    async def fetch_follow_forums(
        self,
        user_key: str,
        id_arg: str | int,
        max_pages: int = 20,
        rn: int = 200,
        user_name_hint: str = "",
    ) -> tuple[list[FollowForumRecord], bool]:
        """Fetch all followed forums for a user with automatic PC-API fallback.

        Returns `(records, privacy_hidden)`.
        """
        client = self.gateway.client
        # aiotieba 收到 id=0 / 空字符串时会把它当成「当前登录用户」，返回的是
        # BDUSS 所属账号的关注列表——那会把别人的数据写成目标用户的，污染整份
        # 统计。这里把无效 id 统一归一为 None，交给下面的兜底逻辑处理。
        if isinstance(id_arg, int) and id_arg <= 0:
            logger.warning(
                "fetch_follow_forums(%r) 收到无效 uid=%r，改用用户名/portrait 查询",
                user_key, id_arg,
            )
            id_arg = (user_name_hint or "").strip() or ""
        elif isinstance(id_arg, str) and not id_arg.strip():
            id_arg = (user_name_hint or "").strip() or ""
        if not id_arg:
            # 既没有 uid 也没有 portrait/用户名：无法查询，直接按「不可见」返回，
            # 绝不发起一个会落到当前登录账号上的请求。
            logger.warning("fetch_follow_forums(%r) 无任何可用身份，跳过", user_key)
            return [], True
        records: dict[str, FollowForumRecord] = {}
        privacy_hidden = False
        network_error: Exception | None = None
        app_completed = False
        app_explicit_privacy = False
        pc_completed = False

        for pn in range(1, max_pages + 1):
            try:
                res = await self.gateway.call(
                    client.get_follow_forums, id_arg, pn=pn, rn=rn, allow_soft_errors=True
                )
                err = getattr(res, "err", None)
                if err is not None:
                    # 已拿到部分数据再遇软错误：直接返回会把截断结果写进 7 天
                    # 长期缓存，必须中止采集（与 PC 回退分支的保护一致）。
                    if pn > 1 or records:
                        raise RuntimeError(f"关注吧第 {pn} 页返回软错误，中止以防截断: {err}")
                    err_text = str(err).lower()
                    # N-01: 与网关共用同一份软错误关键词——漏判会把「无权/
                    # 不存在」记成「公开且关注 0 个吧」。
                    if any(k in err_text for k in SOFT_ERROR_HINTS):
                        privacy_hidden = True
                        app_explicit_privacy = True
                    app_completed = True
                    break
                objs = (res.objs if hasattr(res, "objs") else list(res))
                if not objs:
                    if pn == 1:
                        privacy_hidden = True
                    app_completed = True
                    break
                for ff in objs:
                    fname = str(getattr(ff, "fname", "") or "")
                    if not fname:
                        continue
                    records[fname] = FollowForumRecord(
                        user_key=user_key,
                        fname=fname,
                        fid=int(getattr(ff, "fid", 0) or 0),
                        level=int(getattr(ff, "level", 1) or 1),
                        exp=int(getattr(ff, "exp", 0) or 0),
                        source="follow_forums",
                    )
                if not getattr(res, "has_more", False):
                    app_completed = True
                    break
            except Exception as exc:  # noqa: BLE001
                # A transient network/timeout error must NOT be recorded as privacy-hidden.
                logger.warning("get_follow_forums failed for %s pn=%d: %s", id_arg, pn, exc)
                _reraise_permanent(exc)
                network_error = exc
                break
        else:
            app_completed = True

        # Fallback to PC endpoint only when the app endpoint produced nothing
        # and did not already return an explicit privacy/hidden soft error.
        if not records and not app_explicit_privacy and hasattr(client, "get_follow_forums_pc"):
            try:
                for pn in range(1, min(max_pages, 5) + 1):
                    res_pc = await self.gateway.call(
                        client.get_follow_forums_pc, id_arg, pn=pn, allow_soft_errors=True
                    )
                    if getattr(res_pc, "err", None) is not None:
                        if records:
                            # Page 2+ soft error: returning what we have would cache a
                            # silently truncated follow list as complete.
                            raise RuntimeError(
                                f"关注吧抓取失败（PC 回退第 {pn} 页软错误）: {id_arg}"
                            )
                        # Page 1 with no rows yet: the same privacy semantics as the
                        # app endpoint, instead of claiming "public, 0 follows".
                        privacy_hidden = True
                        # BUG-04: 与空列表分支一致——隐私软错误同样算「回退正常完结」，
                        # 否则 App 端瞬态失败 + PC 隐私软错误会在函数尾部被误判为
                        # 网络异常抛 RuntimeError。
                        pc_completed = True
                        break
                    objs = (res_pc.objs if hasattr(res_pc, "objs") else list(res_pc))
                    if not objs:
                        pc_completed = True
                        if pn == 1 and network_error is not None:
                            # The app side errored and the fallback came back empty:
                            # a hidden list, not a user who follows nothing.
                            privacy_hidden = True
                        break
                    privacy_hidden = False
                    for ff in objs:
                        fname = str(getattr(ff, "fname", "") or "")
                        if not fname:
                            continue
                        records[fname] = FollowForumRecord(
                            user_key=user_key,
                            fname=fname,
                            fid=int(getattr(ff, "fid", 0) or 0),
                            level=int(getattr(ff, "level", 1) or 1),
                            exp=int(getattr(ff, "exp", 0) or 0),
                            source="follow_forums_pc",
                        )
                    if not getattr(res_pc, "has_more", False):
                        pc_completed = True
                        break
                else:
                    # Loop exhausted its page budget without an error/err break:
                    # the 5-page cap is still a usable (if partial) result.
                    pc_completed = True
            except Exception as exc:  # noqa: BLE001
                # H-02：PC 回退与 App 分支语义必须一致——永久错误继续包装成
                # RuntimeError 会让 forum_collector 的 _PermanentUpstreamError
                # 分支失效，该成员被误判为瞬态失败并计入失败率。
                _reraise_permanent(exc)
                logger.warning("get_follow_forums_pc fallback failed for %s: %s", id_arg, exc)
                # 主接口已正常返回空/隐私结果时，PC 回退的瞬态异常不应把该成员
                # 降级成失败样本（否则隐藏关注列表的成员会触发整吧 5% 熔断）。
                if not app_completed:
                    network_error = network_error or exc

        # 主接口与 PC 回退都拿不到时（用户隐藏了关注列表），用 /home/get/panel
        # 的 honor.grade 兜底：它只暴露等级 >=6 的关注吧，虽不完整但远好于空。
        # 该接口必须用**用户名**，不能用 uid —— 传 uid 会返回 no=1130025。
        if not records and user_name_hint:
            try:
                grade = await self.gateway.fetch_honor_grade(user_name_hint)
            except Exception as exc:  # noqa: BLE001
                logger.debug("honor grade fallback failed for %s: %s", id_arg, exc)
                grade = {}
            for level_text, names in grade.items():
                try:
                    level = int(level_text)
                except (TypeError, ValueError):
                    level = 1
                for name in names:
                    records.setdefault(
                        name,
                        FollowForumRecord(
                            user_key=user_key,
                            fname=name,
                            level=level,
                            exp=0,
                            source="honor_grade",
                        ),
                    )
            if records:
                privacy_hidden = False

        # Any transient failure on a later page must abort: a partial follow list
        # would be cached as complete. Only a fully successful PC fallback may
        # rescue the request.
        if network_error is not None and not pc_completed:
            raise RuntimeError(f"关注吧抓取失败（瞬态网络错误）: {id_arg}") from network_error
        return list(records.values()), (privacy_hidden and len(records) == 0)

    async def fetch_user_threads(
        self,
        user_key: str,
        id_arg: str | int,
        max_pages: int = 5,
    ) -> list[UserThreadRecord]:
        """Fetch historical threads authored by the user via `client.get_user_threads`."""
        client = self.gateway.client
        threads: dict[int, UserThreadRecord] = {}
        for pn in range(1, max_pages + 1):
            try:
                res = await self.gateway.call(
                    client.get_user_threads, id_arg, pn=pn, allow_soft_errors=True
                )
                if getattr(res, "err", None) is not None:
                    if pn > 1 or threads:
                        raise RuntimeError(f"用户主题第 {pn} 页返回软错误，中止以防截断: {getattr(res, 'err', None)}")
                    break
                objs = (res.objs if hasattr(res, "objs") else list(res))
                if not objs:
                    break
                before = len(threads)
                for th in objs:
                    tid = int(getattr(th, "tid", 0) or 0)
                    if not tid:
                        continue
                    contents = getattr(th, "contents", None)
                    threads[tid] = UserThreadRecord(
                        user_key=user_key,
                        tid=tid,
                        pid=int(getattr(th, "pid", 0) or 0),
                        fid=int(getattr(th, "fid", 0) or 0),
                        fname=str(getattr(th, "fname", "") or ""),
                        title=str(getattr(th, "title", "") or ""),
                        text=str(getattr(th, "text", "") or ""),
                        view_num=int(getattr(th, "view_num", 0) or 0),
                        reply_num=int(getattr(th, "reply_num", 0) or 0),
                        share_num=int(getattr(th, "share_num", 0) or 0),
                        agree=int(getattr(th, "agree", 0) or 0),
                        disagree=int(getattr(th, "disagree", 0) or 0),
                        image_count=len(getattr(contents, "imgs", []) or []) if contents else 0,
                        emoji_count=len(getattr(contents, "emojis", []) or []) if contents else 0,
                        at_count=len(getattr(contents, "ats", []) or []) if contents else 0,
                        create_time=int(getattr(th, "create_time", 0) or 0),
                    )
                if len(threads) == before:
                    break
            except Exception as exc:  # noqa: BLE001
                logger.debug("get_user_threads failed for %s pn=%d: %s", id_arg, pn, exc)
                _reraise_permanent(exc)
                raise RuntimeError(f"主题帖抓取失败（瞬态网络错误）: {id_arg}") from exc
        return sorted(threads.values(), key=lambda x: x.create_time, reverse=True)

    async def fetch_user_posts(
        self,
        user_key: str,
        id_arg: str | int,
        max_pages: int = 5,
        rn: int = 20,
    ) -> list[UserPostRecord]:
        """Fetch historical replies/comments via `client.get_user_posts` (flattening UserPostss)."""
        client = self.gateway.client
        posts: dict[int, UserPostRecord] = {}
        fid_name_cache: dict[int, str] = {}

        for pn in range(1, max_pages + 1):
            try:
                res = await self.gateway.call(
                    client.get_user_posts, id_arg, pn=pn, rn=rn, allow_soft_errors=True
                )
                if getattr(res, "err", None) is not None:
                    if pn > 1 or posts:
                        raise RuntimeError(f"用户回复第 {pn} 页返回软错误，中止以防截断: {getattr(res, 'err', None)}")
                    break
                groups = (res.objs if hasattr(res, "objs") else list(res))
                if not groups:
                    break
                before = len(posts)
                for group in groups:
                    thread_meta = getattr(group, "thread", None)
                    thread_title = str(getattr(thread_meta, "title", "") or "")
                    group_posts = (group.objs if hasattr(group, "objs") else [group])
                    for p in group_posts:
                        pid = int(getattr(p, "pid", 0) or 0)
                        tid = int(getattr(p, "tid", 0) or getattr(group, "tid", 0) or 0)
                        fid = int(getattr(p, "fid", 0) or getattr(group, "fid", 0) or 0)
                        if not pid:
                            continue
                        fname = str(getattr(p, "fname", "") or "")
                        if not fname:
                            # The group row usually carries the forum name; reading it
                            # avoids a get_fname request per post.
                            fname = str(getattr(group, "fname", "") or "")
                        if not fname and fid and fid not in fid_name_cache and hasattr(client, "get_fname"):
                            try:
                                resolved = str(await self.gateway.call(client.get_fname, fid) or "")
                            except Exception:  # noqa: BLE001
                                resolved = ""
                            if resolved:
                                # Never negative-cache a transient failure.
                                fname = resolved
                                fid_name_cache[fid] = resolved
                        elif not fname and fid in fid_name_cache:
                            fname = fid_name_cache[fid]

                        inner_thread = getattr(p, "thread", None)
                        post_title = str(
                            getattr(inner_thread, "title", "")
                            or getattr(p, "title", "")
                            or thread_title
                            or ""
                        )

                        contents = getattr(p, "contents", None)
                        raw_ctype = getattr(p, "content_type", "")
                        ctype = (getattr(raw_ctype, "name", "") or str(raw_ctype or "")).lower()
                        posts[pid] = UserPostRecord(
                            user_key=user_key,
                            pid=pid,
                            tid=tid,
                            fid=fid,
                            fname=fname,
                            thread_title=post_title,
                            text=str(getattr(p, "text", "") or ""),
                            is_comment=(
                                "comment" in ctype
                                or "lzl" in ctype
                                or bool(getattr(p, "is_comment", False))
                            ),
                            image_count=len(getattr(contents, "imgs", []) or []) if contents else 0,
                            at_count=len(getattr(contents, "ats", []) or []) if contents else 0,
                            create_time=int(getattr(p, "create_time", 0) or 0),
                        )
                if len(posts) == before:
                    break
            except Exception as exc:  # noqa: BLE001
                logger.debug("get_user_posts failed for %s pn=%d: %s", id_arg, pn, exc)
                _reraise_permanent(exc)
                raise RuntimeError(f"回复抓取失败（瞬态网络错误）: {id_arg}") from exc
        return sorted(posts.values(), key=lambda x: x.create_time, reverse=True)

    async def fetch_social_relations(
        self,
        user_key: str,
        id_arg: str | int,
        max_pages: int = 3,
    ) -> tuple[list[UserRelationRecord], list[UserRelationRecord]]:
        """Fetch user followings (`get_follows`) and followers (`get_fans`)."""
        client = self.gateway.client
        followings: list[UserRelationRecord] = []
        followers: list[UserRelationRecord] = []

        for rel_type, method_name, bucket in (
            ("following", "get_follows", followings),
            ("follower", "get_fans", followers),
        ):
            method = getattr(client, method_name, None)
            if method is None:
                continue
            seen: set[str] = set()
            for pn in range(1, max_pages + 1):
                try:
                    res = await self.gateway.call(
                        method, id_arg, pn=pn, allow_soft_errors=True
                    )
                    if getattr(res, "err", None) is not None:
                        if pn > 1 or bucket:
                            raise RuntimeError(f"{method_name} 第 {pn} 页返回软错误，中止以防截断: {getattr(res, 'err', None)}")
                        break
                    objs = (res.objs if hasattr(res, "objs") else list(res))
                    if not objs:
                        break
                    before = len(bucket)
                    for item in objs:
                        target_portrait = str(getattr(item, "portrait", "") or "")
                        target_uid = int(getattr(item, "user_id", 0) or 0)
                        target_name = str(
                            getattr(item, "show_name", "")
                            or getattr(item, "nick_name", "")
                            or getattr(item, "user_name", "")
                            or ""
                        )
                        key = target_portrait or (f"uid:{target_uid}" if target_uid else target_name)
                        if not key or key in seen:
                            continue
                        seen.add(key)
                        bucket.append(
                            UserRelationRecord(
                                user_key=user_key,
                                target_user_id=target_uid,
                                target_portrait=target_portrait,
                                target_name=target_name,
                                relation_type=rel_type,
                            )
                        )
                    if len(bucket) == before:
                        break
                    if not getattr(res, "has_more", False):
                        break
                except Exception as exc:  # noqa: BLE001
                    logger.debug("%s failed for %s pn=%d: %s", method_name, id_arg, pn, exc)
                    _reraise_permanent(exc)
                    raise RuntimeError(f"{method_name} 抓取失败（瞬态网络错误）: {id_arg}") from exc

        return followings, followers

    async def collect_user(
        self,
        identifier: str | int,
        *,
        thread_pages: int = 5,
        post_pages: int = 5,
        follow_forum_pages: int = 10,
        relation_pages: int = 3,
        skip_resources: set[str] | None = None,
        base_dataset: UserDataset | None = None,
        on_update: Callable[[UserDataset, str], None] | None = None,
    ) -> UserDataset:
        """Collect complete user profile, follow forums, threads, posts, and social relations.

        Resources are fetched sequentially so a checkpoint can record which ones
        already completed (``skip_resources``) and merge with ``base_dataset``.
        """
        profile = await self.resolve_profile(identifier)
        if not profile.has_identity:
            raise ValueError(f"无法解析用户身份: {identifier!r}")
        # user_id=0 会被 aiotieba 当成当前登录用户，必须排除
        id_arg: str | int = (
            profile.user_id if profile.user_id and profile.user_id > 0 else ""
        ) or profile.portrait or identifier
        ukey = profile.canonical_key
        completed = set(skip_resources or [])
        base = base_dataset or UserDataset(profile=profile)
        follows = list(base.followed_forums)
        threads = list(base.threads)
        posts = list(base.posts)
        followings = list(base.followings)
        followers = list(base.followers)
        if "follows" in completed and base_dataset is not None:
            # BUG-05: follows 阶段被断点跳过时，关注结论来自 base（上轮已抓取）；
            # 不恢复 fetched 标志，写库时 follow_forums_hidden 的 1->0 纠正会被
            # _upsert_user_cur 的 MAX 语义挡住，公开化无法落库。
            hidden = base.profile.follow_forums_hidden
            profile.follow_forums_fetched = True
        else:
            hidden = profile.follow_forums_hidden
        profile.follow_forums_hidden = hidden

        def _emit(resource: str) -> None:
            if on_update is not None:
                on_update(
                    UserDataset(
                        profile=profile,
                        followed_forums=follows,
                        threads=threads,
                        posts=posts,
                        followings=followings,
                        followers=followers,
                    ),
                    resource,
                )

        if "follows" not in completed:
            follows, hidden = await self.fetch_follow_forums(
                ukey, id_arg, max_pages=follow_forum_pages
            )
            profile.follow_forums_fetched = True
            profile.follow_forums_hidden = hidden
            _emit("follows")
        if "threads" not in completed:
            threads = await self.fetch_user_threads(ukey, id_arg, max_pages=thread_pages)
            _emit("threads")
        if "posts" not in completed:
            posts = await self.fetch_user_posts(ukey, id_arg, max_pages=post_pages)
            _emit("posts")
        if "relations" not in completed:
            followings, followers = await self.fetch_social_relations(
                ukey, id_arg, max_pages=relation_pages
            )
            _emit("relations")

        if not profile.forum_num and follows:
            profile.forum_num = len(follows)
        if not profile.thread_num and threads:
            profile.thread_num = len(threads)

        return UserDataset(
            profile=profile,
            followed_forums=follows,
            threads=threads,
            posts=posts,
            followings=followings,
            followers=followers,
        )
