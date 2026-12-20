#!/usr/bin/env python3
"""Print click points for a GeeTest click captcha picture URL: KEYSTR:<x_y,...>

由 run_checkin.mjs 通过子进程调用；依赖 bili_ticket_gt_python（AGPL-3.0）。
"""
import sys

import bili_ticket_gt_python as bt


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: key.py <picture-url>")
    url = sys.argv[1]
    click = bt.ClickPy()
    print("KEYSTR:" + str(click.calculate_key(url)))


if __name__ == "__main__":
    main()
