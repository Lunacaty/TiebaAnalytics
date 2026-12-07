"""邦多利（BanG Dream）家族统计。

用法：
    .venv/Scripts/python.exe family_job.py

实时进度：family_run.log（每完成一个吧一行；每 15 秒刷新一次在采进度）
最终结果：family_report.json
"""

import asyncio, json, sys, time, traceback
sys.path.insert(0, "E:/text/tieba-scholar/src")

from tieba_analytics.config import AppConfig, TiebaConfig
from tieba_analytics.collector.gateway import TiebaGateway
from tieba_analytics.collector.cache import CollectionService
from tieba_analytics.storage.database import AnalyticsDatabase
from tieba_analytics.analytics.affinity import analyze_affinity

BDUSS = "N2NW1DN3p-eVZYSVBGbldITXpYb3NZVE9URVZ5RVFBQUFBJCQAAAAAAAAAAAEAAADIFT-TxrW3qQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAKXgxWql4MVqQz"
BDUSS = "N2NW1DN3p-eVZYSVBGbldITXpYb3NZVE9UMURWdVl0UU5EVU9ZdlJQS2xiZTFxRVFBQUFBJCQAAAAAAAAAAAEAAADIFT-TxrW3qQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAKXgxWql4MVqQz"

FORUMS = ["bangdream","mygo","avemujica","爱素","祥睦","灯爱","素睦","初祥",
"高松灯","千早爱音","千早爱音厨","新千早爱音","要乐奈","长崎爽世","长崎素世",
"mygo长崎素世","椎名立希","丰川祥子","若叶睦","新若叶睦","三角初华","八幡海铃",
"祐天寺若麦","邦多利抗压","邦多利黑泥","邦多利怀孕","新百合","百合吐槽","百合包容",
"高松灯吐槽","千早爱音吐槽","mygo千早爱音吐槽","长崎素世吐槽","长崎爽世吐槽",
"长崎素世爱与吐槽","椎名立希吐槽","丰川祥子吐槽","丰川祥子内鬼","若叶睦吐槽",
"三角初华吐槽","祐天寺若麦吐槽","喵梦吐槽","纯田真奈吐槽","邦多利百破","mygo丰川祥子吐槽"]

BASE = "E:/text/tieba-scholar"
OUT = BASE + "/family_report.json"
LOG = BASE + "/family_run.log"


def log(msg):
    line = "[" + time.strftime("%H:%M:%S") + "] " + msg
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


async def main():
    base = AppConfig.from_env("nonexistent.env")
    # 并发 32 / 限速 40 是实测最优；enrich_profile=False 省 43% 请求
    cfg = TiebaConfig(bduss=BDUSS, proxy=None, proxy_bypass=True,
                      max_concurrency=32, rate_limit_per_sec=40.0, request_timeout=180.0)
    db = AnalyticsDatabase(base.db_path)
    samples_by_forum = {}
    stats = {}
    done = {"n": 0}
    progress = {}   # 吧名 -> (已采, 总数)

    log("=" * 70)
    log("start forums=%d member_list pages=500 max_members=12000 fpages=5" % len(FORUMS))
    log("proxy=DIRECT conc=32 rate=40 enrich=False parallel")
    log("=" * 70)

    async def reporter():
        """每 15 秒把在采进度写进日志，方便 tail -f 追踪。"""
        while True:
            await asyncio.sleep(15)
            if not progress:
                continue
            active = [f"{k} {v[0]}/{v[1]}" for k, v in progress.items() if v[1]]
            if active:
                log("  [在采 %d 个] %s" % (len(active), " | ".join(active[:8])))

    async with TiebaGateway(cfg) as gw:
        svc = CollectionService(db, gw)
        rep = asyncio.create_task(reporter())

        async def one(name):
            t0 = time.time()
            def cb(cur, total):
                progress[name] = (cur, total)
            try:
                meta, samples = await svc.forum_composition(
                    name, strategy="member_list", pages=500,
                    level_to_out=1, level_to_valid=1, max_members=12000,
                    follow_forum_pages=5, refresh=False, restart=False,
                    enrich_profile=False, progress_cb=cb,
                )
                samples_by_forum[name] = samples
                secs = round(time.time() - t0, 1)
                stats[name] = {"sampled": meta.total_sampled_users,
                               "valid": meta.valid_users,
                               "failed": meta.failed_users,
                               "hidden": meta.hidden_users, "seconds": secs}
                done["n"] += 1
                progress.pop(name, None)
                log("[%d/%d] %s sampled=%d valid=%d failed=%d %.0fs"
                    % (done["n"], len(FORUMS), name, meta.total_sampled_users,
                       meta.valid_users, meta.failed_users, secs))
            except Exception as e:
                done["n"] += 1
                progress.pop(name, None)
                stats[name] = {"error": (type(e).__name__ + ": " + str(e))[:200]}
                log("[%d/%d] %s FAILED %s %s"
                    % (done["n"], len(FORUMS), name, type(e).__name__, str(e)[:110]))
            try:
                with open(OUT, "w", encoding="utf-8") as f:
                    json.dump({"stats": stats, "forums": list(samples_by_forum)},
                              f, ensure_ascii=False, indent=2)
            except OSError:
                pass

        try:
            await asyncio.gather(*[one(n) for n in FORUMS])
        finally:
            rep.cancel()

    log("=" * 70)
    log("collect done ok=%d/%d" % (len(samples_by_forum), len(FORUMS)))
    if len(samples_by_forum) >= 2:
        try:
            log("computing affinity...")
            center = "bangdream" if "bangdream" in samples_by_forum else None
            report = await asyncio.to_thread(
                analyze_affinity, samples_by_forum,
                level_to_valid=1, distance_metric="hellinger",
                weight="tfidf", embedding_method="mds",
                center_forum=center, axes=[],
            )
            with open(OUT, "w", encoding="utf-8") as f:
                json.dump({"stats": stats, "report": report.to_dict()},
                          f, ensure_ascii=False, indent=2)
            log("report written center=%s clusters=%d"
                % (report.center, len(set(report.clusters.values()))))
        except Exception as e:
            log("affinity failed " + type(e).__name__ + " " + str(e)[:300])
            traceback.print_exc()
    log("all done")


asyncio.run(main())