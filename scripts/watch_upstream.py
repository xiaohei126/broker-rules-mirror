#!/usr/bin/env python3
"""检查上游规则是否停更；停更时创建/更新 issue，恢复后自动关闭。"""

import datetime
import json
import subprocess
import sys

TITLE = "[watch] 上游规则停更"
THRESHOLD_DAYS = 30


def gh(*args):
    return subprocess.run(
        ["gh", *args], check=True, text=True, capture_output=True
    ).stdout


def main():
    with open("rule/upstream.json", encoding="utf-8") as handle:
        meta = json.load(handle)

    updated = meta.get("updated")
    try:
        updated_date = datetime.date.fromisoformat(updated)
        days = (datetime.date.today() - updated_date).days
        stale = days > THRESHOLD_DAYS
        reason = f"上游 UPDATED={updated}，距今 {days} 天"
    except (TypeError, ValueError):
        days = None
        stale = True
        reason = f"无法解析上游 UPDATED：{updated!r}"

    issues = json.loads(
        gh("issue", "list", "--state", "open", "--limit", "100", "--json", "number,title")
    )
    existing = next((issue["number"] for issue in issues if issue["title"] == TITLE), None)

    if not stale:
        print(f"上游正常：{reason}")
        if existing:
            gh(
                "issue",
                "close",
                str(existing),
                "--comment",
                f"上游已恢复更新（{reason}），自动关闭。",
            )
            print(f"已关闭 issue #{existing}")
        return

    body = (
        f"{reason}\n\n"
        f"- 上游仓库：{meta.get('upstream')}\n"
        f"- commit：`{meta.get('commit')}`\n"
        f"- 当前条数：{json.dumps(meta.get('counts'), ensure_ascii=False)}\n\n"
        f"规则仍在正常提供，只是上游长期未变。可以继续观察，或在上游恢复后本 issue 会自动关闭。"
    )

    if existing:
        gh("issue", "edit", str(existing), "--body", body)
        print(f"已更新 issue #{existing}")
    else:
        print(gh("issue", "create", "--title", TITLE, "--body", body).strip())


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        print(f"gh 调用失败：{error.stderr}", file=sys.stderr)
        sys.exit(1)
