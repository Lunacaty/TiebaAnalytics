"""精神分析家族：拉康 / 精神分析 / 弗洛伊德 / 齐泽克。

用法：
    .venv/Scripts/python.exe psycho_family.py

结果写入 psycho_report.json，进度写 psycho_run.log。
"""

import asyncio, json, sys, time, traceback
sys.path.insert(0, "E:/text/tieba-scholar/src")

from tieba_analytics.config import AppConfig, TiebaConfig
from tieba_analytics.collector.gateway import TiebaGateway
from tieba_analytics.collector.cache import CollectionService
from tieba_analytics.storage.database import AnalyticsDatabase
from tieba_analytics.analytics.affinity import analyze_affinity

BDUSS = "N2NW1DN3p-eVZYSVBGbldITXpYb3NZVE9UMURWdVl0UU5EVU9ZdlJQS2xiZTFxRVFBQUFBJCQAAAAAAAAAAAEAAADIFT-TxrW3qQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAKXgxWql4MVqQz"

FORUMS = ["拉康", "精神分析", "弗洛伊德", "齐泽克"]
CENTER = "拉康"
BASE = "E:/text/tieba-scholar"
OUT = BASE + "/psycho_report.json"
LOG = BASE + "/psycho_run.log"


def log(msg):
    line = "[" + time.strftime("%H:%M:%S") + "] " + msg
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


async def main():
    base = AppConfig.from_env("nonexistent.env")
    cfg = TiebaConfig(bduss=BDUSS, proxy=None, proxy_bypass=True,
                      max_concurrency=0, rate_limit_per_sec=0.0, request_timeout=180.0)
    db = AnalyticsDatabase(base.db_path)
    samples_by_forum = {}
    stats = {}
    done = {"n": 0}
    log("start forums=" + ",".join(FORUMS)
        + " strategy=member_list pages=500 max_members=12000 fpages=5"
        + " proxy=DIRECT conc=unlimited")

    async with TiebaGateway(cfg) as gw:
        svc = CollectionService(db, gw)

        async def one(name):
            t0 = time.time()
            try:
                # max_members 分批推进，每批写一次日志，避免「几十分钟无输出」。
                meta, samples = await svc.forum_composition(
                    name, strategy="member_list", pages=500,
                    level_to_out=1, level_to_valid=1, max_members=12000,
                    follow_forum_pages=5, refresh=False, restart=False,
                )
                samples_by_forum[name] = samples
                secs = round(time.time() - t0, 1)
                stats[name] = {"sampled": meta.total_sampled_users,
                               "valid": meta.valid_users,
                               "failed": meta.failed_users,
                               "hidden": meta.hidden_users, "seconds": secs}
                done["n"] += 1
                log("[%d/%d] %s sampled=%d valid=%d failed=%d %.0fs"
                    % (done["n"], len(FORUMS), name, meta.total_sampled_users,
                       meta.valid_users, meta.failed_users, secs))
            except Exception as e:
                done["n"] += 1
                stats[name] = {"error": (type(e).__name__ + ": " + str(e))[:200]}
                log("[%d/%d] %s FAILED %s %s"
                    % (done["n"], len(FORUMS), name, type(e).__name__, str(e)[:110]))
            try:
                with open(OUT, "w", encoding="utf-8") as f:
                    json.dump({"stats": stats, "forums": list(samples_by_forum)},
                              f, ensure_ascii=False, indent=2)
            except OSError:
                pass

        await asyncio.gather(*[one(n) for n in FORUMS])

    log("collect done ok=" + str(len(samples_by_forum)))
    if len(samples_by_forum) >= 2:
        try:
            log("computing affinity...")
            center = CENTER if CENTER in samples_by_forum else None
            report = await asyncio.to_thread(
                analyze_affinity, samples_by_forum,
                level_to_valid=1, distance_metric="hellinger",
                weight="tfidf", embedding_method="mds",
                center_forum=center, axes=[],
            )
            payload = {"stats": stats, "report": report.to_dict()}
            with open(OUT, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            log("report written center=" + str(report.center)
                + " clusters=" + str(len(set(report.clusters.values()))))
        except Exception as e:
            log("affinity failed " + type(e).__name__ + " " + str(e)[:300])
            traceback.print_exc()
    log("all done")


asyncio.run(main())