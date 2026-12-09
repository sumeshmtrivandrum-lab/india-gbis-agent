"""HTML parsing helpers shared by the NIC GePNIC, CPPP and generic scrapers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

TENDER_ID_RE = re.compile(r"\b\d{4}_[A-Z0-9]+_\d+_\d+\b", re.I)
GEM_BID_RE = re.compile(r"\bGEM/\d{4}/[A-Z]/\d+\b", re.I)
DATE_RE = re.compile(
    r"\b(\d{1,2}[-/. ](?:\d{1,2}|[A-Za-z]{3,9})[-/. ]\d{2,4}(?:\s+\d{1,2}:\d{2}(?:\s*[AP]M)?)?)", re.I
)


def soupify(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def text_of(node: Optional[Tag]) -> str:
    if node is None:
        return ""
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()


@dataclass
class ListingRow:
    cells: dict[str, str]
    title: str
    ref_no: str
    tender_id: str
    link: str
    organisation: str = ""
    published: str = ""
    closing: str = ""
    opening: str = ""
    raw_cells: list[str] = field(default_factory=list)


# Header keyword -> logical column. First match wins.
HEADER_MAP = [
    ("title", ("title", "name of work", "description", "subject", "tender name", "work name", "brief")),
    ("org", ("organisation", "organization", "department", "dept", "buyer", "ministry", "office")),
    ("published", ("published", "publish", "start date", "issue date", "release")),
    ("closing", ("closing", "submission", "end date", "last date", "due date", "bid end")),
    ("opening", ("opening",)),
    ("ref", ("ref", "tender no", "tender number", "notice no", "nit no", "bid no", "tender id")),
    ("value", ("value", "estimated", "amount", "cost")),
    ("sno", ("s.no", "sl", "sr", "s no", "#")),
]


def classify_header(header: str) -> Optional[str]:
    h = header.lower().strip()
    if not h:
        return None
    # GePNIC/CPPP combine "Title and Ref.No./Tender ID" in one column.
    if "title" in h and ("ref" in h or "tender id" in h):
        return "title"
    for key, needles in HEADER_MAP:
        if any(n in h for n in needles):
            return key
    return None


def split_title_cell(cell: Tag | str) -> tuple[str, str, str]:
    """Split a GePNIC/CPPP "Title and Ref.No./Tender ID" cell into (title, ref, tender_id).

    GePNIC renders ``[Title][Ref No][2026_ABC_123456_1]``; CPPP renders
    ``Title/Ref No/2026_ABC_123456_1``. Other portals just have a title.
    """
    text = text_of(cell) if isinstance(cell, Tag) else re.sub(r"\s+", " ", cell).strip()
    anchor_text = ""
    if isinstance(cell, Tag):
        a = cell.find("a")
        anchor_text = text_of(a) if a else ""

    tender_id = ""
    m = TENDER_ID_RE.search(text)
    if m:
        tender_id = m.group(0)

    brackets = [b.strip() for b in re.findall(r"\[([^\[\]]*)\]", text) if b.strip()]
    if len(brackets) >= 2:
        title = brackets[0]
        rest = [b for b in brackets[1:] if b != tender_id]
        ref = rest[0] if rest else ""
        return title, ref, tender_id

    if tender_id and "/" in text:
        before = text[: text.find(tender_id)].rstrip(" /")
        title = anchor_text.strip("[] ") or before
        remainder = before[len(title):].strip(" /") if before.startswith(title) else ""
        if not remainder and "/" in before and not anchor_text:
            title, _, remainder = before.rpartition("/")
        return title.strip(" /[]"), remainder.strip(" /[]"), tender_id

    title = (anchor_text or text).strip("[] ")
    if tender_id:
        title = title.replace(tender_id, "").strip(" /[]")
    return title, "", tender_id


def find_tender_tables(soup: BeautifulSoup, table_selector: Optional[str] = None) -> list[Tag]:
    if table_selector:
        return [t for t in soup.select(table_selector) if isinstance(t, Tag)]
    preferred = soup.find("table", id="table")
    if preferred is not None:
        return [preferred]
    tables = []
    for table in soup.find_all("table"):
        if table.find("table"):  # skip layout tables that wrap other tables
            continue
        rows = table.find_all("tr")
        if len(rows) < 2:
            continue
        header_text = " ".join(text_of(c) for c in rows[0].find_all(["th", "td"])).lower()
        if any(k in header_text for k in ("title", "tender", "description", "name of work", "subject")):
            tables.append(table)
    return tables


def parse_listing_table(html: str, base_url: str, table_selector: Optional[str] = None) -> list[ListingRow]:
    """Parse a tender listing table by header names. Works for GePNIC, CPPP and most simple portals."""
    soup = soupify(html)
    rows_out: list[ListingRow] = []
    for table in find_tender_tables(soup, table_selector):
        trs = table.find_all("tr")
        header_idx = None
        columns: list[Optional[str]] = []
        for i, tr in enumerate(trs[:5]):
            cells = tr.find_all(["th", "td"])
            mapped = [classify_header(text_of(c)) for c in cells]
            if "title" in mapped:
                header_idx, columns = i, mapped
                break
        if header_idx is None:
            continue
        for tr in trs[header_idx + 1:]:
            cells = tr.find_all(["td", "th"], recursive=False) or tr.find_all(["td", "th"])
            if len(cells) < 2:
                continue
            values: dict[str, str] = {}
            title_cell: Optional[Tag] = None
            for col, cell in zip(columns, cells):
                if col is None:
                    continue
                if col == "title" and title_cell is None:
                    title_cell = cell
                values.setdefault(col, text_of(cell))
            if title_cell is None:
                continue
            title, ref, tid = split_title_cell(title_cell)
            if not title or len(title) < 4:
                continue
            link = ""
            a = title_cell.find("a", href=True) or tr.find("a", href=True)
            if a is not None and not a["href"].lower().startswith("javascript"):
                link = urljoin(base_url, a["href"])
            if not ref and values.get("ref"):
                ref = values["ref"]
            if not tid:
                m = TENDER_ID_RE.search(" ".join(text_of(c) for c in cells))
                tid = m.group(0) if m else ""
            rows_out.append(
                ListingRow(
                    cells=values,
                    title=title,
                    ref_no=ref,
                    tender_id=tid,
                    link=link,
                    organisation=values.get("org", ""),
                    published=values.get("published", ""),
                    closing=values.get("closing", ""),
                    opening=values.get("opening", ""),
                    raw_cells=[text_of(c) for c in cells],
                )
            )
    return rows_out


def find_next_link(html: str, base_url: str) -> Optional[str]:
    """Find the "next page" link (GePNIC uses id=linkFwd; Drupal/CPPP uses rel=next or 'next ›')."""
    soup = soupify(html)
    a = soup.find("a", id="linkFwd") or soup.find("a", rel="next")
    if a is None:
        for cand in soup.find_all("a", href=True):
            label = text_of(cand).lower()
            if label in {"next", "next >", "next ›", "next »", ">", "›", "»"} or label.startswith("next"):
                a = cand
                break
    if a is None or not a.get("href") or a["href"].lower().startswith("javascript"):
        return None
    return urljoin(base_url, a["href"])


def parse_detail_pairs(html: str) -> dict[str, str]:
    """Extract label/value pairs from a tender detail page.

    GePNIC uses ``td.td_caption`` / ``td.td_field``; elsewhere we fall back to
    pairing adjacent cells in rows whose cells alternate label, value.
    """
    soup = soupify(html)
    pairs: dict[str, str] = {}
    captions = soup.select("td.td_caption")
    if captions:
        for cap in captions:
            val = cap.find_next_sibling("td")
            label = text_of(cap).rstrip(":").strip()
            if label and val is not None and label not in pairs:
                pairs[label] = text_of(val)
        return pairs
    for tr in soup.find_all("tr"):
        cells = tr.find_all(["td", "th"], recursive=False)
        if len(cells) < 2 or len(cells) % 2:
            continue
        for i in range(0, len(cells), 2):
            label = text_of(cells[i]).rstrip(":").strip()
            if 2 < len(label) < 60 and label not in pairs:
                pairs[label] = text_of(cells[i + 1])
    return pairs


DETAIL_KEYS = {
    "estimated_value": ("tender value", "estimated cost", "estimated value", "ecv", "value of work"),
    "emd": ("emd amount", "emd fee", "earnest money", "emd"),
    "emd_exemption": ("emd exemption", "emd fee type", "exemption"),
    "work_description": ("work description", "brief description", "scope of work", "description"),
    "pre_qualification": ("pre qualification", "eligibility", "prequalification"),
    "product_category": ("product category", "tender category", "category"),
    "closing_date": ("bid submission end date", "submission end date", "closing date", "bid end date"),
    "location": ("location",),
    "period_of_work": ("period of work",),
    "nda_pre_qualification": ("nda/pre qualification", "nda"),
    "allow_preferential_bidder": ("preferential bidder", "msme", "startup"),
}


def summarise_detail(pairs: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    lowered = {k.lower(): v for k, v in pairs.items()}
    for key, needles in DETAIL_KEYS.items():
        for label, value in lowered.items():
            if value and any(n in label for n in needles):
                out.setdefault(key, value[:600])
                break
    return out
