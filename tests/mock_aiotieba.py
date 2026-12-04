"""Mock of lumina37/aiotieba v4.9 dataclasses & async Client for offline testing."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class MockPage:
    current_page: int = 1
    total_page: int = 1
    has_more: bool = False


@dataclass
class MockMemberUser:
    user_name: str
    portrait: str
    level: int


@dataclass
class MockMemberUsers:
    objs: list[MockMemberUser]
    has_more: bool = False
    err: Exception | None = None
    page: MockPage = field(default_factory=MockPage)


@dataclass
class MockFollowForum:
    fid: int
    fname: str
    level: int
    exp: int


@dataclass
class MockFollowForums:
    objs: list[MockFollowForum]
    has_more: bool = False
    err: Exception | None = None


@dataclass
class MockUserInfo:
    user_id: int
    portrait: str
    user_name: str
    nick_name_new: str
    tieba_uid: int = 0
    gender: str = "male"
    age: float = 5.2
    ip: str = "广东"
    sign: str = "计算社会科学研究样本"
    post_num: int = 420
    thread_num: int = 24
    fan_num: int = 85
    follow_num: int = 40
    forum_num: int = 12
    is_vip: bool = False
    err: Exception | None = None


@dataclass
class MockHomepage:
    user: MockUserInfo
    err: Exception | None = None


@dataclass
class MockContents:
    imgs: list[str] = field(default_factory=list)
    emojis: list[str] = field(default_factory=list)
    ats: list[str] = field(default_factory=list)


@dataclass
class MockUserThread:
    tid: int
    pid: int
    fid: int
    fname: str
    title: str
    text: str
    view_num: int
    reply_num: int
    share_num: int
    agree: int
    disagree: int
    create_time: int
    contents: MockContents = field(default_factory=MockContents)


@dataclass
class MockUserThreads:
    objs: list[MockUserThread]
    err: Exception | None = None


@dataclass
class MockThreadUp:
    fid: int
    tid: int
    title: str


@dataclass
class MockUserPost:
    pid: int
    tid: int
    fid: int
    text: str
    create_time: int
    content_type: str = "post"
    contents: MockContents = field(default_factory=MockContents)


@dataclass
class MockUserPostsGroup:
    fid: int
    tid: int
    thread: MockThreadUp
    objs: list[MockUserPost]


@dataclass
class MockUserPostss:
    objs: list[MockUserPostsGroup]
    err: Exception | None = None


@dataclass
class MockRelation:
    user_id: int
    portrait: str
    show_name: str


@dataclass
class MockRelations:
    objs: list[MockRelation]
    has_more: bool = False
    err: Exception | None = None


@dataclass
class MockForumThread:
    tid: int
    create_time: int
    last_time: int
    user: MockUserInfo
    reply_num: int = 0
    is_top: bool = False
    title: str = ""


@dataclass
class MockForumThreads:
    objs: list[MockForumThread]
    page: MockPage = field(default_factory=MockPage)
    has_more: bool = False
    err: Exception | None = None


@dataclass
class MockForumComment:
    create_time: int
    user: MockUserInfo


@dataclass
class MockForumPost:
    create_time: int
    user: MockUserInfo
    comments: list[MockForumComment] = field(default_factory=list)


@dataclass
class MockForumPosts:
    objs: list[MockForumPost]
    page: MockPage = field(default_factory=MockPage)
    has_more: bool = False
    err: Exception | None = None


class MockAioTiebaClient:
    """Deterministic async mock matching aiotieba.Client method signatures."""

    def __init__(self) -> None:
        self.fid_map = {101: "显卡", 102: "图拉丁", 103: "Steam", 104: "Python", 105: "游戏王"}
        self._users: dict[str, MockUserInfo] = {}
        self._follows: dict[str, list[MockFollowForum]] = {}
        ips = ["广东", "北京", "上海", "江苏", "浙江", "四川"]
        genders = ["male", "male", "male", "female", "unknown"]

        for i in range(1, 25):
            portrait = f"tb.1.mock{i:03d}"
            self._users[portrait] = MockUserInfo(
                user_id=10000 + i,
                portrait=portrait,
                user_name=f"user_{i}",
                nick_name_new=f"学者样本{i}",
                tieba_uid=900000 + i,
                gender=genders[i % len(genders)],
                age=round(1.5 + (i % 10) * 0.9, 1),
                ip=ips[i % len(ips)],
                post_num=100 + i * 25,
                fan_num=10 + i * 3,
                follow_num=20 + i,
            )
            # User 23 & 24 simulate privacy-hidden follow lists
            if i >= 23:
                self._follows[portrait] = []
                continue

            ff = [
                MockFollowForum(101, "显卡", min(16, 4 + (i % 11)), 200 * (i % 10 + 1)),
                MockFollowForum(102, "图拉丁", min(15, 5 + (i % 8)), 150 * (i % 8 + 1)),
            ]
            if i % 2 == 0:
                ff.append(MockFollowForum(103, "Steam", 6 + (i % 5), 500))
            if i % 3 == 0:
                ff.append(MockFollowForum(104, "Python", 8 + (i % 4), 1200))
            if i % 4 == 0:
                ff.append(MockFollowForum(105, "游戏王", 5 + (i % 4), 320))
            self._follows[portrait] = ff

    async def __aenter__(self) -> "MockAioTiebaClient":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    async def get_fid(self, fname: str) -> int:
        return 101 if fname == "显卡" else 202

    async def get_fname(self, fid: int) -> str:
        return self.fid_map.get(fid, f"forum_{fid}")

    async def get_member_users(self, fname: str, pn: int = 1) -> MockMemberUsers:
        if pn > 1:
            return MockMemberUsers(objs=[], has_more=False)
        if fname == "显卡":
            indexes = range(1, 25)
        else:
            start = 3 + (len(fname) % 5)
            indexes = [((start + i) % 24) + 1 for i in range(18)]
        members = [
            MockMemberUser(
                user_name=f"user_{i}",
                portrait=f"tb.1.mock{i:03d}",
                level=(2 if i == 1 else min(16, 4 + ((i + len(fname)) % 11))),
            )
            for i in indexes
        ]
        return MockMemberUsers(objs=members, has_more=False)

    async def get_rank_users(self, fname: str, pn: int = 1) -> MockMemberUsers:
        return await self.get_member_users(fname, pn=pn)

    async def get_homepage(self, id_: str | int, pn: int = 1) -> MockHomepage:
        if isinstance(id_, int):
            for u in self._users.values():
                if u.user_id == id_ or u.tieba_uid == id_:
                    return MockHomepage(user=u)
        if str(id_) in self._users:
            return MockHomepage(user=self._users[str(id_)])
        if isinstance(id_, int):
            for u in self._users.values():
                if u.portrait == str(id_) or u.user_name == str(id_):
                    return MockHomepage(user=u)
        return MockHomepage(user=MockUserInfo(user_id=0, portrait="", user_name="", nick_name_new=""))

    async def tieba_uid2user_info(self, tieba_uid: int) -> MockUserInfo:
        for u in self._users.values():
            if u.tieba_uid == tieba_uid:
                return u
        return MockUserInfo(user_id=0, portrait="", user_name="", nick_name_new="")

    async def get_user_info(self, id_: str | int) -> MockUserInfo:
        return (await self.get_homepage(id_)).user

    async def get_follow_forums(self, id_: str | int, pn: int = 1, rn: int = 50) -> MockFollowForums:
        if pn > 1:
            return MockFollowForums(objs=[], has_more=False)
        u = (await self.get_homepage(id_)).user
        items = self._follows.get(u.portrait, [])
        if not items:
            return MockFollowForums(objs=[], has_more=False, err=PermissionError("privacy hidden"))
        return MockFollowForums(objs=items, has_more=False)

    async def get_follow_forums_pc(self, id_: str | int, pn: int = 1) -> MockFollowForums:
        return MockFollowForums(objs=[], has_more=False)

    async def get_user_threads(self, id_: str | int, pn: int = 1) -> MockUserThreads:
        if pn > 1:
            return MockUserThreads(objs=[])
        base_ts = 1730000000
        return MockUserThreads(
            objs=[
                MockUserThread(
                    tid=5001,
                    pid=6001,
                    fid=101,
                    fname="显卡",
                    title="RTX 5070 实测功耗与散热横评，大家怎么看？",
                    text="实测满载功耗 220W，温度控制非常优秀，欢迎讨论性能对比！",
                    view_num=4800,
                    reply_num=62,
                    share_num=12,
                    agree=95,
                    disagree=3,
                    create_time=base_ts + 3600 * 2,
                    contents=MockContents(imgs=["img1.jpg"]),
                ),
                MockUserThread(
                    tid=5002,
                    pid=6002,
                    fid=104,
                    fname="Python",
                    title="用 aiotieba 做异步数据分析的并发限速经验分享",
                    text="结合 asyncio.Semaphore 和令牌桶算法可以显著降低风控概率。",
                    view_num=2100,
                    reply_num=28,
                    share_num=9,
                    agree=64,
                    disagree=1,
                    create_time=base_ts + 86400 * 2 + 3600 * 23,
                ),
            ]
        )

    async def get_user_posts(self, id_: str | int, pn: int = 1, rn: int = 20) -> MockUserPostss:
        if pn > 1:
            return MockUserPostss(objs=[])
        base_ts = 1730000000
        groups = [
            MockUserPostsGroup(
                fid=102,
                tid=7001,
                thread=MockThreadUp(102, 7001, "3000元预算装机配置单求点评"),
                objs=[
                    MockUserPost(
                        pid=8001,
                        tid=7001,
                        fid=102,
                        text="电源建议换大厂金牌，显卡性价比挺不错的！",
                        create_time=base_ts + 3600 * 14,
                        content_type="post",
                    ),
                    MockUserPost(
                        pid=8002,
                        tid=7001,
                        fid=102,
                        text="请问机箱风道是前进后出吗？",
                        create_time=base_ts + 3600 * 15,
                        content_type="comment",
                    ),
                ],
            ),
            MockUserPostsGroup(
                fid=103,
                tid=7002,
                thread=MockThreadUp(103, 7002, "Steam 秋促有哪些必买独立游戏"),
                objs=[
                    MockUserPost(
                        pid=8003,
                        tid=7002,
                        fid=103,
                        text="推荐黑神话和空洞骑士，史低性价比拉满！",
                        create_time=base_ts + 86400 * 4 + 3600 * 1,
                        content_type="post",
                    ),
                ],
            ),
        ]
        return MockUserPostss(objs=groups)

    async def get_follows(self, id_: str | int, pn: int = 1) -> MockRelations:
        if pn > 1:
            return MockRelations(objs=[], has_more=False)
        return MockRelations(
            objs=[
                MockRelation(20001, "tb.1.friendA", "好友A"),
                MockRelation(20002, "tb.1.friendB", "好友B"),
            ],
            has_more=False,
        )

    async def get_fans(self, id_: str | int, pn: int = 1) -> MockRelations:
        if pn > 1:
            return MockRelations(objs=[], has_more=False)
        return MockRelations(
            objs=[
                MockRelation(20001, "tb.1.friendA", "好友A"),
                MockRelation(20003, "tb.1.fanC", "粉丝C"),
                MockRelation(20004, "tb.1.fanD", "粉丝D"),
            ],
            has_more=False,
        )

    # ------------------------------------------------------------------ #
    # Forum-level thread / post endpoints (used by activity history)
    # ------------------------------------------------------------------ #
    _FORUM_BASE_TS = 1_690_000_000

    def _forum_threads(self) -> list[MockForumThread]:
        base = self._FORUM_BASE_TS
        users = list(self._users.values())
        return [
            MockForumThread(
                tid=9001, create_time=base + 3600 * 10, last_time=base + 3600 * 12,
                user=users[0], reply_num=2, title="窗口内热门帖",
            ),
            MockForumThread(
                tid=9002, create_time=base + 86400 * 5, last_time=base + 86400 * 5 + 600,
                user=users[1], reply_num=1, title="第二时段帖",
            ),
            MockForumThread(
                tid=9003, create_time=base + 86400 * 20, last_time=base + 86400 * 20,
                user=users[2], reply_num=0, title="更晚的帖",
            ),
        ]

    async def get_threads(
        self, fname: str, pn: int = 1, rn: int = 30, sort: int = 1, is_good: bool = False
    ) -> MockForumThreads:
        key = (lambda t: t.last_time) if int(sort) == 6 else (lambda t: t.create_time)
        threads = sorted(self._forum_threads(), key=key, reverse=True)
        if is_good:
            threads = [t for t in threads if t.reply_num >= 1]
        start = (pn - 1) * rn
        chunk = threads[start : start + rn]
        total = max(1, (len(threads) + rn - 1) // rn)
        return MockForumThreads(
            objs=chunk,
            page=MockPage(current_page=pn, total_page=total, has_more=pn < total),
            has_more=pn < total,
        )

    async def get_posts(
        self,
        tid: int,
        pn: int = 1,
        rn: int = 30,
        sort: int = 1,
        only_thread_author: bool = False,
        with_comments: bool = False,
        comment_sort_by_agree: bool = True,
        comment_rn: int = 4,
    ) -> MockForumPosts:
        base = self._FORUM_BASE_TS
        users = list(self._users.values())
        thread = next((t for t in self._forum_threads() if t.tid == tid), None)
        if thread is None or pn > 1:
            return MockForumPosts(objs=[], page=MockPage(current_page=pn, total_page=1))
        posts = [
            MockForumPost(
                create_time=thread.create_time + 120,
                user=users[3],
                comments=(
                    [MockForumComment(create_time=thread.create_time + 180, user=users[4])]
                    if with_comments
                    else []
                ),
            )
        ]
        return MockForumPosts(objs=posts, page=MockPage(current_page=1, total_page=1))
