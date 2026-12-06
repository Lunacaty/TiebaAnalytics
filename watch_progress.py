"""实时查看采集进度。

用法（在 E:\text\tieba-scholar 下）：
    .venv/Scripts/python.exe watch_progress.py           # 每 5 秒刷新
    .venv/Scripts/python.exe watch_progress.py 30        # 每 30 秒刷新
    .venv/Scripts/python.exe watch_progress.py once      # 只打印一次
"""

import sqlite3, sys, time, pathlib

DB = pathlib.Path(__file__).parent / "data" / "tieba_scholar.db"
if not DB.is_file():
    DB = pathlib.Path(__file__).parent / "data" / "tieba_analytics.db"

LOG = pathlib.Path(__file__).parent / "family_run.log"


def snapshot():
    out = []
    if DB.is_file():
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        try:
            n_snap = con.execute("SELECT COUNT(*) FROM forum_snapshots").fetchone()[0]
            n_ev = con.execute("SELECT COUNT(*) FROM activity_events").fetchone()[0]
            n_user = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            running = con.execute(
                "SELECT run_key, cursor_json FROM collection_runs WHERE stage = 'running'"
            ).fetchall()
            done_rows = con.execute(
                "SELECT forum_name, valid_users, total_sampled_users, created_at "
                "FROM forum_snapshots ORDER BY created_at DESC LIMIT 15"
            ).fetchall()
        finally:
            con.close()
        out.append(f"快照 {n_snap} | 事件 {n_ev} | 用户 {n_user} | 进行中 {len(running)}")
        if done_rows:
            out.append("")
            out.append("最近完成的吧:")
            for name, valid, total, ts in done_rows:
                out.append(f"  {name:<16} 采样 {total:>6}  有效 {valid:>6}  {ts[:19]}")
        if running:
            out.append("")
            out.append("正在采集:")
            for k, cur in running[:15]:
                # run_key 形如 run:forum:forum:<吧名>|member_list|...
                parts = k.split("|")
                name = parts[0].split("forum:")[-1] if parts else k
                done = 0
                if cur:
                    import json as _json
                    try:
                        done = int((_json.loads(cur) or {}).get("partial", 0) or 0)
                    except Exception:
                        done = 0
                out.append(f"  {name:<16} 已采 {done}")
    else:
        out.append(f"数据库未找到: {DB}")
    if LOG.is_file():
        lines = [l for l in LOG.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
        out.append("")
        out.append("最近日志:")
        out.extend("  " + l for l in lines[-8:])
    return "\n".join(out)


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else "5"
    once = arg == "once"
    interval = 5 if once else max(2, int(arg))
    try:
        while True:
            sys.stdout.write("\033[2J\033[H")
            print("采集进度  " + time.strftime("%H:%M:%S") + "   (Ctrl+C 退出)")
            print("=" * 60)
            try:
                print(snapshot())
            except Exception as e:
                print("读取失败:", e)
            if once:
                break
            print("=" * 60)
            print(f"{interval} 秒后刷新...")
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\n已退出")


if __name__ == "__main__":
    main()