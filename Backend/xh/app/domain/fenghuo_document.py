from io import BytesIO
from pathlib import PurePosixPath
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from pydantic import BaseModel
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from app.errors import AppError

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_DOCUMENT_CHARS = 24_000
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class DocumentPart(BaseModel):
    locator: str
    text: str


def read_document(filename: str, content: bytes) -> list[DocumentPart]:
    suffix = PurePosixPath(filename).suffix.lower()
    try:
        if suffix == ".docx":
            with ZipFile(BytesIO(content)) as archive:
                entry = archive.getinfo("word/document.xml")
                if entry.file_size > MAX_UPLOAD_BYTES:
                    raise AppError(413, "FENGHUO_DOCUMENT_TOO_LARGE", "Word 正文超出大小限制")
                root = ElementTree.fromstring(archive.read(entry))
            parts = [
                DocumentPart(
                    locator=f"第 {index} 段",
                    text="".join(node.text or "" for node in paragraph.iter(f"{WORD}t")).strip(),
                )
                for index, paragraph in enumerate(root.iter(f"{WORD}p"), 1)
            ]
        elif suffix == ".pdf":
            reader = PdfReader(BytesIO(content))
            if reader.is_encrypted:
                raise AppError(422, "FENGHUO_DOCUMENT_ENCRYPTED", "请上传未加密的 PDF")
            if len(reader.pages) > 50:
                raise AppError(413, "FENGHUO_DOCUMENT_TOO_LARGE", "PDF 最多支持 50 页")
            parts = [
                DocumentPart(locator=f"第 {index} 页", text=(page.extract_text() or "").strip())
                for index, page in enumerate(reader.pages, 1)
            ]
        else:
            raise AppError(415, "FENGHUO_DOCUMENT_TYPE", "请上传 .docx 或 .pdf 文件")
    except (BadZipFile, KeyError, ElementTree.ParseError, PyPdfError, ValueError, OSError) as exc:
        raise AppError(422, "FENGHUO_DOCUMENT_INVALID", "无法读取制度文档") from exc
    if any(not part.text for part in parts) and suffix == ".pdf":
        raise AppError(422, "FENGHUO_DOCUMENT_NO_TEXT", "PDF 存在无法提取正文的页面，请提供可选中文字的版本")
    parts = [part for part in parts if part.text]
    if not parts:
        raise AppError(422, "FENGHUO_DOCUMENT_NO_TEXT", "未提取到制度正文")
    if sum(len(part.text) for part in parts) > MAX_DOCUMENT_CHARS:
        raise AppError(413, "FENGHUO_DOCUMENT_TOO_LARGE", "制度正文超出长度限制")
    return parts
