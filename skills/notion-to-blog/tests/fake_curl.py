#!/usr/bin/env python3
"""用于命令行集成测试的 Notion API 和图片下载边界。"""

import base64
import json
import os
import sys
from pathlib import Path


def main():
    fixture = json.loads(Path(os.environ["FAKE_NOTION_FIXTURE"]).read_text())
    args = sys.argv[1:]
    url = args[-1]
    if url.endswith("/markdown"):
        print(json.dumps(fixture["markdown"]))
    elif url.startswith("https://api.notion.com/v1/pages/"):
        print(json.dumps(fixture["page"]))
    elif "-o" in args:
        if url in fixture.get("failed_assets", []):
            print("模拟下载失败", file=sys.stderr)
            return 22
        data = base64.b64decode(fixture["assets"][url])
        Path(args[args.index("-o") + 1]).write_bytes(data)
        print(fixture.get("reported_sizes", {}).get(url, len(data)))
    else:
        print("未知请求", file=sys.stderr)
        return 22
    return 0


if __name__ == "__main__":
    sys.exit(main())
