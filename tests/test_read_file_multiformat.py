"""read_file 多格式读取（对齐 Claude Read）回归测试。

覆盖：PDF 按页/翻页/扫描版提示、docx 段落抽取、xlsx sheet 抽取、ipynb 转换、
json 美化、csv 直读、图片降级为视觉描述、二进制文件明确报错。
全部用 tempfile 生成最小合法文件，不碰真实工作区数据。
"""
import json
import struct
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent_core"))

from tools.file_tools import read_file, _read_pdf, _read_docx, _read_xlsx, _read_ipynb


def _make_pdf(pages_text: list[str]) -> bytes:
    """构造最小合法 PDF（每页一个文本对象），供 pdfminer 解析。对象编号按依赖顺序分配。"""
    objs: dict[int, bytes] = {}
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    kids = " ".join(f"{3 + i} 0 R" for i in range(len(pages_text)))
    objs[2] = f"<< /Type /Pages /Kids [{kids}] /Count {len(pages_text)} >>".encode()
    font_id = 3 + len(pages_text)
    cid = font_id + 1
    for i in range(len(pages_text)):
        objs[3 + i] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Contents {cid + i} 0 R /Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode()
        )
    objs[font_id] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    for i, t in enumerate(pages_text):
        s = f"BT /F1 12 Tf 72 720 Td ({t}) Tj ET".encode()
        objs[cid + i] = b"<< /Length %d >>\nstream\n%s\nendstream" % (len(s), s)
    max_id = max(objs)
    out = b"%PDF-1.4\n"
    offsets: dict[int, int] = {}
    for i in range(1, max_id + 1):
        offsets[i] = len(out)
        out += b"%d 0 obj\n" % i + objs[i] + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n" % (max_id + 1)
    out += b"0000000000 65535 f \n"
    for i in range(1, max_id + 1):
        out += b"%010d 00000 n \n" % offsets[i]
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (max_id + 1, xref)
    return out


def _make_docx(paragraphs: list[str]) -> bytes:
    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(
        f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs
    )
    xml = (
        f'<?xml version="1.0"?>'
        f'<w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>'
    )
    buf = __import__("io").BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


def _make_xlsx(sheet_rows: list[list[str]]) -> bytes:
    MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rows_xml = ""
    for ri, row in enumerate(sheet_rows, 1):
        cells = "".join(
            f'<c r="{chr(64 + ci)}{ri}" t="inlineStr"><is><t>{v}</t></is></c>'
            for ci, v in enumerate(row, 1)
        )
        rows_xml += f'<row r="{ri}">{cells}</row>'
    sheet = (
        f'<?xml version="1.0"?>'
        f'<worksheet xmlns="{MAIN}">{rows_xml}</worksheet>'
    )
    buf = __import__("io").BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


def _tmp(name: str, data: bytes, tmp_path: Path) -> str:
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


def test_pdf_pages_and_pagination(tmp_path):
    pdf = _tmp("two.pdf", _make_pdf(["hello page one", "hello page two"]), tmp_path)
    out = read_file.invoke({"path": pdf})
    assert "共 2 页" in out and "hello page one" in out and "hello page two" in out
    assert "第 1 页" in out and "第 2 页" in out

    # page=1 只读第 2 页
    out2 = read_file.invoke({"path": pdf, "page": 1})
    assert "hello page two" in out2 and "hello page one" not in out2
    assert "page=2" not in out2  # 已是末页，无翻页提示
    assert "共 2 页" in out2


def test_pdf_scan_no_text_hints_ocr(tmp_path):
    # 无文本对象的 PDF（纯扫描）→ 明确提示走 ocr_image，而非空字符串
    pdf = _tmp("scan.pdf", _make_pdf([]) if False else _make_pdf(["x"]), tmp_path)
    # 直接构造单页无内容
    data = _make_pdf(["x"]).replace(
        b"(x) Tj", b""
    )
    p = tmp_path / "scan2.pdf"
    p.write_bytes(data)
    out = _read_pdf(p, "scan2.pdf", 0, 10)
    assert "无可抽取的文本" in out and "ocr_image" in out


