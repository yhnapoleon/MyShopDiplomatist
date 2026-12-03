"""RAilG c7048a3, railg/retrieval/parents.py. See knowledge_seed/RAilG-LICENSE.txt."""
import re

_TH_RE = re.compile(r"^<th>(.*?)</th>\s*\n?", flags=re.S)


def strip_propagated_header(text: str) -> tuple[str, str]:
    """剥掉传播上去的表头,返回 (表头行, 剩余内容)。"""
    m = _TH_RE.match(text)
    if not m:
        return "", text
    return m.group(1).strip(), text[m.end():]


def rejoin_table(pieces: list[str]) -> str:
    """把表格子块拼回一张完整表:表头只留一份。"""
    header = ""
    rows: list[str] = []
    for piece in pieces:
        found, body = strip_propagated_header(piece)
        if found and not header:
            header = found
        body = body.strip()
        if body:
            rows.append(body)
    if not header:
        return "\n".join(rows)
    # 还原成标准 markdown 表格:表头 + 分隔行 + 数据行
    n_cols = max(1, header.count("|") - 1)
    sep = "|" + "|".join([" --- "] * n_cols) + "|"
    body = "\n".join(rows)
    # 子块里若已带分隔行就不再补
    if body.lstrip().startswith("|") and re.match(r"^\|[\s:-]+\|", body.lstrip()):
        return f"{header}\n{body}"
    return f"{header}\n{sep}\n{body}"

