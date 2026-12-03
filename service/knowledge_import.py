"""Parse public merchant source files. Every child carries a source coordinate."""
import csv
import io
import math
import re
from pathlib import Path
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from .knowledge_tables import rejoin_table

KINDS = {"size", "compatibility", "wash", "activity", "return", "faq"}
SCOPE = ("sku", "size", "device", "activity", "region", "event")
ALIASES = {
    "SKU": "sku", "商品编码": "sku", "商品系列": "family", "款式": "style", "尺码": "size",
    "袖长（cm）": "sleeve_cm", "袖长(cm)": "sleeve_cm", "测量口径": "method",
    "单位": "unit", "型号": "device", "设备型号": "device", "用途": "usage",
    "协议": "protocol", "线材要求": "cable", "线材": "cable", "兼容结果": "result",
    "活动": "activity", "地区": "region", "事件": "event",
    "条件": "conditions", "例外": "exceptions", "条款号": "clause",
}
REQUIRED = {
    "size": ("sku", "style", "size", "sleeve_cm", "method"),
    "compatibility": ("sku", "device", "usage", "protocol", "result"),
}
META_KEYS = set(SCOPE) | {"fact_key", "value", "clause"}


def _parent(role, text, locator):
    return {"role": role, "text": text, "locator": locator}


def _row(head, values, locator, head_locator, kind, metadata, parents, issues):
    keys = [ALIASES.get(k, k) for k in head]
    if not all(keys) or len(keys) != len(set(keys)) or len(values) != len(keys):
        issues.append(f"{locator}：请核对表头、空列及数据列数")
        return None
    fields = dict(metadata)
    for key, value in zip(keys, values):
        if key in SCOPE and metadata.get(key):
            if value and value != metadata[key]:
                issues.append(f"{locator}：{key} 与文件声明的适用范围不一致")
            continue
        fields[key] = value
    for key in REQUIRED.get(kind, ()):
        if not fields.get(key):
            issues.append(f"{locator}：缺少 {key}")
    if kind == "size":
        if fields.get("unit") not in (None, "", "cm", "厘米"):
            issues.append(f"{locator}：袖长单位与厘米列不一致")
        fields["unit"] = "cm"
        try:
            number = float(fields["sleeve_cm"])
            if not math.isfinite(number) or number <= 0:
                raise ValueError
            fields["sleeve_cm"] = int(number) if number.is_integer() else number
        except (KeyError, TypeError, ValueError):
            issues.append(f"{locator}：袖长需要正数")
    return dict(text=" | ".join(values), locator=locator, fields=fields,
                parents=[*parents, _parent("header", " | ".join(head), head_locator)])


def _csv(content, filename):
    reader = csv.reader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
    table = []
    end = 0
    for row in reader:
        first, end = end + 1, reader.line_num
        if not any(row):
            continue
        letters = _column(len(row))
        location = f"{filename}!A{first}:{letters}{end}"
        table.append(([str(v).strip() for v in row], location))
    return [table]


def _column(n):
    result = ""
    while n:
        n, rest = divmod(n - 1, 26)
        result = chr(65 + rest) + result
    return result


def _xlsx(content, issues):
    from openpyxl import load_workbook
    from openpyxl.utils.cell import range_boundaries
    from openpyxl.utils.exceptions import InvalidFileException
    try:
        with ZipFile(io.BytesIO(content)) as bundle:
            if sum(f.file_size for f in bundle.infolist()) > 32 * 1024**2:
                raise ValueError("XLSX 解压后超过 32 MiB")
            total_cells = 0
            for path in bundle.namelist():
                if not path.startswith("xl/worksheets/") or not path.endswith(".xml"):
                    continue
                rows = cols = 0
                with bundle.open(path) as source:
                    for _, node in ElementTree.iterparse(source):
                        tag = node.tag.rsplit("}", 1)[-1]
                        if tag in {"dimension","mergeCell","c"}:
                            ref = node.get("r" if tag == "c" else "ref")
                            if ref:
                                _, _, col, row = range_boundaries(ref)
                                if not col or not row:
                                    raise ValueError("XLSX 坐标需要明确行列")
                                rows, cols = max(rows,row), max(cols,col)
                        node.clear()
                total_cells += rows * cols
                if total_cells > 100000:
                    raise ValueError("XLSX 各工作表的行列范围合计超过 100000 个单元格")
        book = load_workbook(io.BytesIO(content), data_only=False)
        cached = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    except (InvalidFileException, BadZipFile, KeyError, OSError, ElementTree.ParseError) as exc:
        raise ValueError("XLSX 文件结构无效") from exc
    tables = []
    try:
        for sheet in book.worksheets:
            table = []
            if sheet.sheet_state != "visible":
                continue
            for merged in sheet.merged_cells.ranges:
                issues.append(f"{sheet.title}!{merged}：合并单元格需核对归属")
            for cells, cache in zip(sheet.iter_rows(), cached[sheet.title].iter_rows()):
                if not any(c.value is not None for c in cells):
                    continue
                values = []
                for cell, copy in zip(cells, cache):
                    value = cell.value
                    if cell.data_type == "f":
                        value = copy.value
                        if value is None:
                            issues.append(f"{sheet.title}!{cell.coordinate}：公式缺少缓存值")
                    values.append("" if value is None else str(value).strip())
                table.append((values, f"{sheet.title}!{cells[0].coordinate}:{cells[-1].coordinate}"))
            tables.append(table)
    finally:
        book.close()
        cached.close()
    return tables


