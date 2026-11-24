#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一次性调参：扫几组权重，用真实回测挑最好的一组。

只读轻推库。跑完把结果打印出来，权重是手写回 contacts_build.py 的（不做自动覆写，
免得悄改代码）。数据只 collect 一次，每组权重只重算 build 的排序部分。
"""
import collections
import datetime
import importlib
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
cb = importlib.import_module("contacts_build")
bt = importlib.import_module("contacts_backtest")

COMBOS = [
    # name, (W_ASK_AT, W_REPLIED, W_ASKED_AT, W_ANSWERED, W_FOLLOWUP, W_AT_BY_OTHERS, W_VOLUME, W_DEPT)
    ("只信对话 (8/6/5/10/8/1.0/0.2/20)", (8, 6, 5, 10, 8, 1.0, 0.2, 20)),
    ("再压话多 (8/6/5/12/10/0.5/0.1/20)", (8, 6, 5, 12, 10, 0.5, 0.1, 20)),
    ("他@我很重(8/6/9/12/10/0.5/0.1/20)", (8, 6, 9, 12, 10, 0.5, 0.1, 20)),
    ("我@他更重(14/10/5/12/10/0.5/0.1/20)", (14, 10, 5, 12, 10, 0.5, 0.1, 20)),
    ("应答最重(6/5/4/16/14/0.4/0.1/20)", (6, 5, 4, 16, 14, 0.4, 0.1, 20)),
    ("完全砍话多(8/6/5/10/8/0/0/20)", (8, 6, 5, 10, 8, 0.0, 0.0, 20)),
    ("加回一点话多(8/6/5/10/8/1.0/0.4/20)", (8, 6, 5, 10, 8, 1.0, 0.4, 20)),
]


def main():
    print("收集一次数据（只读轻推库）…")
    coll = cb.collect()
    names = cb.load_names()
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 120

    # 回测用的样本：我提问 + 30 分钟内有人接话
    cases = bt.build_cases(days=days)
    print("回测样本 %d 条\n" % len(cases))

    print("%-34s %s" % ("权重组合", "产品口径 Top1 / Top3 / Top5"))
    print("-" * 74)
    best = None
    for label, (a, r, am, av, fu, oth, vol, dept) in COMBOS:
        cb.W_ASK_AT, cb.W_REPLIED, cb.W_ASKED_AT = float(a), float(r), float(am)
        cb.W_ANSWERED, cb.W_FOLLOWUP = float(av), float(fu)
        cb.W_AT_BY_OTHERS, cb.W_VOLUME, cb.W_DEPT = float(oth), float(vol), float(dept)
        doc = cb.build(verbose=False, names=names, _collected=coll)
        # 直接用内存里的结果评，不落盘对比
        m = bt.evaluate_doc(cases, doc)
        print("%-34s %5.1f%% / %5.1f%% / %5.1f%%   (乐观 %5.1f%%/%5.1f%%)"
              % (label, m["p1"], m["p3"], m["p5"], m["o1"], m["o3"]))
        key = (m["p3"], m["p1"])
        if best is None or key > best[0]:
            best = (key, label, (a, r, am, av, fu, oth, vol, dept))
    print("\n最好的一组：%s" % best[1])
    print("  W_ASK_AT=%s W_REPLIED=%s W_ASKED_AT=%s W_ANSWERED=%s W_FOLLOWUP=%s "
          "W_AT_BY_OTHERS=%s W_VOLUME=%s W_DEPT=%s" % best[2])


if __name__ == "__main__":
    main()
