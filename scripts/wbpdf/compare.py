# -*- coding: utf-8 -*-
"""值序列多重集比对器 —— 数值表数字化的复核闸门。

来自核对指南第 4 步与样例经验：
  · 不按行号对齐（库按牌号分组、原页按标准分块，行序天生不同）；
  · 用「值序列多重集」比对，能暴露三类隐蔽错误：
      1) 重复值被合并 → 少录一个相同值；
      2) 末尾截断     → 最后一两列没录；
      3) 行序不同     → 按行号比会误报。
  · 只比「印出来的」与「录进去的」，不做单位换算、不推断。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable, Sequence


@dataclass
class CompareResult:
    """比对结果。"""

    only_in_source: list[str] = field(default_factory=list)  # 原页有、库内无
    only_in_target: list[str] = field(default_factory=list)  # 库内有、原页无
    source_count: int = 0
    target_count: int = 0
    matched_count: int = 0

    @property
    def ok(self) -> bool:
        return not self.only_in_source and not self.only_in_target

    def report(self) -> str:
        lines = [
            f"原页值数：{self.source_count}　库内值数：{self.target_count}　匹配：{self.matched_count}",
        ]
        if self.ok:
            lines.append("结果：多重集完全一致 ✓")
        else:
            if self.only_in_source:
                lines.append(f"原页多出（库内漏录）：{self.only_in_source}")
            if self.only_in_target:
                lines.append(f"库内多出（原页无据）：{self.only_in_target}")
        return "\n".join(lines)


def flatten_values(rows: Iterable[Sequence[str]], skip: int = 0) -> list[str]:
    """把二维表展平为值序列，跳过前 skip 列（如牌号/标准等非数值列）。"""
    out: list[str] = []
    for row in rows:
        for cell in row[skip:]:
            v = str(cell).strip()
            if v:
                out.append(v)
    return out


def multiset_compare(
    source: Iterable[str],
    target: Iterable[str],
    *,
    normalize: bool = True,
) -> CompareResult:
    """对两个值序列做多重集比对（忽略顺序与行号）。

    Args:
        source: 原页解码值序列。
        target: 库内录入值序列。
        normalize: 是否去除空白与全角空格差异。

    Returns:
        CompareResult，含双向差值多重集。
    """

    def clean(x: str) -> str:
        s = str(x)
        if normalize:
            s = s.strip().replace("\u3000", "")
        return s

    src = Counter(clean(x) for x in source if clean(x))
    tgt = Counter(clean(x) for x in target if clean(x))

    only_src = list((src - tgt).elements())
    only_tgt = list((tgt - src).elements())
    matched = sum((src & tgt).values())

    return CompareResult(
        only_in_source=sorted(only_src),
        only_in_target=sorted(only_tgt),
        source_count=sum(src.values()),
        target_count=sum(tgt.values()),
        matched_count=matched,
    )