def _sections(lines):
    heading, heading_line, rows = "", 0, []
    for n, line in enumerate(lines, 1):
        if match := re.match(r"^#{1,6}\s+(.+?)\s*$", line):
            if rows:
                yield heading, heading_line, rows
            heading, heading_line, rows = match[1], n, []
        elif line.strip():
            rows.append((n, line.strip()))
        else:
            rows.append((n, ""))
    if rows:
        yield heading, heading_line, rows


def _markdown(content, filename, kind, metadata, issues):
    segments = []
    for heading, heading_line, lines in _sections(content.decode("utf-8-sig").splitlines()):
        section_start = len(segments)
        def loc(first, last):
            return f"{filename} § {heading or '正文'} · L{first}" + (f"–L{last}" if last != first else "")
        parents = [_parent("heading", heading, loc(heading_line, heading_line))] if heading else []
        chunks, para, groups = [], [], []
        for n, line in [*lines, (0, "")]:
            table_line = line.startswith("|")
            if para and (not line or table_line != para[-1][1].startswith("|")):
                groups.append(para)
                para = []
            if line:
                para.append((n, line))
        for group in groups:
            first, last = group[0][0], group[-1][0]
            if group[0][1].startswith("|"):
                rows = [[v.strip() for v in line.strip("|").split("|")] for _, line in group]
                if len(rows) < 3 or not all(re.fullmatch(r":?-{3,}:?", v) for v in rows[1]):
                    issues.append(f"{loc(first,last)}：Markdown 表缺少完整表头与分隔行")
                    continue
                for ix in range(2, len(rows)):
                    row = _row(rows[0], rows[ix], loc(group[ix][0], group[ix][0]),
                               loc(first, first), kind, metadata, parents, issues)
                    if row:
                        segments.append(row)
                continue
            # A new labelled condition/exception on the next line also has its own locator.
            pieces = []
            for point, line in group:
                if not pieces or re.match(r"^(?:适用条件|条件|例外|除外|注)[：:]", line):
                    pieces.append([])
                pieces[-1].append((point, line))
            for piece in pieces:
                value = "\n".join(v for _, v in piece)
                match = re.match(r"^(适用条件|条件|例外|除外|注)[：:]\s*(.*)", value, re.S)
                if match:
                    role = {"例外": "exception", "除外": "exception", "注": "note"}.get(match[1], "condition")
                    parents.append(_parent(role, value, loc(piece[0][0], piece[-1][0])))
                else:
                    chunks.append((value, loc(piece[0][0], piece[-1][0])))
        for value, location in chunks:
            if kind in REQUIRED:
                issues.append(f"{location}：商品规格须使用逐行表格")
                continue
            fields = dict(metadata, clause=metadata.get("clause") or heading)
            for field, role in (("conditions","condition"), ("exceptions","exception")):
                fields[field] = "\n".join(p["text"] for p in parents if p["role"] == role)
            segments.append(dict(text=value, locator=location, fields=fields, parents=parents.copy()))
        # Scope footnotes only to rows within this section, never to adjacent headings.
        for row in segments[section_start:]:
            if any(p["role"] == "header" for p in row["parents"]):
                for p in parents:
                    if p not in row["parents"]:
                        row["parents"].append(p)
    return segments


def parse_document(content, filename, kind, metadata):
    if kind not in KINDS:
        raise ValueError("不支持的资料类型")
    if not isinstance(metadata, dict) or set(metadata) - META_KEYS or any(
            not isinstance(v, str) or not v.strip() for v in metadata.values()):
        raise ValueError("资料范围应为有效字符串；条件与例外请填写在原文中")
    issues, segments = [], []
    suffix = Path(filename).suffix.lower()
    try:
        if suffix == ".md":
            segments = _markdown(content, filename, kind, metadata, issues)
        elif suffix in {".xlsx", ".csv"}:
            tables = _csv(content, filename) if suffix == ".csv" else _xlsx(content, issues)
            for table in tables:
                if not table:
                    continue
                (head, location), *rows = table
                for values, address in rows:
                    item = _row(head, values, address, location, kind, metadata, [], issues)
                    if item:
                        segments.append(item)
        else:
            raise ValueError("支持 CSV、XLSX 和 Markdown 原件")
    except (UnicodeError, csv.Error) as exc:
        raise ValueError("CSV 或 Markdown 需要有效的 UTF-8 文本") from exc
    if not segments:
        issues.append("没有可发布的数据行或条款")
    for seg in segments:
        fields = seg["fields"]
        if kind == "wash" and not fields.get("sku"):
            issues.append(f"{seg['locator']}：洗标缺少 SKU")
        if kind == "activity" and not all(fields.get(k) for k in ("activity", "event")):
            issues.append(f"{seg['locator']}：活动缺少活动标识或适用事件")
        if fields.get("value") and str(fields["value"]) not in seg["text"]:
            issues.append(f"{seg['locator']}：结论 value 未出现在原文")
    return segments, issues


def table_excerpt(segment):
    header = next((p["text"] for p in segment["parents"] if p["role"] == "header"), None)
    if header is None:
        return None
    # RAilG's round-trip formatter receives only this permitted row. Keeping original
    # cell coordinates on the child avoids exposing the neighbouring SKU as context.
    return rejoin_table([f"<th>| {header} |</th>\n| {segment['text']} |"])


def index_text(segment):
    return "\n".join([*(p["text"] for p in segment["parents"] if p["role"] == "heading"),
                      table_excerpt(segment) or segment["text"], *(p["text"] for p in segment["parents"]
                                        if p["role"] not in {"heading","header"})])
