"""剧本文件解析：把上传的文件转成纯文本。

支持 .txt / .md / .docx / .pdf。解析库缺失或格式不支持时抛 ScriptParseError，
由接口层转成 400，不静默失败。
"""
from __future__ import annotations

import io
from pathlib import Path

MAX_BYTES = 5 * 1024 * 1024  # 单文件 5MB
ALLOWED_SUFFIXES = {".txt", ".md", ".markdown", ".docx", ".pdf"}


class ScriptParseError(ValueError):
    """无法解析：格式不支持、文件过大、内容为空、缺少解析库。"""


def _decode_text(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ScriptParseError("文本编码无法识别（试过 UTF-8 / GB18030）")


def _extract_docx(raw: bytes) -> str:
    try:
        import docx  # python-docx
    except ImportError as exc:  # pragma: no cover
        raise ScriptParseError("缺少 python-docx，无法解析 .docx") from exc

    document = docx.Document(io.BytesIO(raw))
    blocks = [p.text.strip() for p in document.paragraphs]
    # 表格里的文字也要，合同/分镜类文档常在表格里
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                blocks.append("　".join(cells))
    return "\n".join(b for b in blocks if b)


def _extract_pdf(raw: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover
        raise ScriptParseError("缺少 pypdf，无法解析 .pdf") from exc

    reader = PdfReader(io.BytesIO(raw))
    pages = [(page.extract_text() or "").strip() for page in reader.pages]
    return "\n".join(p for p in pages if p)


def extract_text(filename: str, raw: bytes) -> str:
    """按后缀选择解析器；返回清理后的纯文本。"""
    if not raw:
        raise ScriptParseError("文件是空的")
    if len(raw) > MAX_BYTES:
        raise ScriptParseError(f"文件过大（上限 {MAX_BYTES // 1024 // 1024}MB）")

    suffix = Path(filename or "").suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise ScriptParseError(
            f"不支持的文件类型 {suffix or '(无后缀)'}；支持 "
            + " / ".join(sorted(ALLOWED_SUFFIXES))
        )

    if suffix == ".docx":
        text = _extract_docx(raw)
    elif suffix == ".pdf":
        text = _extract_pdf(raw)
    else:
        text = _decode_text(raw)

    text = "\n".join(line.strip() for line in text.splitlines())
    text = "\n".join(line for line in text.splitlines() if line)
    if len(text.strip()) < 10:
        raise ScriptParseError("提取到的文本过短，可能是扫描件或空文档")
    return text
