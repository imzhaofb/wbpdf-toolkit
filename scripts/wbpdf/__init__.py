# -*- coding: utf-8 -*-
"""wbpdf —— WorkBuddy 自建 PDF 读写编辑工具箱。

设计目标：把「七份资料 + 方正说明书 + 字形解码核对指南」的结论，
落成一套可运行、可复用、可自检的 PDF 处理工具，专治国标/工程标准
这类「显示正常、复制乱码」的方正书版矢量 PDF。

核心分支（classify）：
  1. fzbookmaker-glyph  方正书版字形编码型 —— 走字形轮廓哈希字典，拒绝 OCR 猜数
  2. text               常规文本层 PDF   —— 直接抽取，零 OCR
  3. scanned            扫描/图片版       —— 预留 OCR 接口（Indra / PP-OCRv6）

命令入口见 cli.py；纯函数均带类型标注与 docstring，便于接入 Skills/MCP。
"""
from .classify import classify, PDFKind, Classification
from .pageclass import classify_pages, PageMap, PageVerdict
from .extract import extract_pdf, ExtractResult, PageExtract
from .glyph import GlyphDecoder, GlyphDictionary, build_dictionary
from .table import TableGrid, extract_table
from .compare import multiset_compare, CompareResult
from . import dictdb
from . import rag
from .inspector import (
    inspect, InspectorVerdict, available as inspector_available,
    deep_inspect, ocr_route, RoutePlan,
)

__version__ = "2.0.0"
__all__ = [
    "classify", "PDFKind", "Classification",
    "classify_pages", "PageMap", "PageVerdict",
    "extract_pdf", "ExtractResult", "PageExtract",
    "GlyphDecoder", "GlyphDictionary", "build_dictionary",
    "TableGrid", "extract_table",
    "multiset_compare", "CompareResult",
    "inspect", "InspectorVerdict", "inspector_available",
    "deep_inspect", "ocr_route", "RoutePlan",
    "dictdb", "rag",
]
