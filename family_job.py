import asyncio, json, os, sys, time, traceback
sys.path.insert(0, "E:/text/tieba-scholar/src")

from tieba_analytics.config import AppConfig, TiebaConfig
from tieba_analytics.collector.gateway import TiebaGateway
from tieba_analytics.collector.cache import CollectionService
from tieba_analytics.storage.database import AnalyticsDatabase
from tieba_analytics.analytics.affinity import analyze_affinity_from_snapshots

BDUSS = "N2NW1DN3p-eVZYSVBGbldITXpYb3NZVE9UMURWdVl0UU5EVU9ZdlJQS2xiZTFxRVFBQUFBJCQAAAAAAAAAAAEAAADIFT-TxrW3qQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAKXgxWql4MVqQz"

FORUMS = ["bangdream","mygo","avemujica","爱素","祥睦","灯爱","素睦","初祥",
"高松灯","千早爱音","新千早爱音","要乐奈","长崎爽世","长崎素世",
"mygo长崎素世","椎名立希","丰川祥子","若叶睦","新若叶睦","三角初华","八幡海铃",
"佑天寺若麦","佑天寺若麦吐槽","邦多利抗压","邦多利黑泥","邦多利怀孕","新百合","百合吐槽","百合包容",
"高松灯吐槽","千早爱音吐槽","mygo千早爱音吐槽","长崎素世吐槽",
"长崎素世爱与吐槽","椎名立希吐槽","丰川祥子吐槽","若叶睦吐槽",
"三角初华吐槽","邦多利百破","mygo丰川祥子吐槽",
"丰川祥子背锅","睦祥"]

OUT = "E:/text/tieba-scholar/family_report.json"
LOG = "E:/text/tieba-scholar/family_run.log"

def log(msg):
    line = "[" + time.strftime("%H:%M:%S") + "] " + msg
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")

async def main():
    base = AppConfig.from_env("nonexistent.env")
    # 单吧串行：一个吧独占全部配额，并发与限速拉满。
    # panel 走人工验证模式，降级时弹窗让你手动过验证码。
    cfg = TiebaConfig(bduss=BDUSS, proxy=None, proxy_bypass=True,
                      max_concurrency=64, rate_limit_per_sec=80.0,
                      request_timeout=180.0,
                      panel_max_concurrency=16, panel_rate_limit_per_sec=20.0,
                      panel_human_verify=True)
    db = AnalyticsDatabase(base.db_path)
    snapshot_ids_by_forum = {}
    stats = {}
    done = {"n": 0}
    log("start forums=" + str(len(FORUMS)) + " member_list pages=500 max_members=12000 fpages=5"
        + " proxy=DIRECT conc=64 rate=80 SERIAL panel=human_verify")

    async with TiebaGateway(cfg) as gw:
        svc = CollectionService(db, gw)

        async def one(name):
            t0 = time.time()
            try:
                meta, _ = await svc.forum_composition(
                    name, strategy="member_list", pages=500,
                    level_to_out=1, level_to_valid=1, max_members=12000,
                    follow_forum_pages=5, enrich_profile=False,
                    refresh=False, restart=False, load_samples=False,
                )
                snapshot_ids_by_forum[name] = meta.snapshot_id
                secs = round(time.time() - t0, 1)
                stats[name] = {"sampled": meta.total_sampled_users, "valid": meta.valid_users,
                               "failed": meta.failed_users, "hidden": meta.hidden_users, "seconds": secs}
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
                    json.dump({"stats": stats, "forums": list(snapshot_ids_by_forum)}, f, ensure_ascii=False, indent=2)
            except OSError:
                pass

        # 逐个吧串行：单吧能吃满并发上限，进度线性可见，
        # 也避免 45 个吧同时抢 panel 信号量互相拖死。
        for name in FORUMS:
            await one(name)

    log("collect done ok=" + str(len(snapshot_ids_by_forum)))
    if len(snapshot_ids_by_forum) >= 2:
        try:
            log("computing affinity...")
            center = "bangdream" if "bangdream" in snapshot_ids_by_forum else None
            report = await asyncio.to_thread(
                analyze_affinity_from_snapshots, db, snapshot_ids_by_forum,
                level_to_valid=1, distance_metric="hellinger",
                weight="tfidf", embedding_method="mds",
                center_forum=center, axes=[],
            )
            with open(OUT, "w", encoding="utf-8") as f:
                json.dump({"stats": stats, "report": report.to_dict()}, f, ensure_ascii=False, indent=2)
            log("report written center=" + str(report.center))
        except Exception as e:
            log("affinity failed " + type(e).__name__ + " " + str(e)[:200])
            traceback.print_exc()
    log("all done")

asyncio.run(main())