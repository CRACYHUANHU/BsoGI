"""从镜像是直接拉一个源码包（pip 的 --only-binary 会跳过 sdist）。

用法::

    python tools/fetch_sdist.py vgamepad
"""
from __future__ import annotations

import os
import re
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIRROR = "https://mirrors.aliyun.com/pypi"


def main(argv=None) -> int:
    argv = argv or sys.argv[1:]
    if not argv:
        print("用法: python tools/fetch_sdist.py <包名> [更多包名...]")
        return 1

    out_dir = os.path.join(ROOT, "_wheels")
    os.makedirs(out_dir, exist_ok=True)
    rc = 0
    for pkg in argv:
        url_index = f"{MIRROR}/simple/{pkg}/"
        try:
            html = urllib.request.urlopen(url_index, timeout=25).read().decode("utf-8", "ignore")
        except Exception as e:  # noqa: BLE001
            print(f"  {pkg}: 索引失败 {e}")
            rc = 1
            continue

        # 优先 wheel，没有就取最新的 sdist
        wheels = re.findall(r'href="(\.\./\.\./[^"]+\.whl)', html)
        sdists = re.findall(r'href="(\.\./\.\./[^"]+\.(?:tar\.gz|zip))', html)
        pick = (wheels or sdists)
        if not pick:
            print(f"  {pkg}: 没有可下载的文件")
            rc = 1
            continue
        rel = pick[-1]
        url = MIRROR + "/" + rel.replace("../../", "")
        name = rel.rsplit("/", 1)[-1].split("#")[0]
        dest = os.path.join(out_dir, name)
        try:
            urllib.request.urlretrieve(url, dest)
            kb = os.path.getsize(dest) // 1024
            print(f"  {pkg}: {name} ({kb} KB)")
        except Exception as e:  # noqa: BLE001
            print(f"  {pkg}: 下载失败 {e}")
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