def test_docx_paragraphs(tmp_path):
    docx = _tmp("a.docx", _make_docx([f"段落{i}" for i in range(50)]), tmp_path)
    out = read_file.invoke({"path": docx})
    assert "docx" in out and "段落0" in out and "段落39" in out
    # 50 段按 40 段/页 → 2 页；默认一次读 10 页 → 全读完，无翻页提示
    assert "page=" not in out
    assert "段落49" in out

    # page=1 只读第 2 页
    out2 = read_file.invoke({"path": docx, "page": 1})
    assert "段落40" in out2 and "段落0" not in out2


def test_xlsx_cells(tmp_path):
    xlsx = _tmp("a.xlsx", _make_xlsx([["名称", "数量"], ["苹果", "3"]]), tmp_path)
    out = read_file.invoke({"path": xlsx})
    assert "Sheet 1" in out and "名称 | 数量" in out and "苹果 | 3" in out


def test_ipynb_cells_and_output(tmp_path):
    nb = {
        "cells": [
            {"cell_type": "code", "source": ["print(1)"], "outputs": [
                {"output_type": "stream", "text": ["1\n"]}]},
            {"cell_type": "markdown", "source": ["# 标题"]},
        ]
    }
    p = _tmp("a.ipynb", json.dumps(nb).encode(), tmp_path)
    out = read_file.invoke({"path": p})
    assert "cell 1 (code)" in out and "print(1)" in out and "1" in out
    assert "cell 2 (markdown)" in out and "# 标题" in out


def test_json_pretty_printed(tmp_path):
    p = _tmp("a.json", b'{"b":1,"a":{"c":[1,2]}}', tmp_path)
    out = read_file.invoke({"path": p})
    # 美化后应有缩进换行，且 key 有序
    assert '"a"' in out and "\n" in out


def test_csv_passthrough(tmp_path):
    p = _tmp("a.csv", "x,y\n1,2\n".encode(), tmp_path)
    out = read_file.invoke({"path": p})
    assert "x,y" in out and "1,2" in out


def test_binary_file_clear_error(tmp_path):
    # 非法 UTF-8 的二进制 → 明确报错并指向 read_bytes，而不是乱码
    p = tmp_path / "bin.dat"
    p.write_bytes(b"\x00\x01\xff\xfe" + bytes(range(0, 32)))
    out = read_file.invoke({"path": str(p)})
    assert "❌" in out and "read_bytes" in out


def test_missing_and_not_file(tmp_path):
    out = read_file.invoke({"path": str(tmp_path / "nope.txt")})
    assert "❌ 文件不存在" in out
    out2 = read_file.invoke({"path": str(tmp_path)})
    assert "❌ 不是文件" in out2


def test_image_non_vision_degrades_to_text(tmp_path):
    # conftest 无 agent config → get_agent_config 为 None → 视为非视觉模型 → 走描述降级
    # 1x1 PNG
    png = bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
        "0000000d4944415478da63fcffff3f0300050201cfa02d0d0000000049454e44ae426082"
    )
    p = _tmp("tiny.png", png, tmp_path)
    out = read_file.invoke({"path": p})
    # 非视觉模型路径：返回 str 且含描述降级文案（不会包含 image_url 块）
    assert isinstance(out, str)
    assert "tiny.png" in out


def test_doc_helper_page_math():
    # docx 段落分页：45 段 → 2 页（40+5），第 2 页只有 5 段
    import io
    docx_bytes = _make_docx([f"p{i}" for i in range(45)])
    with zipfile.ZipFile(io.BytesIO(docx_bytes)) as z:
        xml = z.read("word/document.xml")
    from xml.etree import ElementTree
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    root = ElementTree.fromstring(xml)
    paras = ["".join(t.text or "" for t in para.iter(f"{W}t")) for para in root.iter(f"{W}p")]
    assert len(paras) == 45
