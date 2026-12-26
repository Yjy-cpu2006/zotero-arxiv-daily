"""汇总反馈 Issue：按主题统计、写 .state/feedback.json、关闭 Issue、发摘要邮件。

由 .github/workflows/feedback.yml 每天调用一次（也可 workflow_dispatch 手动跑）。
Issue 标题约定：以 "👍 主题 论文标题" 或 "👎 主题 论文标题" 开头，由邮件按钮预填。
"""
import json
import os
import re
import smtplib
import subprocess
from email.mime.text import MIMEText
from pathlib import Path

REPO = os.environ.get("GITHUB_REPOSITORY", "Yjy-cpu2006/zotero-arXiv-Daily")
STATE = Path(".state/feedback.json")


def gh(args: list[str]) -> str:
    proc = subprocess.run(["gh", *args], capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[:300])
    return proc.stdout


def main() -> int:
    issues = json.loads(
        gh(["issue", "list", "--state", "open", "--limit", "300",
            "--json", "number,title", "--repo", REPO]) or "[]"
    )
    tally: dict[str, dict[str, int]] = {}
    handled: list[int] = []
    for issue in issues:
        match = re.match(r"^(👍|👎)\s+(\S+)\s+", str(issue.get("title", "")).strip())
        if not match:
            continue
        verdict, topic = match.group(1), match.group(2)
        entry = tally.setdefault(topic, {"up": 0, "down": 0})
        entry["up" if verdict == "👍" else "down"] += 1
        handled.append(int(issue["number"]))

    if not handled:
        print("没有待处理的反馈 Issue")
        return 0

    STATE.parent.mkdir(exist_ok=True)
    scores = {topic: v["up"] - v["down"] for topic, v in tally.items()}
    STATE.write_text(
        json.dumps({"topics": scores, "tally": tally}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    for number in handled:
        subprocess.run(
            ["gh", "issue", "close", str(number), "--repo", REPO,
             "--comment", "已计入反馈统计 ✅"],
            capture_output=True,
        )

    lines = [
        f"{topic}: 👍{v['up']} 👎{v['down']}（净 {v['up'] - v['down']:+d}）"
        for topic, v in sorted(tally.items(), key=lambda kv: kv[1]["up"] - kv[1]["down"], reverse=True)
    ]
    body = (
        "反馈统计\n\n" + "\n".join(lines)
        + f"\n\n本次处理 {len(handled)} 条。净支持度差距 ≥2 时，明天的主题名额会挪 1 个。"
    )
    sender = os.environ.get("SENDER", "")
    receiver = os.environ.get("RECEIVER", "")
    password = os.environ.get("SENDER_PASSWORD", "")
    if sender and receiver and password:
        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = "[Zotero arXiv Daily] 反馈统计"
        msg["From"] = sender
        msg["To"] = receiver
        with smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=30) as server:
            server.login(sender, password)
            server.send_message(msg)
    print(body)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
